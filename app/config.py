"""Runtime configuration, all overridable by environment variables (see docker-compose.yml)."""
import os
from pathlib import Path

DATA_DIR = Path(os.environ.get("DATA_DIR", Path(__file__).resolve().parent.parent / "data"))
DB_PATH = DATA_DIR / "ecobee.db"
UPLOAD_DIR = DATA_DIR / "uploads"
BACKUP_DIR = DATA_DIR / "backups"

# Thermostat's local timezone. Ecobee exports timestamps in local wall-clock time.
HOME_TZ = os.environ.get("HOME_TZ", "America/Chicago")

# Highlandville, MO 65669
HOME_LAT = float(os.environ.get("HOME_LAT", "36.9395"))
HOME_LON = float(os.environ.get("HOME_LON", "-93.2827"))
HOME_LABEL = os.environ.get("HOME_LABEL", "Highlandville, MO")

# ecobee's outdoor temp comes from an online forecast for the location set on the thermostat. It was
# set to an old address in another state until this local time; before it, analysis uses Open-Meteo.
# Stored in the DB (app_config) once the app starts; this is only the default for a fresh install.
ECOBEE_OUTDOOR_TRUSTED_FROM = os.environ.get("ECOBEE_OUTDOOR_TRUSTED_FROM", "2026-11-26 22:00")

# Set WEATHER_ENABLED=0 to run fully offline.
WEATHER_ENABLED = os.environ.get("WEATHER_ENABLED", "1") not in ("0", "false", "no")
# How often the background task tops up recent weather (hours).
WEATHER_REFRESH_HOURS = float(os.environ.get("WEATHER_REFRESH_HOURS", "6"))

# Number of timestamped DB backups to keep (one is taken before every upload).
BACKUP_KEEP = int(os.environ.get("BACKUP_KEEP", "20"))


def ensure_dirs() -> None:
    for d in (DATA_DIR, UPLOAD_DIR, BACKUP_DIR):
        d.mkdir(parents=True, exist_ok=True)
