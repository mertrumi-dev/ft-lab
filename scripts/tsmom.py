import numpy as np
import pandas as pd

LOOKBACK_DAYS = 28
VOL_DAYS = 30
TARGET_VOL = 0.40
MAX_WEIGHT = 0.25
BUFFER = 0.20

def target_weights(
    daily: pd.DataFrame,
    lookback: int = LOOKBACK_DAYS,
    vol_days: int = VOL_DAYS,
    target_vol: float = TARGET_VOL,
    max_weight: float = MAX_WEIGHT,
    buffer: float = BUFFER,
) -> pd.DataFrame:
        n = daily.shape[1]
    part = 1.0 / n
    signal = daily / daily.shift(lookback) - 1 > 0
    vol = daily.pct_change(fill_method=None).rolling(vol_days).std() * np.sqrt(365)
    raw = (target_vol / vol).clip(upper=1.0) * part
    raw = raw.where(signal & vol.notna(), 0.0).clip(upper=max_weight).fillna(0.0)

    current = pd.Series(0.0, index=daily.columns)
    rows, days = [], []
    for day, want in raw.iterrows():
        flipped = (want > 0) != (current > 0)
        drifted = (want - current).abs() > buffer * part
        change = flipped | drifted
        if change.any():
            current = current.where(~change, want)

            rows.append(want.where(change))
            days.append(day)
    return pd.DataFrame(rows, index=pd.DatetimeIndex(days), columns=daily.columns)

def simulate(hourly: pd.DataFrame, weights: pd.DataFrame, fee: float) -> tuple[pd.Series, int]:
        prices = hourly.to_numpy()
    cols = list(hourly.columns)
    apply_at = {d + pd.Timedelta(days=1): w.reindex(cols).to_numpy() for d, w in weights.iterrows()}
    cash, units = 1.0, np.zeros(len(cols))
    equity = np.empty(len(prices))
    orders = 0
    for i, ts in enumerate(hourly.index):
        p = prices[i]
        if ts in apply_at:
            value = cash + np.nansum(units * p)
            w = apply_at[ts]
            todo = ~np.isnan(w) & ~np.isnan(p)
            trade = np.zeros(len(cols))
            trade[todo] = w[todo] * value - units[todo] * p[todo]
            for k in np.flatnonzero(trade < -1e-12):
                sold = min(-trade[k] / p[k], units[k])
                cash += sold * p[k] * (1 - fee)
                units[k] -= sold
                orders += 1
            for k in np.flatnonzero(trade > 1e-12):
                spend = min(trade[k], cash)
                if spend > 0:
                    units[k] += spend * (1 - fee) / p[k]
                    cash -= spend
                    orders += 1
        equity[i] = cash + np.nansum(units * p)
    equity[-1] = cash + np.nansum(units * prices[-1]) * (1 - fee)
    return pd.Series(equity, index=hourly.index), orders

