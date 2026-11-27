from __future__ import annotations

import asyncio
import csv
import io
import json
import logging
import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import BackgroundTasks, FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import analysis, config, db, ingest, recommendations, weather
from .settings_catalog import CATALOG_DICTS, SEED_SNAPSHOTS

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("app")
STATIC = Path(__file__).parent / "static"
MAX_UPLOAD_BYTES = 25 * 1024 * 1024


def _seed_settings():
    with db.session() as conn:
        if conn.execute("SELECT COUNT(*) FROM settings_snapshots").fetchone()[0] == 0:
            for snap in SEED_SNAPSHOTS:
                conn.execute(
                    'INSERT INTO settings_snapshots(effective_from, note, "values", created_at) VALUES (?,?,?,?)',
                    (snap["effective_from"], snap["note"], json.dumps(snap["values"]), int(time.time())),
                )


async def _weather_loop():
    while True:
        try:
            res = await asyncio.to_thread(weather.sync)
            log.info("weather sync: %s", res)
        except Exception:
            log.exception("weather sync failed")
        await asyncio.sleep(config.WEATHER_REFRESH_HOURS * 3600)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.init()
    _seed_settings()
    if db.get_config("ecobee_outdoor_trusted_from") is None:
        db.set_config("ecobee_outdoor_trusted_from", config.ECOBEE_OUTDOOR_TRUSTED_FROM)
    task = asyncio.create_task(_weather_loop()) if config.WEATHER_ENABLED else None
    yield
    if task:
        task.cancel()


app = FastAPI(title="Ecobee Tuner", lifespan=lifespan)


@app.get("/api/health")
def health():
    return {"ok": True}


@app.get("/api/status")
def status():
    cov = ingest.coverage()
    cov.pop("days")
    with db.session() as conn:
        n_uploads = conn.execute("SELECT COUNT(*) FROM uploads").fetchone()[0]
    return {"coverage": cov, "weather": weather.status(), "uploads": n_uploads,
            "location": config.HOME_LABEL, "timezone": config.HOME_TZ}


# ------------------------------------------------------------------ data in
@app.post("/api/upload")
async def upload(background: BackgroundTasks, files: list[UploadFile] = File(...)):
    results = []
    # oldest export first, so "newest upload wins" also means "newest export wins"
    blobs = []
    for f in files:
        content = await f.read()
        if len(content) > MAX_UPLOAD_BYTES:
            results.append({"filename": f.filename, "error": "File too large (25 MB max)."})
            continue
        blobs.append((f.filename, content))
    blobs.sort(key=lambda b: b[0] or "")
    for name, content in blobs:
        try:
            results.append(await asyncio.to_thread(ingest.ingest, content, name))
        except ingest.IngestError as e:
            results.append({"filename": name, "error": str(e)})
        except Exception as e:  # keep going with the other files
            log.exception("ingest failed for %s", name)
            results.append({"filename": name, "error": f"Unexpected error: {e}"})
    if any("error" not in r for r in results):
        background.add_task(weather.sync)
    return {"results": results}


@app.get("/api/uploads")
def uploads():
    with db.session() as conn:
        rows = [dict(r) for r in conn.execute("SELECT * FROM uploads ORDER BY id DESC")]
    for r in rows:
        r["warnings"] = json.loads(r["warnings"] or "[]")
    return rows


@app.get("/api/coverage")
def coverage():
    return ingest.coverage()


class TrustedFrom(BaseModel):
    local: str  # "YYYY-MM-DD HH:MM" thermostat local time


@app.get("/api/config/ecobee-outdoor")
def get_trusted():
    ts, local = analysis.ecobee_outdoor_trusted_from()
    return {"local": local, "ts": ts}


@app.put("/api/config/ecobee-outdoor")
def set_trusted(body: TrustedFrom):
    try:
        time.strptime(body.local, "%Y-%m-%d %H:%M")
    except ValueError:
        raise HTTPException(400, "Use YYYY-MM-DD HH:MM")
    db.set_config("ecobee_outdoor_trusted_from", body.local)
    return get_trusted()


