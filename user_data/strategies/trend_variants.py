from datetime import datetime

import pandas as pd
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import stoploss_from_absolute
from trend_ema import (
    MAX_STAKE_RATIO,
    RISK_PER_TRADE,
    STOPLOSS,
    TrendEma,
    ema,
    risk_based_stake,
)

ATR_LENGTH = 14
ATR_STOP_MULT = 2.5
BREAKOUT_LENGTH = 20

def atr(dataframe: DataFrame, length: int = ATR_LENGTH) -> pd.Series:
        prev_close = dataframe["close"].shift(1)
    true_range = pd.concat(
        [
            dataframe["high"] - dataframe["low"],
            (dataframe["high"] - prev_close).abs(),
            (dataframe["low"] - prev_close).abs(),
        ],
        axis=1,
    ).max(axis=1)
    return true_range.ewm(alpha=1 / length, adjust=False).mean()

def atr_stop_distance(close: float, atr_value: float, mult: float, cap: float) -> float:
        return min(mult * atr_value / close, cap)

class TrendEmaAtr(TrendEma):

    use_custom_stoploss = True
    atr_mult = ATR_STOP_MULT

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["atr"] = atr(dataframe)
        return dataframe

    def _last_candle(self, pair: str) -> pd.Series | None:
        dataframe, _ = self.dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty:
            return None
        return dataframe.iloc[-1]

    def custom_stake_amount(
        self,
        pair: str,
        current_time: datetime,
        current_rate: float,
        proposed_stake: float,
        min_stake: float | None,
        max_stake: float,
        leverage: float,
        entry_tag: str | None,
        side: str,
        **kwargs,
    ) -> float:

        candle = self._last_candle(pair)
        distance = abs(STOPLOSS)
        if candle is not None and candle["atr"] > 0:
            distance = atr_stop_distance(candle["close"], candle["atr"], self.atr_mult, abs(STOPLOSS))
        capital = self.wallets.get_total_stake_amount()
        stake = risk_based_stake(capital, RISK_PER_TRADE, -distance, MAX_STAKE_RATIO)
        return min(stake, max_stake)

    def custom_stoploss(
        self,
        pair: str,
        trade: Trade,
        current_time: datetime,
        current_rate: float,
        current_profit: float,
        after_fill: bool,
        **kwargs,
    ) -> float | None:
        candle = self._last_candle(pair)
        if candle is None or not candle["atr"] > 0:
            return None

        stop_price = candle["close"] - self.atr_mult * candle["atr"]
        return stoploss_from_absolute(stop_price, current_rate)

class TrendEmaAtrTrail(TrendEmaAtr):

    use_exit_signal = False

class TrendEma4h(TrendEma):

    timeframe = "4h"

class TrendBreakout(TrendEma):

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)

        dataframe["high_n"] = dataframe["high"].rolling(BREAKOUT_LENGTH).max().shift(1)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["close"] > dataframe["high_n"])
            & (dataframe["close"] > dataframe["ema_trend"])
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "breakout_20")
        return dataframe

class TrendEmaAtrWide(TrendEmaAtr):

    atr_mult = 5.0

class TrendEmaSlow(TrendEma):

    fast_len, slow_len, trend_len = 50, 200, 600
    startup_candle_count = 1500

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema_fast"] = ema(dataframe["close"], self.fast_len)
        dataframe["ema_slow"] = ema(dataframe["close"], self.slow_len)
        dataframe["ema_trend"] = ema(dataframe["close"], self.trend_len)
        return dataframe

class SlowFast40(TrendEmaSlow):
    fast_len = 40

class SlowFast60(TrendEmaSlow):
    fast_len = 60

class SlowSlow150(TrendEmaSlow):
    slow_len = 150

class SlowSlow250(TrendEmaSlow):
    slow_len = 250

class SlowTrend450(TrendEmaSlow):
    trend_len = 450

class SlowTrend750(TrendEmaSlow):
    trend_len = 750

