"""Turn 5-minute thermostat rows into the numbers that matter for tuning.

Notes on what 5-minute export data can and can't tell you:
  * Runtime columns are seconds-of-run inside each 5-min interval. A "cycle" here is a run of
    consecutive intervals with runtime > 0. Two short cycles inside the same interval can't be
    separated, so cycle counts are a slight undercount when short cycling is severe.
  * Outdoor temp prefers ecobee's own value (what the thermostat used for lockouts) and falls
    back to Open-Meteo hourly when ecobee's is missing.
"""
from __future__ import annotations

import statistics
from collections import defaultdict
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from . import config, db

HEAT_SETTINGS = {"heat", "auto", "auxHeatOnly"}
COOL_SETTINGS = {"cool", "auto"}
INTERVAL = 300


# ---------------------------------------------------------------- loading
def ecobee_outdoor_trusted_from() -> tuple[int, str]:
    """(epoch, local string) from which ecobee's outdoor temp is for the right location."""
    local = db.get_config("ecobee_outdoor_trusted_from") or config.ECOBEE_OUTDOOR_TRUSTED_FROM
    dt = datetime.strptime(local, "%Y-%m-%d %H:%M").replace(tzinfo=ZoneInfo(config.HOME_TZ))
    return int(dt.timestamp()), local


def load(start: str | None = None, end: str | None = None) -> list[dict]:
    q = "SELECT * FROM readings"
    args: list = []
    if start and end:
        q += " WHERE local_date BETWEEN ? AND ?"
        args = [start, end]
    elif start:
        q += " WHERE local_date >= ?"
        args = [start]
    elif end:
        q += " WHERE local_date <= ?"
        args = [end]
    q += " ORDER BY ts"
    with db.session() as conn:
        rows = [dict(r) for r in conn.execute(q, args)]
        if not rows:
            return rows
        wx = {
            r["ts"]: r
            for r in conn.execute(
                "SELECT ts, temp_f, rh, wind_mph, solar_wm2 FROM weather WHERE ts BETWEEN ? AND ?",
                (rows[0]["ts"] - 3600, rows[-1]["ts"] + 3600),
            )
        }
    trusted_ts, _ = ecobee_outdoor_trusted_from()
    for r in rows:
        w = wx.get(r["ts"] - r["ts"] % 3600)
        r["wx_temp"] = w["temp_f"] if w else None
        r["wx_rh"] = w["rh"] if w else None
        r["wx_wind"] = w["wind_mph"] if w else None
        r["wx_solar"] = w["solar_wm2"] if w else None
        # ecobee's own reading once its location was right (it's what the thermostat acts on);
        # before that it was another city's weather, so use actual local weather instead
        r["ecobee_out_ok"] = r["ts"] >= trusted_ts
        if r["ecobee_out_ok"] and r["outdoor_temp"] is not None:
            r["out"] = r["outdoor_temp"]
        else:
            r["out"] = r["wx_temp"]
        r["heat_s"] = (r["heat1_s"] or 0) + (r["heat2_s"] or 0)
        r["cool_s"] = (r["cool1_s"] or 0) + (r["cool2_s"] or 0)
        r["aux_s"] = (r["aux1_s"] or 0) + (r["aux2_s"] or 0)
        r["heat_capable"] = r["system_setting"] in HEAT_SETTINGS
        r["cool_capable"] = r["system_setting"] in COOL_SETTINGS
    return rows


def _mean(xs):
    xs = [x for x in xs if x is not None]
    return round(statistics.fmean(xs), 2) if xs else None


def _pct(n, d):
    return round(100.0 * n / d, 1) if d else None


def _quantile(xs, q):
    xs = sorted(xs)
    if not xs:
        return None
    i = (len(xs) - 1) * q
    lo, hi = int(i), min(int(i) + 1, len(xs) - 1)
    return round(xs[lo] + (xs[hi] - xs[lo]) * (i - lo), 1)


