import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from minibot import bot, paper, signals

KEY_ENV, SECRET_ENV = "FTLAB_DEMO_KEY", "FTLAB_DEMO_SECRET"
DEMO_SPOT_HOST = "demo-api.binance.com"
STATE_FILE = Path(__file__).resolve().parent / "state.demo.json"
RESEARCH_EQUITY = 1000.0
UNFILLED_TIMEOUT_S = 10 * 60
POLL_S = 10

STOP_LIMIT_BELOW = 0.01
DONE = ("closed", "canceled", "cancelled", "expired", "rejected")
NETWORK_RETRIES = 3

def is_network_error(e: Exception) -> bool:
        return any(c.__name__ == "NetworkError" for c in type(e).__mro__)

class DemoRefused(SystemExit):
    pass

def keys_from_env(env=os.environ) -> tuple[str, str]:
    key, secret = env.get(KEY_ENV, ""), env.get(SECRET_ENV, "")
    if not key or not secret:
        raise DemoRefused(f"refusing to start: {KEY_ENV} / {SECRET_ENV} not set (they belong in .env, demo account only)")
    return key, secret

def assert_demo_urls(exchange) -> None:
        api = exchange.urls.get("api", {})
    urls = api.values() if isinstance(api, dict) else [api]
    hosts = {u: urlparse(u).hostname or "" for u in urls}
    live = [u for u, h in hosts.items() if not (h.startswith("demo-") and h.endswith(".binance.com"))]
    if not hosts or live:
        raise DemoRefused(f"refusing: not a Binance demo url: {live or 'no urls'}")
    for name in ("public", "private"):
        if urlparse(api.get(name, "")).hostname != DEMO_SPOT_HOST:
            raise DemoRefused(f"refusing: spot {name} url is not {DEMO_SPOT_HOST}: {api.get(name)!r}")

def demo_exchange(env=os.environ, factory=None):
        key, secret = keys_from_env(env)
    if factory is None:
        import ccxt

        factory = ccxt.binance

    exchange = factory({"enableRateLimit": True, "options": {"defaultType": "spot", "adjustForTimeDifference": True},
                        "apiKey": key, "secret": secret})
    exchange.enable_demo_trading(True)
    assert_demo_urls(exchange)
    if exchange.options.get("defaultType", "spot") != "spot":
        raise DemoRefused("refusing: defaultType is not spot")
    return exchange

def too_small(market: dict, amount: float, price: float) -> str | None:
        limits = market.get("limits", {}) if market else {}
    amin = (limits.get("amount") or {}).get("min") or 0.0
    cmin = (limits.get("cost") or {}).get("min") or 0.0
    if amount <= 0 or amount < amin:
        return f"amount {amount} below the minimum {amin}"
    if amount * price < cmin:
        return f"order value {amount * price:.2f} below the minimum {cmin}"
    return None

