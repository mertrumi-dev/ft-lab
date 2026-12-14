import argparse
import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parent))
from splits import SLICES
from universe import UNIVERSES

ROOT = Path(__file__).resolve().parent.parent
CONFIG_FILE = ROOT / "user_data" / "config" / "config.json"
DATA_DIR = ROOT / "user_data" / "data" / "binance"
DEFAULT_FEE = 0.0015

def load_closes(pair: str, timeframe: str, data_dir: Path = DATA_DIR) -> pd.Series:
        path = data_dir / f"{pair.replace('/', '_')}-{timeframe}.feather"
    if not path.exists():
        raise FileNotFoundError(f"{path} not found. Download data first (see README).")
    df = pd.read_feather(path)
    return df.set_index("date")["close"]

def buy_and_hold_equity(closes: dict[str, pd.Series], fee: float) -> pd.Series:
        frame = pd.DataFrame(closes).dropna()
    if frame.empty:
        raise ValueError("no overlapping data for these pairs in this slice")
    weight = 1.0 / frame.shape[1]
    units = weight * (1 - fee) / frame.iloc[0]
    equity = (frame * units).sum(axis=1)
    equity.iloc[-1] *= 1 - fee
    return equity

def dca_equity(closes: dict[str, pd.Series], fee: float, every: str = "W") -> pd.Series:
        frame = pd.DataFrame(closes).dropna()
    if frame.empty:
        raise ValueError("no overlapping data for these pairs in this slice")

    periods = frame.index.tz_localize(None).to_period(every)
    buy_rows = ~periods.duplicated()
    n_buys = int(buy_rows.sum())
    per_pair = 1.0 / n_buys / frame.shape[1]
    bought = (per_pair * (1 - fee) / frame).mul(buy_rows.astype(float), axis=0)
    units = bought.cumsum()
    cash = 1.0 - pd.Series(buy_rows.astype(float), index=frame.index).cumsum() / n_buys
    equity = (frame * units).sum(axis=1) + cash
    equity.iloc[-1] = (frame.iloc[-1] * units.iloc[-1]).sum() * (1 - fee) + cash.iloc[-1]
    return equity

def invested_ratio(curve: pd.DataFrame) -> pd.Series:
        return (curve["invested"] / curve["equity"]).clip(0.0, 1.0)

def exposure_matched_equity(closes: dict[str, pd.Series], ratio: pd.Series, fee: float, charge_turnover: bool = False) -> pd.Series:
        basket = buy_and_hold_equity(closes, 0.0)
    r = ratio.reindex(basket.index).fillna(0.0).clip(0.0, 1.0)
    equity = (1 + r.shift(1).fillna(0.0) * basket.pct_change().fillna(0.0)).cumprod()
    if charge_turnover:
        trades = r.diff().abs().fillna(r.iloc[0])
        trades.iloc[-1] += r.iloc[-1]
        return equity * (1 - fee * trades).cumprod()
    average = float(r.mean())
    equity *= 1 - fee * average
    equity.iloc[-1] *= 1 - fee * average
    return equity

def max_drawdown(equity: pd.Series) -> float:
        return float((1 - equity / equity.cummax()).max())

def summarize(equity: pd.Series) -> dict:
    total = float(equity.iloc[-1] / equity.iloc[0] - 1)
    years = (equity.index[-1] - equity.index[0]).days / 365.25
    cagr = (1 + total) ** (1 / years) - 1 if years > 0 else 0.0
    mdd = max_drawdown(equity)
    return {
        "start": str(equity.index[0].date()),
        "end": str(equity.index[-1].date()),
        "total_return": total,
        "cagr": cagr,
        "max_drawdown": mdd,
        "calmar": cagr / mdd if mdd > 0 else float("inf"),
    }

def universe_pairs(universe: str = "core") -> list[str]:
    pairs = UNIVERSES[universe]
    return pairs if pairs else json.loads(CONFIG_FILE.read_text())["exchange"]["pair_whitelist"]

def by_year(equity: pd.Series) -> dict[int, dict]:
        out = {}
    for year, part in equity.groupby(equity.index.year):
        out[int(year)] = {
            "return": float(part.iloc[-1] / part.iloc[0] - 1),
            "max_drawdown": max_drawdown(part),
        }
    return out

def load_slice_closes(
    slice_name: str, timeframe: str, data_dir: Path = DATA_DIR, universe: str = "core"
) -> tuple[dict[str, pd.Series], list[str]]:
        s = SLICES[slice_name]
    pairs = universe_pairs(universe)
    start = pd.Timestamp(s.start, tz="UTC")
    end = pd.Timestamp(s.end, tz="UTC")
    closes, skipped = {}, []
    for pair in pairs:
        try:
            series = load_closes(pair, timeframe, data_dir)
        except FileNotFoundError:
            if universe == "core":
                raise
            skipped.append(pair)
            continue
        closes[pair] = series[(series.index >= start) & (series.index < end)]
    return closes, skipped

def window_warning(slice_start, index) -> str | None:
        first = index[0]
    if first.date() > slice_start:
        return (f"WARNING: buy & hold starts {first.date()}, not {slice_start} (a coin was listed later). "
                f"Return/CAGR from Freqtrade cover the whole slice; compare with the bots table "
                f"(same window for every row) instead.")
    return None

def run(
    slice_name: str, timeframe: str, fee: float, data_dir: Path = DATA_DIR, universe: str = "core"
) -> dict:
    s = SLICES[slice_name]
    closes, skipped = load_slice_closes(slice_name, timeframe, data_dir, universe)
    equity = buy_and_hold_equity(closes, fee)
    result = summarize(equity)
    result["years"] = by_year(equity)
    result.update(
        slice=slice_name, timerange=s.timerange, pairs=list(closes), skipped=skipped, fee=fee
    )
    result["closes"] = closes
    result["index"] = equity.index
    return result

def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--slice", choices=["train", "validation", "test", "fresh", "early"], required=True)
    parser.add_argument("--timeframe", default="1h")
    parser.add_argument("--fee", type=float, default=DEFAULT_FEE)
    parser.add_argument("--universe", choices=UNIVERSES, default="core")
    args = parser.parse_args()

    r = run(args.slice, args.timeframe, args.fee, universe=args.universe)
    dca = summarize(dca_equity(r["closes"], args.fee))
    print(f"Buy-and-hold benchmark, {r['slice']} slice (--timerange {r['timerange']})")
    print(f"Pairs: {', '.join(r['pairs'])}  equal weight, fee {r['fee']:.2%} per side")
    print(f"Period:        {r['start']} -> {r['end']}")
    print(f"Total return:  {r['total_return']:+.1%}")
    print(f"CAGR:          {r['cagr']:+.1%}  (yearly growth rate)")
    print(f"Max drawdown:  {r['max_drawdown']:.1%}  (worst fall from a peak)")
    print(f"Calmar:        {r['calmar']:.2f}  (CAGR / max drawdown)")
    print()
    print("DCA: same money, spent in equal weekly parts over the slice")
    print(f"Total return:  {dca['total_return']:+.1%}")
    print(f"CAGR:          {dca['cagr']:+.1%}")
    print(f"Max drawdown:  {dca['max_drawdown']:.1%}")
    print(f"Calmar:        {dca['calmar']:.2f}")

if __name__ == "__main__":
    main()

