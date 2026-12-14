import json
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "user_data" / "data" / "external" / "cm_btc.json"
BASE = "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
METRICS = ["AdrActCnt", "CapMVRVCur", "HashRate"]
START = "2010-07-18"
USER_AGENT = "ft-lab-research/0.1 (crypto trading-rule research; github mertrumi-dev)"
PAUSE_S = 1.0

def first_url(start: str = START) -> str:
    q = {"assets": "btc", "metrics": ",".join(METRICS), "frequency": "1d", "start_time": start, "page_size": "10000"}
    return f"{BASE}?{urllib.parse.urlencode(q)}"

def parse(payload: dict, into: dict[str, dict[str, float]]) -> str | None:
        for row in payload.get("data", []):
        day = row["time"][:10]
        for m in METRICS:
            if row.get(m) not in (None, ""):
                into.setdefault(m, {})[day] = float(row[m])
    return payload.get("next_page_url")

STABLE_OUT = ROOT / "user_data" / "data" / "external" / "cm_stable.json"
STABLE_ASSETS = ["usdt", "usdc"]
STABLE_START = "2014-10-06"

def stable_url(start: str = STABLE_START) -> str:
    q = {"assets": ",".join(STABLE_ASSETS), "metrics": "SplyCur", "frequency": "1d", "start_time": start, "page_size": "10000"}
    return f"{BASE}?{urllib.parse.urlencode(q)}"

def parse_stable(payload: dict, into: dict[str, dict[str, float]]) -> str | None:
        for row in payload.get("data", []):
        if row.get("SplyCur") not in (None, ""):
            into.setdefault(row["asset"], {})[row["time"][:10]] = float(row["SplyCur"])
    return payload.get("next_page_url")

CAPS_OUT = ROOT / "user_data" / "data" / "external" / "cm_caps.json"

CAPS_ASSETS = ["btc", "eth", "xrp"]
CAPS_START = "2017-01-01"

def caps_url(start: str = CAPS_START) -> str:
    q = {"assets": ",".join(CAPS_ASSETS), "metrics": "CapMrktCurUSD", "frequency": "1d", "start_time": start, "page_size": "10000"}
    return f"{BASE}?{urllib.parse.urlencode(q)}"

def parse_caps(payload: dict, into: dict[str, dict[str, float]]) -> str | None:
        for row in payload.get("data", []):
        if row.get("CapMrktCurUSD") not in (None, ""):
            into.setdefault(row["asset"], {})[row["time"][:10]] = float(row["CapMrktCurUSD"])
    return payload.get("next_page_url")

def get(url: str) -> dict:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.load(r)

def main() -> int:
    data: dict[str, dict[str, float]] = {}
    url: str | None = first_url()
    pages = 0
    while url:
        if pages:
            time.sleep(PAUSE_S)
        url = parse(get(url), data)
        pages += 1
    if not all(data.get(m) for m in METRICS):
        print(f"missing metrics: {[m for m in METRICS if not data.get(m)]}", file=sys.stderr)
        return 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps({m: dict(sorted(v.items())) for m, v in data.items()}))
    for m, v in data.items():
        print(f"{m}: {len(v)} days, {min(v)} -> {max(v)}")
    print(f"wrote {OUT.relative_to(ROOT)} ({pages} page(s))")
    stable: dict[str, dict[str, float]] = {}
    url = stable_url()
    while url:
        time.sleep(PAUSE_S)
        url = parse_stable(get(url), stable)
    if not all(stable.get(a) for a in STABLE_ASSETS):
        print(f"missing stablecoins: {[a for a in STABLE_ASSETS if not stable.get(a)]}", file=sys.stderr)
        return 1
    STABLE_OUT.write_text(json.dumps({a: dict(sorted(v.items())) for a, v in stable.items()}))
    for a, v in stable.items():
        print(f"{a} SplyCur: {len(v)} days, {min(v)} -> {max(v)}")
    caps: dict[str, dict[str, float]] = {}
    url = caps_url()
    while url:
        time.sleep(PAUSE_S)
        url = parse_caps(get(url), caps)
    if not all(caps.get(a) for a in CAPS_ASSETS):
        print(f"missing market caps: {[a for a in CAPS_ASSETS if not caps.get(a)]}", file=sys.stderr)
        return 1
    CAPS_OUT.write_text(json.dumps({a: dict(sorted(v.items())) for a, v in caps.items()}))
    for a, v in caps.items():
        print(f"{a} CapMrktCurUSD: {len(v)} days, {min(v)} -> {max(v)}")
    return 0

if __name__ == "__main__":
    sys.exit(main())

