"""data/references.json: the day each monthly reference was last rebuilt from its source.

The minimums of every basin (BOE plans), the water bodies of the Water Framework Directive
(EEA WISE and BOE) and the context around each point are references: they change once a
month at most and their sources go down now and then. A rebuild that fails keeps the
previous files, so the date here is the day of the files actually in data/, never the day
of an attempt. evaluated.json carries these dates and their age.

The first dates are the last commit that changed each file before this record existed
(a rebuild with no change makes no commit), so they can only be older than the truth.
"""
from __future__ import annotations

import json
from datetime import date

from .config import DATA_DIR

REFS_FILE = DATA_DIR / "references.json"
BASINS = ("cantabrico", "guadalquivir", "guadiana", "jucar")
NAMES = tuple(f"plan:{b}" for b in BASINS) + ("wfd", "context")
# Rebuilt when older than this, on whatever day the scheduled run happens to start:
# GitHub delays or drops scheduled runs, and none started on 1 November or 1 December 2026.
MAX_AGE_DAYS = 28


def load() -> dict[str, str]:
    if not REFS_FILE.exists():
        return {}
    return json.loads(REFS_FILE.read_text(encoding="utf-8"))


def mark(name: str, day: date) -> None:
    refs = load()
    refs[name] = day.isoformat()
    REFS_FILE.write_text(json.dumps(dict(sorted(refs.items())), indent=1) + "\n", encoding="utf-8")


def age(name: str, today: date, refs: dict[str, str] | None = None) -> int | None:
    day = (load() if refs is None else refs).get(name)
    return (today - date.fromisoformat(day)).days if day else None


def due(names, today: date, refs: dict[str, str] | None = None) -> list[str]:
    """The references among `names` that are missing or at least MAX_AGE_DAYS old."""
    refs = load() if refs is None else refs
    out = []
    for n in names:
        a = age(n, today, refs)
        if a is None or a >= MAX_AGE_DAYS:
            out.append(n)
    return out


def summary(today: date, refs: dict[str, str] | None = None) -> dict:
    """For evaluated.json: every reference with its day and age, None where there is none."""
    refs = load() if refs is None else refs
    return {n: {"refreshed": refs.get(n), "age_days": age(n, today, refs)} for n in NAMES}