# ---------------------------------------------------------------- time series for charts
def timeseries(start=None, end=None) -> dict:
    rows = load(start, end)
    if not rows:
        return {"bucket": None, "points": []}
    span_days = (rows[-1]["ts"] - rows[0]["ts"]) / 86400
    bucket = 300 if span_days <= 21 else 3600
    groups: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        groups[r["ts"] - r["ts"] % bucket].append(r)
    pts = []
    for t, g in sorted(groups.items()):
        heat_on = [r for r in g if r["heat_capable"]]
        cool_on = [r for r in g if r["cool_capable"]]
        pts.append({
            "t": t * 1000,
            "temp": _mean(r["temp"] for r in g),
            "heat_set": _mean(r["heat_set"] for r in heat_on) if heat_on else None,
            "cool_set": _mean(r["cool_set"] for r in cool_on) if cool_on else None,
            "out": _mean(r["outdoor_temp"] for r in g),
            "wx": _mean(r["wx_temp"] for r in g),
            "rh": _mean(r["rh"] for r in g),
            "wx_rh": _mean(r["wx_rh"] for r in g),
            # minutes of runtime in the bucket
            "heat": round(sum(r["heat_s"] for r in g) / 60, 1),
            "cool": round(sum(r["cool_s"] for r in g) / 60, 1),
            "aux": round(sum(r["aux_s"] for r in g) / 60, 1),
            "fan": round(sum((r["fan_s"] or 0) for r in g) / 60, 1),
            "mode": g[-1]["system_setting"],
            "program": g[-1]["program_mode"],
            "event": g[-1]["calendar_event"],
        })
    trusted_ts, trusted_local = ecobee_outdoor_trusted_from()
    return {"bucket": bucket, "points": pts,
            "ecobee_outdoor_trusted_from": {"t": trusted_ts * 1000, "local": trusted_local}}


# ---------------------------------------------------------------- cycles
def cycles(rows: list[dict], key: str) -> list[dict]:
    out, cur = [], None
    prev_ts = None
    for r in rows:
        on = r[key] > 0
        contiguous = prev_ts is not None and r["ts"] - prev_ts <= INTERVAL
        if on and cur and contiguous:
            cur["sec"] += r[key]
            cur["end"] = r["ts"] + INTERVAL
            cur["outs"].append(r["out"])
        else:
            if cur:
                out.append(cur)
                cur = None
            if on:
                cur = {"start": r["ts"], "end": r["ts"] + INTERVAL, "sec": r[key], "outs": [r["out"]]}
        prev_ts = r["ts"]
    if cur:
        out.append(cur)
    for c in out:
        c["minutes"] = round(c.pop("sec") / 60, 1)
        c["out"] = _mean(c.pop("outs"))
    return out


# ---------------------------------------------------------------- daily rollup
def daily(start=None, end=None, rows=None) -> list[dict]:
    rows = rows if rows is not None else load(start, end)
    by_day: dict[str, list[dict]] = defaultdict(list)
    for r in rows:
        by_day[r["local_date"]].append(r)
    out = []
    for d, g in sorted(by_day.items()):
        heat_rows = [r for r in g if r["heat_capable"]]
        cool_rows = [r for r in g if r["cool_capable"]]
        out_mean = _mean(r["out"] for r in g)
        heat_s = sum(r["heat_s"] for r in g)
        cool_s = sum(r["cool_s"] for r in g)
        out.append({
            "date": d,
            "rows": len(g),
            "heat_h": round(heat_s / 3600, 2),
            "cool_h": round(cool_s / 3600, 2),
            "aux_h": round(sum(r["aux_s"] for r in g) / 3600, 2),
            "fan_h": round(sum((r["fan_s"] or 0) for r in g) / 3600, 2),
            "heat_duty": _pct(heat_s, len(heat_rows) * INTERVAL) if heat_rows else None,
            "cool_duty": _pct(cool_s, len(cool_rows) * INTERVAL) if cool_rows else None,
            "heat_capable_pct": _pct(len(heat_rows), len(g)),
            "cool_capable_pct": _pct(len(cool_rows), len(g)),
            "out_mean": out_mean,
            "out_min": min((r["out"] for r in g if r["out"] is not None), default=None),
            "out_max": max((r["out"] for r in g if r["out"] is not None), default=None),
            "in_mean": _mean(r["temp"] for r in g),
            "heat_set": _mean(r["heat_set"] for r in heat_rows),
            "cool_set": _mean(r["cool_set"] for r in cool_rows),
            "rh_mean": _mean(r["rh"] for r in g),
            "rh_min": min((r["rh"] for r in g if r["rh"] is not None), default=None),
            "hdd": round(max(0.0, 65 - out_mean), 1) if out_mean is not None else None,
            "cdd": round(max(0.0, out_mean - 65), 1) if out_mean is not None else None,
            "heat_cycles": len(cycles(g, "heat_s")),
            "cool_cycles": len(cycles(g, "cool_s")),
            "hold_pct": _pct(sum(1 for r in g if (r["calendar_event"] or "").startswith("hold")), len(g)),
        })
    return out


