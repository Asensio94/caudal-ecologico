import json
from datetime import date, timedelta

import pytest
from typer.testing import CliRunner

from caudal import cli, evaluated, plan, references, signals, wfd

TODAY = date.today()
OLD = (TODAY - timedelta(days=references.MAX_AGE_DAYS)).isoformat()
FRESH = (TODAY - timedelta(days=3)).isoformat()


@pytest.fixture
def refs(tmp_path, monkeypatch):
    path = tmp_path / "references.json"
    monkeypatch.setattr(references, "REFS_FILE", path)

    def write(d):
        path.write_text(json.dumps(d), encoding="utf-8")
    return write


def test_a_reference_is_due_when_missing_or_as_old_as_the_limit(refs):
    refs({"wfd": OLD, "context": FRESH})
    assert references.due(["wfd", "context", "plan:jucar"], TODAY) == ["wfd", "plan:jucar"]
    s = references.summary(TODAY)
    assert s["wfd"] == {"refreshed": OLD, "age_days": references.MAX_AGE_DAYS}
    assert s["plan:jucar"] == {"refreshed": None, "age_days": None}


def test_young_references_are_not_rebuilt(refs, monkeypatch):
    refs({n: FRESH for n in references.NAMES})

    def never(*a, **k):
        raise AssertionError("rebuilt a reference that is still young")
    for f in ("build_plan", "build_wfd", "context"):
        monkeypatch.setattr(cli, f, never)
    result = CliRunner().invoke(cli.app, ["refresh"])
    assert result.exit_code == 0, result.output


def test_a_provider_that_is_down_keeps_its_files_and_its_date(refs, tmp_path, monkeypatch):
    """EEA answers 503 during the refresh: the water bodies stay as they were, dated as they
    were, while the references whose sources answered move to today."""
    refs({n: OLD for n in references.NAMES})
    wfd_dir = tmp_path / "wfd"
    wfd_dir.mkdir()
    for name in ("water_bodies.csv", "exemptions.csv", "objectives.csv"):
        (wfd_dir / name).write_text("previous\n", encoding="utf-8")
    monkeypatch.setattr(wfd, "WFD_DIR", wfd_dir)

    def down(*a, **k):
        raise RuntimeError("503 Service Unavailable")
    monkeypatch.setattr(wfd, "sql", down)
    rebuilt = []
    monkeypatch.setattr(cli, "build_plan", lambda only="": [references.mark(f"plan:{b}", TODAY)
                                                            for b in only.split(",") if not rebuilt.append(b)])
    monkeypatch.setattr(cli, "context", lambda: references.mark("context", TODAY))

    result = CliRunner().invoke(cli.app, ["refresh"])
    assert result.exit_code == 0, result.output
    assert "kept the previous water bodies" in result.output
    assert sorted(rebuilt) == sorted(references.BASINS)
    for name in ("water_bodies.csv", "exemptions.csv", "objectives.csv"):
        assert (wfd_dir / name).read_text(encoding="utf-8") == "previous\n"
    s = references.summary(TODAY)
    assert s["wfd"] == {"refreshed": OLD, "age_days": references.MAX_AGE_DAYS}
    assert s["context"]["age_days"] == 0 and s["plan:jucar"]["age_days"] == 0


def test_a_rebuild_of_one_basin_keeps_the_others_catalogue(refs, monkeypatch):
    previous = [{"station_id": "jucar-1", "basin": "jucar"}, {"station_id": "cantabrico-1", "basin": "cantabrico"}]
    monkeypatch.setattr(cli.store, "load_stations", lambda: previous)
    monkeypatch.setattr(plan, "load_excluded", lambda: [("jucar", "x"), ("cantabrico", "y")])
    written = {}
    monkeypatch.setattr(plan, "write_stations", lambda s: written.setdefault("stations", s))
    monkeypatch.setattr(plan, "write_excluded", lambda e: written.setdefault("excluded", e))
    monkeypatch.setattr(plan, "fetch_block", lambda b: (_ for _ in ()).throw(RuntimeError("down")))

    cli.build_plan(only="jucar")   # jucar is down too: everything stays
    assert written["stations"] == previous
    assert sorted(written["excluded"]) == [("cantabrico", "y"), ("jucar", "x")]
    assert references.load() == {}


def test_evaluated_json_carries_the_date_and_age_of_each_reference(refs):
    from test_evaluated import KNOWN, NOW, ROWS, START
    data = evaluated.build(ROWS, START, [], KNOWN, NOW, refs={"wfd": "2026-10-14", "plan:cantabrico": "2026-12-01"})
    assert data["references"]["wfd"] == {"refreshed": "2026-10-14", "age_days": 65}
    assert data["references"]["plan:cantabrico"] == {"refreshed": "2026-12-01", "age_days": 17}
    assert data["references"]["context"] == {"refreshed": None, "age_days": None}


def test_without_a_minimum_there_is_no_conclusion_about_compliance():
    """A station whose basin has no valid minimum (no requirements file at all: the build
    reads `reqs.get(id, [])`) is neither a signal nor a measured zero."""
    from caudal.compliance import Status, evaluate
    from caudal.config import TOLERANCE
    from test_evaluated import KNOWN, NOW, START, station
    window = {START + timedelta(days=i): 1.0 for i in range(30)}
    results = evaluate(window, [], tolerance=TOLERANCE)
    assert {r.status for r in results} == {Status.NO_RULE}
    r = {"station": station("jucar-08089", "18-33"), "results": results, "latest": results[-1], "below_days": 0}
    assert signals.river_flow([r]) == []
    unit = evaluated.build([r], START, [], KNOWN, NOW)["units"][0]
    assert unit["status"] == "no_data" and unit["value"] is None and unit["signal"] is None
