import json
from collections import Counter
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from caudal import evaluated, signals
from caudal.compliance import Requirement, daily_mean, evaluate
from caudal.config import TOLERANCE

START = date(2026, 11, 18)
NOW = datetime(2026, 12, 18, 13, 56, tzinfo=ZoneInfo("UTC"))
KNOWN = {"ES018MSPFES092MAR000230", "ES080MSPF18-33", "ES040MSPF00013353A", "ES017MSPFES018MAR002491"}


def station(sid, code="ES018MSPFES092MAR000230"):
    return {"station_id": sid, "name": sid, "river": "Pas", "water_body_code": code,
            "lon": "-3.96993", "lat": "43.33343"}


def row(sid, flows, minimum=(10.0,) * 12, code="ES018MSPFES092MAR000230"):
    """A row as web.build_rows makes it, over a 30-day window."""
    window = {START + timedelta(days=i): (flows[i] if i < len(flows) else None) for i in range(30)}
    results = evaluate(window, [Requirement(sid, monthly_min=minimum)], tolerance=TOLERANCE)
    latest = next((r for r in reversed(results) if r.flow is not None), None)
    return {"station": station(sid, code), "results": results, "latest": latest,
            "below_days": sum(r.status.value == "below" for r in results)}


ROWS = [
    row("cantabrico-1216", [20.0] * 23 + [5.0] * 7),      # 7 days below
    row("cantabrico-1105", [20.0] * 30, code="ES018MAR002491"),  # measured zero
    row("jucar-08089", [9.6] * 30, code="18-33"),        # within the 5 % margin: zero
    # A gauge that sent three readings a day: daily_mean leaves every day empty.
    row("guadiana-CR1-07", [daily_mean([(0, 1.0), (60, 1.0), (120, 1.0)], expected=96)] * 30),
    row("guadalquivir-a07", [20.0] * 30, minimum=(None,) * 12, code=""),  # no rule in force
]


def units_by_id(rows=ROWS, excluded=()):
    data = evaluated.build(rows, START, list(excluded), KNOWN, NOW)
    return data, {u["id"]: u for u in data["units"]}


def test_every_signal_has_its_unit_with_the_same_id_and_value():
    sigs = signals.river_flow(ROWS)
    _, units = units_by_id()
    assert sigs
    for s in sigs:
        u = units[s["id"]]
        assert u["status"] == "evaluated"
        assert u["signal"] == s["id"]
        assert u["value"] == s["details"]["days_below"]
        assert u["of"] <= s["details"]["days"]
    signalled = {s["id"] for s in sigs}
    assert {u["id"] for u in units.values() if u["signal"]} == signalled


def test_a_station_with_no_day_below_is_listed_as_a_measured_zero():
    _, units = units_by_id()
    for sid in ("cantabrico-1105", "jucar-08089"):
        assert units[sid]["status"] == "evaluated"
        assert units[sid]["value"] == 0 and units[sid]["of"] == 30
        assert units[sid]["signal"] is None


def test_carandia_is_listed_even_with_zero_days():
    _, units = units_by_id([row("cantabrico-1216", [20.0] * 30)])
    u = units["cantabrico-1216"]
    assert (u["status"], u["value"], u["of"], u["signal"]) == ("evaluated", 0, 30, None)
    assert u["territory"] == {"scheme": "es-ph-2022-2027", "code": "ES018MSPFES092MAR000230"}


def test_a_station_without_enough_readings_is_no_data_never_zero():
    _, units = units_by_id()
    for sid in ("guadiana-CR1-07", "guadalquivir-a07"):
        u = units[sid]
        assert u["status"] == "no_data"
        assert u["value"] is None and u["value"] != 0
        assert u["signal"] is None


def test_partial_data_counts_only_the_days_that_could_be_compared():
    _, units = units_by_id([row("cantabrico-1216", [20.0] * 10 + [None] * 18 + [5.0] * 2)])
    assert units["cantabrico-1216"]["value"] == 2
    assert units["cantabrico-1216"]["of"] == 12


def test_plan_spellings_become_the_full_water_body_code():
    _, units = units_by_id()
    assert units["jucar-08089"]["territory"]["code"] == "ES080MSPF18-33"
    assert units["cantabrico-1105"]["territory"]["code"] == "ES017MSPFES018MAR002491"
    assert units["guadalquivir-a07"]["territory"] is None   # the plan names a point, not a body


def test_period_and_rule_are_explicit():
    data, _ = units_by_id()
    assert data["period"] == {"start": "2026-11-18", "end": "2026-12-17"}
    assert data["rule"].startswith("Días con media diaria < 0,95 × caudal mínimo")
    assert data["generated"] == "2026-12-18T13:56Z"
    assert (data["source"], data["version"], data["kind"]) == ("caudal-ecologico", 1, "river_flow")


def test_excluded_points_keep_their_reason_and_a_stable_id():
    excluded = [
        ("cantabrico", "Puente Viesgo (Pas), ROEA 1215: su cuenca no coincide con la de ningún punto de control"),
        ("guadiana", "Masa ES040MSPF00013353A: tramo del Alto Guadiana marcado (*), exigible solo cuando se recupere el acuífero"),
        ("guadiana", "Los Canchales (E2-22), masa ES040MSPF000120100: salida de embalse o azud: el SIRA no publica el caudal soltado al río"),
        ("jucar", "Río Mijares: embalse de Sichar - toma del tramo común (ROEA 08119, masa 10-10A): el SAIH no publica un aforo con ese código"),
        ("guadalquivir", "Presa de Cordobilla: el SAIH no publica el caudal que circula por el punto"),
    ]
    _, units = units_by_id([], excluded)
    assert list(units) == ["cantabrico-1215", "guadiana-ES040MSPF00013353A", "guadiana-E2-22",
                           "jucar-08119", "guadalquivir-presa-de-cordobilla"]
    for u in units.values():
        assert u["status"] == "excluded" and u["reason"] and u["signal"] is None
        assert "value" not in u
    assert units["guadiana-ES040MSPF00013353A"]["territory"]["code"] == "ES040MSPF00013353A"
    assert units["cantabrico-1215"]["territory"] is None


def test_published_data_covers_the_104_compared_stations():
    """Against the stored series: a past window, so the result does not move with new fetches."""
    from caudal.web import build_rows
    rows, start = build_rows(date(2026, 12, 18))
    data = evaluated.build(rows, start, evaluated.load_excluded(), evaluated.known_codes(), NOW)
    compared = [u for u in data["units"] if u["status"] != "excluded"]
    assert Counter(u["id"].split("-")[0] for u in compared) == {
        "cantabrico": 33, "guadalquivir": 16, "guadiana": 13, "jucar": 42}
    ids = [u["id"] for u in data["units"]]
    assert len(ids) == len(set(ids))
    units = {u["id"]: u for u in data["units"]}
    assert units["cantabrico-1216"]["status"] in ("evaluated", "no_data")
    assert units["cantabrico-1216"]["territory"]["code"] == "ES018MSPFES092MAR000230"
    for s in signals.river_flow(rows):
        assert units[s["id"]]["value"] == s["details"]["days_below"]
    for u in compared:
        assert u["status"] == "no_data" or isinstance(u["value"], int)
    json.dumps(data, ensure_ascii=False)
