"""End-to-end smoke test through the HTTP API (no network: weather disabled)."""
import importlib

import pytest
from fastapi.testclient import TestClient

from tests.test_ingest import day_rows, make_csv


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WEATHER_ENABLED", "0")
    import app.config, app.db, app.ingest, app.weather, app.analysis, app.main
    for m in (app.config, app.db, app.ingest, app.weather, app.analysis, app.main):
        importlib.reload(m)
    with TestClient(app.main.app) as c:
        yield c


def test_upload_then_analyze(client):
    days = []
    for d in range(1, 11):
        # some heat runtime so cycles/recs have something to chew on
        on, off = day_rows(f"2026-01-{d:02d}", heat=300), day_rows(f"2026-01-{d:02d}", heat=0)
        days += [on[i] if i % 6 < 3 else off[i] for i in range(288)]
    files = [("files", ("report-a.csv", make_csv("2026-01-01", "2026-01-10", days), "text/csv")),
             ("files", ("junk.csv", b"hello", "text/csv"))]
    r = client.post("/api/upload", files=files).json()["results"]
    by = {x["filename"]: x for x in r}
    assert by["report-a.csv"]["inserted"] == 2880
    assert "error" in by["junk.csv"]

    assert client.get("/api/status").json()["coverage"]["rows"] == 2880
    ts = client.get("/api/timeseries?start=2026-01-01&end=2026-01-03").json()
    assert ts["bucket"] == 300 and len(ts["points"]) == 864
    perf = client.get("/api/performance").json()
    assert perf["heat_cycles"]["count"] > 0
    recs = client.get("/api/recommendations").json()
    assert recs["recommendations"] and recs["settings"]["configure_staging"] == "Automatically"  # Jan data -> baseline seed
    cmp = client.get("/api/compare?a_start=2026-01-01&a_end=2026-01-05&b_start=2026-01-06&b_end=2026-01-10").json()
    assert cmp["a"]["days"] == 5 and cmp["b"]["days"] == 5

    from app.settings_catalog import SEED_SNAPSHOTS
    seeded = len(SEED_SNAPSHOTS)
    snap = client.post("/api/settings", json={"effective_from": "2026-01-06", "note": "t",
                                              "values": {"heat_differential": 1.5, "temperature_correction": 0}})
    assert snap.status_code == 200
    assert len(client.get("/api/settings").json()["snapshots"]) == seeded + 1

    # compare reports what changed between the periods' settings
    client.post("/api/settings", json={"effective_from": "2026-01-08", "values": {"heat_differential": 1.5,
                                                                                  "temperature_correction": 2}})
    cmp = client.get("/api/compare?a_start=2026-01-06&a_end=2026-01-07&b_start=2026-01-08&b_end=2026-01-10").json()
    keys = {c["key"]: c for c in cmp["setting_changes"]}
    assert keys["temperature_correction"]["before"] == 0 and keys["temperature_correction"]["after"] == 2
    recs = client.get("/api/recommendations").json()["recommendations"]
    assert any(r["setting"] == "temperature_correction" and "cooler" in r["finding"] for r in recs)

    exp = client.get("/api/export.csv")
    assert exp.status_code == 200 and exp.text.count("\n") == 2881
    assert client.get("/").status_code == 200


def test_archive_is_frozen_and_judged_against_settings_of_its_period(client):
    rows = []
    for d in range(1, 6):
        rows += day_rows(f"2026-01-{d:02d}", heat=300)[:144] + day_rows(f"2026-01-{d:02d}", heat=0)[144:]
    client.post("/api/upload", files=[("files", ("r.csv", make_csv("2026-01-01", "2026-01-05", rows), "text/csv"))])
    client.post("/api/settings", json={"effective_from": "2026-01-01", "values": {"configure_staging": "Automatically"}})
    client.post("/api/settings", json={"effective_from": "2026-01-04", "values": {"configure_staging": "Manually",
                                                                                  "heat_differential": 1.0}})
    a = client.post("/api/recommendations/archives", json={"label": "pre", "start": "2026-01-01", "end": "2026-01-03"}).json()
    assert a["range"] == {"start": "2026-01-01", "end": "2026-01-03", "rows": 864, "days": 3}
    got = client.get(f"/api/recommendations/archives/{a['id']}").json()
    assert got["label"] == "pre" and got["settings_effective_from"] == "2026-01-01"
    assert got["settings"]["configure_staging"] == "Automatically"
    assert got["metrics"]["totals"]["heat_h"] > 0 and got["recommendations"]

    # more data later doesn't change the frozen archive
    client.post("/api/upload", files=[("files", ("s.csv", make_csv("2026-01-02", "2026-01-02", day_rows("2026-01-02", temp=75.0)), "text/csv"))])
    again = client.get(f"/api/recommendations/archives/{a['id']}").json()
    assert again["metrics"] == got["metrics"]
    assert [x["id"] for x in client.get("/api/recommendations/archives").json()] == [a["id"]]
    assert client.delete(f"/api/recommendations/archives/{a['id']}").json()["ok"]


def test_outdoor_source_switches_at_location_fix(client):
    client.post("/api/upload", files=[("files", ("r.csv", make_csv("2026-01-01", "2026-01-02",
                day_rows("2026-01-01") + day_rows("2026-01-02")), "text/csv"))])
    from app import analysis, db
    # weather is disabled in tests, so before the fix there is no trusted outdoor temp at all
    assert client.put("/api/config/ecobee-outdoor", json={"local": "2026-01-02 00:00"}).json()["local"] == "2026-01-02 00:00"
    rows = analysis.load("2026-01-01", "2026-01-02")
    before = [r for r in rows if r["local_date"] == "2026-01-01"]
    after = [r for r in rows if r["local_date"] == "2026-01-02"]
    assert all(r["out"] is None and r["outdoor_temp"] == 40 for r in before)   # raw kept, not used
    assert all(r["out"] == 40 for r in after)
    assert client.put("/api/config/ecobee-outdoor", json={"local": "nope"}).status_code == 400
    ts = client.get("/api/timeseries?start=2026-01-01&end=2026-01-02").json()
    assert ts["ecobee_outdoor_trusted_from"]["local"] == "2026-01-02 00:00"
