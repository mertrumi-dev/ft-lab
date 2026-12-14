import json
import logging
from pathlib import Path

import pandas as pd
from pandas import DataFrame

from trend_ema import TrendEma
from trend_variants import atr

logger = logging.getLogger(__name__)

FNG_FILE = Path(__file__).resolve().parent.parent / "data" / "fear_greed.json"
FNG_EXTREME_GREED = 75

CALM_WINDOW = 720
CALM_QUANTILE = 0.80

def load_fear_greed(path: Path = FNG_FILE) -> pd.Series:
        if not path.exists():
        return pd.Series(dtype=float)
    days = json.loads(path.read_text())
    index = pd.to_datetime(list(days.keys()), utc=True)
    return pd.Series(list(days.values()), index=index, dtype=float)

def fng_for_candles(dates: pd.Series, fng: pd.Series) -> pd.Series:
        yesterday = dates.dt.floor("D") - pd.Timedelta(days=1)
    return pd.Series(yesterday.map(fng).to_numpy(dtype=float), index=dates.index)

def atr_pct_is_wild(dataframe: DataFrame, window: int = CALM_WINDOW, q: float = CALM_QUANTILE) -> pd.Series:
        atr_pct = atr(dataframe) / dataframe["close"]
    limit = atr_pct.shift(1).rolling(window).quantile(q)
    return atr_pct > limit

class TrendEmaFng(TrendEma):

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        fng = load_fear_greed()
        if fng.empty:
            logger.warning("Fear & Greed file %s missing: filter OFF (run scripts/sentiment.py).", FNG_FILE)
        dataframe["fng"] = fng_for_candles(dataframe["date"], fng)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            greedy = dataframe["fng"] >= FNG_EXTREME_GREED
            dataframe.loc[greedy, ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

class TrendEmaCalm(TrendEma):

    startup_candle_count = 2 * 200 + CALM_WINDOW

    def populate_indicators(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_indicators(dataframe, metadata)
        dataframe["wild"] = atr_pct_is_wild(dataframe)
        return dataframe

    def populate_entry_trend(self, dataframe: DataFrame, metadata: dict) -> DataFrame:
        dataframe = super().populate_entry_trend(dataframe, metadata)
        if "enter_long" in dataframe:
            dataframe.loc[dataframe["wild"], ["enter_long", "enter_tag"]] = (0, None)
        return dataframe

