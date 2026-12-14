from dataclasses import dataclass
from datetime import date, datetime, timezone

DATA_START = date(2021, 1, 1)
DATA_END = date(2026, 10, 1)
RATIOS = {"train": 0.6, "validation": 0.2, "test": 0.2}

@dataclass(frozen=True)
class Slice:
    name: str
    start: date
    end: date

    @property
    def timerange(self) -> str:
                return f"{self.start:%Y%m%d}-{self.end:%Y%m%d}"

def compute_slices(start: date = DATA_START, end: date = DATA_END) -> dict[str, Slice]:
    total_days = (end - start).days
    train_end = date.fromordinal(start.toordinal() + round(total_days * RATIOS["train"]))
    val_end = date.fromordinal(
        start.toordinal() + round(total_days * (RATIOS["train"] + RATIOS["validation"]))
    )
    return {
        "train": Slice("train", start, train_end),
        "validation": Slice("validation", train_end, val_end),
        "test": Slice("test", val_end, end),
    }

def fresh_slice(today: date | None = None) -> Slice:
        today = today or datetime.now(timezone.utc).date()
    return Slice("fresh", DATA_END, max(today, DATA_END))

EARLY_START = date(2018, 1, 1)

def early_slice() -> Slice:
        return Slice("early", EARLY_START, DATA_START)

WINDOW24 = Slice("window24", date(2024, 1, 1), date(2025, 8, 7))
WINDOW24_UNIVERSES = ("alt2024b",)

JUDGE21 = Slice("judge21", date(2021, 1, 1), date(2025, 8, 7))
JUDGE25 = Slice("judge25", date(2025, 1, 1), date(2025, 8, 7))

EARLY19 = Slice("early19", date(2019, 9, 1), date(2021, 1, 1))
RESTRICTED_SLICES = {"window24": ("alt2024b",), "judge21": ("judge_old",), "judge25": ("judge_2025a",), "early19": ("early",)}

SLICES = {**compute_slices(), "fresh": fresh_slice(), "early": early_slice(), "window24": WINDOW24, "judge21": JUDGE21, "judge25": JUDGE25, "early19": EARLY19}
SLICE_NAMES = list(SLICES)

if __name__ == "__main__":
    for s in SLICES.values():
        print(f"{s.name:<11} {s.start} -> {s.end}   --timerange {s.timerange}")

