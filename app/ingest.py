"""Parse ecobee "Download Data" CSV exports and merge them into the dataset.

Merge rules (so you can upload overlapping 30-day exports in any order, any number of times):
  * Each 5-minute row is keyed by its UTC timestamp. Local wall-clock times are converted
    with the thermostat's timezone; the repeated hour on DST fall-back day is resolved by
    order of appearance (first = DST, second = standard time).
  * Rows with no data (ecobee pads the export to the end date with blank rows) are skipped,
    so a blank row can never overwrite a real one.
  * A row that already exists is replaced only if the new upload carries different values
    (newest upload wins), and that's reported as "updated" instead of silently changing.
  * The original file is archived under DATA_DIR/uploads and a DB backup is taken first.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from . import config, db

# Export header -> column in `readings`. Anything not listed (non-empty) goes to `extra`.
COLUMN_MAP = {
    "System Setting": "system_setting",
    "System Mode": "system_mode",
    "Calendar Event": "calendar_event",
    "Program Mode": "program_mode",
    "Cool Set Temp (F)": "cool_set",
    "Heat Set Temp (F)": "heat_set",
    "Current Temp (F)": "temp",
    "Current Humidity (%RH)": "rh",
    "Outdoor Temp (F)": "outdoor_temp",
    "Wind Speed (km/h)": "wind_kmh",
    "Cool Stage 1 (sec)": "cool1_s",
    "Cool Stage 2 (sec)": "cool2_s",
    "Heat Stage 1 (sec)": "heat1_s",
    "Heat Stage 2 (sec)": "heat2_s",
    "Aux Heat 1 (sec)": "aux1_s",
    "Aux Heat 2 (sec)": "aux2_s",
    "Fan (sec)": "fan_s",
    "Thermostat Temperature (F)": "tstat_temp",
    "Thermostat Humidity (%RH)": "tstat_rh",
}
TEXT_COLS = {"system_setting", "system_mode", "calendar_event", "program_mode"}
DATA_COLS = list(dict.fromkeys(COLUMN_MAP.values()))
# Columns ecobee fills with sentinel values like -5002 when not applicable.
SENTINELS = {"-5002", "-5000", "-5001"}


class IngestError(ValueError):
    pass


@dataclass
class ParsedFile:
    meta: dict
    rows: list[dict]
    rows_total: int
    skipped_empty: int
    warnings: list[str] = field(default_factory=list)


def _num(v: str):
    v = v.strip()
    if v == "" or v in SENTINELS:
        return None
    try:
        f = float(v)
    except ValueError:
        return None
    return int(f) if f.is_integer() else f


def _to_utc(local_dt: datetime, fold: int, tz: ZoneInfo) -> int:
    aware = local_dt.replace(tzinfo=tz, fold=fold)
    return int(aware.astimezone(timezone.utc).timestamp())


def parse(content: bytes, tz_name: str | None = None) -> ParsedFile:
    tz = ZoneInfo(tz_name or config.HOME_TZ)
    text = content.decode("utf-8-sig", errors="replace")
    lines = text.splitlines()

    meta: dict = {}
    header_idx = None
    for i, line in enumerate(lines[:50]):
        if line.startswith("#"):
            parts = [p.strip() for p in line.split(",")]
            if len(parts) >= 4:
                meta[f"{parts[1]} {parts[2]}".lower()] = parts[3]
        elif line.startswith("Date,Time"):
            header_idx = i
            break
    if header_idx is None:
        raise IngestError("This doesn't look like an ecobee export: no 'Date,Time,...' header row found.")

    reader = csv.reader(io.StringIO("\n".join(lines[header_idx:])))
    header = [h.strip() for h in next(reader)]
    missing = [h for h in ("Date", "Time", "Current Temp (F)", "System Setting") if h not in header]
    if missing:
        raise IngestError(f"Export is missing expected columns: {', '.join(missing)}")

    thermostat_id = meta.get("thermostat identifier")
    rows, warnings = [], []
    seen_local: dict[tuple[str, str], int] = {}
    seen_ts: set[int] = set()
    rows_total = skipped_empty = 0

    for raw in reader:
        if not raw or not raw[0].strip():
            continue
        rows_total += 1
        rec = dict(zip(header, raw))
        date_s, time_s = rec.get("Date", "").strip(), rec.get("Time", "").strip()
        try:
            local_dt = datetime.strptime(f"{date_s} {time_s}", "%Y-%m-%d %H:%M:%S")
        except ValueError:
            warnings.append(f"Unparseable timestamp '{date_s} {time_s}' skipped")
            continue

        # Repeated wall-clock time => second pass through the DST fall-back hour.
        key = (date_s, time_s)
        fold = seen_local.get(key, 0)
        seen_local[key] = fold + 1
        if fold > 1:
            warnings.append(f"{date_s} {time_s} appears more than twice; extra copies skipped")
            continue

        out: dict = {"local_date": date_s, "local_time": time_s, "thermostat_id": thermostat_id}
        extra = {}
        for col, val in rec.items():
            if col in ("Date", "Time") or col == "" or val is None:
                continue
            target = COLUMN_MAP.get(col)
            if target is None:
                v = _num(val)
                if v is not None:
                    extra[col] = v
                elif val.strip() and val.strip() not in SENTINELS:
                    extra[col] = val.strip()
            elif target in TEXT_COLS:
                out[target] = val.strip() or None
            else:
                out[target] = _num(val)
        out["extra"] = json.dumps(extra, sort_keys=True) if extra else None

        if out.get("system_setting") is None and out.get("temp") is None:
            skipped_empty += 1  # ecobee pads exports with blank future/offline rows
            continue

        ts = _to_utc(local_dt, 1 if fold else 0, tz)
        # Spring-forward: a non-existent local time maps onto a real one; don't double count.
        if ts in seen_ts:
            warnings.append(f"{date_s} {time_s} maps to an already-seen instant (DST gap); skipped")
            continue
        seen_ts.add(ts)
        out["ts"] = ts
        rows.append(out)

    if not rows:
        raise IngestError("The file parsed, but it contains no rows with thermostat data.")
    return ParsedFile(meta=meta, rows=rows, rows_total=rows_total, skipped_empty=skipped_empty, warnings=warnings)


def _row_signature(r) -> tuple:
    return tuple(r[c] if not isinstance(r, dict) else r.get(c) for c in DATA_COLS) + (
        r["extra"] if not isinstance(r, dict) else r.get("extra"),
    )


def ingest(content: bytes, filename: str) -> dict:
    """Parse + merge one export. Returns a summary dict (also stored in `uploads`)."""
    db.init()
    sha = hashlib.sha256(content).hexdigest()
    parsed = parse(content)

    with db.session() as conn:
        prev = conn.execute(
            "SELECT id, filename, uploaded_at FROM uploads WHERE sha256=? ORDER BY id DESC LIMIT 1", (sha,)
        ).fetchone()
        known_ids = {r[0] for r in conn.execute("SELECT DISTINCT thermostat_id FROM readings WHERE thermostat_id IS NOT NULL")}
    warnings = list(parsed.warnings)
    if prev:
        warnings.insert(0, f"Identical file was already uploaded as '{prev['filename']}' (upload #{prev['id']}); re-merged anyway, expect no changes.")
    tid = parsed.meta.get("thermostat identifier")
    if tid and known_ids and tid not in known_ids:
        warnings.insert(0, f"Thermostat {tid} differs from existing data ({', '.join(sorted(known_ids))}). Rows are merged by time regardless.")

    backup_path = db.backup("pre-upload")

    config.ensure_dirs()
    stamp = time.strftime("%Y%m%d-%H%M%S")
    safe_name = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in (filename or "upload.csv"))
    stored = config.UPLOAD_DIR / f"{stamp}-{sha[:8]}-{safe_name}"
    stored.write_bytes(content)

    now = int(time.time())
    inserted = updated = unchanged = 0
    cols = ["ts", "local_date", "local_time", "thermostat_id", *DATA_COLS, "extra", "upload_id", "updated_at"]
    placeholders = ",".join("?" for _ in cols)
    quoted = ",".join(cols)

    with db.session() as conn:
        cur = conn.execute(
            "INSERT INTO uploads(filename, sha256, stored_path, thermostat_id, thermostat_name, range_start, range_end, uploaded_at)"
            " VALUES (?,?,?,?,?,?,?,?)",
            (filename, sha, str(stored), tid, parsed.meta.get("thermostat name"),
             parsed.meta.get("start date"), parsed.meta.get("end date"), now),
        )
        upload_id = cur.lastrowid
        existing = {
            r["ts"]: r
            for r in conn.execute(
                f"SELECT ts, {', '.join(DATA_COLS)}, extra FROM readings WHERE ts BETWEEN ? AND ?",
                (parsed.rows[0]["ts"] - 7200, parsed.rows[-1]["ts"] + 7200),
            )
        }
        batch = []
        for r in parsed.rows:
            old = existing.get(r["ts"])
            if old is None:
                inserted += 1
            elif _row_signature(old) == _row_signature(r):
                unchanged += 1
                continue
            else:
                updated += 1
            r = {**r, "upload_id": upload_id, "updated_at": now}
            batch.append(tuple(r.get(c) for c in cols))
        conn.executemany(f"INSERT OR REPLACE INTO readings({quoted}) VALUES ({placeholders})", batch)

        summary = {
            "upload_id": upload_id,
            "filename": filename,
            "thermostat_id": tid,
            "thermostat_name": parsed.meta.get("thermostat name"),
            "range_start": parsed.meta.get("start date"),
            "range_end": parsed.meta.get("end date"),
            "data_start": f"{parsed.rows[0]['local_date']} {parsed.rows[0]['local_time']}",
            "data_end": f"{parsed.rows[-1]['local_date']} {parsed.rows[-1]['local_time']}",
            "rows_total": parsed.rows_total,
            "rows_with_data": len(parsed.rows),
            "inserted": inserted,
            "updated": updated,
            "unchanged": unchanged,
            "skipped_empty": parsed.skipped_empty,
            "warnings": warnings,
            "backup": backup_path,
        }
        conn.execute(
            "UPDATE uploads SET data_start=?, data_end=?, rows_total=?, rows_with_data=?, inserted=?, updated=?,"
            " unchanged=?, skipped_empty=?, warnings=? WHERE id=?",
            (summary["data_start"], summary["data_end"], parsed.rows_total, len(parsed.rows), inserted, updated,
             unchanged, parsed.skipped_empty, json.dumps(warnings), upload_id),
        )
    return summary


def coverage() -> dict:
    """Which local dates have data, and how complete each is (288 five-minute rows = full day)."""
    with db.session() as conn:
        days = conn.execute(
            "SELECT local_date AS date, COUNT(*) AS rows FROM readings GROUP BY local_date ORDER BY local_date"
        ).fetchall()
        tot = conn.execute("SELECT COUNT(*) n, MIN(ts) a, MAX(ts) b FROM readings").fetchone()
    days = [dict(d) for d in days]
    gaps = []
    for prev, cur in zip(days, days[1:]):
        d0 = datetime.strptime(prev["date"], "%Y-%m-%d")
        d1 = datetime.strptime(cur["date"], "%Y-%m-%d")
        if (d1 - d0).days > 1:
            gaps.append({"from": (d0 + timedelta(days=1)).strftime("%Y-%m-%d"),
                         "to": (d1 - timedelta(days=1)).strftime("%Y-%m-%d"),
                         "days": (d1 - d0).days - 1})
    return {
        "rows": tot["n"],
        "first_ts": tot["a"],
        "last_ts": tot["b"],
        "first_date": days[0]["date"] if days else None,
        "last_date": days[-1]["date"] if days else None,
        "days": days,
        "gaps": gaps,
        "partial_days": [d for d in days if d["rows"] < 276],  # <95% of a normal day
    }
