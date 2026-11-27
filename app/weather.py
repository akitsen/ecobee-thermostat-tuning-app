"""Hourly local weather from Open-Meteo (free, no API key).

* Historical: archive-api.open-meteo.com (reanalysis; lags real time by a few days)
* Recent:     api.open-meteo.com forecast endpoint with explicit past dates

Rows from the forecast endpoint are marked source='forecast' and get replaced by archive
data once the archive catches up, so the stored history converges on the better source.
"""
from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request
from datetime import date, datetime, timedelta, timezone

from . import config, db

log = logging.getLogger("weather")

ARCHIVE_URL = "https://archive-api.open-meteo.com/v1/archive"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
HOURLY = "temperature_2m,relative_humidity_2m,wind_speed_10m,wind_gusts_10m,shortwave_radiation,precipitation"
ARCHIVE_LAG_DAYS = 6


def _fetch(url: str, start: date, end: date) -> list[tuple]:
    params = {
        "latitude": config.HOME_LAT,
        "longitude": config.HOME_LON,
        "start_date": start.isoformat(),
        "end_date": end.isoformat(),
        "hourly": HOURLY,
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
        "precipitation_unit": "inch",
        "timezone": "GMT",
        "timeformat": "unixtime",
    }
    req = urllib.request.Request(f"{url}?{urllib.parse.urlencode(params)}", headers={"User-Agent": "ecobee-tuner/1.0"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.load(resp)
    h = payload.get("hourly") or {}
    return list(zip(
        h.get("time", []), h.get("temperature_2m", []), h.get("relative_humidity_2m", []),
        h.get("wind_speed_10m", []), h.get("wind_gusts_10m", []), h.get("shortwave_radiation", []),
        h.get("precipitation", []),
    ))


def _store(rows: list[tuple], source: str) -> int:
    now = int(time.time())
    rows = [r for r in rows if r[1] is not None]
    with db.session() as conn:
        if source == "forecast":
            # never let forecast-endpoint data overwrite archive data
            conn.executemany(
                "INSERT INTO weather(ts,temp_f,rh,wind_mph,gust_mph,solar_wm2,precip_in,source,fetched_at)"
                " VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(ts) DO UPDATE SET temp_f=excluded.temp_f, rh=excluded.rh,"
                " wind_mph=excluded.wind_mph, gust_mph=excluded.gust_mph, solar_wm2=excluded.solar_wm2,"
                " precip_in=excluded.precip_in, fetched_at=excluded.fetched_at WHERE weather.source='forecast'",
                [(*r, source, now) for r in rows],
            )
        else:
            conn.executemany(
                "INSERT OR REPLACE INTO weather(ts,temp_f,rh,wind_mph,gust_mph,solar_wm2,precip_in,source,fetched_at)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                [(*r, source, now) for r in rows],
            )
    return len(rows)


def _days_needing_weather() -> list[date]:
    """UTC dates spanned by thermostat data that lack 24 archive-quality hours."""
    with db.session() as conn:
        span = conn.execute("SELECT MIN(ts) a, MAX(ts) b FROM readings").fetchone()
        if not span or span["a"] is None:
            return []
        have = {
            r["d"]: (r["n"], r["fc"])
            for r in conn.execute(
                "SELECT date(ts,'unixepoch') d, COUNT(*) n, SUM(source='forecast') fc FROM weather GROUP BY d"
            )
        }
    today = datetime.now(timezone.utc).date()
    archive_ready = today - timedelta(days=ARCHIVE_LAG_DAYS)
    d = datetime.fromtimestamp(span["a"], timezone.utc).date()
    last = min(datetime.fromtimestamp(span["b"], timezone.utc).date(), today)
    need = []
    while d <= last:
        n, fc = have.get(d.isoformat(), (0, 0))
        if n < 24 or (fc and d <= archive_ready) or d >= today - timedelta(days=1):
            need.append(d)
        d += timedelta(days=1)
    return need


def _ranges(days: list[date]) -> list[tuple[date, date]]:
    out: list[list[date]] = []
    for d in days:
        if out and (d - out[-1][1]).days == 1 and (d - out[-1][0]).days < 90:
            out[-1][1] = d
        else:
            out.append([d, d])
    return [(a, b) for a, b in out]


def sync() -> dict:
    """Fetch whatever hourly weather is missing for the span of thermostat data."""
    if not config.WEATHER_ENABLED:
        return {"enabled": False, "fetched": 0}
    db.init()
    today = datetime.now(timezone.utc).date()
    archive_ready = today - timedelta(days=ARCHIVE_LAG_DAYS)
    need = _days_needing_weather()
    fetched, errors = 0, []
    for start, end in _ranges(need):
        try:
            if start <= archive_ready:
                a_end = min(end, archive_ready)
                fetched += _store(_fetch(ARCHIVE_URL, start, a_end), "archive")
                start = a_end + timedelta(days=1)
            if start <= end:
                fetched += _store(_fetch(FORECAST_URL, start, end), "forecast")
        except Exception as exc:  # network down, API hiccup: keep going, report it
            log.warning("weather fetch %s..%s failed: %s", start, end, exc)
            errors.append(f"{start}..{end}: {exc}")
    return {"enabled": True, "days_checked": len(need), "fetched": fetched, "errors": errors}


def status() -> dict:
    with db.session() as conn:
        r = conn.execute(
            "SELECT COUNT(*) n, MIN(ts) a, MAX(ts) b, SUM(source='forecast') fc, MAX(fetched_at) f FROM weather"
        ).fetchone()
    return {"hours": r["n"], "first_ts": r["a"], "last_ts": r["b"], "forecast_hours": r["fc"] or 0,
            "last_fetched": r["f"], "enabled": config.WEATHER_ENABLED, "location": config.HOME_LABEL,
            "lat": config.HOME_LAT, "lon": config.HOME_LON}
