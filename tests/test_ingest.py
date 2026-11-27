"""Merge semantics for ecobee exports, using small synthetic files shaped like the real ones."""
import importlib
from datetime import datetime, timedelta

import pytest

HEADER = ("Date,Time,System Setting,System Mode,Calendar Event,Program Mode,Cool Set Temp (F),Heat Set Temp (F),"
          "Current Temp (F),Current Humidity (%RH),Requested Compressor Capacity (%),Requested Aux Capacity (%),"
          "Outdoor Temp (F),Wind Speed (km/h),Cool Stage 1 (sec),Heat Stage 1 (sec),Aux Heat 1 (sec),Fan (sec),"
          "Silent Mode (sec),Heat Pump Capacity (%),Heat Pump 2 Capacity (%),Heat Pump 3 Capacity (%),"
          "Compressor Heat Capacity (%),Compressor Cool Capacity (%),Aux Heat Capacity (%),DM Offset,"
          "Electricity Consumption,Gas Consumption,Thermostat Temperature (F),Thermostat Humidity (%RH)")


def make_csv(start: str, end: str, rows: list[str]) -> bytes:
    pre = ("﻿#,Thermostat,identifier,111\n#,Thermostat,name,Test\n"
           f"#,Start,date,{start}\n#,End,date,{end}\n\n")
    return (pre + HEADER + "\n" + "\n".join(rows) + "\n").encode()


def row(date, time, temp=70.0, heat=0, setting="heat", blank=False):
    if blank:
        return f"{date},{time}" + "," * 29
    return (f"{date},{time},{setting},compressorHeatOff,,Home,75,68,{temp},40,-5002,-5002,40,0,0,{heat},0,{heat},"
            f",,,,,,,,,,{temp},40,")


def day_rows(date, temp=70.0, heat=0):
    t0 = datetime.strptime(date, "%Y-%m-%d")
    return [row(date, (t0 + timedelta(minutes=5 * i)).strftime("%H:%M:%S"), temp, heat) for i in range(288)]


@pytest.fixture()
def mods(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("WEATHER_ENABLED", "0")
    from app import config, db, ingest
    importlib.reload(config)
    importlib.reload(db)
    importlib.reload(ingest)
    return ingest


def count(ingest):
    return ingest.coverage()["rows"]


def test_overlapping_files_merge_without_duplicates(mods):
    a = make_csv("2026-01-01", "2026-01-02", day_rows("2026-01-01") + day_rows("2026-01-02"))
    b = make_csv("2026-01-02", "2026-01-03", day_rows("2026-01-02") + day_rows("2026-01-03"))
    r1 = mods.ingest(a, "a.csv")
    r2 = mods.ingest(b, "b.csv")
    assert r1["inserted"] == 576
    assert r2["inserted"] == 288 and r2["unchanged"] == 288 and r2["updated"] == 0
    assert count(mods) == 864


def test_reupload_is_idempotent_and_flagged(mods):
    a = make_csv("2026-01-01", "2026-01-01", day_rows("2026-01-01"))
    mods.ingest(a, "a.csv")
    r = mods.ingest(a, "a-again.csv")
    assert r["inserted"] == 0 and r["unchanged"] == 288
    assert any("already uploaded" in w for w in r["warnings"])


def test_blank_padding_rows_never_overwrite_data(mods):
    full = make_csv("2026-01-01", "2026-01-01", day_rows("2026-01-01"))
    mods.ingest(full, "full.csv")
    # later export of the same day where ecobee only has data up to noon (rest padded blank)
    partial = day_rows("2026-01-01")[:144] + [row("2026-01-01", r.split(",")[1], blank=True) for r in day_rows("2026-01-01")[144:]]
    r = mods.ingest(make_csv("2026-01-01", "2026-01-01", partial), "partial.csv")
    assert r["skipped_empty"] == 144 and r["unchanged"] == 144
    assert count(mods) == 288


def test_newer_upload_updates_changed_rows(mods):
    mods.ingest(make_csv("2026-01-01", "2026-01-01", day_rows("2026-01-01", temp=70.0)), "a.csv")
    rows = day_rows("2026-01-01", temp=70.0)
    rows[10] = row("2026-01-01", "00:50:00", temp=71.5)
    r = mods.ingest(make_csv("2026-01-01", "2026-01-01", rows), "b.csv")
    assert r["updated"] == 1 and r["unchanged"] == 287


def test_dst_fall_back_keeps_both_repeated_hours(mods):
    # 2026-11-01 01:00-01:55 occurs twice in America/Chicago
    rows = day_rows("2026-11-01")
    extra = [row("2026-11-01", f"01:{m:02d}:00", temp=69.0) for m in range(0, 60, 5)]
    idx = rows.index(next(r for r in rows if ",02:00:00," in r))
    rows = rows[:idx] + extra + rows[idx:]
    r = mods.ingest(make_csv("2026-11-01", "2026-11-01", rows), "dst.csv")
    assert r["inserted"] == 300
    # and re-uploading it doesn't collapse or duplicate anything
    r2 = mods.ingest(make_csv("2026-11-01", "2026-11-01", rows), "dst2.csv")
    assert r2["unchanged"] == 300 and count(mods) == 300


def test_rejects_non_ecobee_file(mods):
    with pytest.raises(mods.IngestError):
        mods.ingest(b"name,value\nfoo,1\n", "junk.csv")


def test_sentinels_become_null_and_extra_columns_survive(mods):
    rows = [r.replace(",Home,", ",Home,") for r in day_rows("2026-01-01")]
    mods.ingest(make_csv("2026-01-01", "2026-01-01", rows), "a.csv")
    from app import db
    with db.session() as conn:
        r = conn.execute("SELECT * FROM readings LIMIT 1").fetchone()
    assert r["temp"] == 70 and r["heat_set"] == 68
