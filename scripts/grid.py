import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from benchmark import DATA_DIR, DEFAULT_FEE
from splits import SLICES

STEP = 0.02
LEVELS = 10

def load_candles(pair: str, slice_name: str, data_dir: Path = DATA_DIR) -> pd.DataFrame:
    s = SLICES[slice_name]
    path = data_dir / f"{pair.replace('/', '_')}-1h.feather"
    df = pd.read_feather(path).set_index("date")
    start, end = pd.Timestamp(s.start, tz="UTC"), pd.Timestamp(s.end, tz="UTC")
    return df[(df.index >= start) & (df.index < end)][["high", "low", "close"]]

def simulate_pair(
    candles: pd.DataFrame, cash: float, step: float = STEP, levels: int = LEVELS, fee: float = DEFAULT_FEE
) -> tuple[pd.Series, int]:
        high, low, close = (candles[c].to_numpy() for c in ("high", "low", "close"))
    per_rung = cash / levels
    anchor = close[0]
    rungs = anchor * (1 - step) ** np.arange(1, levels + 1)
    held = np.zeros(levels)
    equity = np.empty(len(close))
    trips = 0
    for i in range(len(close)):

        for k in range(levels):
            if held[k] > 0 and high[i] >= rungs[k] * (1 + step):
                cash += held[k] * rungs[k] * (1 + step) * (1 - fee)
                held[k] = 0.0
                trips += 1

        if not held.any() and close[i] >= anchor * (1 + step):
            anchor = close[i]
            rungs = anchor * (1 - step) ** np.arange(1, levels + 1)

        else:
            for k in range(levels):
                if held[k] == 0 and low[i] <= rungs[k] and cash >= per_rung * 0.999:
                    spend = min(per_rung, cash)
                    held[k] = spend * (1 - fee) / rungs[k]
                    cash -= spend
        equity[i] = cash + held.sum() * close[i]
    equity[-1] = cash + held.sum() * close[-1] * (1 - fee)
    return pd.Series(equity, index=candles.index), trips

