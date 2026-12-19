from datetime import date

from caudal.sources import cantabrico, expected_readings, jucar


def test_expected_readings_on_dst_days():
    assert expected_readings(date(2026, 10, 7), 5) == 288
    assert expected_readings(date(2026, 3, 29), 5) == 276    # clocks forward: 23 h
    assert expected_readings(date(2026, 10, 25), 5) == 300   # clocks back: 25 h


def test_jucar_keeps_valid_states_inside_the_local_day():
    payload = [
        {"valor": 1.0, "fecha": "2026-10-06T21:55:00.000Z", "estado": 0},   # 23:55 local, day before
        {"valor": 2.0, "fecha": "2026-10-06T22:00:00.000Z", "estado": 128}, # 00:00 local
        {"valor": 0.0, "fecha": "2026-10-06T22:05:00.000Z", "estado": 130}, # invalid code
        {"valor": 3.0, "fecha": "2026-10-07T21:55:00.000Z", "estado": 0},   # 23:55 local
        {"valor": 4.0, "fecha": "2026-10-07T22:00:00.000Z", "estado": 0},   # next day
    ]
    assert jucar.parse(payload, date(2026, 10, 7)) == [(0, 2.0), (1435, 3.0)]


def test_cantabrico_parses_utc_csv_and_skips_junk():
    text = "Valor;Fecha-hora UTC\n1.24;2026-10-05 22:00:00\nn/a;2026-10-05 22:05:00\n0.79;2026-10-06 21:55:00\n0.5;2026-10-06 22:00:00\n"
    assert cantabrico.parse(text, date(2026, 10, 6)) == [(0, 1.24), (1435, 0.79)]


def test_guadiana_drops_the_next_day_boundary_and_nulls():
    from caudal.sources import guadiana
    v = "CR2-25/QR1"
    payload = {"valores": [
        {"timestamp": "2026-10-06 22:00:00", v: 20.25},   # 00:00 local
        {"timestamp": "2026-10-06 22:10:00", v: None},
        {"timestamp": "2026-10-07 22:00:00", v: 19.73},   # 00:00 next local day
    ]}
    assert guadiana.parse(payload, v, date(2026, 10, 7)) == [(0, 20.25)]


def test_jucar_gauges_map_ea_numbers_to_roea():
    page = 'x; let aforos = [{"idVariable": "13070", "fldTNombre": "EA 89 HUERTO MULET", ' \
           '"fldTNombreVariable": "CAUDAL RÍO JÚCAR", "fldNCoordGPSLat": 715000.5, "fldNCoordGPSLon": 4330000.0}, ' \
           '{"idVariable": "1", "fldTNombre": "EMBALSE DE FORATA", "fldTNombreVariable": "CAUDAL SALIDA RÍO MAGRO", ' \
           '"fldNCoordGPSLat": 0, "fldNCoordGPSLon": 0}];'
    gauges = jucar.parse_gauges(page)
    assert list(gauges) == ["08089"]
    assert gauges["08089"].variable_id == "13070" and gauges["08089"].river == "Júcar"


def test_guadalquivir_hourly_xml_is_cut_to_the_local_day():
    from caudal.sources import guadalquivir
    # 2026-10-12 local starts at 2026-10-11 22:00 UTC (epoch 1791756000).
    xs = [1791756000 - 3600] + [1791756000 + 3600 * h for h in range(24)]
    ys = ["99.0"] + ["2.0"] * 22 + ["-999", "4.0"]
    xml = f"<datos><sen><x>{';'.join(map(str, xs))}</x><y>{';'.join(ys)}</y></sen></datos>"
    series = guadalquivir.parse(xml)
    assert len(series) == 24 and guadalquivir.parse("<Error>SQL return null</Error>") == []

    class Http:
        def get(self, url, timeout):
            assert "saihhist4.aspx?b=" in url
            return type("R", (), {"text": xml, "raise_for_status": lambda self: None})()
    (day,) = guadalquivir.fetch_range("A08_211_X", date(2026, 10, 12), date(2026, 10, 12), http=Http())
    assert day.readings == 23 and day.expected == 24 and abs(day.mean - 48 / 23) < 1e-9


