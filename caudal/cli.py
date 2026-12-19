"""Command line: rebuild the plan catalogue, fetch daily flows, render the page."""
from __future__ import annotations

import time
from datetime import date, timedelta

import typer

from . import plan, sources, store
from .config import REFRESH_DAYS
from .sources import cantabrico, guadalquivir, guadiana, jucar

app = typer.Typer(add_completion=False, help="Caudal ecológico: daily flows against the legal minimum.")

READERS = {"saih-jucar": jucar.fetch_day, "saih-cantabrico": cantabrico.fetch_day, "sira-guadiana": guadiana.fetch_day}
# Sources that answer a date range in one request; the rest are read day by day.
RANGE_READERS = {"saih-jucar": jucar.fetch_range, "saih-guadalquivir": guadalquivir.fetch_range}
RANGE_CHUNK_DAYS = 31


@app.command("plan")
def build_plan():
    """Parse the minimums from the BOE and rebuild data/stations.csv and data/requirements/."""
    builds = {
        "jucar": lambda: plan.build_jucar(plan.fetch_block(plan.JUCAR_BLOCK), jucar.fetch_gauges()),
        "guadiana": lambda: plan.build_guadiana(plan.fetch_block(plan.GUADIANA_BLOCK), guadiana.fetch_stations()),
        "cantabrico": lambda: plan.build_cantabrico(
            {b: plan.fetch_block(b) for b in plan.CANTABRICO_PLANS}, cantabrico.fetch_gauges(),
            cantabrico.fetch_catchments(), cantabrico.fetch_river_bodies()),
        "guadalquivir": lambda: plan.build_guadalquivir(plan.fetch_block(plan.GUADALQUIVIR_BLOCK), guadalquivir.GAUGES),
    }
    all_stations, excluded = [], []
    previous = store.load_stations()
    previous_excluded = plan.load_excluded()
    for basin, build in builds.items():
        try:
            stations, reqs, unread = build()
        except Exception as e:   # one basin whose source is down keeps last month's catalogue
            kept = [s for s in previous if s["basin"] == basin]
            all_stations += kept
            excluded += [(b, r) for b, r in previous_excluded if b == basin]
            typer.echo(f"{basin}: {type(e).__name__} {e}; kept the previous {len(kept)} control points", err=True)
            continue
        plan.write_requirements(basin, reqs)
        all_stations += stations
        excluded += [(basin, u) for u in unread]
        typer.echo(f"{basin}: {len(stations)} control points with public flows; not compared:")
        for u in unread:
            typer.echo(f"  - {u}")
    plan.write_stations(all_stations)
    plan.write_excluded(excluded)


@app.command("wfd")
def build_wfd():
    """Status and exemptions of every water body (EEA WISE) and deadlines from the BOE plans."""
    from . import objectives, wfd
    # Read everything before writing anything: a source that is down keeps last month's three files
    # together, instead of new water bodies next to old objectives or a failed run.
    try:
        http = sources.session()
        bodies = wfd.build_bodies(wfd.sql(wfd.SURFACE_SQL, http), wfd.sql(wfd.GROUND_SQL, http),
                                  wfd.fetch_places(http))
        exemptions = wfd.fetch_exemptions(http)
        found = []
        for block, read in objectives.READERS.items():
            found += read(plan.fetch_block(block), block)
        rows, unmatched = objectives.rows(found, {b["code"] for b in bodies})
    except Exception as e:
        typer.echo(f"wfd: {type(e).__name__} {e}; kept the previous water bodies, exemptions and objectives",
                   err=True)
        return
    wfd.write_csv("water_bodies.csv", wfd.WB_FIELDS, bodies)
    wfd.write_csv("exemptions.csv", wfd.EXEMPTION_FIELDS, exemptions)
    wfd.write_csv("objectives.csv", objectives.OBJ_FIELDS, rows)
    typer.echo(f"{len(bodies)} water bodies, {len(exemptions)} exemption rows; "
               f"{sum(not b['lat'] for b in bodies)} without a point")
    typer.echo(f"{len(rows)} plan objectives from the BOE; {len(unmatched)} plan codes match no reported body:")
    for u in unmatched:
        typer.echo(f"  - {u}")


@app.command()
def fetch(days: int = REFRESH_DAYS, until: str = "", station: str = "", pause: float = 0.5):
    """Fetch the daily means of the last `days` complete days (yesterday backwards)."""
    last = date.fromisoformat(until) if until else date.today() - timedelta(days=1)
    span = [last - timedelta(days=i) for i in range(days)][::-1]
    for s in store.load_stations():
        if station and s["station_id"] != station:
            continue
        got = []
        if ranged := RANGE_READERS.get(s["source"]):
            chunks = [span[i:i + RANGE_CHUNK_DAYS] for i in range(0, len(span), RANGE_CHUNK_DAYS)]
            for c in chunks:
                try:
                    got += ranged(s["source_id"], c[0], c[-1])
                except Exception as e:   # one bad gauge must not stop the run
                    typer.echo(f"{s['station_id']} {c[0]}..{c[-1]}: {type(e).__name__} {e}", err=True)
                time.sleep(pause)
        else:
            for d in span:
                try:
                    got.append(READERS[s["source"]](s["source_id"], d))
                except Exception as e:
                    typer.echo(f"{s['station_id']} {d}: {type(e).__name__} {e}", err=True)
                time.sleep(pause)
        store.save_flows(s["station_id"], got)
        typer.echo(f"{s['station_id']}: {sum(g.mean is not None for g in got)}/{len(span)} days")


@app.command()
def context():
    """Rebuild data/context.csv: river pressures and aquifer status (EEA) and level trends (CHJ)."""
    from .context import build
    try:
        typer.echo(f"{build(typer.echo)} rows")
    except Exception as e:   # the file is only written once every source answered
        typer.echo(f"context: {type(e).__name__} {e}; kept the previous context", err=True)


@app.command()
def page():
    """Render docs/index.html, docs/2027.html (with masas-2027.json), signals.json and evaluated.json."""
    from datetime import datetime
    from zoneinfo import ZoneInfo

    from . import countdown, evaluated, signals, web
    web.render()
    countdown.render()
    # Both files from the same rows, so evaluated.json can never disagree with the signals.
    rows, start = web.build_rows(datetime.now(ZoneInfo("Europe/Madrid")).date())
    signals.write(rows)
    evaluated.write(rows, start)


if __name__ == "__main__":
    app()
