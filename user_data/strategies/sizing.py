import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from pandas import DataFrame

from trend_ema import MAX_STAKE_RATIO, RISK_PER_TRADE, TrendEma, risk_based_stake

TARGET_VOL = 0.60
VOL_WINDOW = 24 * 30
HOURS_PER_YEAR = 24 * 365

def realized_vol(close: pd.Series, window: int = VOL_WINDOW, periods_per_year: int = HOURS_PER_YEAR) -> pd.Series:
        returns = np.log(close).diff()
    return returns.rolling(window).std() * np.sqrt(periods_per_year)

def vol_scale(vol: float, target: float = TARGET_VOL) -> float:
        if not np.isfinite(vol) or vol <= 0:
        return 1.0
    return min(1.0, target / vol)

class TrendEmaVolTarget(TrendEma):

    startup_candle_count = 2 * 200 + VOL_WINDOW
    target_vol = TARGET_VOL
    vol_window = VOL_WINDOW
    periods_per_year = HOURS_PER_YEAR

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["rvol"] = realized_vol(dataframe["close"], self.vol_window, self.periods_per_year)
        return dataframe

    def custom_stake_amount(
        self, pair: str, current_time: datetime, current_rate: float, proposed_stake: float,
        min_stake: float | None, max_stake: float, leverage: float, entry_tag: str | None,
        side: str, **kwargs,
    ) -> float:
        capital = self.wallets.get_total_stake_amount()
        stake = risk_based_stake(capital, RISK_PER_TRADE, self.stoploss, MAX_STAKE_RATIO)
        vol = float("nan")
        dp = getattr(self, "dp", None)
        if dp is not None:
            dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
            if dataframe is not None and not dataframe.empty and "rvol" in dataframe:
                vol = float(dataframe["rvol"].iloc[-1])
        return min(stake * vol_scale(vol, self.target_vol), max_stake)

class VolTarget45(TrendEmaVolTarget):
    target_vol = 0.45

class VolTarget80(TrendEmaVolTarget):
    target_vol = 0.80

VOL_NEIGHBOURS = [VolTarget45, VolTarget80]

from regime import TrendEmaBtcRising

class TrendEmaVolTargetBtc(TrendEmaBtcRising, TrendEmaVolTarget):
    pass

TOP_N = 15
VOLUME_WINDOW = 24 * 30

def volume_rank_flags(frames: dict[str, DataFrame], top_n: int = TOP_N, window: int = VOLUME_WINDOW) -> DataFrame:
        qv = {}
    for pair, df in frames.items():
        s = (df["close"] * df["volume"]).set_axis(pd.DatetimeIndex(df["date"]))
        qv[pair] = s.rolling(window, min_periods=window).sum().shift(1)
    table = pd.DataFrame(qv).sort_index()
    ranks = table.rank(axis=1, ascending=False, method="first")
    return ranks.le(top_n) & table.notna()

