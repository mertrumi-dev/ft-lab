import numpy as np
import pandas as pd

from benchmark import DEFAULT_FEE

LOOKBACK_DAYS = 30
TOP = 4
WEIGHT = 0.25
BTC_SMA_DAYS = 100
REBALANCE = "W-MON"

def daily_closes(hourly: dict[str, pd.Series]) -> pd.DataFrame:
        return pd.DataFrame(hourly).resample("1D").last()

def target_weights(
    daily: pd.DataFrame,
    btc_daily: pd.Series,
    lookback: int = LOOKBACK_DAYS,
    top: int = TOP,
    weight: float = WEIGHT,
    sma_days: int = BTC_SMA_DAYS,
) -> pd.DataFrame:
        score = daily / daily.shift(lookback) - 1
    btc_ok = btc_daily > btc_daily.rolling(sma_days).mean()
    sundays = daily.index[daily.index.day_of_week == 6]
    rows = []
    for day in sundays:
        w = pd.Series(0.0, index=daily.columns)
        if bool(btc_ok.get(day, False)):
            s = score.loc[day].dropna()
            best = s[s > 0].sort_values(ascending=False).head(top)
            w[best.index] = weight
        rows.append(w)
    return pd.DataFrame(rows, index=sundays)

def simulate(
    hourly: pd.DataFrame, weights: pd.DataFrame, fee: float = DEFAULT_FEE
) -> tuple[pd.Series, int]:
        prices = hourly.to_numpy()
    cols = list(hourly.columns)

    apply_at = {d + pd.Timedelta(days=1): w.reindex(cols).fillna(0.0).to_numpy() for d, w in weights.iterrows()}
    cash, units = 1.0, np.zeros(len(cols))
    equity = np.empty(len(prices))
    orders = 0
    for i, ts in enumerate(hourly.index):
        p = prices[i]
        if ts in apply_at:
            value = cash + np.nansum(units * p)
            target = apply_at[ts] * value
            target[np.isnan(p)] = 0.0
            current = np.where(np.isnan(p), 0.0, units * p)
            trade = target - current
            trade[np.abs(trade) < 1e-9] = 0.0

            for k in np.flatnonzero(trade < 0):
                cash += -trade[k] * (1 - fee)
                units[k] -= -trade[k] / p[k]
                orders += 1
            for k in np.flatnonzero(trade > 0):
                spend = min(trade[k], cash)
                units[k] += spend * (1 - fee) / p[k]
                cash -= spend
                orders += 1
            units[np.abs(units) < 1e-12] = 0.0
        equity[i] = cash + np.nansum(units * p)
    last = prices[-1]
    equity[-1] = cash + np.nansum(units * last) * (1 - fee)
    return pd.Series(equity, index=hourly.index), orders

