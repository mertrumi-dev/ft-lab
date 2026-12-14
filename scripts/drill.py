import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))

PAIRS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"]

BASE_PRICE = {"BTC/USDT": 50_000.0, "ETH/USDT": 3_000.0, "SOL/USDT": 150.0, "BNB/USDT": 500.0, "XRP/USDT": 1.0}
START = "2029-10-01"
TIMERANGE = "20291215-20300601"
WARMUP_H = 24 * 75
CRASH_WEEK_H = 24 * 12
CYCLE_H = 120
CYCLES = 30
DRILL_DIR = ROOT / "user_data" / "data" / "drill"

OFFSET_H = 13

def path_for(offset: int) -> np.ndarray:
        p = [100.0]
    for _ in range(WARMUP_H):
        p.append(p[-1] * 1.0006)

    for _ in range(40):
        p.append(p[-1] * 0.998)
    for _ in range(48):
        p.append(p[-1] * 1.004)
    for _ in range(120):
        p.append(p[-1] * (0.65 ** (1 / 120)))
    for _ in range(CRASH_WEEK_H - 208):
        p.append(p[-1] * 1.0002)

    for _ in range(offset):
        p.append(p[-1])
    for _ in range(CYCLES):
        for _ in range(40):
            p.append(p[-1] * 0.998)
        for _ in range(30):
            p.append(p[-1] * 1.006)
        p.append(p[-1] * 0.80)
        for _ in range(CYCLE_H - 71):
            p.append(p[-1] * 1.0047)
    return np.array(p)

def make_candles():
        import pandas as pd

    out = {}
    for k, pair in enumerate(PAIRS):
        close = path_for(offset=OFFSET_H * k) * BASE_PRICE[pair] / 100.0
        n = len(close)
        open_ = np.r_[close[0], close[:-1]]
        high = np.maximum(open_, close) * 1.001
        low = np.minimum(open_, close) * 0.999
        dates = pd.date_range(START, periods=n, freq="1h", tz="UTC")
        out[pair] = pd.DataFrame({"date": dates, "open": open_, "high": high, "low": low, "close": close, "volume": 1000.0})
    return out

def write(candles, directory: Path = DRILL_DIR) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    for pair, df in candles.items():
        df.to_feather(directory / f"{pair.replace('/', '_')}-1h.feather")

def as_rows(candles) -> dict[str, list[list[float]]]:
    import pandas as pd

    rows = {}
    for pair, df in candles.items():
        ms = pd.to_datetime(df["date"], utc=True).astype("datetime64[ms, UTC]").astype("int64")
        rows[pair] = [[int(t), o, h, lo, c, v] for t, o, h, lo, c, v in
                      zip(ms, df["open"], df["high"], df["low"], df["close"], df["volume"])]
    return rows

