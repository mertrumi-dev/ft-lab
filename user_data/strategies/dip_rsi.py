from datetime import datetime

import pandas as pd
from pandas import DataFrame

from freqtrade.persistence import Trade
from freqtrade.strategy import stoploss_from_absolute
from trend_ema import ema
from trend_variants import TrendEmaAtr, atr

RSI_LENGTH = 2
RSI_ENTRY = 10
EXIT_SMA = 5
TREND_LEN = 200
DIP_ATR_MULT = 2.5

def rsi(close: pd.Series, length: int) -> pd.Series:
        change = close.diff()
    gain = change.clip(lower=0).ewm(alpha=1 / length, adjust=False).mean()
    loss = (-change.clip(upper=0)).ewm(alpha=1 / length, adjust=False).mean()

    rs = gain / loss.where(loss > 0)
    return (100 - 100 / (1 + rs)).fillna(100.0).where(change.notna())

def dip_stop_price(open_rate: float, atr_value: float, mult: float, cap: float) -> float:
        distance = min(mult * atr_value, cap * open_rate)
    return open_rate - distance

class DipRsi(TrendEmaAtr):

    atr_mult = DIP_ATR_MULT
    startup_candle_count: int = 2 * TREND_LEN

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["ema_trend"] = ema(dataframe["close"], TREND_LEN)
        dataframe["rsi"] = rsi(dataframe["close"], RSI_LENGTH)
        dataframe["sma_exit"] = dataframe["close"].rolling(EXIT_SMA).mean()
        dataframe["atr"] = atr(dataframe)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["close"] > dataframe["ema_trend"])
            & (dataframe["rsi"] < RSI_ENTRY)
            & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "rsi_dip")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["close"] > dataframe["sma_exit"]) & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "bounce")
        return dataframe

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

        stop_price = dip_stop_price(trade.open_rate, candle["atr"], self.atr_mult, abs(self.stoploss))
        return stoploss_from_absolute(stop_price, current_rate)

class DipRsi4h(DipRsi):

    timeframe = "4h"