SLOW_NEIGHBOURS = [SlowFast40, SlowFast60, SlowSlow150, SlowSlow250, SlowTrend450, SlowTrend750]

MULTI_PAIRS = [(20, 50), (50, 150), (100, 300)]

class TrendEmaMulti(TrendEma):

    startup_candle_count = 600

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        votes = sum(
            (ema(dataframe["close"], fast) > ema(dataframe["close"], slow)).astype(int)
            for fast, slow in MULTI_PAIRS
        )
        dataframe["votes"] = votes
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        bull = dataframe["votes"] >= 2
        dataframe.loc[
            bull & ~bull.shift(1, fill_value=False)
            & (dataframe["close"] > dataframe["ema_trend"])
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "votes_up")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        bull = dataframe["votes"] >= 2
        dataframe.loc[
            ~bull & bull.shift(1, fill_value=False) & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "votes_down")
        return dataframe

def add_btc_bull(strategy, dataframe: DataFrame, length: int = 200) -> DataFrame:
        dataframe["btc_bull"] = True
    dp = getattr(strategy, "dp", None)
    if dp is not None:
        btc = dp.get_pair_dataframe("BTC/USDT", strategy.timeframe)
        if not btc.empty:
            btc = btc[["date", "close"]].copy()
            btc["btc_bull"] = btc["close"] > ema(btc["close"], length)
            merged = dataframe[["date"]].merge(btc[["date", "btc_bull"]], on="date", how="left")
            dataframe["btc_bull"] = merged["btc_bull"].fillna(False).astype(bool).to_numpy()
    return dataframe