def test_jucar_access_gate_is_reported_not_parsed():
    import pytest
    from caudal.sources import jucar
    gate = "<html><head><title>Request Rejected</title></head><body>The requested URL was rejected.</body></html>"
    with pytest.raises(jucar.AccessGated):
        jucar.parse_gauges(gate)


def test_a_basin_that_fails_keeps_its_previous_catalogue(tmp_path, monkeypatch):
    import csv
    from typer.testing import CliRunner
    from caudal import cli, config, plan, store

    stations, excluded = tmp_path / "stations.csv", tmp_path / "excluded.csv"
    req_dir = tmp_path / "requirements"
    req_dir.mkdir()
    (req_dir / "jucar.csv").write_text("previous\n", encoding="utf-8")
    with stations.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=plan.STATION_FIELDS)
        w.writeheader()
        w.writerow({k: "" for k in plan.STATION_FIELDS} | {"station_id": "jucar-08005", "basin": "jucar"})
        w.writerow({k: "" for k in plan.STATION_FIELDS} | {"station_id": "cantabrico-1", "basin": "cantabrico"})
    excluded.write_text('basin,reason\njucar,"old reason"\n', encoding="utf-8")
    for mod in (config, store):
        monkeypatch.setattr(mod, "STATIONS_FILE", stations, raising=False)
    monkeypatch.setattr(config, "EXCLUDED_FILE", excluded)
    monkeypatch.setattr(plan, "REQUIREMENTS_DIR", req_dir)

    def gated():
        raise RuntimeError("gate")
    new_station = {k: "" for k in plan.STATION_FIELDS} | {"station_id": "cantabrico-2", "basin": "cantabrico"}
    monkeypatch.setattr(plan, "fetch_block", lambda b: "")
    monkeypatch.setattr(cli.jucar, "fetch_gauges", gated)
    for name in ("build_guadiana", "build_cantabrico", "build_guadalquivir"):
        monkeypatch.setattr(plan, name, lambda *a, **k: ([new_station], [], []))
    for name in ("fetch_stations", "fetch_gauges", "fetch_catchments", "fetch_river_bodies"):
        for src in (cli.guadiana, cli.cantabrico):
            if hasattr(src, name):
                monkeypatch.setattr(src, name, lambda *a, **k: None)

    result = CliRunner().invoke(cli.app, ["plan"])
    assert result.exit_code == 0, result.output
    ids = [r["station_id"] for r in csv.DictReader(stations.open(encoding="utf-8"))]
    assert "jucar-08005" in ids and "cantabrico-2" in ids and "cantabrico-1" not in ids
    assert (req_dir / "jucar.csv").read_text(encoding="utf-8") == "previous\n"   # untouched
    assert "old reason" in excluded.read_text(encoding="utf-8")


def test_a_wfd_source_that_fails_keeps_all_three_previous_files(tmp_path, monkeypatch):
    from typer.testing import CliRunner
    from caudal import cli, plan, wfd

    for name in ("water_bodies.csv", "exemptions.csv", "objectives.csv"):
        (tmp_path / name).write_text("previous\n", encoding="utf-8")
    monkeypatch.setattr(wfd, "WFD_DIR", tmp_path)
    monkeypatch.setattr(wfd, "sql", lambda q, http=None: [])
    monkeypatch.setattr(wfd, "fetch_places", lambda http=None: {})
    monkeypatch.setattr(wfd, "fetch_exemptions", lambda http=None: [])

    def down(block):   # the BOE answers after the EEA already did: nothing may be half written
        raise RuntimeError("503")
    monkeypatch.setattr(plan, "fetch_block", down)

    result = CliRunner().invoke(cli.app, ["wfd"])
    assert result.exit_code == 0
    assert "kept the previous" in result.output
    for name in ("water_bodies.csv", "exemptions.csv", "objectives.csv"):
        assert (tmp_path / name).read_text(encoding="utf-8") == "previous\n"


CONTEXT_STATIONS = [{"station_id": sid, "lon": "0", "lat": "0", "water_body_code": "", "river": ""} for sid in ("a", "b")]
CONTEXT_BEFORE = "station_id,river_body_code\r\na,ES1\r\nb,ES2\r\n"
CONTEXT_DATE = "2026-11-01"