class TrendEmaVolTargetTopVol(TrendEmaVolTarget):

    top_n = TOP_N
    _flags_cache: dict = {}

    def _flags(self) -> DataFrame | None:
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        pairs = tuple(sorted(dp.current_whitelist()))
        frames = {}
        for p in pairs:
            df = dp.get_pair_dataframe(p, self.timeframe)
            if df is not None and not df.empty:
                frames[p] = df
        if not frames:
            return None
        key = (pairs, self.top_n, max(len(f) for f in frames.values()), max(f["date"].iloc[-1] for f in frames.values()))
        if key not in self._flags_cache:
            type(self)._flags_cache = {key: volume_rank_flags(frames, self.top_n)}
        return self._flags_cache[key]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["in_top"] = True
        flags = self._flags()
        if flags is not None and metadata.get("pair") in flags:
            col = flags[metadata["pair"]]
            dates = pd.DatetimeIndex(dataframe["date"])
            dataframe["in_top"] = col.reindex(dates).fillna(False).astype(bool).to_numpy()
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[~dataframe["in_top"], ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

from freqtrade.persistence import Trade

PORTFOLIO_VOL_BUDGET = 0.15

def portfolio_room(open_loads: list[float], budget: float = PORTFOLIO_VOL_BUDGET) -> float:
        return max(0.0, budget - sum(open_loads))

class TrendEmaVolTargetPortfolio(TrendEmaVolTarget):

    vol_budget = PORTFOLIO_VOL_BUDGET

    def _vol_now(self, pair: str) -> float:
        dp = getattr(self, "dp", None)
        if dp is None:
            return float("nan")
        dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty or "rvol" not in dataframe:
            return float("nan")
        return float(dataframe["rvol"].iloc[-1])

    def custom_stake_amount(
        self, pair: str, current_time: datetime, current_rate: float, proposed_stake: float,
        min_stake: float | None, max_stake: float, leverage: float, entry_tag: str | None,
        side: str, **kwargs,
    ) -> float:
        stake = super().custom_stake_amount(
            pair, current_time, current_rate, proposed_stake, min_stake, max_stake, leverage, entry_tag, side, **kwargs
        )
        vol = self._vol_now(pair)
        if not np.isfinite(vol) or vol <= 0:
            return stake
        capital = self.wallets.get_total_stake_amount()
        loads = []
        for t in Trade.get_trades_proxy(is_open=True):
            v = self._vol_now(t.pair)
            loads.append(t.stake_amount / capital * (v if np.isfinite(v) else vol))
        room = portfolio_room(loads, self.vol_budget)
        return min(stake, capital * room / vol)

CORE_PAIRS = ("BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT")
POOL2_TOP_N = 20
DAILY_SMA = 200

def daily_above_sma(daily: DataFrame, hourly_dates: pd.Series, length: int = DAILY_SMA) -> np.ndarray:
        sma = daily["close"].rolling(length).mean()
    flags = pd.DataFrame({
        "available_from": (daily["date"] + pd.Timedelta(days=1)).astype("datetime64[ns, UTC]"),
        "above": (daily["close"] > sma).to_numpy(),
    }).sort_values("available_from")
    left = pd.DataFrame({"date": pd.DatetimeIndex(hourly_dates).astype("datetime64[ns, UTC]")})
    merged = pd.merge_asof(left, flags, left_on="date", right_on="available_from", direction="backward")
    return merged["above"].fillna(False).astype(bool).to_numpy()

class TrendEmaVolTargetPool2(TrendEmaVolTargetTopVol):

    top_n = POOL2_TOP_N

    def informative_pairs(self):
        dp = getattr(self, "dp", None)
        pairs = dp.current_whitelist() if dp is not None else []
        return [(p, "1d") for p in pairs]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        pair = metadata.get("pair")
        if pair in CORE_PAIRS:
            dataframe["in_top"] = True
            return dataframe
        dp = getattr(self, "dp", None)
        if dp is not None:
            daily = dp.get_pair_dataframe(pair, "1d")
            above = daily_above_sma(daily, dataframe["date"]) if daily is not None and not daily.empty else False
            dataframe["in_top"] = dataframe["in_top"] & above
        return dataframe

PULLBACK_WINDOW = 12

def pullback_entries(dataframe: DataFrame, window: int = PULLBACK_WINDOW) -> pd.Series:
        armed_at = pd.Series(np.where(
        (dataframe["ema_fast"] > dataframe["ema_slow"])
        & (dataframe["ema_fast"].shift(1) <= dataframe["ema_slow"].shift(1))
        & (dataframe["close"] > dataframe["ema_trend"]),
        np.arange(len(dataframe)), np.nan), index=dataframe.index)
    last_arm = armed_at.ffill()
    age = np.arange(len(dataframe)) - last_arm
    touch = (
        (age >= 1) & (age <= window)
        & (dataframe["low"] <= dataframe["ema_fast"])
        & (dataframe["ema_fast"] > dataframe["ema_slow"])
        & (dataframe["close"] > dataframe["ema_trend"])
        & (dataframe["volume"] > 0)
    )
    first = touch & ~touch.groupby(last_arm).cumsum().gt(1)
    return first.fillna(False).astype(bool)

class TrendEmaVolTargetPullback(TrendEmaVolTarget):

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[pullback_entries(dataframe), ["enter_long", "enter_tag"]] = (1, "pullback_ema20")
        return dataframe

class TrendEmaVolTarget2h(TrendEmaVolTarget):
    timeframe = "2h"
    vol_window = 12 * 30
    periods_per_year = 12 * 365
    startup_candle_count = 2 * 200 + 12 * 30

DERISK_START = 0.10
DERISK_END = 0.05
DERISK_FACTOR = 0.5

def derisk_active(starting: float, closed_profits: list[float],
                  start: float = DERISK_START, end: float = DERISK_END) -> bool:
        equity = peak = starting
    on = False
    for profit in closed_profits:
        equity += profit
        peak = max(peak, equity)
        dd = (peak - equity) / peak if peak > 0 else 0.0
        if not on and dd > start:
            on = True
        elif on and dd <= end:
            on = False
    return on

class TrendEmaVolTargetDerisk(TrendEmaVolTarget):

    def custom_stake_amount(
        self, pair: str, current_time: datetime, current_rate: float, proposed_stake: float,
        min_stake: float | None, max_stake: float, leverage: float, entry_tag: str | None,
        side: str, **kwargs,
    ) -> float:
        stake = super().custom_stake_amount(
            pair, current_time, current_rate, proposed_stake, min_stake, max_stake, leverage, entry_tag, side, **kwargs
        )
        closed = sorted(Trade.get_trades_proxy(is_open=False), key=lambda t: t.close_date_utc)
        if derisk_active(self.wallets.get_starting_balance(), [t.close_profit_abs or 0.0 for t in closed]):
            return stake * DERISK_FACTOR
        return stake

from freqtrade.strategy import stoploss_from_absolute
from trend_variants import atr

ATR_STOP_MULT = 3.0
STOP_MIN, STOP_MAX = 0.03, 0.08

def atr_stop_distance(close: float, atr_value: float, mult: float = ATR_STOP_MULT) -> float:
        if not np.isfinite(atr_value) or atr_value <= 0 or close <= 0:
        return STOP_MAX
    return float(min(STOP_MAX, max(STOP_MIN, mult * atr_value / close)))

class TrendEmaVolTargetAtrStop(TrendEmaVolTarget):

    use_custom_stoploss = True

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["atr"] = atr(dataframe)
        return dataframe

    def _signal_row(self, pair: str, when=None):
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        df, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        if df is None or df.empty:
            return None
        if when is None:
            return df.iloc[-1]
        rows = df[df["date"] < when]
        return rows.iloc[-1] if not rows.empty else None

    def custom_stake_amount(
        self, pair: str, current_time: datetime, current_rate: float, proposed_stake: float,
        min_stake: float | None, max_stake: float, leverage: float, entry_tag: str | None,
        side: str, **kwargs,
    ) -> float:
        row = self._signal_row(pair)
        dist = atr_stop_distance(float(row["close"]), float(row["atr"])) if row is not None else STOP_MAX
        vol = float(row["rvol"]) if row is not None and "rvol" in row else float("nan")
        capital = self.wallets.get_total_stake_amount()
        stake = risk_based_stake(capital, RISK_PER_TRADE, -dist, MAX_STAKE_RATIO)
        return min(stake * vol_scale(vol, self.target_vol), max_stake)

    def custom_stoploss(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
        current_profit: float, after_fill: bool, **kwargs,
    ) -> float | None:
        row = self._signal_row(pair, trade.open_date_utc)
        if row is None:
            return None
        dist = atr_stop_distance(float(row["close"]), float(row["atr"]))
        return stoploss_from_absolute(trade.open_rate * (1 - dist), current_rate)

BREADTH_SET_SIZE = 5
BREADTH_MIN_UP = 3

def breadth_count(frames: dict[str, DataFrame], trend_len: int = 200) -> pd.Series:
        ups = {}
    for pair, df in frames.items():
        c = df["close"].set_axis(pd.DatetimeIndex(df["date"]))
        ups[pair] = (c > c.ewm(span=trend_len, adjust=False).mean()).astype(int)
    return pd.DataFrame(ups).sort_index().fillna(0).sum(axis=1)

class TrendEmaVolTargetBreadth(TrendEmaVolTarget):

    _breadth_cache: dict = {}

    def _breadth(self) -> pd.Series | None:
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        frames = {}
        for p in dp.current_whitelist():
            df = dp.get_pair_dataframe(p, self.timeframe)
            if df is not None and not df.empty:
                frames[p] = df
            if len(frames) == BREADTH_SET_SIZE:
                break
        if not frames:
            return None
        key = (tuple(frames), max(len(f) for f in frames.values()), max(f["date"].iloc[-1] for f in frames.values()))
        if key not in self._breadth_cache:
            type(self)._breadth_cache = {key: breadth_count(frames)}
        return self._breadth_cache[key]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["breadth_ok"] = True
        b = self._breadth()
        if b is not None:
            dataframe["breadth_ok"] = (b.reindex(pd.DatetimeIndex(dataframe["date"])).fillna(0) >= BREADTH_MIN_UP).to_numpy()
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[~dataframe["breadth_ok"], ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class _VolTargetLens(TrendEmaVolTarget):
    fast_len, slow_len, trend_len = 20, 50, 200

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_ema import ema

        dataframe["ema_fast"] = ema(dataframe["close"], self.fast_len)
        dataframe["ema_slow"] = ema(dataframe["close"], self.slow_len)
        dataframe["ema_trend"] = ema(dataframe["close"], self.trend_len)
        dataframe["rvol"] = realized_vol(dataframe["close"], self.vol_window, self.periods_per_year)
        return dataframe

class VTFast15(_VolTargetLens):
    fast_len = 15

class VTFast25(_VolTargetLens):
    fast_len = 25

class VTSlow40(_VolTargetLens):
    slow_len = 40

class VTSlow60(_VolTargetLens):
    slow_len = 60

class VTTrend150(_VolTargetLens):
    trend_len = 150

class VTTrend250(_VolTargetLens):
    trend_len = 250
    startup_candle_count = 2 * 250 + VOL_WINDOW

class VTStop6(TrendEmaVolTarget):
    stoploss = -0.06

class VTStop10(TrendEmaVolTarget):
    stoploss = -0.10

class VTVol480(TrendEmaVolTarget):
    vol_window = 480

class VTVol960(TrendEmaVolTarget):
    vol_window = 960
    startup_candle_count = 2 * 200 + 960

VT_NEIGHBOURS = [VTFast15, VTFast25, VTSlow40, VTSlow60, VTTrend150, VTTrend250, VTStop6, VTStop10, VTVol480, VTVol960]

BULL_SMA, BULL_SLOPE_DAYS = 200, 20
BULL_TARGET_VOL = 0.80

def btc_bull_flags(daily: DataFrame, hourly_dates: pd.Series, sma: int = BULL_SMA, days: int = BULL_SLOPE_DAYS) -> np.ndarray:
        s = daily["close"].rolling(sma).mean()
    bull = (daily["close"] > s) & (s > s.shift(days))
    flags = pd.DataFrame({
        "available_from": (daily["date"] + pd.Timedelta(days=1)).astype("datetime64[ns, UTC]"),
        "bull": bull.to_numpy(),
    }).sort_values("available_from")
    left = pd.DataFrame({"date": pd.DatetimeIndex(hourly_dates).astype("datetime64[ns, UTC]")})
    merged = pd.merge_asof(left, flags, left_on="date", right_on="available_from", direction="backward")
    return merged["bull"].fillna(False).astype(bool).to_numpy()

class TrendEmaVolTargetBullVol(TrendEmaVolTarget):

    bull_target_vol = BULL_TARGET_VOL

    def informative_pairs(self):
        return [("BTC/USDT", "1d")]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["btc_bull"] = False
        dp = getattr(self, "dp", None)
        if dp is not None:
            daily = dp.get_pair_dataframe("BTC/USDT", "1d")
            if daily is not None and not daily.empty:
                dataframe["btc_bull"] = btc_bull_flags(daily, dataframe["date"])
        return dataframe

    def custom_stake_amount(
        self, pair: str, current_time: datetime, current_rate: float, proposed_stake: float,
        min_stake: float | None, max_stake: float, leverage: float, entry_tag: str | None,
        side: str, **kwargs,
    ) -> float:
        capital = self.wallets.get_total_stake_amount()
        stake = risk_based_stake(capital, RISK_PER_TRADE, self.stoploss, MAX_STAKE_RATIO)
        vol, bull = float("nan"), False
        dp = getattr(self, "dp", None)
        if dp is not None:
            dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
            if dataframe is not None and not dataframe.empty and "rvol" in dataframe:
                vol = float(dataframe["rvol"].iloc[-1])
                bull = bool(dataframe["btc_bull"].iloc[-1]) if "btc_bull" in dataframe else False
        target = self.bull_target_vol if bull else self.target_vol
        return min(stake * vol_scale(vol, target), max_stake)

KAMA_N, KAMA_FAST, KAMA_SLOW = 10, 2, 30

def kama(close: pd.Series, n: int = KAMA_N, fast: int = KAMA_FAST, slow: int = KAMA_SLOW) -> pd.Series:
        c = close.to_numpy(dtype=float)
    out = np.full(len(c), np.nan)
    if len(c) < n:
        return pd.Series(out, index=close.index)
    change = np.abs(c[n:] - c[:-n])
    step = np.abs(np.diff(c))
    volatility = pd.Series(step).rolling(n).sum().to_numpy()[n - 1:]
    er = np.divide(change, volatility, out=np.zeros_like(change), where=volatility > 0)
    fast_sc, slow_sc = 2 / (fast + 1), 2 / (slow + 1)
    sc = (er * (fast_sc - slow_sc) + slow_sc) ** 2
    out[n - 1] = c[n - 1]
    for i in range(n, len(c)):
        out[i] = out[i - 1] + sc[i - n] * (c[i] - out[i - 1])
    return pd.Series(out, index=close.index)

class TrendEmaVolTargetKama(TrendEmaVolTarget):

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["ema_fast"] = kama(dataframe["close"])
        return dataframe

class TrendEmaVolTargetDaily(TrendEmaVolTarget):

    timeframe = "1d"
    vol_window = 30
    periods_per_year = 365
    startup_candle_count = 2 * 50 + 30

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_ema import ema

        dataframe["ema_fast"] = ema(dataframe["close"], 20)
        dataframe["ema_slow"] = ema(dataframe["close"], 50)
        dataframe["rvol"] = realized_vol(dataframe["close"], self.vol_window, self.periods_per_year)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        ok = (dataframe["ema_fast"] > dataframe["ema_slow"]) & (dataframe["close"] > dataframe["ema_slow"])
        dataframe.loc[ok & ~ok.shift(1, fill_value=False) & (dataframe["volume"] > 0), ["enter_long", "enter_tag"]] = (
            1, "daily_trend_up")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_ema import crossed_below

        dataframe.loc[crossed_below(dataframe["ema_fast"], dataframe["ema_slow"]) & (dataframe["volume"] > 0),
                      ["exit_long", "exit_tag"]] = (1, "ema_cross_down")
        return dataframe

ROUND_TRIP_COST = 2 * 0.0015
FEE_COVER = 3

class TrendEmaVolTargetFeeAware(TrendEmaVolTarget):

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_variants import atr

        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["atr_pct"] = atr(dataframe) / dataframe["close"]
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            too_small = dataframe["atr_pct"] < FEE_COVER * ROUND_TRIP_COST
            dataframe.loc[too_small, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

SIGNAL_EXIT_COOLDOWN_CANDLES = 24

class TrendEmaVolTargetCooldown24(TrendEmaVolTarget):

    signal_exit_cooldown = SIGNAL_EXIT_COOLDOWN_CANDLES

    def confirm_trade_exit(
        self, pair: str, trade, order_type: str, amount: float, rate: float, time_in_force: str,
        exit_reason: str, current_time: datetime, **kwargs,
    ) -> bool:
        if exit_reason == "ema_cross_down":
            from datetime import timedelta

            from freqtrade.exchange import timeframe_to_minutes

            until = current_time + timedelta(minutes=timeframe_to_minutes(self.timeframe) * self.signal_exit_cooldown)
            self.lock_pair(pair, until, reason=f"{self.signal_exit_cooldown} candles after a signal exit")
        return True

class VTCooldown12(TrendEmaVolTargetCooldown24):
    signal_exit_cooldown = 12

class VTCooldown48(TrendEmaVolTargetCooldown24):
    signal_exit_cooldown = 48

class TrendEmaVolTargetDerisk2x(TrendEmaVolTarget):

    position_adjustment_enable = True
    max_entry_position_adjustment = 0

    def _scale_at(self, dataframe: DataFrame, when) -> float:
                rows = dataframe[dataframe["date"] < pd.Timestamp(when) - pd.Timedelta(hours=1) + pd.Timedelta(seconds=1)]
        if rows.empty or "rvol" not in rows:
            return float("nan")
        return vol_scale(float(rows["rvol"].iloc[-1]), self.target_vol)

    def adjust_trade_position(self, trade, current_time, current_rate, current_profit, min_stake, max_stake,
                              current_entry_rate, current_exit_rate, current_entry_profit, current_exit_profit,
                              **kwargs):
        if trade.nr_of_successful_exits > 0 or getattr(trade, "has_open_orders", False):
            return None
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        dataframe, _ = dp.get_analyzed_dataframe(trade.pair, self.timeframe)
        if dataframe is None or dataframe.empty:
            return None
        at_entry = self._scale_at(dataframe, trade.open_date_utc)
        now = vol_scale(float(dataframe["rvol"].iloc[-1]), self.target_vol)
        if np.isfinite(at_entry) and now < 0.5 * at_entry:
            return -(trade.stake_amount / 2), "derisk_vol_2x"
        return None

SHORT_VOL_WINDOW = 72

class TrendEmaVolTargetDerisk72h(TrendEmaVolTargetDerisk2x):

    short_vol_window = SHORT_VOL_WINDOW

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["rvol_short"] = realized_vol(dataframe["close"], self.short_vol_window, self.periods_per_year)
        return dataframe

    def adjust_trade_position(self, trade, current_time, current_rate, current_profit, min_stake, max_stake,
                              current_entry_rate, current_exit_rate, current_entry_profit, current_exit_profit,
                              **kwargs):
        if trade.nr_of_successful_exits > 0 or getattr(trade, "has_open_orders", False):
            return None
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        dataframe, _ = dp.get_analyzed_dataframe(trade.pair, self.timeframe)
        if dataframe is None or dataframe.empty or "rvol_short" not in dataframe:
            return None
        at_entry = self._scale_at(dataframe, trade.open_date_utc)
        now = vol_scale(float(dataframe["rvol_short"].iloc[-1]), self.target_vol)
        if np.isfinite(at_entry) and now < 0.5 * at_entry:
            return -(trade.stake_amount / 2), "derisk_vol_72h"
        return None

class VTDerisk48h(TrendEmaVolTargetDerisk72h):
    short_vol_window = 48

class VTDerisk96h(TrendEmaVolTargetDerisk72h):
    short_vol_window = 96

MIN_HOLD_CANDLES = 24

class TrendEmaVolTargetMinHold24(TrendEmaVolTarget):

    min_hold_candles = MIN_HOLD_CANDLES

    def _old_enough(self, trade, current_time) -> bool:
        from datetime import timedelta

        from freqtrade.exchange import timeframe_to_minutes

        return current_time - trade.open_date_utc >= timedelta(minutes=timeframe_to_minutes(self.timeframe) * self.min_hold_candles)

    def confirm_trade_exit(
        self, pair: str, trade, order_type: str, amount: float, rate: float, time_in_force: str,
        exit_reason: str, current_time: datetime, **kwargs,
    ) -> bool:
        if exit_reason == "ema_cross_down" and not self._old_enough(trade, current_time):
            return False
        return True

    def custom_exit(self, pair: str, trade, current_time: datetime, current_rate: float, current_profit: float, **kwargs):
        if not self._old_enough(trade, current_time):
            return None
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty:
            return None
        last = dataframe.iloc[-1]
        if last["ema_fast"] < last["ema_slow"]:
            return "ema_below_after_minhold"
        return None

MOM_WINDOW = 24 * 30

def momentum_half_flags(frames: dict[str, DataFrame], window: int = MOM_WINDOW) -> DataFrame:
        ret = {}
    for pair, df in frames.items():
        c = df["close"].set_axis(pd.DatetimeIndex(df["date"]))
        ret[pair] = (c / c.shift(window) - 1).shift(1)
    table = pd.DataFrame(ret).sort_index()
    n = table.notna().sum(axis=1)
    ranks = table.rank(axis=1, ascending=False, method="first")
    return ranks.le(np.ceil(n / 2), axis=0) & (table > 0)

class TrendEmaVolTargetMomHalf(TrendEmaVolTargetTopVol):

    _flags_cache: dict = {}

    def _flags(self) -> DataFrame | None:
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        pairs = tuple(sorted(dp.current_whitelist()))
        frames = {p: df for p in pairs if (df := dp.get_pair_dataframe(p, self.timeframe)) is not None and not df.empty}
        if not frames:
            return None
        key = (pairs, max(len(f) for f in frames.values()), max(f["date"].iloc[-1] for f in frames.values()))
        if key not in self._flags_cache:
            type(self)._flags_cache = {key: momentum_half_flags(frames)}
        return self._flags_cache[key]

ADX_GATE = 20

class TrendEmaVolTargetAdx(TrendEmaVolTarget):

    adx_min = ADX_GATE

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_variants import adx

        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["adx"] = adx(dataframe)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[~(dataframe["adx"] > self.adx_min), ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTAdx15(TrendEmaVolTargetAdx):
    adx_min = 15

class VTAdx25(TrendEmaVolTargetAdx):
    adx_min = 25

TAKE_PROFIT_R = 2

class TrendEmaVolTargetTakeHalf2R(TrendEmaVolTarget):

    position_adjustment_enable = True
    max_entry_position_adjustment = 0

    def adjust_trade_position(self, trade, current_time, current_rate, current_profit, min_stake, max_stake,
                              current_entry_rate, current_exit_rate, current_entry_profit, current_exit_profit,
                              **kwargs):
        if trade.nr_of_successful_exits > 0 or getattr(trade, "has_open_orders", False):
            return None
        if current_profit >= TAKE_PROFIT_R * abs(self.stoploss):
            return -(trade.stake_amount / 2), "take_half_2r"
        return None

import logging

CORR_WINDOW = 24 * 30
CORR_MAX = 0.8
_corr_log = logging.getLogger(__name__)

def return_correlation(a: DataFrame, b: DataFrame, window: int = CORR_WINDOW) -> float:
        ra = np.log(a.set_index("date")["close"]).diff()
    rb = np.log(b.set_index("date")["close"]).diff()
    both = pd.concat([ra, rb], axis=1, join="inner").dropna().tail(window)
    if len(both) < window // 2:
        return float("nan")
    return float(both.iloc[:, 0].corr(both.iloc[:, 1]))

class TrendEmaVolTargetLowCorr(TrendEmaVolTarget):

    corr_max = CORR_MAX

    def confirm_trade_entry(self, pair: str, order_type: str, amount: float, rate: float, time_in_force: str,
                            current_time: datetime, entry_tag: str | None, side: str, **kwargs) -> bool:
        if not super().confirm_trade_entry(pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs):
            return False
        dp = getattr(self, "dp", None)
        if dp is None:
            return True
        new, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        for trade in Trade.get_trades_proxy(is_open=True):
            if trade.pair == pair:
                continue
            held, _ = dp.get_analyzed_dataframe(trade.pair, self.timeframe)
            c = return_correlation(new, held)
            if np.isfinite(c) and c >= self.corr_max:
                _corr_log.warning("LOWCORR: %s refused, correlation %.2f with open %s", pair, c, trade.pair)
                return False
        return True

LOSS_GUARD_LOOKBACK = timedelta(hours=24)
LOSS_GUARD_LIMIT = 3
LOSS_GUARD_PAUSE = timedelta(hours=12)
_guard_log = logging.getLogger(__name__)

def loss_guard_until(loss_times: list[datetime], lookback: timedelta = LOSS_GUARD_LOOKBACK,
                     limit: int = LOSS_GUARD_LIMIT, pause: timedelta = LOSS_GUARD_PAUSE) -> datetime | None:
        times = sorted(loss_times)
    until = None
    for i, t in enumerate(times):
        in_window = sum(1 for u in times[: i + 1] if u >= t - lookback)
        if in_window >= limit and (until is None or t + pause > until):
            until = t + pause
    return until

class TrendEmaVolTargetLossGuard(TrendEmaVolTarget):

    def confirm_trade_entry(self, pair: str, order_type: str, amount: float, rate: float, time_in_force: str,
                            current_time: datetime, entry_tag: str | None, side: str, **kwargs) -> bool:
        if not super().confirm_trade_entry(pair, order_type, amount, rate, time_in_force, current_time, entry_tag, side, **kwargs):
            return False
        since = current_time - LOSS_GUARD_LOOKBACK - LOSS_GUARD_PAUSE
        losses = [t.close_date_utc for t in Trade.get_trades_proxy(is_open=False)
                  if (t.close_profit or 0.0) < 0 and t.close_date_utc >= since]
        until = loss_guard_until(losses)
        if until is not None and current_time < until:
            _guard_log.warning("LOSSGUARD: %s refused, %d losing exits in 24h, paused until %s", pair, LOSS_GUARD_LIMIT, until)
            return False
        return True

VOLUME_WINDOW = 20

def volume_confirmed(volume: pd.Series, window: int = VOLUME_WINDOW) -> pd.Series:
        return volume > volume.shift(1).rolling(window).mean()

class TrendEmaVolTargetVolConfirm(TrendEmaVolTarget):

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[~volume_confirmed(dataframe["volume"]), ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

VOTE_PAIRS = [(f, s) for f in (15, 20, 25) for s in (40, 50, 60)]
VOTE_ENTER = 5
VOTE_EXIT = 3

def ema_votes(close: pd.Series, pairs: list[tuple[int, int]] = VOTE_PAIRS) -> pd.Series:
        from trend_ema import ema

    return sum((ema(close, f) > ema(close, s)).astype(int) for f, s in pairs)

class TrendEmaVolTargetVote9(TrendEmaVolTarget):

    vote_enter = VOTE_ENTER
    vote_exit = VOTE_EXIT

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["votes"] = ema_votes(dataframe["close"])
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        up = dataframe["votes"] >= self.vote_enter
        dataframe.loc[
            up & ~up.shift(1, fill_value=True) & (dataframe["close"] > dataframe["ema_trend"]) & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "votes_up")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        down = dataframe["votes"] <= self.vote_exit
        dataframe.loc[
            down & ~down.shift(1, fill_value=True) & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "votes_down")
        return dataframe

class VTVote4x2(TrendEmaVolTargetVote9):
    vote_enter, vote_exit = 4, 2

class VTVote6x4(TrendEmaVolTargetVote9):
    vote_enter, vote_exit = 6, 4

CHANDELIER_ATR = 22
CHANDELIER_MULT = 3.0

def chandelier_exit(open_rate: float, max_rate: float, close: float, atr_value: float,
                    stop: float, mult: float = CHANDELIER_MULT) -> bool:
        if not (atr_value > 0) or max_rate < open_rate * (1 + abs(stop)):
        return False
    return close < max_rate - mult * atr_value

class TrendEmaVolTargetChandelier(TrendEmaVolTarget):

    chandelier_mult = CHANDELIER_MULT

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["atr22"] = atr(dataframe, CHANDELIER_ATR)
        return dataframe

    def custom_exit(self, pair: str, trade, current_time: datetime, current_rate: float, current_profit: float, **kwargs):
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty:
            return None
        last = dataframe.iloc[-1]
        high = max(trade.max_rate or trade.open_rate, trade.open_rate)
        if chandelier_exit(trade.open_rate, high, float(last["close"]), float(last["atr22"]), self.stoploss, self.chandelier_mult):
            return "chandelier"
        return None

LETRUN_EMA = 100

def reached_one_r(open_rate: float, max_rate: float | None, stop: float) -> bool:
        return max(max_rate or open_rate, open_rate) >= open_rate * (1 + abs(stop))

class TrendEmaVolTargetLetRun(TrendEmaVolTarget):

    letrun_ema = LETRUN_EMA

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_ema import ema

        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["ema_letrun"] = ema(dataframe["close"], self.letrun_ema)
        return dataframe

    def confirm_trade_exit(self, pair: str, trade, order_type: str, amount: float, rate: float, time_in_force: str,
                           exit_reason: str, current_time: datetime, **kwargs) -> bool:
        if exit_reason == "ema_cross_down" and reached_one_r(trade.open_rate, trade.max_rate, self.stoploss):
            return False
        return True

    def custom_exit(self, pair: str, trade, current_time: datetime, current_rate: float, current_profit: float, **kwargs):
        if not reached_one_r(trade.open_rate, trade.max_rate, self.stoploss):
            return None
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty:
            return None
        last = dataframe.iloc[-1]
        if last["close"] < last["ema_letrun"]:
            return f"letrun_ema{self.letrun_ema}"
        return None

class VTLetRun75(TrendEmaVolTargetLetRun):
    letrun_ema = 75

class VTLetRun150(TrendEmaVolTargetLetRun):
    letrun_ema = 150

class VTMax5(TrendEmaVolTarget):
    pass

def vote_share(votes: float, n_pairs: int = len(VOTE_PAIRS)) -> float:
        if not np.isfinite(votes):
        return 1.0
    return min(max(votes / n_pairs, 0.0), 1.0)

class TrendEmaVolTargetVoteSize(TrendEmaVolTarget):

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["votes"] = ema_votes(dataframe["close"])
        return dataframe

    def custom_stake_amount(self, pair: str, current_time: datetime, current_rate: float, proposed_stake: float,
                            min_stake: float | None, max_stake: float, leverage: float, entry_tag: str | None,
                            side: str, **kwargs) -> float:
        stake = super().custom_stake_amount(pair, current_time, current_rate, proposed_stake, min_stake, max_stake,
                                            leverage, entry_tag, side, **kwargs)
        votes = float("nan")
        dp = getattr(self, "dp", None)
        if dp is not None:
            dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
            if dataframe is not None and not dataframe.empty and "votes" in dataframe:
                votes = float(dataframe["votes"].iloc[-1])
        return stake * vote_share(votes)

OBV_TREND = 200

def obv(dataframe: DataFrame) -> pd.Series:
        direction = np.sign(dataframe["close"].diff()).fillna(0.0)
    return (direction * dataframe["volume"]).cumsum()

class TrendEmaVolTargetObv(TrendEmaVolTarget):

    obv_trend = OBV_TREND

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_ema import ema

        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["obv"] = obv(dataframe)
        dataframe["obv_trend"] = ema(dataframe["obv"], self.obv_trend)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        from trend_ema import crossed_above

        dataframe.loc[
            crossed_above(dataframe["ema_fast"], dataframe["ema_slow"])
            & (dataframe["obv"] > dataframe["obv_trend"])
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "ema_cross_up_obv")
        return dataframe

class VTObv150(TrendEmaVolTargetObv):
    obv_trend = 150

class VTObv250(TrendEmaVolTargetObv):
    obv_trend = 250

PARTIC_SHORT = 24 * 7
PARTIC_LONG = 24 * 30

def participation_rising(volume: pd.Series, short: int = PARTIC_SHORT, long: int = PARTIC_LONG) -> pd.Series:
    prev = volume.shift(1)
    return prev.rolling(short).mean() > prev.rolling(long).mean()

class TrendEmaVolTargetPartic(TrendEmaVolTarget):

    partic_short = PARTIC_SHORT

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            ok = participation_rising(dataframe["volume"], self.partic_short)
            dataframe.loc[~ok, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTPartic3d(TrendEmaVolTargetPartic):
    partic_short = 24 * 3

class VTPartic14d(TrendEmaVolTargetPartic):
    partic_short = 24 * 14

FEAR_MAX = 24

from trend_sentiment import fng_for_candles, load_fear_greed

class TrendEmaVolTargetFearBlock(TrendEmaVolTarget):

    fear_max = FEAR_MAX

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["fng"] = fng_for_candles(dataframe["date"], load_fear_greed())
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            fearful = dataframe["fng"] <= self.fear_max
            dataframe.loc[fearful, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTFear19(TrendEmaVolTargetFearBlock):
    fear_max = 19

class VTFear29(TrendEmaVolTargetFearBlock):
    fear_max = 29

class TrendEmaVolTargetFearExit(TrendEmaVolTarget):

    fear_max = FEAR_MAX

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["fng"] = fng_for_candles(dataframe["date"], load_fear_greed())
        return dataframe

    def custom_exit(self, pair: str, trade, current_time: datetime, current_rate: float, current_profit: float, **kwargs):
        dp = getattr(self, "dp", None)
        if dp is None:
            return None
        dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty or "fng" not in dataframe:
            return None
        if dataframe["fng"].iloc[-1] <= self.fear_max:
            return "fear_exit"
        return None

class VTFearExit19(TrendEmaVolTargetFearExit):
    fear_max = 19

class VTFearExit29(TrendEmaVolTargetFearExit):
    fear_max = 29

WIKI_FILE = Path(__file__).resolve().parent.parent / "data" / "external" / "wiki_bitcoin.json"
WIKI_SPIKE = 3.0
WIKI_WINDOW = 30

def load_daily_json(path: Path) -> pd.Series:
        if not path.exists():
        return pd.Series(dtype=float)
    days = json.loads(path.read_text())
    return pd.Series(list(days.values()), index=pd.to_datetime(list(days.keys()), utc=True), dtype=float).sort_index()

def spike_days(views: pd.Series, mult: float = WIKI_SPIKE, window: int = WIKI_WINDOW) -> pd.Series:
        base = views.shift(1).rolling(window).median()
    out = (views > mult * base).astype(float)
    return out.where(base.notna())

class TrendEmaVolTargetWikiSpike(TrendEmaVolTarget):

    spike_mult = WIKI_SPIKE

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        views = load_daily_json(WIKI_FILE)
        if views.empty:
            logging.getLogger(__name__).warning("Wikipedia file %s missing: filter OFF (run scripts/attention.py).", WIKI_FILE)
        dataframe["wiki_spike"] = fng_for_candles(dataframe["date"], spike_days(views, self.spike_mult))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["wiki_spike"] == 1.0, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTWikiSpike2x(TrendEmaVolTargetWikiSpike):
    spike_mult = 2.0

class VTWikiSpike4x(TrendEmaVolTargetWikiSpike):
    spike_mult = 4.0

CM_FILE = Path(__file__).resolve().parent.parent / "data" / "external" / "cm_btc.json"
ADR_SHORT, ADR_LONG = 30, 365
MVRV_MAX = 3.7

def load_cm_metric(metric: str, path: Path | None = None) -> pd.Series:
        path = path or CM_FILE
    if not path.exists():
        return pd.Series(dtype=float)
    days = json.loads(path.read_text()).get(metric, {})
    return pd.Series(list(days.values()), index=pd.to_datetime(list(days.keys()), utc=True), dtype=float).sort_index()

def adr_rising(adr: pd.Series, short: int = ADR_SHORT, long: int = ADR_LONG) -> pd.Series:
        s, l_ = adr.rolling(short).mean(), adr.rolling(long).mean()
    return (s > l_).astype(float).where(l_.notna())

class TrendEmaVolTargetAdrTrend(TrendEmaVolTarget):

    adr_short = ADR_SHORT

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["adr_up"] = fng_for_candles(dataframe["date"], adr_rising(load_cm_metric("AdrActCnt"), self.adr_short))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["adr_up"] == 0.0, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTAdrTrend15(TrendEmaVolTargetAdrTrend):
    adr_short = 15

class VTAdrTrend60(TrendEmaVolTargetAdrTrend):
    adr_short = 60

class TrendEmaVolTargetMvrvBlock(TrendEmaVolTarget):

    mvrv_max = MVRV_MAX

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["mvrv"] = fng_for_candles(dataframe["date"], load_cm_metric("CapMVRVCur"))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["mvrv"] > self.mvrv_max, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTMvrv32(TrendEmaVolTargetMvrvBlock):
    mvrv_max = 3.2

class VTMvrv42(TrendEmaVolTargetMvrvBlock):
    mvrv_max = 4.2

CHASE_ATR = 14
CHASE_MULT = 2.0

def too_extended(dataframe: DataFrame, mult: float = CHASE_MULT) -> pd.Series:
        return (dataframe["close"] - dataframe["ema_fast"]) > mult * atr(dataframe, CHASE_ATR)

class TrendEmaVolTargetNoChase(TrendEmaVolTarget):

    chase_mult = CHASE_MULT

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[too_extended(dataframe, self.chase_mult), ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTNoChase15(TrendEmaVolTargetNoChase):
    chase_mult = 1.5

class VTNoChase25(TrendEmaVolTargetNoChase):
    chase_mult = 2.5

WEEKEND = (5, 6)

class TrendEmaVolTargetNoWeekend(TrendEmaVolTarget):

    skip_days = WEEKEND

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["date"].dt.dayofweek.isin(self.skip_days), ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTNoSunday(TrendEmaVolTargetNoWeekend):
    skip_days = (6,)

BTC_EXIT_EMA = 200

def btc_cross_down(btc: DataFrame, length: int = BTC_EXIT_EMA) -> DataFrame:
        from trend_ema import crossed_below, ema

    out = DataFrame({"date": btc["date"]})
    out["btc_break"] = crossed_below(btc["close"], ema(btc["close"], length)).astype(bool)
    return out

class TrendEmaVolTargetBtcExit(TrendEmaVolTarget):

    btc_ema = BTC_EXIT_EMA

    def informative_pairs(self):
        return [("BTC/USDT", self.timeframe)]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        btc = self.dp.get_pair_dataframe("BTC/USDT", self.timeframe) if getattr(self, "dp", None) else None
        if btc is None or btc.empty:
            dataframe["btc_break"] = False
            return dataframe
        merged = dataframe[["date"]].merge(btc_cross_down(btc, self.btc_ema), on="date", how="left")
        dataframe["btc_break"] = merged["btc_break"].fillna(False).astype(bool).to_numpy()
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_exit_trend(dataframe, metadata)
        if metadata.get("pair", "").startswith("BTC/"):
            return dataframe
        hit = dataframe["btc_break"] & (dataframe.get("exit_long", 0) != 1) & (dataframe["volume"] > 0)
        dataframe.loc[hit, ["exit_long", "exit_tag"]] = (1, "btc_breakdown")
        return dataframe

class VTBtcExit150(TrendEmaVolTargetBtcExit):
    btc_ema = 150

class VTBtcExit250(TrendEmaVolTargetBtcExit):
    btc_ema = 250

FUNDING_DIR = Path(__file__).resolve().parent.parent / "data" / "external"
FUNDING_WINDOW = 270
FUNDING_QUANTILE = 0.90

def load_funding(coin: str, folder: Path | None = None) -> pd.Series:
        path = (folder or FUNDING_DIR) / f"funding_{coin}.json"
    if not path.exists():
        return pd.Series(dtype=float)
    days = json.loads(path.read_text())
    idx = pd.to_datetime([int(k) for k in days], unit="ms", utc=True)
    return pd.Series(list(days.values()), index=idx, dtype=float).sort_index()

def crowded_flags(rates: pd.Series, q: float = FUNDING_QUANTILE, window: int = FUNDING_WINDOW) -> pd.Series:
        limit = rates.shift(1).rolling(window).quantile(q)
    return (rates > limit).astype(float).where(limit.notna())

def crowded_at(dates: pd.Series, flags: pd.Series) -> pd.Series:
        if flags.empty:
        return pd.Series(np.nan, index=dates.index)
    left = pd.DataFrame({"date": pd.to_datetime(dates, utc=True).astype("datetime64[ns, UTC]"), "i": dates.index})
    right = pd.DataFrame({"t": flags.index.astype("datetime64[ns, UTC]"), "crowded": flags.to_numpy()})
    merged = pd.merge_asof(left.sort_values("date"), right.sort_values("t"), left_on="date", right_on="t", direction="backward")
    return merged.set_index("i")["crowded"].reindex(dates.index)

class TrendEmaVolTargetFunding(TrendEmaVolTarget):

    funding_q = FUNDING_QUANTILE

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        coin = metadata.get("pair", "").split("/")[0]
        dataframe["crowded"] = crowded_at(dataframe["date"], crowded_flags(load_funding(coin), self.funding_q))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["crowded"] == 1.0, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTFunding80(TrendEmaVolTargetFunding):
    funding_q = 0.80

class VTFunding95(TrendEmaVolTargetFunding):
    funding_q = 0.95

STABLE_FILE = Path(__file__).resolve().parent.parent / "data" / "external" / "cm_stable.json"
STABLE_DAYS = 30

def stable_total(path: Path | None = None) -> pd.Series:
        path = path or STABLE_FILE
    if not path.exists():
        return pd.Series(dtype=float)
    parts = []
    for days in json.loads(path.read_text()).values():
        s = pd.Series(list(days.values()), index=pd.to_datetime(list(days.keys()), utc=True), dtype=float).sort_index()
        parts.append(s)
    if not parts:
        return pd.Series(dtype=float)
    full = pd.date_range(min(s.index[0] for s in parts), max(s.index[-1] for s in parts), freq="D", tz="UTC")
    return sum(s.reindex(full).ffill().fillna(0.0) for s in parts)

def stable_growing(total: pd.Series, days: int = STABLE_DAYS) -> pd.Series:
        before = total.shift(days)
    return (total > before).astype(float).where(before.notna())

class TrendEmaVolTargetStableFlow(TrendEmaVolTarget):

    stable_days = STABLE_DAYS

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["stable_up"] = fng_for_candles(dataframe["date"], stable_growing(stable_total(), self.stable_days))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["stable_up"] == 0.0, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTStableFlow14(TrendEmaVolTargetStableFlow):
    stable_days = 14

class VTStableFlow60(TrendEmaVolTargetStableFlow):
    stable_days = 60

RIBBON_FAST, RIBBON_SLOW = 30, 60

def miner_stress(hash_rate: pd.Series, fast: int = RIBBON_FAST, slow: int = RIBBON_SLOW) -> pd.Series:
        f, s = hash_rate.rolling(fast).mean(), hash_rate.rolling(slow).mean()
    return (f < s).astype(float).where(s.notna())

class TrendEmaVolTargetHashRibbon(TrendEmaVolTarget):

    ribbon = (RIBBON_FAST, RIBBON_SLOW)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["miner_stress"] = fng_for_candles(dataframe["date"], miner_stress(load_cm_metric("HashRate"), *self.ribbon))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["miner_stress"] == 1.0, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTHashRibbon2050(TrendEmaVolTargetHashRibbon):
    ribbon = (20, 50)

class VTHashRibbon4080(TrendEmaVolTargetHashRibbon):
    ribbon = (40, 80)

ATTN_FAST, ATTN_SLOW = 30, 90

def attention_rising(views: pd.Series, fast: int = ATTN_FAST, slow: int = ATTN_SLOW) -> pd.Series:
        f, s = views.rolling(fast).mean(), views.rolling(slow).mean()
    return (f >= s).astype(float).where(s.notna())

class TrendEmaVolTargetAttnTrend(TrendEmaVolTarget):

    attn = (ATTN_FAST, ATTN_SLOW)

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["attn_up"] = fng_for_candles(dataframe["date"], attention_rising(load_daily_json(WIKI_FILE), *self.attn))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["attn_up"] == 0.0, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTAttnTrend2060(TrendEmaVolTargetAttnTrend):
    attn = (20, 60)

class VTAttnTrend45135(TrendEmaVolTargetAttnTrend):
    attn = (45, 135)

CAPS_FILE = Path(__file__).resolve().parent.parent / "data" / "external" / "cm_caps.json"
BTCDOM_DAYS = 30

def btc_share(path: Path | None = None) -> pd.Series:
        path = path or CAPS_FILE
    if not path.exists():
        return pd.Series(dtype=float)
    raw = json.loads(path.read_text())
    df = DataFrame({a: pd.Series(list(v.values()), index=pd.to_datetime(list(v.keys()), utc=True), dtype=float)
                    for a, v in raw.items()}).sort_index().dropna()
    if df.empty or "btc" not in df:
        return pd.Series(dtype=float)
    return df["btc"] / df.sum(axis=1)

def btc_losing_share(share: pd.Series, days: int = BTCDOM_DAYS) -> pd.Series:
        if share.empty:
        return share
    daily = share.asfreq("D").ffill()
    before = daily.shift(days)
    return (daily < before).astype(float).where(before.notna())

class TrendEmaVolTargetBtcDom(TrendEmaVolTarget):

    dom_days = BTCDOM_DAYS

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["alt_season"] = fng_for_candles(dataframe["date"], btc_losing_share(btc_share(), self.dom_days))
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe and not metadata.get("pair", "").startswith("BTC/"):
            dataframe.loc[dataframe["alt_season"] == 0.0, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class VTBtcDom14(TrendEmaVolTargetBtcDom):
    dom_days = 14

class VTBtcDom60(TrendEmaVolTargetBtcDom):
    dom_days = 60