@app.post("/api/weather/sync")
def weather_sync():
    return weather.sync()


# ------------------------------------------------------------------ analysis
@app.get("/api/timeseries")
def timeseries(start: str | None = None, end: str | None = None):
    return analysis.timeseries(start, end)


@app.get("/api/daily")
def daily(start: str | None = None, end: str | None = None):
    return analysis.daily(start, end)


@app.get("/api/performance")
def performance(start: str | None = None, end: str | None = None):
    return analysis.performance(start, end)


def _snapshots() -> list[dict]:
    """All snapshots, oldest first (ties broken by insertion order)."""
    with db.session() as conn:
        rows = conn.execute('SELECT * FROM settings_snapshots ORDER BY effective_from, id').fetchall()
    return [{**dict(r), "values": json.loads(r["values"])} for r in rows]


def _settings_as_of(day: str, snaps: list[dict]) -> dict | None:
    """The snapshot in force at the end of `day`."""
    live = [s for s in snaps if s["effective_from"] <= day]
    return live[-1] if live else None


def _recommend(start: str | None, end: str | None) -> tuple[dict, dict]:
    """Recommendations for a date range, judged against the settings in force at the END of
    that range (so an archive of an old period isn't graded against today's settings)."""
    perf = analysis.performance(start, end)
    if perf.get("empty"):
        return perf, {"effective_from": None, "settings": {}, "recommendations": []}
    as_of = perf["range"]["end"]
    snaps = [s for s in _snapshots() if s["effective_from"] <= as_of]
    latest = snaps[-1] if snaps else None
    values, eff = (latest["values"], latest["effective_from"]) if latest else ({}, None)
    return perf, {"effective_from": eff, "settings": values, "range": perf["range"],
                  "recommendations": recommendations.build(perf, values, eff, history=snaps)}


@app.get("/api/recommendations")
def recs(start: str | None = None, end: str | None = None):
    return _recommend(start, end)[1]


class ArchiveReq(BaseModel):
    label: str
    start: str | None = None
    end: str | None = None


def _metrics_summary(perf: dict) -> dict:
    """The headline numbers worth keeping next to archived recommendations."""
    keep = {}
    for k in ("range", "totals", "heat_cycles", "cool_cycles", "heat_swing", "cool_swing", "heat_control",
              "cool_control", "capacity", "humidity", "outdoor_agreement", "programs", "heat_duty_by_outdoor"):
        v = perf.get(k)
        if isinstance(v, dict):
            v = {kk: vv for kk, vv in v.items() if kk not in ("hist", "scatter", "length_hist")}
        keep[k] = v
    keep["recoveries_count"] = len(perf.get("recoveries") or [])
    keep["aux_events_count"] = len(perf.get("aux_events") or [])
    return keep


@app.post("/api/recommendations/archives")
def archive_recs(req: ArchiveReq):
    perf, rec = _recommend(req.start, req.end)
    if perf.get("empty"):
        raise HTTPException(400, "No data in that range.")
    payload = {**rec, "metrics": _metrics_summary(perf)}
    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO recommendation_archives(label, range_start, range_end, settings_effective_from, payload, created_at)"
            " VALUES (?,?,?,?,?,?)",
            (req.label.strip() or "Archive", perf["range"]["start"], perf["range"]["end"], rec["effective_from"],
             json.dumps(payload), int(time.time())))
    return {"id": cur.lastrowid, "range": perf["range"], "count": len(rec["recommendations"])}


@app.get("/api/recommendations/archives")
def list_archives():
    with db.session() as conn:
        rows = conn.execute("SELECT id, label, range_start, range_end, settings_effective_from, created_at"
                            " FROM recommendation_archives ORDER BY id DESC").fetchall()
    return [dict(r) for r in rows]


