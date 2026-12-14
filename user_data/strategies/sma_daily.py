from pandas import DataFrame

from trend_ema import TrendEma

SMA_DAYS = 200

class TrendSmaDaily(TrendEma):
    timeframe = "1d"
    startup_candle_count: int = SMA_DAYS + 10

    @property
    def protections(self):

        return [
            {"method": "CooldownPeriod", "stop_duration_candles": 1},
            {
                "method": "StoplossGuard",
                "lookback_period_candles": 1,
                "trade_limit": 3,
                "stop_duration_candles": 1,
                "only_per_pair": False,
            },
        ]

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe["sma"] = dataframe["close"].rolling(SMA_DAYS).mean()
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["close"] > dataframe["sma"]) & (dataframe["volume"] > 0),
            ["enter_long", "enter_tag"],
        ] = (1, "above_sma200d")
        return dataframe

    def populate_exit_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe.loc[
            (dataframe["close"] < dataframe["sma"]) & (dataframe["volume"] > 0),
            ["exit_long", "exit_tag"],
        ] = (1, "below_sma200d")
        return dataframe

