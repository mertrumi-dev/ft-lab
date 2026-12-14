import argparse
import json
import time
from datetime import datetime, timezone
from pathlib import Path

from minibot import paper, signals

STATE_FILE = Path(__file__).resolve().parent / "state.json"
PAIRS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"]
TIMEFRAME = "1h"
LIMIT = 1000
RULES = ("voltarget", "trendema")

def public_exchange():
        import ccxt

    exchange = ccxt.binance({"enableRateLimit": True})
    assert not exchange.apiKey and not exchange.secret, "mini bot must never hold API keys"
    return exchange

def closed_candles(exchange, pair: str, now_ms: int) -> list[list[float]]:
        rows = exchange.fetch_ohlcv(pair, TIMEFRAME, limit=LIMIT)
    hour_ms = 3_600_000
    return [r for r in rows if r[0] + hour_ms <= now_ms]

def step(acc: dict, exchange, now_ms: int, pairs: list[str] = PAIRS, rule: str = "voltarget") -> list[str]:
        log, candles = [], {}
    for pair in pairs:
        candles[pair] = closed_candles(exchange, pair, now_ms)
    prices = {p: c[-1][4] for p, c in candles.items() if c}
    entries = []
    for pair, rows in candles.items():
        if not rows:
            continue
        stamp = datetime.fromtimestamp(rows[-1][0] / 1000, timezone.utc).isoformat()
        low, close = rows[-1][3], rows[-1][4]
        if paper.stop_hit(acc, pair, low):
            stop_price = acc["positions"][pair]["entry"] * (1 + paper.STOPLOSS)
            log.append(paper.sell(acc, pair, stop_price, stamp, "stoploss"))
            paper.after_close(acc, pair, now_ms, "stoploss")
            continue
        closes = [r[4] for r in rows]
        sig = signals.signal(closes)
        if sig == "sell":
            note = paper.sell(acc, pair, close, stamp, "ema_cross_down")
            if note:
                log.append(note)
                paper.after_close(acc, pair, now_ms, "ema_cross_down")
        elif sig == "buy":
            entries.append((pair, closes, stamp))
    for pair, closes, stamp in entries:
        if pair in acc["positions"] or paper.entry_blocked(acc, pair, now_ms):
            continue
        scale = signals.vol_scale(signals.realized_vol(closes)) if rule == "voltarget" else 1.0
        note = paper.buy(acc, pair, closes[-1], prices, stamp, scale)
        if note:
            log.append(note)
    return log

def load_state(path: Path = STATE_FILE) -> dict:
    return json.loads(path.read_text()) if path.exists() else paper.new_account()

def save_state(acc: dict, path: Path = STATE_FILE) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(acc, indent=2))
    tmp.replace(path)

def main() -> None:
    parser = argparse.ArgumentParser(description="ft-lab mini bot (paper trading only)")
    parser.add_argument("--once", action="store_true", help="one pass, then exit")
    parser.add_argument("--rule", choices=RULES, default="voltarget", help="sizing: voltarget (default) or trendema")
    parser.add_argument("--demo", action="store_true",
                        help="Binance Demo Mode: real orders with fake money (keys from FTLAB_DEMO_KEY/SECRET only)")
    args = parser.parse_args()

    if args.demo:
        from minibot import demo

        exchange = demo.demo_exchange()
        state_path, load, save = demo.STATE_FILE, demo.load_state, demo.save_state
    else:
        exchange = public_exchange()
        state_path, load, save = STATE_FILE, load_state, save_state
    while True:
        state = load(state_path)
        now_ms = int(time.time() * 1000)
        if args.demo:
            acc = state.setdefault("ledger", paper.new_account(demo.RESEARCH_EQUITY))
            lines = demo.step(acc, demo.DemoBroker(exchange, state), exchange, now_ms, rule=args.rule)
        else:
            acc = state
            lines = step(acc, exchange, now_ms, rule=args.rule)
        for line in lines:
            print(line, flush=True)
        save(state, state_path)
        prices = {p: pos["entry"] for p, pos in acc["positions"].items()}
        print(f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC  cash {acc['cash']:.2f}  "
              f"open {list(acc['positions'])}  closed trades {len(acc['closed'])}  "
              f"capital~{paper.capital(acc, prices):.2f}", flush=True)
        if args.once:
            return
        time.sleep(3600 - time.time() % 3600 + 30)

if __name__ == "__main__":
    main()

