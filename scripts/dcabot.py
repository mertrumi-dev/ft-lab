import numpy as np
import pandas as pd

from benchmark import DEFAULT_FEE

TAKE_PROFIT = 0.015
SAFETY_ORDERS = 5
FIRST_DEVIATION = 0.02
STEP_SCALE = 1.5
VOLUME_SCALE = 1.5

def ladder(
    n: int = SAFETY_ORDERS, first: float = FIRST_DEVIATION, step: float = STEP_SCALE, volume: float = VOLUME_SCALE
) -> tuple[np.ndarray, np.ndarray]:
        gaps = first * step ** np.arange(n)
    drops = np.cumsum(gaps)
    sizes = np.concatenate([[1.0], volume ** np.arange(n)])
    return drops, sizes

def simulate_pair(candles: pd.DataFrame, cash: float, fee: float = DEFAULT_FEE) -> tuple[pd.Series, int]:
        high, low, close = (candles[c].to_numpy() for c in ("high", "low", "close"))
    drops, sizes = ladder()
    unit = cash / sizes.sum()
    coins = spent = 0.0
    start = None
    next_so = 0
    deals = 0
    equity = np.empty(len(close))
    for i in range(len(close)):
        if start is not None:

            target = spent / (coins * (1 - fee)) * (1 + TAKE_PROFIT)
            if high[i] >= target:
                cash += coins * target * (1 - fee)
                coins = spent = 0.0
                start = None
                deals += 1
            else:

                while next_so < len(drops) and low[i] <= start * (1 - drops[next_so]):
                    price = start * (1 - drops[next_so])
                    amount = min(unit * sizes[next_so + 1], cash)
                    coins += amount * (1 - fee) / price
                    spent += amount
                    cash -= amount
                    next_so += 1
        if start is None:

            start = close[i]
            amount = min(unit * sizes[0], cash)
            coins, spent, next_so = amount * (1 - fee) / start, amount, 0
            cash -= amount
        equity[i] = cash + coins * close[i]
    equity[-1] = cash + coins * close[-1] * (1 - fee)
    return pd.Series(equity, index=candles.index), deals

DEAL_STOP = 0.08
GATE_SMA = 50
GATE_DAYS = 10

def btc_gate(index: pd.DatetimeIndex, btc_daily: pd.DataFrame, sma: int = GATE_SMA, days: int = GATE_DAYS) -> np.ndarray:
        s = btc_daily["close"].rolling(sma).mean()
    flags = pd.DataFrame({
        "available_from": (btc_daily["date"] + pd.Timedelta(days=1)).astype("datetime64[ns, UTC]"),
        "rising": (s > s.shift(days)).to_numpy(),
    }).sort_values("available_from")
    left = pd.DataFrame({"date": pd.DatetimeIndex(index).astype("datetime64[ns, UTC]")})
    merged = pd.merge_asof(left, flags, left_on="date", right_on="available_from", direction="backward")
    return merged["rising"].fillna(False).astype(bool).to_numpy()

def simulate_pair_safe(
    candles: pd.DataFrame, cash: float, fee: float = DEFAULT_FEE, gate: np.ndarray | None = None
) -> tuple[pd.Series, int]:
        high, low, close = (candles[c].to_numpy() for c in ("high", "low", "close"))
    gate = np.ones(len(close), dtype=bool) if gate is None else gate
    drops, sizes = ladder()
    unit = cash / sizes.sum()
    coins = spent = 0.0
    start = None
    next_so = 0
    deals = 0
    equity = np.empty(len(close))
    for i in range(len(close)):
        if start is not None:
            target = spent / (coins * (1 - fee)) * (1 + TAKE_PROFIT)
            if high[i] >= target:
                cash += coins * target * (1 - fee)
                coins = spent = 0.0
                start = None
                deals += 1
            else:
                while next_so < len(drops) and low[i] <= start * (1 - drops[next_so]):
                    price = start * (1 - drops[next_so])
                    amount = min(unit * sizes[next_so + 1], cash)
                    coins += amount * (1 - fee) / price
                    spent += amount
                    cash -= amount
                    next_so += 1

                if coins * close[i] * (1 - fee) <= spent * (1 - DEAL_STOP):
                    cash += coins * close[i] * (1 - fee)
                    coins = spent = 0.0
                    start = None
                    deals += 1
        if start is None and gate[i]:
            start = close[i]
            amount = min(unit * sizes[0], cash)
            coins, spent, next_so = amount * (1 - fee) / start, amount, 0
            cash -= amount
        equity[i] = cash + coins * close[i]
    equity[-1] = cash + coins * close[-1] * (1 - fee)
    return pd.Series(equity, index=candles.index), deals

