"""docs/evaluated.json: every unit this project looked at, signal or not.

signals.json only carries stations with a day below the minimum, so a station missing
from it may be a measured zero or a gauge that was never read. This file tells them apart
(terra-aperta, design/hito-0/conjunto-evaluado.md). It sits next to signals.json and does
not change it: same rows, same window, same 5 % margin.

One unit per compared station:
- `evaluated`: at least one day in the window with a daily mean and a minimum in force.
  `value` is the days below the minimum (the signal's `details.days_below`), `of` the days
  that could be compared. A 0 here is a measured zero.
- `no_data`: no such day (no valid daily mean, or no minimum in force). Never 0.
And one per plan point or gauge in data/excluded.csv, as `excluded` with its `reason`.
"""
from __future__ import annotations

import csv
import json
import re
import unicodedata
from datetime import date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from . import references
from .compliance import Status
from .config import DOCS_DIR, EXCLUDED_FILE, TOLERANCE
from .signals import SOURCE
from .wfd import read_csv

SCHEME = "es-ph-2022-2027"
RULE = (f"Días con media diaria < {1 - TOLERANCE:.2f}".replace(".", ",")
        + f" × caudal mínimo del plan (margen del {round(TOLERANCE * 100)} % por error de medida)")


def known_codes() -> set[str]:
    """EU codes of the water bodies Spain reported for the 2022–2027 plans (data/wfd)."""
    return {r["code"] for r in read_csv("water_bodies.csv")}


def water_body(code: str, known: set[str]) -> str | None:
    """The full code of a body the way the plan or the stations file names it.

    stations.csv keeps the plan's own spelling: '18-33' (Júcar) is ES080MSPF18-33 and
    'ES018MAR002491' (Cantábrico Oriental) is ES017MSPFES018MAR002491. A spelling that
    matches no reported body, or more than one, is kept as it is rather than guessed.
    """
    if not code:
        return None
    if code in known:
        return code
    tail = [k for k in known if k.endswith(code) and re.match(r"ES\d{3}MSPF", k)]
    return tail[0] if len(tail) == 1 else code


def _territory(code: str | None) -> dict | None:
    return {"scheme": SCHEME, "code": code} if code else None


def station_unit(row: dict, known: set[str]) -> dict:
    """`row` as built by web.build_rows."""
    s = row["station"]
    compared = [r for r in row["results"] if r.status in (Status.OK, Status.BELOW)]
    unit = {"id": s["station_id"], "country": "ES",
            "territory": _territory(water_body(s["water_body_code"], known)),
            "point": [float(s["lon"]), float(s["lat"])]}
    if not compared:
        return {**unit, "status": "no_data", "value": None, "of": None, "unit": "días", "signal": None}
    below = sum(r.status is Status.BELOW for r in compared)
    # Same condition as signals.river_flow: a signal exists iff some day was below.
    return {**unit, "status": "evaluated", "value": below, "of": len(compared), "unit": "días",
            "signal": s["station_id"] if below else None}


def _slug(text: str) -> str:
    plain = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", plain.lower()).strip("-")


def excluded_unit(basin: str, reason: str, known: set[str]) -> dict:
    """A plan point or gauge the project does not compare, with the id it would have had.

    Gauges keep the station id scheme (`<basin>-<ROEA>` in Cantábrico and Júcar, the SIRA
    code in Guadiana) so a later run that does compare them keeps the same id.
    """
    roea = re.search(r"ROEA (\d+)", reason)
    sira = re.search(r"\(([A-Z]\d-\d+)\)", reason)
    masa = re.search(r"masa (ES\w+|[\d-]+[A-Z]?)\b", reason, re.I)
    if roea:
        ident = f"{basin}-{roea.group(1)}"
    elif sira:
        ident = f"{basin}-{sira.group(1)}"
    elif masa:
        ident = f"{basin}-{masa.group(1)}"
    else:
        ident = f"{basin}-{_slug(reason.split(':')[0])}"
    code = water_body(masa.group(1), known) if masa else None
    return {"id": ident, "country": "ES", "territory": _territory(code), "point": None,
            "status": "excluded", "reason": reason, "signal": None}


def load_excluded() -> list[tuple[str, str]]:
    if not EXCLUDED_FILE.exists():
        return []
    with EXCLUDED_FILE.open(encoding="utf-8") as f:
        return [(r["basin"], r["reason"]) for r in csv.DictReader(f)]


def build(rows: list[dict], start: date, excluded: list[tuple[str, str]], known: set[str],
          now: datetime | None = None, refs: dict[str, str] | None = None) -> dict:
    now = now or datetime.now(ZoneInfo("UTC"))
    end = max((r.day for row in rows for r in row["results"]), default=start)
    units = [station_unit(r, known) for r in sorted(rows, key=lambda r: r["station"]["station_id"])]
    units += [excluded_unit(b, reason, known) for b, reason in excluded]
    return {"source": SOURCE, "version": 1, "generated": now.strftime("%Y-%m-%dT%H:%MZ"),
            "kind": "river_flow", "period": {"start": start.isoformat(), "end": end.isoformat()},
            "rule": RULE,
            # Day and age of the minimums, water bodies and context these units were read
            # against: a source that is down keeps the previous ones, and this says how old.
            "references": references.summary(now.date(), refs),
            "units": units}


def write(rows: list[dict], start: date, now: datetime | None = None) -> Path:
    out = DOCS_DIR / "evaluated.json"
    data = build(rows, start, load_excluded(), known_codes(), now)
    out.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    return out


def render(today: date | None = None) -> Path:
    from .web import build_rows
    today = today or datetime.now(ZoneInfo("Europe/Madrid")).date()
    rows, start = build_rows(today)
    return write(rows, start)
