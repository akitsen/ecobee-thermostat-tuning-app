# ecobee-thermostat-tuning-app

Simple app to help me identify ideal tuning and configuration settings.

Upload ecobee "Download Data" CSV exports (30 days at a time), and it stitches them into one
persistent dataset, pulls hourly local weather, and turns it into charts and tuning advice for
the thermostat's installer **Thresholds** settings.

## What it does

- **Upload & merge**: drop any number of exports, in any order, overlapping or not. Rows are
  keyed by UTC timestamp (DST fall-back hour handled), blank padding rows never overwrite real
  data, changed rows are reported as "updated", and re-uploading a file is a no-op. Every upload is
  archived and a DB backup is taken first.
- **Weather**: hourly outdoor temp / humidity / wind / solar for Highlandville, MO from
  [Open-Meteo](https://open-meteo.com) (free, no key). It also checks whether the ecobee's own
  outdoor reading matches.
- **Timeline**: indoor temp, setpoints, outdoor temps, runtime (heat pump / aux / cool / fan) and
  humidity, zoomable and linked.
- **Performance**: runtime vs. outdoor temp, a heat-pump capacity model (where it would hit 100%
  runtime → informs aux lockout), cycle length distribution, setpoint tracking, setback recoveries.
- **Recommendations**: rules that compare measured behaviour with the recorded settings and say
  keep / consider / watch, with the evidence.
- **Settings snapshots**: record thermostat settings with an effective date; **Compare** shows
  before vs. after, normalized per degree-day.

## Run locally

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/uvicorn app.main:app --port 8765
# open http://localhost:8765
```

Data goes to `./data/` (gitignored). Tests: `.venv/bin/pip install pytest httpx && .venv/bin/python -m pytest -q`.

## Run on the OptiPlex (Docker, like the *arr containers)

```bash
git clone git@github.com:akitsen/ecobee-thermostat-tuning-app.git && cd ecobee-thermostat-tuning-app
PUID=$(id -u) PGID=$(id -g) docker compose up -d --build
# open http://<optiplex-ip>:8765
```

Or paste the `ecobee-tuner` service from `docker-compose.yml` into your existing *arr compose file
and point the volume at your appdata folder (e.g. `/opt/appdata/ecobee-tuner:/data`).

Everything persistent is in the `/data` volume:

| path | what |
|---|---|
| `ecobee.db` | the dataset (SQLite, WAL mode) |
| `uploads/` | every original CSV you uploaded |
| `backups/` | DB snapshots taken before each upload (newest 20 kept) |

Rebuilding or restarting the container doesn't touch `/data`. To move machines, copy that folder.
For an offline copy, use **Data → Export all readings** (CSV) or download a backup `.db`.

### Configuration (env vars)

| var | default | |
|---|---|---|
| `HOME_TZ` | `America/Chicago` | thermostat timezone (ecobee exports local time) |
| `HOME_LAT` / `HOME_LON` | `36.9395` / `-93.2827` | weather location |
| `HOME_LABEL` | `Highlandville, MO` | display name |
| `WEATHER_ENABLED` | `1` | `0` to run with no outbound calls |
| `WEATHER_REFRESH_HOURS` | `6` | background weather top-up interval |
| `BACKUP_KEEP` | `20` | pre-upload backups to retain |

## Getting the exports

ecobee web portal → **Home IQ → System Monitor → Download Data**, pick a ≤30-day range, CSV.

## Caveats

- Runtime is reported in 5-minute buckets, so two very short cycles inside one bucket count as one.
- The capacity model and aux-lockout advice need cold-weather days. Until there are several
  sub-30°F days the app says so instead of guessing.
- Equipment limits (compressor minimum outdoor temp, minimum off time) come from the heat pump's
  spec sheet; the app won't invent those numbers.