def _context_run(tmp_path, monkeypatch, river_body_at, aquifers_at=lambda lon, lat, http=None: []):
    """Run `cli context` over stations a and b with a previous file dated CONTEXT_DATE."""
    import json
    from typer.testing import CliRunner
    from caudal import cli, context, references

    previous = tmp_path / "context.csv"
    previous.write_bytes(CONTEXT_BEFORE.encode())
    refs = tmp_path / "references.json"
    refs.write_text(json.dumps({"context": CONTEXT_DATE}), encoding="utf-8")
    monkeypatch.setattr(context, "CONTEXT_FILE", previous)
    monkeypatch.setattr(references, "REFS_FILE", refs)
    monkeypatch.setattr(context.chj_piezometry, "fetch", lambda http: None)
    monkeypatch.setattr(context.chj_piezometry, "trends", lambda data: {})
    monkeypatch.setattr(context.store, "load_stations", lambda: CONTEXT_STATIONS)
    monkeypatch.setattr(context.wise, "river_body_at", river_body_at)
    monkeypatch.setattr(context.wise, "aquifers_at", aquifers_at)
    result = CliRunner().invoke(cli.app, ["context"])
    return result, previous, references.load().get("context")


def _river_or_down(down):
    from caudal.sources.wise import RiverBody

    def river_body_at(lon, lat, code="", river="", http=None):
        if river_body_at.calls in down:
            river_body_at.calls += 1
            raise RuntimeError("503 Service Unavailable")
        river_body_at.calls += 1
        return RiverBody("ES9", "RIVER", ("P3-1",))
    river_body_at.calls = 0
    return river_body_at


def test_context_is_kept_when_one_lookup_fails(tmp_path, monkeypatch):
    """a answers and b raises: writing only a would drop b and date the loss as a renewal."""
    result, previous, day = _context_run(tmp_path, monkeypatch, _river_or_down({1}))
    assert result.exit_code == 0, result.output
    assert "1 of 2 lookups failed (b)" in result.output
    assert "kept the previous context" in result.output
    assert previous.read_bytes() == CONTEXT_BEFORE.encode()
    assert day == CONTEXT_DATE


def test_context_is_kept_when_every_lookup_fails(tmp_path, monkeypatch):
    result, previous, day = _context_run(tmp_path, monkeypatch, _river_or_down({0, 1}))
    assert result.exit_code == 0, result.output
    assert "2 of 2 lookups failed (a, b)" in result.output
    assert "kept the previous context" in result.output
    assert previous.read_bytes() == CONTEXT_BEFORE.encode()
    assert day == CONTEXT_DATE


def test_context_is_replaced_and_dated_today_once_every_lookup_answers(tmp_path, monkeypatch):
    from datetime import date
    from caudal import context

    result, previous, day = _context_run(tmp_path, monkeypatch, _river_or_down(set()))
    assert result.exit_code == 0, result.output
    assert "kept the previous context" not in result.output
    assert day == date.today().isoformat()
    ctx = context.load()
    assert sorted(ctx) == ["a", "b"]
    assert ctx["b"].river_body_code == "ES9" and ctx["b"].flow_pressures == ("P3-1",)


def test_an_empty_answer_is_context_not_a_failure(tmp_path, monkeypatch):
    """No river body and no aquifer under a gauge is a valid answer: written, and dated."""
    from datetime import date
    from caudal import context
    from caudal.sources.wise import Aquifer

    def aquifers_at(lon, lat, http=None):
        aquifers_at.calls += 1
        return [Aquifer("ES080MSBT080-133", "REQUENA - UTIEL", "poor", True)] if aquifers_at.calls == 1 else []
    aquifers_at.calls = 0
    result, previous, day = _context_run(tmp_path, monkeypatch, lambda lon, lat, code="", river="", http=None: None,
                                         aquifers_at)
    assert result.exit_code == 0, result.output
    assert day == date.today().isoformat()
    ctx = context.load()
    assert [a["aquifer_code"] for a in ctx["a"].aquifers] == ["ES080MSBT080-133"]
    assert ctx["b"] == context.Context("", (), ())
