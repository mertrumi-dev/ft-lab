import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "user_data" / "data" / "fear_greed.json"
URL = "https://api.alternative.me/fng/?limit=0&format=json"

def parse(payload: dict) -> dict[str, int]:
        days = {}
    for row in payload["data"]:
        day = datetime.fromtimestamp(int(row["timestamp"]), tz=timezone.utc).strftime("%Y-%m-%d")
        days[day] = int(row["value"])
    return dict(sorted(days.items()))

def main() -> int:
    with urllib.request.urlopen(URL, timeout=30) as resp:
        payload = json.load(resp)
    days = parse(payload)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(days, indent=0))
    first, last = next(iter(days)), next(reversed(days))
    print(f"{len(days)} days, {first} .. {last} -> {OUT.relative_to(ROOT)}")
    return 0

if __name__ == "__main__":
    sys.exit(main())