@app.get("/api/recommendations/archives/{arch_id}")
def get_archive(arch_id: int):
    with db.session() as conn:
        r = conn.execute("SELECT * FROM recommendation_archives WHERE id=?", (arch_id,)).fetchone()
    if not r:
        raise HTTPException(404)
    return {**{k: r[k] for k in r.keys() if k != "payload"}, **json.loads(r["payload"])}


@app.delete("/api/recommendations/archives/{arch_id}")
def delete_archive(arch_id: int):
    with db.session() as conn:
        conn.execute("DELETE FROM recommendation_archives WHERE id=?", (arch_id,))
    return {"ok": True}


@app.get("/api/compare")
def compare(a_start: str, a_end: str, b_start: str, b_end: str):
    snaps = _snapshots()
    sa, sb = _settings_as_of(a_end, snaps), _settings_as_of(b_end, snaps)
    va, vb = (sa or {}).get("values", {}), (sb or {}).get("values", {})
    changes = [{"key": k, "label": next((c["label"] for c in CATALOG_DICTS if c["key"] == k), k),
                "before": va.get(k), "after": vb.get(k)}
               for k in dict.fromkeys([*va, *vb]) if str(va.get(k)) != str(vb.get(k))]
    return {"a": analysis.kpis(a_start, a_end), "b": analysis.kpis(b_start, b_end),
            "settings_before": sa and sa["effective_from"], "settings_after": sb and sb["effective_from"],
            "setting_changes": changes}


# ------------------------------------------------------------------ settings snapshots
class Snapshot(BaseModel):
    effective_from: str
    note: str | None = None
    values: dict


@app.get("/api/settings")
def get_settings():
    with db.session() as conn:
        snaps = [dict(r) for r in conn.execute(
            "SELECT * FROM settings_snapshots ORDER BY effective_from DESC, id DESC")]
    for s in snaps:
        s["values"] = json.loads(s["values"])
    return {"catalog": CATALOG_DICTS, "snapshots": snaps}


@app.post("/api/settings")
def add_settings(snap: Snapshot):
    try:
        time.strptime(snap.effective_from, "%Y-%m-%d")
    except ValueError:
        raise HTTPException(400, "effective_from must be YYYY-MM-DD")
    with db.session() as conn:
        cur = conn.execute(
            'INSERT INTO settings_snapshots(effective_from, note, "values", created_at) VALUES (?,?,?,?)',
            (snap.effective_from, snap.note, json.dumps(snap.values), int(time.time())))
    return {"id": cur.lastrowid}


@app.delete("/api/settings/{snap_id}")
def delete_settings(snap_id: int):
    with db.session() as conn:
        conn.execute("DELETE FROM settings_snapshots WHERE id=?", (snap_id,))
    return {"ok": True}


# ------------------------------------------------------------------ data out / safety
@app.get("/api/export.csv")
def export_csv():
    def gen():
        buf = io.StringIO()
        w = csv.writer(buf)
        with db.session() as conn:
            cur = conn.execute("SELECT * FROM readings ORDER BY ts")
            w.writerow([d[0] for d in cur.description])
            yield buf.getvalue()
            while batch := cur.fetchmany(2000):
                buf.seek(0)
                buf.truncate()
                w.writerows(batch)
                yield buf.getvalue()
    stamp = time.strftime("%Y%m%d")
    return StreamingResponse(gen(), media_type="text/csv",
                             headers={"Content-Disposition": f'attachment; filename="ecobee-all-{stamp}.csv"'})


@app.post("/api/backup")
def make_backup():
    return {"path": db.backup("manual")}


@app.get("/api/backups")
def list_backups():
    return [{"name": p.name, "bytes": p.stat().st_size} for p in sorted(config.BACKUP_DIR.glob("*.db"), reverse=True)]


@app.get("/api/backups/{name}")
def download_backup(name: str):
    p = (config.BACKUP_DIR / name).resolve()
    if p.parent != config.BACKUP_DIR.resolve() or not p.exists():
        raise HTTPException(404)
    return FileResponse(p, filename=name)


app.mount("/", StaticFiles(directory=STATIC, html=True), name="static")
