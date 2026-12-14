import pandas as pd
from pandas import DataFrame

from trend_ema import TrendEma

BTC_SMA = 50
BTC_SLOPE_DAYS = 10

def btc_daily_rising(daily: DataFrame, sma: int = BTC_SMA, days: int = BTC_SLOPE_DAYS) -> DataFrame:
        s = daily["close"].rolling(sma).mean()
    out = pd.DataFrame({
        "available_from": daily["date"] + pd.Timedelta(days=1),
        "btc_rising": (s > s.shift(days)).to_numpy(),
    })
    return out

def attach_btc_rising(
    hourly: DataFrame, daily: DataFrame, sma: int = BTC_SMA, days: int = BTC_SLOPE_DAYS
) -> pd.Series:
        flags = btc_daily_rising(daily, sma, days).sort_values("available_from")

    flags["available_from"] = flags["available_from"].astype("datetime64[ns, UTC]")
    left = hourly[["date"]].astype({"date": "datetime64[ns, UTC]"}).sort_values("date")
    merged = pd.merge_asof(
        left, flags,
        left_on="date", right_on="available_from", direction="backward",
    )
    return pd.Series(merged["btc_rising"].fillna(False).astype(bool).to_numpy(), index=hourly.index)

class TrendEmaBtcRising(TrendEma):

    btc_sma = BTC_SMA
    btc_days = BTC_SLOPE_DAYS

    def informative_pairs(self):
        return [("BTC/USDT", "1d")]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["btc_rising"] = True
        dp = getattr(self, "dp", None)
        if dp is not None:
            daily = dp.get_pair_dataframe("BTC/USDT", "1d")
            if daily is not None and not daily.empty:
                dataframe["btc_rising"] = attach_btc_rising(dataframe, daily, self.btc_sma, self.btc_days)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[~dataframe["btc_rising"], ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class BtcRisingSma40(TrendEmaBtcRising):
    btc_sma = 40

class BtcRisingSma60(TrendEmaBtcRising):
    btc_sma = 60

class BtcRisingDays5(TrendEmaBtcRising):
    btc_days = 5

class BtcRisingDays15(TrendEmaBtcRising):
    btc_days = 15

BTC_RISING_NEIGHBOURS = [BtcRisingSma40, BtcRisingSma60, BtcRisingDays5, BtcRisingDays15]

from trend_variants import TrendEmaPyramid

class TrendEmaBtcRisingPyramid(TrendEmaBtcRising, TrendEmaPyramid):
    pass

MIN_GAP_ABOVE_TREND = 0.01

class TrendEmaBtcRisingGap(TrendEmaBtcRising):

    min_gap = MIN_GAP_ABOVE_TREND

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            hugging = dataframe["close"] < dataframe["ema_trend"] * (1 + self.min_gap)
            dataframe.loc[hugging, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class BtcRisingGap05(TrendEmaBtcRisingGap):
    min_gap = 0.005

class BtcRisingGap2(TrendEmaBtcRisingGap):
    min_gap = 0.02

GAP_NEIGHBOURS = [BtcRisingGap05, BtcRisingGap2]

from datetime import datetime

from freqtrade.persistence import Trade
from freqtrade.strategy import stoploss_from_absolute

BREAKEVEN_TRIGGER = 0.05
BREAKEVEN_LOCK = 0.005

class TrendEmaGapBreakeven(TrendEmaBtcRisingGap):

    use_custom_stoploss = True
    be_trigger = BREAKEVEN_TRIGGER
    be_lock = BREAKEVEN_LOCK

    def custom_stoploss(
        self, pair: str, trade: Trade, current_time: datetime, current_rate: float,
        current_profit: float, after_fill: bool, **kwargs,
    ) -> float | None:
        best = (trade.max_rate or trade.open_rate) / trade.open_rate - 1
        if best < self.be_trigger:
            return None
        return stoploss_from_absolute(trade.open_rate * (1 + self.be_lock), current_rate)

class GapBreakeven3(TrendEmaGapBreakeven):
    be_trigger = 0.03

class GapBreakeven8(TrendEmaGapBreakeven):
    be_trigger = 0.08

BREAKEVEN_NEIGHBOURS = [GapBreakeven3, GapBreakeven8]

from trend_ema import MAX_STAKE_RATIO, STOPLOSS, risk_based_stake

GAP_RESEARCH_RISK = 0.02

class TrendEmaBtcRisingGapRisk2(TrendEmaBtcRisingGap):

    def custom_stake_amount(
        self, pair: str, current_time: datetime, current_rate: float, proposed_stake: float,
        min_stake: float | None, max_stake: float, leverage: float, entry_tag: str | None,
        side: str, **kwargs,
    ) -> float:
        capital = self.wallets.get_total_stake_amount()
        stake = risk_based_stake(capital, GAP_RESEARCH_RISK, STOPLOSS, MAX_STAKE_RATIO)
        return min(stake, max_stake)

    def confirm_trade_entry(self, pair: str, *args, **kwargs) -> bool:
        runmode = getattr(getattr(getattr(self, "dp", None), "runmode", None), "value", None)
        if runmode not in ("backtest", "hyperopt"):
            return False
        return super().confirm_trade_entry(pair, *args, **kwargs)

class TrendEmaBtcRisingGap4h(TrendEmaBtcRisingGap):
    timeframe = "4h"

