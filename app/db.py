"""SQLite storage. One file in DATA_DIR; WAL mode so reads never block an ingest."""
import sqlite3
import time
from contextlib import contextmanager

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    ts              INTEGER PRIMARY KEY,   -- UTC epoch seconds (start of the 5-min interval)
    local_date      TEXT NOT NULL,         -- as exported, thermostat local time
    local_time      TEXT NOT NULL,
    thermostat_id   TEXT,
    system_setting  TEXT,                  -- heat / cool / auto / off / auxHeatOnly
    system_mode     TEXT,                  -- e.g. compressorHeatStage1On
    calendar_event  TEXT,                  -- hold / auto / (SmartRecovery) ...
    program_mode    TEXT,                  -- comfort setting: Home / Sleep / Away ...
    cool_set        REAL,
    heat_set        REAL,
    temp            REAL,                  -- current (sensor-averaged) indoor temp
    rh              REAL,
    outdoor_temp    REAL,                  -- ecobee's weather feed
    wind_kmh        REAL,
    cool1_s         REAL,
    cool2_s         REAL,
    heat1_s         REAL,
    heat2_s         REAL,
    aux1_s          REAL,
    aux2_s          REAL,
    fan_s           REAL,
    tstat_temp      REAL,                  -- the thermostat's own sensor
    tstat_rh        REAL,
    extra           TEXT,                  -- JSON of any other non-empty columns (remote sensors etc.)
    upload_id       INTEGER,
    updated_at      INTEGER
);
CREATE INDEX IF NOT EXISTS readings_local_date ON readings(local_date);

CREATE TABLE IF NOT EXISTS uploads (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    filename        TEXT,
    sha256          TEXT,
    stored_path     TEXT,
    thermostat_id   TEXT,
    thermostat_name TEXT,
    range_start     TEXT,
    range_end       TEXT,
    data_start      TEXT,
    data_end        TEXT,
    rows_total      INTEGER,
    rows_with_data  INTEGER,
    inserted        INTEGER,
    updated         INTEGER,
    unchanged       INTEGER,
    skipped_empty   INTEGER,
    warnings        TEXT,
    uploaded_at     INTEGER
);

CREATE TABLE IF NOT EXISTS weather (
    ts              INTEGER PRIMARY KEY,   -- UTC epoch, top of hour
    temp_f          REAL,
    rh              REAL,
    wind_mph        REAL,
    gust_mph        REAL,
    solar_wm2       REAL,
    precip_in       REAL,
    source          TEXT,                  -- archive / forecast
    fetched_at      INTEGER
);

CREATE TABLE IF NOT EXISTS app_config (
    key             TEXT PRIMARY KEY,
    value           TEXT
);

CREATE TABLE IF NOT EXISTS recommendation_archives (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    label           TEXT NOT NULL,
    range_start     TEXT,
    range_end       TEXT,
    settings_effective_from TEXT,          -- snapshot the rules were judged against
    payload         TEXT NOT NULL,         -- JSON: recommendations + key metrics + settings
    created_at      INTEGER
);

CREATE TABLE IF NOT EXISTS settings_snapshots (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    effective_from  TEXT NOT NULL,         -- YYYY-MM-DD the settings took effect
    note            TEXT,
    "values"        TEXT NOT NULL,         -- JSON {key: value}
    created_at      INTEGER
);
"""


def connect() -> sqlite3.Connection:
    config.ensure_dirs()
    conn = sqlite3.connect(config.DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def session():
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def init() -> None:
    with session() as conn:
        conn.executescript(SCHEMA)


def backup(reason: str = "manual") -> str:
    """Consistent online copy of the DB (sqlite backup API), pruned to BACKUP_KEEP."""
    config.ensure_dirs()
    if not config.DB_PATH.exists():
        return ""
    stamp = time.strftime("%Y%m%d-%H%M%S")
    dest = config.BACKUP_DIR / f"ecobee-{stamp}-{reason}.db"
    src = connect()
    try:
        dst = sqlite3.connect(dest)
        with dst:
            src.backup(dst)
        dst.close()
    finally:
        src.close()
    backups = sorted(config.BACKUP_DIR.glob("ecobee-*.db"))
    for old in backups[: max(0, len(backups) - config.BACKUP_KEEP)]:
        old.unlink(missing_ok=True)
    return str(dest)


def get_config(key: str, default=None):
    with session() as conn:
        r = conn.execute("SELECT value FROM app_config WHERE key=?", (key,)).fetchone()
    return r["value"] if r else default


def set_config(key: str, value) -> None:
    with session() as conn:
        conn.execute("INSERT INTO app_config(key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                     (key, None if value is None else str(value)))