# ---------------------------------------------------------------- deeper performance analysis
def _fit(xs, ys):
    n = len(xs)
    if n < 3:
        return None
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    sxx = sum((x - mx) ** 2 for x in xs)
    if sxx == 0:
        return None
    a = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / sxx
    b = my - a * mx
    ss_tot = sum((y - my) ** 2 for y in ys)
    ss_res = sum((y - (a * x + b)) ** 2 for x, y in zip(xs, ys))
    return {"slope": a, "intercept": b, "r2": (1 - ss_res / ss_tot) if ss_tot else None, "n": n}


def _hourly(rows):
    by_hour: dict[int, list[dict]] = defaultdict(list)
    for r in rows:
        by_hour[r["ts"] - r["ts"] % 3600].append(r)
    return by_hour


def _duty_by_outdoor(rows, mode: str, bin_f: int = 5):
    """Hourly duty cycle binned by outdoor temp: how hard the equipment works as it gets colder."""
    run_key, cap_key = ("heat_s", "heat_capable") if mode == "heat" else ("cool_s", "cool_capable")
    bins: dict[int, list[float]] = defaultdict(list)
    aux_bins: dict[int, list[float]] = defaultdict(list)
    for _, g in _hourly(rows).items():
        if len(g) < 10 or not all(r[cap_key] for r in g):
            continue
        o = _mean(r["out"] for r in g)
        if o is None:
            continue
        b = int((o // bin_f) * bin_f)
        bins[b].append(sum(r[run_key] for r in g) / (len(g) * INTERVAL))
        if mode == "heat":
            aux_bins[b].append(sum(r["aux_s"] for r in g) / (len(g) * INTERVAL))
    return [
        {"out_lo": b, "out_hi": b + bin_f, "hours": len(v), "duty_pct": round(100 * statistics.fmean(v), 1),
         "p90_pct": round(100 * (_quantile(v, 0.9) or 0), 1),
         "aux_pct": round(100 * statistics.fmean(aux_bins[b]), 1) if aux_bins.get(b) else 0.0}
        for b, v in sorted(bins.items())
    ]


def _capacity_model(days: list[dict]):
    """Daily heat duty vs (setpoint - outdoor). Extrapolates where the heat pump would hit 100%."""
    pts = [d for d in days
           if d["heat_capable_pct"] and d["heat_capable_pct"] >= 90 and d["rows"] >= 270
           and d["heat_duty"] is not None and d["heat_set"] is not None and d["out_mean"] is not None
           and d["aux_h"] == 0 and d["heat_duty"] > 0]
    if len(pts) < 5:
        return {"ok": False, "reason": f"Need ≥5 full heating days without aux; have {len(pts)}.", "points": len(pts)}
    xs = [d["heat_set"] - d["out_mean"] for d in pts]
    ys = [d["heat_duty"] / 100 for d in pts]
    fit = _fit(xs, ys)
    if not fit or fit["slope"] <= 0:
        return {"ok": False, "reason": "Runtime doesn't yet rise with colder weather in this data.", "points": len(pts)}
    sp = statistics.fmean(d["heat_set"] for d in pts)
    dt100 = (1 - fit["intercept"]) / fit["slope"]
    dt0 = -fit["intercept"] / fit["slope"]
    coldest = min(d["out_mean"] for d in pts)
    t100 = sp - dt100
    # Only trust the extrapolation when the fit is decent and we're not reaching absurdly far
    # past the coldest weather actually observed.
    reliable = (fit["r2"] or 0) >= 0.5 and (coldest - t100) <= 30
    why = None
    if not reliable:
        why = (f"Fit is weak (R² {fit['r2']:.2f})" if (fit["r2"] or 0) < 0.5 else
               f"Would extrapolate {coldest - t100:.0f}°F past the coldest day seen ({coldest:.0f}°F)")
        why += "; needs more cold-weather days before this number means anything."
    return {
        "ok": True,
        "reliable": reliable,
        "unreliable_reason": why,
        "points": len(pts),
        "r2": round(fit["r2"], 2) if fit["r2"] is not None else None,
        "slope_pct_per_f": round(100 * fit["slope"], 2),
        "intercept": fit["intercept"],
        "setpoint": round(sp, 1),
        "outdoor_at_100pct": round(sp - dt100, 1),     # heat pump alone just barely keeps up here
        "outdoor_at_0pct": round(sp - dt0, 1),         # house needs no heat above here (balance point)
        "coldest_day_seen": coldest,
        "scatter": [{"date": d["date"], "dt": round(d["heat_set"] - d["out_mean"], 1),
                     "out": d["out_mean"], "duty": d["heat_duty"]} for d in pts],
    }


def _control(rows, mode: str):
    """Distribution of indoor temp relative to the active setpoint (excluding recoveries)."""
    def in_auto_band(r, want):  # in Auto, attribute each interval to the nearer setpoint
        if r["system_setting"] != "auto" or r["heat_set"] is None or r["cool_set"] is None:
            return True
        mid = (r["heat_set"] + r["cool_set"]) / 2
        return r["temp"] < mid if want == "heat" else r["temp"] >= mid

    if mode == "heat":
        sel = [r for r in rows if r["heat_capable"] and r["heat_set"] is not None and r["temp"] is not None
               and in_auto_band(r, "heat")]
        dev = [r["temp"] - r["heat_set"] for r in sel]
    else:
        sel = [r for r in rows if r["cool_capable"] and r["cool_set"] is not None and r["temp"] is not None
               and in_auto_band(r, "cool")]
        dev = [r["temp"] - r["cool_set"] for r in sel]
    # only hours when the equipment actually ran: otherwise a mild day "floating" above the heat
    # setpoint (sun, cooking) would read as overshoot
    run_key = "heat_s" if mode == "heat" else "cool_s"
    active = {r["ts"] - r["ts"] % 3600 for r in rows if r[run_key] > 0}
    keep = [(d, r) for d, r in zip(dev, sel) if r["ts"] - r["ts"] % 3600 in active]
    dev, sel = [d for d, _ in keep], [r for _, r in keep]
    # drop intervals in the 2h after a setpoint jump (recovery), they aren't steady-state control
    recov = set()
    key = "heat_set" if mode == "heat" else "cool_set"
    for a, b in zip(rows, rows[1:]):
        if a[key] is not None and b[key] is not None and abs(b[key] - a[key]) >= 1:
            recov.update(range(b["ts"], b["ts"] + 7200, INTERVAL))
    dev = [d for d, r in zip(dev, sel) if r["ts"] not in recov]
    if not dev:
        return None
    hist = defaultdict(int)
    for d in dev:
        hist[round(max(-5, min(5, d)) * 2) / 2] += 1
    n = len(dev)
    if mode == "heat":
        below1 = sum(1 for d in dev if d <= -1.0)
        below2 = sum(1 for d in dev if d <= -2.0)
        over1 = sum(1 for d in dev if d >= 1.0)
        return {"n": n, "mean": round(statistics.fmean(dev), 2), "p05": _quantile(dev, .05), "p95": _quantile(dev, .95),
                "pct_cold_1": _pct(below1, n), "pct_cold_2": _pct(below2, n), "pct_over_1": _pct(over1, n),
                "hist": sorted(hist.items())}
    above1 = sum(1 for d in dev if d >= 1.0)
    above2 = sum(1 for d in dev if d >= 2.0)
    under1 = sum(1 for d in dev if d <= -1.0)
    return {"n": n, "mean": round(statistics.fmean(dev), 2), "p05": _quantile(dev, .05), "p95": _quantile(dev, .95),
            "pct_warm_1": _pct(above1, n), "pct_warm_2": _pct(above2, n), "pct_under_1": _pct(under1, n),
            "hist": sorted(hist.items())}


def _cycle_swing(rows, cs, mode: str):
    """Per steady-state cycle: how far temp drifted from setpoint before the cycle started
    (should be ~ the differential) and how far it overshot afterwards (min-on-time/dissipation)."""
    if not cs:
        return None
    idx = {r["ts"]: i for i, r in enumerate(rows)}
    set_key = "heat_set" if mode == "heat" else "cool_set"
    sign = 1 if mode == "heat" else -1
    droops, overs = [], []
    for c in cs:
        i = idx.get(c["start"])
        if i is None or i == 0:
            continue
        window = [r for r in rows[max(0, i - 1): i + 1 + int((c["end"] - c["start"] + 1800) / INTERVAL)]]
        sets = {r[set_key] for r in window if r[set_key] is not None}
        if len(sets) != 1:
            continue  # setpoint moved during the cycle: a recovery/schedule change, not steady state
        sp = sets.pop()
        before = rows[i - 1]["temp"]
        peak = [r["temp"] for r in window if r["temp"] is not None]
        if before is None or not peak:
            continue
        droops.append(round(sign * (sp - before), 1))           # positive = how far it fell behind
        overs.append(round(sign * ((max(peak) if mode == "heat" else min(peak)) - sp), 1))
    if not droops:
        return None
    return {"cycles": len(droops),
            "start_lag_median": _quantile(droops, .5), "start_lag_p90": _quantile(droops, .9),
            "overshoot_median": _quantile(overs, .5), "overshoot_p90": _quantile(overs, .9),
            "swing_median": _quantile([a + b for a, b in zip(droops, overs)], .5)}


def _recoveries(rows):
    """Heat setpoint step-ups (e.g. Sleep -> Home): how long until indoor temp catches up."""
    tz = ZoneInfo(config.HOME_TZ)
    events = []
    i = 1
    while i < len(rows):
        a, b = rows[i - 1], rows[i]
        if (b["heat_capable"] and a["heat_set"] is not None and b["heat_set"] is not None
                and b["heat_set"] - a["heat_set"] >= 1 and b["temp"] is not None and b["temp"] < b["heat_set"] - 0.5):
            target, start_temp = b["heat_set"], b["temp"]
            j, aux_s, heat_s = i, 0, 0
            done = None
            while j < len(rows) and rows[j]["ts"] - b["ts"] <= 6 * 3600:
                r = rows[j]
                if r["heat_set"] is None or r["heat_set"] < target - 0.5:
                    break  # setpoint dropped again: abandoned
                aux_s += r["aux_s"]
                heat_s += r["heat_s"]
                if r["temp"] is not None and r["temp"] >= target - 0.5:
                    done = r["ts"]
                    break
                j += 1
            if done:
                mins = (done - b["ts"]) / 60
                events.append({
                    "start": datetime.fromtimestamp(b["ts"], tz).strftime("%Y-%m-%d %H:%M"),
                    "from_set": a["heat_set"], "to_set": target, "start_temp": start_temp,
                    "rise_f": round(target - start_temp, 1), "minutes": round(mins),
                    "rate_f_per_h": round((target - 0.5 - start_temp) / (mins / 60), 2) if mins else None,
                    "out": b["out"], "aux_min": round(aux_s / 60), "heat_min": round(heat_s / 60),
                    "program": b["program_mode"], "event": b["calendar_event"],
                })
            i = max(j, i + 1)
        else:
            i += 1
    return events


def performance(start=None, end=None) -> dict:
    rows = load(start, end)
    if not rows:
        return {"empty": True}
    days = daily(rows=rows)
    heat_cycles = cycles(rows, "heat_s")
    cool_cycles = cycles(rows, "cool_s")
    aux_cycles = cycles(rows, "aux_s")

    def cyc_stats(cs, rows_capable):
        if not cs:
            return None
        mins = [c["minutes"] for c in cs]
        hours_capable = rows_capable * INTERVAL / 3600
        lens = defaultdict(int)
        for m in mins:
            lens[min(60, int(m // 5) * 5)] += 1
        return {"count": len(cs), "median_min": _quantile(mins, .5), "p10_min": _quantile(mins, .1),
                "p90_min": _quantile(mins, .9), "mean_min": round(statistics.fmean(mins), 1),
                "short_lt10": sum(1 for m in mins if m < 10),
                "per_active_hour": round(len(cs) / hours_capable, 2) if hours_capable else None,
                "length_hist": sorted(lens.items())}

    heat_capable_rows = sum(1 for r in rows if r["heat_capable"])
    cool_capable_rows = sum(1 for r in rows if r["cool_capable"])
    # cycles per hour while actually loaded (hours with any runtime)
    busy_heat = {r["ts"] - r["ts"] % 3600 for r in rows if r["heat_s"] > 0}
    hours_by_cph = defaultdict(int)
    for c in heat_cycles:
        hours_by_cph[c["start"] - c["start"] % 3600] += 1
    max_cph = max(hours_by_cph.values(), default=0)

    progs = defaultdict(lambda: {"rows": 0, "heat": [], "cool": [], "temp": []})
    for r in rows:
        p = progs[r["program_mode"] or "?"]
        p["rows"] += 1
        if r["heat_capable"]:
            p["heat"].append(r["heat_set"])
        if r["cool_capable"]:
            p["cool"].append(r["cool_set"])
        p["temp"].append(r["temp"])

    # ecobee's outdoor temp drives its lockouts; compare it with independent local weather
    eco_h: dict[int, list[float]] = defaultdict(list)
    wx_h: dict[int, float] = {}
    for r in rows:
        if r["ecobee_out_ok"] and r["outdoor_temp"] is not None and r["wx_temp"] is not None:
            h = r["ts"] - r["ts"] % 3600
            eco_h[h].append(r["outdoor_temp"])
            wx_h[h] = r["wx_temp"]
    diffs = [statistics.fmean(v) - wx_h[h] for h, v in eco_h.items()]
    trusted_ts, trusted_local = ecobee_outdoor_trusted_from()
    outdoor_agreement = {
        "trusted_from": trusted_local,
        "rows_before_fix": sum(1 for r in rows if not r["ecobee_out_ok"]),
        "hours": len(diffs),
        "mean_diff": round(statistics.fmean(diffs), 1) if diffs else None,
        "mean_abs_diff": round(statistics.fmean(abs(d) for d in diffs), 1) if diffs else None,
        "pct_hours_off_by_10": _pct(sum(1 for d in diffs if abs(d) >= 10), len(diffs)),
    }

    rh = [r["rh"] for r in rows if r["rh"] is not None]
    settings_used = defaultdict(int)
    for r in rows:
        settings_used[r["system_setting"] or "?"] += 1

    return {
        "empty": False,
        "range": {"start": rows[0]["local_date"], "end": rows[-1]["local_date"], "rows": len(rows),
                  "days": len(days)},
        "totals": {
            "heat_h": round(sum(r["heat_s"] for r in rows) / 3600, 1),
            "cool_h": round(sum(r["cool_s"] for r in rows) / 3600, 1),
            "aux_h": round(sum(r["aux_s"] for r in rows) / 3600, 1),
            "fan_h": round(sum((r["fan_s"] or 0) for r in rows) / 3600, 1),
            "hdd": round(sum(d["hdd"] or 0 for d in days), 1),
            "cdd": round(sum(d["cdd"] or 0 for d in days), 1),
            "out_min": min((r["out"] for r in rows if r["out"] is not None), default=None),
            "out_max": max((r["out"] for r in rows if r["out"] is not None), default=None),
            "hold_pct": _pct(sum(1 for r in rows if (r["calendar_event"] or "").startswith("hold")), len(rows)),
            "smart_recovery_rows": sum(1 for r in rows if "SmartRecovery" in (r["calendar_event"] or "")),
            "system_setting_pct": {k: _pct(v, len(rows)) for k, v in sorted(settings_used.items(), key=lambda kv: -kv[1])},
        },
        "heat_cycles": cyc_stats(heat_cycles, heat_capable_rows),
        "cool_cycles": cyc_stats(cool_cycles, cool_capable_rows),
        "aux_cycles": cyc_stats(aux_cycles, heat_capable_rows),
        "heat_swing": _cycle_swing(rows, heat_cycles, "heat"),
        "cool_swing": _cycle_swing(rows, cool_cycles, "cool"),
        "max_heat_cycles_in_an_hour": max_cph,
        "busy_heat_hours": len(busy_heat),
        "heat_duty_by_outdoor": _duty_by_outdoor(rows, "heat"),
        "cool_duty_by_outdoor": _duty_by_outdoor(rows, "cool"),
        "capacity": _capacity_model(days),
        "heat_control": _control(rows, "heat"),
        "cool_control": _control(rows, "cool"),
        "recoveries": _recoveries(rows),
        "aux_events": [
            {"start": datetime.fromtimestamp(c["start"], ZoneInfo(config.HOME_TZ)).strftime("%Y-%m-%d %H:%M"),
             "minutes": c["minutes"], "out": c["out"]} for c in aux_cycles
        ],
        "programs": [
            {"program": k, "pct_time": _pct(v["rows"], len(rows)), "heat_set": _mean(v["heat"]),
             "cool_set": _mean(v["cool"]), "in_mean": _mean(v["temp"])}
            for k, v in sorted(progs.items(), key=lambda kv: -kv[1]["rows"])
        ],
        "outdoor_agreement": outdoor_agreement,
        "humidity": {
            "mean": _mean(rh), "min": min(rh, default=None), "max": max(rh, default=None),
            "pct_below_30": _pct(sum(1 for x in rh if x < 30), len(rh)),
            "pct_above_55": _pct(sum(1 for x in rh if x > 55), len(rh)),
            "pct_above_60": _pct(sum(1 for x in rh if x > 60), len(rh)),
        },
        "daily": days,
    }


def kpis(start, end) -> dict:
    """Compact, weather-normalized metrics for before/after comparisons."""
    p = performance(start, end)
    if p.get("empty"):
        return {"empty": True, "start": start, "end": end}
    t = p["totals"]
    hc, cc, ctl = p["heat_cycles"] or {}, p["cool_cycles"] or {}, p["heat_control"] or {}
    cctl = p["cool_control"] or {}
    return {
        "start": start, "end": end, "days": p["range"]["days"],
        "heat_h": t["heat_h"], "cool_h": t["cool_h"], "aux_h": t["aux_h"],
        "hdd": t["hdd"], "cdd": t["cdd"],
        "heat_min_per_hdd": round(60 * t["heat_h"] / t["hdd"], 1) if t["hdd"] else None,
        "cool_min_per_cdd": round(60 * t["cool_h"] / t["cdd"], 1) if t["cdd"] else None,
        "heat_cycles_per_day": round(hc.get("count", 0) / p["range"]["days"], 1) if hc else 0,
        "heat_median_cycle_min": hc.get("median_min"),
        "cool_median_cycle_min": cc.get("median_min"),
        "heat_pct_cold_1": ctl.get("pct_cold_1"),
        "heat_pct_over_1": ctl.get("pct_over_1"),
        "cool_pct_warm_1": cctl.get("pct_warm_1"),
        "rh_mean": p["humidity"]["mean"],
        "out_mean": _mean(d["out_mean"] for d in p["daily"]),
    }