class DemoBroker:

    def __init__(self, exchange, state: dict, sleep=time.sleep, clock=time.monotonic):
        assert_demo_urls(exchange)

        exchange.load_markets()
        self.exchange, self.state, self.sleep, self.clock = exchange, state, sleep, clock
        self.at = None
        state.setdefault("orders", [])

    def free_usdt(self) -> float:
        return float(self.exchange.fetch_balance().get("free", {}).get("USDT", 0.0) or 0.0)

    def _call(self, fn, *args):
                for attempt in range(NETWORK_RETRIES + 1):
            try:
                return fn(*args)
            except Exception as e:
                if not is_network_error(e) or attempt == NETWORK_RETRIES:
                    raise
                self.sleep(POLL_S)
        raise RuntimeError("unreachable")

    def _wait(self, order: dict, pair: str) -> dict:
                start = self.clock()
        while order.get("status") not in DONE:
            if self.clock() - start >= UNFILLED_TIMEOUT_S:
                self._call(self.exchange.cancel_order, order["id"], pair)
                order = self._call(self.exchange.fetch_order, order["id"], pair)
                order["timed_out"] = True
                break
            self.sleep(POLL_S)
            order = self._call(self.exchange.fetch_order, order["id"], pair)
        return order

    def _order(self, pair: str, side: str, kind: str, amount: float, price: float) -> dict:
                if not pair.endswith("/USDT") or ":" in pair:
            raise DemoRefused(f"refusing: {pair} is not a spot USDT pair")
        amount = float(self.exchange.amount_to_precision(pair, amount))
        price = float(self.exchange.price_to_precision(pair, price))
        created = self.at or datetime.now(timezone.utc).isoformat()
        small = too_small(self.exchange.markets.get(pair, {}), amount, price)
        if small:
            self.state["orders"].append({"pair": pair, "side": side, "kind": kind, "type": "limit", "requested": price,
                                         "amount": amount, "id": None, "status": "too_small", "reason": small,
                                         "timed_out": False, "filled": 0.0, "average": 0.0, "fee_usdt": 0.0,
                                         "candle": created, "created": created, "filled_at": None})
            return {"filled": 0.0, "price": 0.0, "fee_usdt": 0.0}
        order = self.exchange.create_order(pair, "limit", side, amount, price, {"timeInForce": "GTC"})
        order = self._wait(order, pair)
        if float(order.get("filled") or 0.0) > 0 and not order.get("fee") and not order.get("fees"):

            trades = self._call(self.exchange.fetch_order_trades, order["id"], pair)
            order = {**order, "fees": [t["fee"] for t in trades if t.get("fee")]}
        fill = fill_result(order, pair, side)
        self.state["orders"].append({
            "pair": pair, "side": side, "kind": kind, "type": "limit", "requested": price, "amount": amount,
            "id": order.get("id"), "status": order.get("status"), "timed_out": order.get("timed_out", False),
            "filled": fill["filled"], "average": fill["price"], "fee_usdt": fill["fee_usdt"],
            "candle": created, "created": created,
            "filled_at": datetime.now(timezone.utc).isoformat() if fill["filled"] else None,
        })
        return fill

    def buy(self, pair: str, amount: float, price: float) -> dict:
        return self._order(pair, "buy", "entry", amount, price)

    def place_stop(self, pair: str, amount: float, stop_price: float) -> str | None:
                amount = float(self.exchange.amount_to_precision(pair, amount))
        stop = float(self.exchange.price_to_precision(pair, stop_price))
        limit = float(self.exchange.price_to_precision(pair, stop_price * (1 - STOP_LIMIT_BELOW)))
        try:
            order = self.exchange.create_order(pair, "limit", "sell", amount, limit, {"stopLossPrice": stop, "timeInForce": "GTC"})
        except Exception as e:
            self.state.setdefault("errors", []).append(f"{self.at} stop order refused for {pair}: {e}")
            return None
        self.state["orders"].append({
            "pair": pair, "side": "sell", "kind": "stoploss", "type": "stop_loss_limit", "requested": stop,
            "limit": limit, "amount": amount, "id": order.get("id"), "status": order.get("status"), "timed_out": False,
            "filled": 0.0, "average": None, "fee_usdt": 0.0, "candle": None, "created": self.at, "filled_at": None,
        })
        return order.get("id")

    def _stop_result(self, order: dict, pair: str) -> dict:
        fill = fill_result(order, pair, "sell")
        ts = order.get("lastTradeTimestamp")
        when = datetime.fromtimestamp(ts / 1000, timezone.utc).isoformat() if ts else self.at
        for rec in self.state["orders"]:
            if rec.get("id") == order.get("id") and rec.get("type") == "stop_loss_limit":
                rec.update(status=order.get("status"), filled=fill["filled"], average=fill["price"] if fill["filled"] else None,
                           fee_usdt=fill["fee_usdt"], candle=when if fill["filled"] else None,
                           filled_at=when if fill["filled"] else None)
        return {**fill, "done": order.get("status") in DONE, "ts": ts}

    def check_stop(self, pair: str, order_id: str) -> dict:
        return self._stop_result(self.exchange.fetch_order(order_id, pair), pair)

    def cancel_stop(self, pair: str, order_id: str) -> dict:
                try:
            self.exchange.cancel_order(order_id, pair)
        except Exception as e:
            self.state.setdefault("errors", []).append(f"{self.at} cancel stop {pair}: {e}")
        return self._stop_result(self.exchange.fetch_order(order_id, pair), pair)

    def sell(self, pair: str, amount: float, price: float, kind: str = "exit") -> dict:

        free = self._call(self.exchange.fetch_balance).get("free", {}).get(pair.split("/")[0])
        if free is not None and amount > float(free):
            amount = float(free)
        return self._order(pair, "sell", kind, amount, price)

