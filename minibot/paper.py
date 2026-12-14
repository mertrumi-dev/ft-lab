import json
from pathlib import Path

CONFIG = Path(__file__).resolve().parent.parent / "user_data" / "config" / "config.json"
TRADABLE_BALANCE_RATIO = float(json.loads(CONFIG.read_text())["tradable_balance_ratio"])

FEE = 0.0015
STOPLOSS = -0.08
RISK_PER_TRADE = 0.01
MAX_STAKE_RATIO = 0.25
KILL_SWITCH_DRAWDOWN = 0.20

MAX_OPEN_TRADES = 3
COOLDOWN_HOURS = 2
GUARD_LOOKBACK_HOURS, GUARD_STOPS, GUARD_LOCK_HOURS = 24, 3, 12
HOUR_MS = 3_600_000

def new_account(cash: float = 1000.0) -> dict:
    return {"cash": cash, "start": cash, "positions": {}, "closed": [], "peak": cash, "realized": cash}

def capital(acc: dict, prices: dict[str, float]) -> float:
        return acc["cash"] + sum(p["amount"] * prices.get(pair, p["entry"]) for pair, p in acc["positions"].items())

def kill_switch_hit(acc: dict) -> bool:
        if (acc["peak"] - acc["realized"]) / acc["peak"] >= KILL_SWITCH_DRAWDOWN:
        acc["kill_switch"] = True
    return bool(acc.get("kill_switch"))

def risk_capital(acc: dict) -> float:
        return (acc["cash"] + sum(p["stake"] for p in acc["positions"].values())) * TRADABLE_BALANCE_RATIO

def stake_for(acc: dict, prices: dict[str, float], scale: float = 1.0) -> float:
        cap = risk_capital(acc)
    return min(min(cap * RISK_PER_TRADE / abs(STOPLOSS), cap * MAX_STAKE_RATIO) * min(scale, 1.0), acc["cash"])

def buy(acc: dict, pair: str, price: float, prices: dict[str, float], time: str, scale: float = 1.0) -> str | None:
        if pair in acc["positions"]:
        return None
    if kill_switch_hit(acc):
        return f"KILL SWITCH: no new trades ({pair} refused)"
    stake = stake_for(acc, prices, scale)
    if stake < 10:
        return None
    amount = stake * (1 - FEE) / price
    acc["cash"] -= stake
    acc["positions"][pair] = {"amount": amount, "entry": price, "stake": stake, "time": time}
    return f"BUY {pair} {amount:.6f} @ {price:.4f} (stake {stake:.2f}, size {min(scale, 1.0):.0%})"

def sell(acc: dict, pair: str, price: float, time: str, reason: str) -> str | None:
        pos = acc["positions"].pop(pair, None)
    if pos is None:
        return None
    proceeds = pos["amount"] * price * (1 - FEE)
    profit = proceeds - pos["stake"]
    acc["cash"] += proceeds
    acc["realized"] += profit
    acc["peak"] = max(acc["peak"], acc["realized"])
    acc["closed"].append({"pair": pair, "open": pos["time"], "close": time, "profit": profit, "reason": reason})
    return f"SELL {pair} @ {price:.4f} ({reason}) profit {profit:+.2f}"

def stop_hit(acc: dict, pair: str, low: float) -> bool:
        pos = acc["positions"].get(pair)
    return pos is not None and low <= pos["entry"] * (1 + STOPLOSS)

def open_from_fill(acc: dict, pair: str, filled: float, price: float, fee_usdt: float, time: str) -> str | None:
        if filled <= 0:
        return None
    cost = filled * price + fee_usdt
    acc["cash"] -= cost
    acc["positions"][pair] = {"amount": filled, "entry": price, "stake": cost, "time": time}
    return f"BUY {pair} {filled:.6f} @ {price:.4f} (filled, cost {cost:.2f})"

def close_from_fill(acc: dict, pair: str, filled: float, price: float, fee_usdt: float, time: str, reason: str) -> str | None:
        pos = acc["positions"].get(pair)
    if pos is None or filled <= 0:
        return None
    part = min(filled / pos["amount"], 1.0)
    proceeds = filled * price - fee_usdt
    stake_part = pos["stake"] * part
    profit = proceeds - stake_part
    acc["cash"] += proceeds
    acc["realized"] += profit
    acc["peak"] = max(acc["peak"], acc["realized"])
    if part >= 0.999:
        acc["positions"].pop(pair)
        acc["closed"].append({"pair": pair, "open": pos["time"], "close": time, "profit": profit, "reason": reason})
    else:
        pos["amount"] -= filled
        pos["stake"] -= stake_part
    return f"SELL {pair} {filled:.6f} @ {price:.4f} ({reason}{', partial' if part < 0.999 else ''}) profit {profit:+.2f}"

def entry_blocked(acc: dict, pair: str, now_ms: int) -> str | None:
        if len(acc["positions"]) >= MAX_OPEN_TRADES:
        return "max open trades"

    if now_ms <= acc.get("cooldown", {}).get(pair, -1):
        return "cooldown"
    if now_ms <= acc.get("guard_until", -1):
        return "stoploss guard"
    return None

def after_close(acc: dict, pair: str, now_ms: int, reason: str) -> None:
        acc.setdefault("cooldown", {})[pair] = now_ms + COOLDOWN_HOURS * HOUR_MS
    if reason == "stoploss":
        stops = [t for t in acc.get("stop_times", []) if t > now_ms - GUARD_LOOKBACK_HOURS * HOUR_MS] + [now_ms]
        acc["stop_times"] = stops
        if len(stops) >= GUARD_STOPS:
            acc["guard_until"] = now_ms + GUARD_LOCK_HOURS * HOUR_MS