def run_minibot(candles, restart_at_ms: int | None = None, state_file: Path | None = None) -> dict:
        import pandas as pd

    import replay
    from minibot import demo

    rows = as_rows(candles)
    start = int(pd.Timestamp(TIMERANGE.split("-")[0], tz="UTC").value // 10**6)
    end = int(pd.Timestamp(TIMERANGE.split("-")[1], tz="UTC").value // 10**6)
    if restart_at_ms is None:
        return replay.run_replay(rows, start, end, 0.0015, pairs=PAIRS)
    ex = replay.ReplayExchange(rows, 0.0015)
    first = replay.run_replay(rows, start, restart_at_ms, 0.0015, pairs=PAIRS, exchange=ex)
    demo.save_state(first, state_file)
    loaded = demo.load_state(state_file)
    return replay.run_replay(rows, restart_at_ms, end, 0.0015, pairs=PAIRS, state=loaded, exchange=ex)

def kill_point(trades: list[dict], start_balance: float = 1000.0, limit: float = 0.20):
        eq, peak = start_balance, start_balance
    for i, t in enumerate(sorted(trades, key=lambda t: t["close"])):
        eq += t["profit"]
        peak = max(peak, eq)
        if (peak - eq) / peak >= limit:
            return i, t["close"], (peak - eq) / peak
    return None, None, None

def main() -> int:
    import pandas as pd

    import report
    import replay

    mode = sys.argv[1] if len(sys.argv) > 1 else "compare"
    candles = make_candles()
    if mode == "generate":
        write(candles)
        print(f"drill data written to {DRILL_DIR} ({len(candles['BTC/USDT'])} hourly candles per coin)")
        return 0
    ft_stats = report.latest_stats_per_strategy(TIMERANGE, PAIRS, 0.0015, ROOT / "user_data" / "backtest_results" / "drill")
    ft = ft_stats.get("TrendEmaVolTarget")
    if not ft:
        print("no drill backtest found: run python3 scripts/ft.py drill")
        return 1
    ft_trades = [{"pair": t["pair"], "open": pd.Timestamp(t["open_date"]), "close": pd.Timestamp(t["close_date"]),
                  "profit": t["profit_abs"], "reason": t["exit_reason"]} for t in ft["trades"]]
    def closed(state):
        return [{"pair": t["pair"], "open": pd.Timestamp(t["open"]), "close": pd.Timestamp(t["close"]),
                 "profit": round(t["profit"], 6), "reason": t["reason"]}
                for t in replay.minibot_trades(state) if t["close"] is not None]

    mini_trades = closed(run_minibot(candles))
    _, kill_at, _ = kill_point(mini_trades)
    restart_ms = int((kill_at + pd.Timedelta(hours=24)).value // 10**6) if kill_at is not None else None
    state_file = Path("/tmp/drill-state.demo.json")
    restarted = closed(run_minibot(candles, restart_ms, state_file)) if restart_ms else mini_trades
    print(report_text(ft_trades, mini_trades, restarted))
    c = replay.compare([{**t, "open": t["open"], "close": t["close"], "stake": 0} for t in mini_trades],
                       [{**t, "open_date": str(t["open"]), "close_date": str(t["close"]), "stake_amount": 1,
                         "profit_abs": t["profit"], "exit_reason": t["reason"]} for t in ft_trades])
    print(f"  trade lists: same entry hour {len(c['matched'])}, only Freqtrade {len(c['only_ft'])}, only minibot {len(c['only_mini'])}")
    return 0

def summarize(trades: list[dict]) -> dict:
    import pandas as pd

    i, when, dd = kill_point(trades)
    crash_week_end = pd.Timestamp(START, tz="UTC") + pd.Timedelta(hours=WARMUP_H + CRASH_WEEK_H)
    out = {"trades": len(trades), "kill_index": i, "kill_time": when, "kill_dd": dd,
           "crash_week_pl": sum(t["profit"] for t in trades if t["close"] <= crash_week_end),
           "crash_week_trades": sum(t["close"] <= crash_week_end for t in trades)}
    if when is not None:
        out["entries_after"] = [t for t in trades if t["open"] > when]
        out["open_at_kill"] = [t for t in trades if t["open"] <= when < t["close"]]
    return out

def report_text(ft_trades, mini_trades, restarted_trades) -> str:
    lines = [f"Kill-switch drill ({TIMERANGE}, made-up data, core 5, kill switch ON, offset {OFFSET_H}h)"]
    res = {}
    for name, trades in (("Freqtrade", ft_trades), ("minibot", mini_trades), ("minibot+restart", restarted_trades)):
        r = res[name] = summarize(trades)
        lines.append(f"  {name:<16} trades {r['trades']}; crash week: {r['crash_week_trades']} trades, P/L {r['crash_week_pl']:+.2f} USDT")
        if r["kill_time"] is None:
            lines.append("                   kill switch NOT reached")
            continue
        lines.append(f"                   kill switch after closed trade #{r['kill_index'] + 1} at {r['kill_time']} "
                     f"(realized drawdown {r['kill_dd']:.1%}); entries after it: {len(r['entries_after'])}; "
                     f"open at that moment: {len(r['open_at_kill'])} -> closed later by "
                     f"{sorted({t['reason'] for t in r['open_at_kill']}) or '-'}")
    a, b = res["Freqtrade"], res["minibot"]
    same = a["kill_time"] is not None and a["kill_time"] == b["kill_time"]
    lines.append(f"  same kill moment in both bots: {'YES' if same else 'NO'}; "
                 f"restart changed nothing: {'YES' if restarted_trades == mini_trades else 'NO'}")
    return "\n".join(lines)

if __name__ == "__main__":
    sys.exit(main())