class TrendEmaBtc(TrendEma):

    def informative_pairs(self):
        return [("BTC/USDT", self.timeframe)]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return add_btc_bull(self, super().populate_indicators(dataframe, metadata))

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[~dataframe["btc_bull"], ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

ADX_LENGTH = 14
ADX_MIN = 20
LONG_TREND_EMA = 1000

def adx(dataframe: DataFrame, length: int = ADX_LENGTH) -> pd.Series:
        up = dataframe["high"].diff()
    down = -dataframe["low"].diff()
    plus_dm = up.where((up > down) & (up > 0), 0.0)
    minus_dm = down.where((down > up) & (down > 0), 0.0)
    alpha = 1 / length
    atr_ = atr(dataframe, length)
    plus_di = 100 * plus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_
    minus_di = 100 * minus_dm.ewm(alpha=alpha, adjust=False).mean() / atr_
    total = (plus_di + minus_di).replace(0, float("nan"))
    dx = 100 * (plus_di - minus_di).abs() / total
    return dx.ewm(alpha=alpha, adjust=False).mean()

class TrendEmaAdx(TrendEma):

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["adx"] = adx(dataframe)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            weak = ~(dataframe["adx"] > ADX_MIN)
            dataframe.loc[weak, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class TrendEmaLongTrend(TrendEma):

    startup_candle_count = 2000

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["ema_long"] = ema(dataframe["close"], LONG_TREND_EMA)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            below = ~(dataframe["close"] > dataframe["ema_long"])
            dataframe.loc[below, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class TrendEmaHold(TrendEma):

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        below = dataframe["close"] < dataframe["ema_trend"]
        dataframe.loc[
            below & ~below.shift(1, fill_value=False) & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "below_trend")
        return dataframe

EXIT_CONFIRM_CANDLES = 3
SLOPE_LOOKBACK = 24

class TrendEmaExitConfirm(TrendEma):

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        below = (dataframe["ema_fast"] < dataframe["ema_slow"]).astype(int)
        held = below.rolling(EXIT_CONFIRM_CANDLES).sum() == EXIT_CONFIRM_CANDLES
        dataframe.loc[
            held & ~held.shift(1, fill_value=False) & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "ema_cross_down_confirmed")
        return dataframe

class TrendEmaSlope(TrendEma):

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        falling = dataframe["ema_slow"] <= dataframe["ema_slow"].shift(SLOPE_LOOKBACK)
        dataframe.loc[falling, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

ENTRY_CONFIRM_CANDLES = 3

class TrendEmaEntryConfirm(TrendEma):

    confirm_candles = ENTRY_CONFIRM_CANDLES

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        n = self.confirm_candles
        above = (dataframe["ema_fast"] > dataframe["ema_slow"]).astype(int)
        held = above.rolling(n).sum() == n
        dataframe.loc[
            held & ~held.shift(1, fill_value=False)
            & (dataframe["close"] > dataframe["ema_trend"])
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, f"ema_cross_up_{n}h")
        return dataframe

class EntryConfirm2(TrendEmaEntryConfirm):

    confirm_candles = 2

class EntryConfirm4(TrendEmaEntryConfirm):

    confirm_candles = 4

PYRAMID_TRIGGER = 0.04

def pyramid_stop_price(avg_price: float, amount: float, capital: float, risk: float, max_loss: float) -> float:
        by_risk = avg_price - risk * capital / amount
    by_cap = avg_price * (1 - max_loss)
    return max(by_risk, by_cap)

class TrendEmaPyramid(TrendEma):

    position_adjustment_enable = True
    max_entry_position_adjustment = 1
    pyramid_trigger = PYRAMID_TRIGGER
    use_custom_stoploss = True

    def adjust_trade_position(
        self, trade: Trade, current_time: datetime, current_rate: float, current_profit: float,
        min_stake: float | None, max_stake: float, current_entry_rate: float,
        current_exit_rate: float, current_entry_profit: float, current_exit_profit: float,
        **kwargs,
    ) -> float | None:
        if trade.nr_of_successful_entries != 1 or current_profit < self.pyramid_trigger:
            return None
        capital = self.wallets.get_total_stake_amount()
        room = capital * MAX_STAKE_RATIO - trade.stake_amount
        add = min(trade.stake_amount, room, max_stake)
        if add <= 0 or (min_stake is not None and add < min_stake):
            return None
        return add

    def custom_stoploss(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
        current_profit: float, after_fill: bool, **kwargs,
    ) -> float | None:
        if trade.nr_of_successful_entries < 2:
            return None
        capital = self.wallets.get_total_stake_amount()
        stop = pyramid_stop_price(trade.open_rate, trade.amount, capital, RISK_PER_TRADE, abs(STOPLOSS))
        return stoploss_from_absolute(stop, current_rate)

class Pyramid3(TrendEmaPyramid):

    pyramid_trigger = 0.03

class Pyramid6(TrendEmaPyramid):

    pyramid_trigger = 0.06

class TrendEmaPyramidBtc(TrendEmaPyramid):

    def informative_pairs(self):
        return [("BTC/USDT", self.timeframe)]

    btc_len = 200

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        return add_btc_bull(self, super().populate_indicators(dataframe, metadata), self.btc_len)

    def _btc_bull_now(self, pair: str) -> bool:
        dp = getattr(self, "dp", None)
        if dp is None:
            return True
        dataframe, _ = dp.get_analyzed_dataframe(pair, self.timeframe)
        if dataframe is None or dataframe.empty or "btc_bull" not in dataframe:
            return False
        return bool(dataframe["btc_bull"].iloc[-1])

    def adjust_trade_position(self, trade: Trade, *args, **kwargs) -> float | None:
        if not self._btc_bull_now(trade.pair):
            return None
        return super().adjust_trade_position(trade, *args, **kwargs)

class PyramidBtc150(TrendEmaPyramidBtc):

    btc_len = 150

class PyramidBtc250(TrendEmaPyramidBtc):

    btc_len = 250

class PyramidBtc3(TrendEmaPyramidBtc):

    pyramid_trigger = 0.03

class PyramidBtc6(TrendEmaPyramidBtc):

    pyramid_trigger = 0.06