def fill_result(order: dict, pair: str, side: str) -> dict:
        filled = float(order.get("filled") or 0.0)
    price = float(order.get("average") or order.get("price") or 0.0)
    base = pair.split("/")[0]
    fee_usdt = 0.0
    for fee in order.get("fees") or ([order["fee"]] if order.get("fee") else []):
        cost, cur = float(fee.get("cost") or 0.0), fee.get("currency")
        if cur == "USDT":
            fee_usdt += cost
        elif cur == base and side == "buy":
            filled -= cost
            fee_usdt += cost * price
    return {"filled": max(filled, 0.0), "price": price, "fee_usdt": fee_usdt}

def step(acc: dict, broker: DemoBroker, exchange, now_ms: int, pairs: list[str] = bot.PAIRS, rule: str = "voltarget") -> list[str]:
        broker.at = datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat()
    log, candles = [], {p: bot.closed_candles(exchange, p, now_ms) for p in pairs}
    prices = {p: c[-1][4] for p, c in candles.items() if c}

    entries = []
    for pair, rows in candles.items():
        if not rows:
            continue
        stamp = datetime.fromtimestamp(rows[-1][0] / 1000, timezone.utc).isoformat()
        low, close = rows[-1][3], rows[-1][4]
        pos = acc["positions"].get(pair)
        closes = [r[4] for r in rows]
        sig = signals.signal(closes)
        stop_id = pos.get("stop_order") if pos else None
        if stop_id:
            f = broker.check_stop(pair, stop_id)
            if f["filled"] > 0:
                log.append(_book_stop(acc, pair, f, stamp, now_ms))
                if pair not in acc["positions"]:
                    continue
                pos = acc["positions"][pair]
            elif f["done"]:
                pos["stop_order"] = stop_id = None
        if pos is not None and not stop_id and paper.stop_hit(acc, pair, low):
            f = broker.sell(pair, pos["amount"], close * (1 - STOP_LIMIT_BELOW), kind="stoploss")
            note = paper.close_from_fill(acc, pair, f["filled"], f["price"], f["fee_usdt"], stamp, "stoploss")
            if note and pair not in acc["positions"]:
                paper.after_close(acc, pair, now_ms, "stoploss")
            log.append(note or f"STOP {pair}: sell order not filled")
        elif sig == "sell" and pos is not None:
            if stop_id:
                f = broker.cancel_stop(pair, stop_id)
                pos["stop_order"] = None
                if f["filled"] > 0:
                    log.append(_book_stop(acc, pair, f, stamp, now_ms))
                    if pair not in acc["positions"]:
                        continue
                    pos = acc["positions"][pair]
            f = broker.sell(pair, pos["amount"], close)
            note = paper.close_from_fill(acc, pair, f["filled"], f["price"], f["fee_usdt"], stamp, "ema_cross_down")
            if note and pair not in acc["positions"]:
                paper.after_close(acc, pair, now_ms, "ema_cross_down")
            log.append(note or f"SELL {pair}: not filled within {UNFILLED_TIMEOUT_S // 60} min, cancelled")
        elif sig == "buy" and pos is None:
            entries.append((pair, closes, stamp))
    for pair, closes, stamp in entries:
        close = closes[-1]
        if paper.entry_blocked(acc, pair, now_ms):
            continue
        if paper.kill_switch_hit(acc):
            log.append(f"KILL SWITCH: no new trades ({pair} refused)")
            continue
        scale = signals.vol_scale(signals.realized_vol(closes)) if rule == "voltarget" else 1.0
        stake = min(paper.stake_for(acc, prices, scale), broker.free_usdt())
        if stake < 10:
            continue
        f = broker.buy(pair, stake / close, close)
        note = paper.open_from_fill(acc, pair, f["filled"], f["price"], f["fee_usdt"], stamp)
        if note:
            stop_price = f["price"] * (1 + paper.STOPLOSS)
            acc["positions"][pair]["stop_order"] = broker.place_stop(pair, f["filled"], stop_price)
        log.append(note or f"BUY {pair}: not filled within {UNFILLED_TIMEOUT_S // 60} min, cancelled")
    return log

def _book_stop(acc: dict, pair: str, f: dict, stamp: str, now_ms: int) -> str:
        note = paper.close_from_fill(acc, pair, f["filled"], f["price"], f["fee_usdt"], stamp, "stoploss")
    if pair not in acc["positions"]:
        paper.after_close(acc, pair, int(f["ts"]) if f.get("ts") else now_ms, "stoploss")
    return f"{note} (stop order on the exchange)"

def load_state(path: Path = STATE_FILE) -> dict:
    return json.loads(path.read_text()) if path.exists() else {}

def save_state(state: dict, path: Path = STATE_FILE) -> None:
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(path)

