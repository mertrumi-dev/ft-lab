import math
import statistics

FAST, SLOW, TREND = 20, 50, 200
TARGET_VOL = 0.60
VOL_WINDOW = 24 * 30
HOURS_PER_YEAR = 24 * 365

def ema(values: list[float], length: int) -> list[float]:
        alpha = 2 / (length + 1)
    out: list[float] = []
    for v in values:
        out.append(v if not out else out[-1] + alpha * (v - out[-1]))
    return out

def signal(closes: list[float]) -> str:
        if len(closes) < 2 * TREND:
        return "hold"
    fast, slow, trend = ema(closes, FAST), ema(closes, SLOW), ema(closes, TREND)
    crossed_up = fast[-1] > slow[-1] and fast[-2] <= slow[-2]
    crossed_down = fast[-1] < slow[-1] and fast[-2] >= slow[-2]
    if crossed_up and closes[-1] > trend[-1]:
        return "buy"
    if crossed_down:
        return "sell"
    return "hold"

def realized_vol(closes: list[float], window: int = VOL_WINDOW) -> float:
        if len(closes) < window + 1:
        return math.nan
    tail = closes[-(window + 1):]
    returns = [math.log(b / a) for a, b in zip(tail, tail[1:])]
    return statistics.stdev(returns) * math.sqrt(HOURS_PER_YEAR)

def vol_scale(vol: float, target: float = TARGET_VOL) -> float:
        if not math.isfinite(vol) or vol <= 0:
        return 1.0
    return min(1.0, target / vol)

