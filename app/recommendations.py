"""Rule-based tuning advice: each rule looks at measured behaviour, compares it to the recorded
setting, and says keep / consider changing / watch, with the evidence it used.

These are deliberately conservative. Equipment limits (minimum compressor outdoor temp, minimum
off time) come from the heat pump manufacturer, so rules touching them say "check the spec"
rather than inventing a number.
"""
from __future__ import annotations

import statistics

OK, CONSIDER, WATCH, INFO = "ok", "consider", "watch", "info"


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _last_correction_change(history: list[dict]):
    """Most recent snapshot where Temperature Correction differs from the one before it."""
    prev = None
    found = None
    for snap in history or []:
        cur = _num(snap["values"].get("temperature_correction"))
        if prev is not None and cur is not None and cur != prev:
            found = (snap["effective_from"], prev, cur)
        if cur is not None:
            prev = cur
    return found


def build(perf: dict, settings: dict, effective_from: str | None = None,
          history: list[dict] | None = None) -> list[dict]:
    if perf.get("empty"):
        return []
    s = settings or {}
    t = perf["totals"]
    days = perf["range"]["days"]
    out: list[dict] = []

    def add(key, title, status, finding, suggestion=None, evidence=None, confidence="medium"):
        out.append({"setting": key, "title": title, "status": status, "finding": finding,
                    "suggestion": suggestion, "evidence": evidence or {}, "confidence": confidence,
                    "current": s.get(key)})

    # ---- are we even measuring the current settings?
    if effective_from:
        before = sum(1 for d in perf["daily"] if d["date"] < effective_from)
        after = len(perf["daily"]) - before
        was_auto = any(h["effective_from"] < effective_from
                       and str(h["values"].get("configure_staging", "")).lower().startswith("auto")
                       for h in history or [])
        if before and after < 14:
            add(None, "Most of this data predates your current settings", WATCH,
                f"{before} of {len(perf['daily'])} days in range are from before {effective_from}, when the recorded "
                "settings took effect. The findings below describe how the system behaved on the earlier settings; "
                "where they say 'keep', it means 'the old behaviour was fine here'."
                + (" Before then, staging was Automatic, so ecobee chose its own differentials, aux thresholds and "
                   "timings. Treat the earlier data as the baseline your manual settings have to beat, not as a "
                   "measurement of them." if was_auto else ""),
                "After 2–3 more weeks of uploads, use Settings → Compare to measure before vs. after "
                "(runtime per degree-day, cycle length, comfort).",
                {"days_before": before, "days_after": after}, "high")

    corr = _last_correction_change(history)
    if corr:
        day, old, new = corr
        shift = new - old
        # correction is added to the reading: +shift means the sensor had been reading low, so the
        # house was actually warmer than recorded before, and the same setpoint now holds it cooler
        warmer_or_cooler = "cooler" if shift > 0 else "warmer"
        add("temperature_correction", "Indoor readings shift at the temperature-correction change", INFO,
            f"Temperature Correction went from {old:+g}°F to {new:+g}°F on {day}. Indoor temperatures recorded before "
            f"then read {abs(shift):g}°F {'low' if shift > 0 else 'high'} compared with your reference device. From {day} "
            f"on, the same setpoint holds the house about {abs(shift):g}°F {warmer_or_cooler} than it used to.",
            f"Before/after comparisons across {day} mix this effect with any other setting changes: "
            f"{'lower' if shift > 0 else 'higher'} heating runtime per degree-day is expected from the correction alone. "
            f"If the house now feels {warmer_or_cooler} than you like, adjust the comfort-setting temperatures by about "
            f"{abs(shift):g}°F rather than changing the correction back.",
            {"changed_on": day, "from_F": old, "to_F": new}, "high")

    agree = perf.get("outdoor_agreement") or {}
    if agree.get("rows_before_fix"):
        add(None, "Outdoor temps before the ecobee location fix", INFO,
            f"Until {agree['trusted_from']} the thermostat's location was an old address in another state, so its outdoor "
            "reading was another city's weather. For that period the analysis uses actual local weather (Open-Meteo, which "
            "matched the Springfield airport within ~2°F). The thermostat itself made its outdoor-based decisions "
            "(aux and compressor lockouts, automatic staging) from that other city's weather during that time.",
            None, {"ecobee_outdoor_trusted_from": agree["trusted_from"],
                   "readings_before_fix": agree["rows_before_fix"]}, "high")
    if agree.get("hours", 0) >= 48 and (agree.get("mean_abs_diff") or 0) >= 5:
        add("aux_heat_max_outdoor", "Ecobee's outdoor temperature doesn't match local weather", CONSIDER,
            f"Hour by hour, ecobee's outdoor reading differs from Open-Meteo for {agree.get('hours')} h of overlap by "
            f"{agree['mean_abs_diff']}°F on average (off by 10°F+ in {agree['pct_hours_off_by_10']}% of hours), and "
            "no time offset explains it. The thermostat decides the Aux Max Outdoor and Compressor Min Outdoor "
            "lockouts from its own outdoor reading, so if that reading is wrong, the lockouts trigger at the wrong times.",
            "The location was already corrected once (it had been set to an old address). Check the thermostat's "
            "location/ZIP is still 65669 and compare a few readings against the Springfield airport (KSGF).",
            agree, "medium")

    equip = (s.get("equipment") or "").lower()
    strips = "strip" in equip or "electric" in equip

    hc = perf.get("heat_cycles")
    hs = perf.get("heat_swing")
    ctl = perf.get("heat_control")
    cap = perf.get("capacity") or {}
    duty_bins = perf.get("heat_duty_by_outdoor") or []

    # ---- data sufficiency
    cold_hours = sum(b["hours"] for b in duty_bins if b["out_hi"] <= 35)
    if days < 21 or cold_hours < 24:
        add(None, "Data coverage", WATCH,
            f"{days} days loaded; {cold_hours} heating hours below 35°F outdoors. Rules about aux heat and "
            "heat pump capacity need cold-weather data, so treat those as provisional until you've uploaded "
            "a few weeks with freezing nights.",
            evidence={"days": days, "heating_hours_below_35F": cold_hours, "coldest_seen_F": t["out_min"]},
            confidence="high")

    # ---- short cycling / differential / min on time
    if hc and hc["count"] >= 10:
        maxcph = perf.get("max_heat_cycles_in_an_hour", 0)
        diff = _num(s.get("heat_differential"))
        minon = _num(s.get("compressor_min_on_time"))
        ev = {"heat_cycles": hc["count"], "median_cycle_min": hc["median_min"], "p10_cycle_min": hc["p10_min"],
              "cycles_<10min": hc["short_lt10"], "max_cycles_in_one_hour": maxcph}
        if hs:
            ev.update({"median_swing_F": hs["swing_median"], "overshoot_p90_F": hs["overshoot_p90"]})
        if hc["median_min"] is not None and (hc["median_min"] < 10 or maxcph > 3):
            add("heat_differential", "Heat cycling: short cycles", CONSIDER,
                f"Median heat cycle is {hc['median_min']} min with up to {maxcph} cycles in one hour.",
                f"Raise Heat Differential from {diff}°F to {diff + 0.5 if diff is not None else '1.5'}°F so each "
                "cycle runs longer (better efficiency and dehumidification, less compressor wear).", ev, "high")
        else:
            add("heat_differential", "Heat cycling", OK,
                f"No short cycling. Median heat cycle {hc['median_min']} min, at most {maxcph} cycles in any hour"
                + (f", indoor swing about {hs['swing_median']}°F per cycle." if hs else "."),
                "Keep Heat Differential where it is. A larger differential would only lengthen cycles that are "
                "already long, at the cost of comfort.", ev, "high")
        if hs and minon:
            if hs["overshoot_p90"] is not None and hs["overshoot_p90"] >= 1.5:
                add("compressor_min_on_time", "Overshoot after heat cycles", CONSIDER,
                    f"Temperature overshoots setpoint by {hs['overshoot_p90']}°F or more on 10% of cycles; a "
                    f"{minon:.0f}-minute Compressor Min On Time can force the heat pump to keep running past setpoint.",
                    f"Try Compressor Min On Time of {max(5, minon - 5):.0f} min and compare overshoot over the next couple of weeks.",
                    ev, "medium")
            else:
                add("compressor_min_on_time", "Compressor Min On Time", OK,
                    f"Overshoot after heat cycles is small (90th percentile {hs['overshoot_p90']}°F above setpoint). "
                    f"A long minimum on-time ({minon:.0f} min) is the usual cause of overshoot, so this is the number to "
                    "watch once you have data on the current setting.",
                    "Keep it unless overshoot grows past ~1.5°F.", ev, "medium")

    # ---- comfort while heating
    if ctl:
        ev = {"pct_active_time_>=1F_below": ctl["pct_cold_1"], "pct_active_time_>=2F_below": ctl["pct_cold_2"],
              "p05_deviation_F": ctl["p05"]}
        if (ctl["pct_cold_2"] or 0) > 2:
            add("compressor_to_aux_delta", "Falling behind setpoint", WATCH,
                f"While heating, the house sits 2°F+ below setpoint {ctl['pct_cold_2']}% of the time, so the heat "
                "pump alone isn't always keeping up.",
                "Look at which outdoor temperatures this happens at (Performance tab). If it's only in the coldest "
                "hours, that's what aux heat is for; if it's at mild temps, suspect airflow/charge/filter.", ev, "medium")
        else:
            add(None, "Comfort while heating", OK,
                f"While the heat pump is active, the house is ≥1°F below setpoint {ctl['pct_cold_1']}% of the time and "
                f"≥2°F below {ctl['pct_cold_2']}%. The heat pump holds setpoint well.", None, ev, "high")

    # ---- aux heat lockout vs heat pump capacity
    aux_max = _num(s.get("aux_heat_max_outdoor"))
    aux_h = t["aux_h"]
    aux_events = perf.get("aux_events") or []
    aux_warm = [e for e in aux_events if aux_max is not None and e["out"] is not None and e["out"] > aux_max]
    coldest_bin = min(duty_bins, key=lambda b: b["out_lo"]) if duty_bins else None
    ev = {"aux_hours": aux_h, "aux_events": len(aux_events), "coldest_outdoor_F": t["out_min"]}
    if coldest_bin:
        ev["duty_in_coldest_bin"] = f"{coldest_bin['duty_pct']}% avg at {coldest_bin['out_lo']}-{coldest_bin['out_hi']}°F ({coldest_bin['hours']} h)"
    if cap.get("ok") and cap.get("reliable"):
        t100 = cap["outdoor_at_100pct"]
        ev.update({"est_outdoor_temp_at_100pct_runtime": t100, "fit_r2": cap["r2"]})
        if aux_max is not None and t100 < aux_max - 5:
            add("aux_heat_max_outdoor", "Aux Heat Max Outdoor Temp", CONSIDER,
                f"The heat pump is projected to keep up on its own down to about {t100:.0f}°F outdoors, but aux heat "
                f"is allowed up to {aux_max:.0f}°F.",
                f"Consider lowering Aux Heat Max Outdoor Temp toward {round((t100 + 5) / 5) * 5:.0f}°F so expensive "
                "resistance heat is held back until the heat pump really can't keep up. Re-check after the first cold snap.",
                ev, "medium")
        elif aux_max is not None and t100 > aux_max + 3:
            add("aux_heat_max_outdoor", "Aux Heat Max Outdoor Temp", CONSIDER,
                f"The heat pump is projected to run flat out at about {t100:.0f}°F, warmer than the {aux_max:.0f}°F "
                "aux lockout, so there may be a band where it can't keep up and aux isn't allowed to help.",
                f"Consider raising Aux Heat Max Outdoor Temp to about {round(t100 / 5) * 5 + 5:.0f}°F.", ev, "medium")
        else:
            add("aux_heat_max_outdoor", "Aux Heat Max Outdoor Temp", OK,
                f"The aux lockout ({aux_max}°F) lines up with where the heat pump runs out of capacity (~{t100:.0f}°F).",
                None, ev, "medium")
    else:
        reason = cap.get("unreliable_reason") or cap.get("reason") or "Not enough heating data yet."
        add("aux_heat_max_outdoor", "Aux Heat Max Outdoor Temp", WATCH,
            f"Aux heat has run {aux_h} h. The heat pump hasn't been pushed hard enough yet to see where it runs out "
            f"of capacity. {reason}"
            + (" Your aux is electric strips (roughly 2–3× the cost per unit of heat vs. the heat pump in mild "
               "weather), so this is the setting most worth getting right." if strips else ""),
            f"Keep {aux_max:.0f}°F for now. Upload more data after some sub-30°F days and this rule will estimate "
            "the outdoor temperature where the heat pump alone hits 100% runtime." if aux_max is not None else None,
            ev, "low")
    if aux_warm:
        add("aux_heat_max_outdoor", "Aux ran above its lockout", WATCH,
            f"{len(aux_warm)} aux events happened warmer than {aux_max}°F outdoors (per the recorded setting). "
            "Either the setting was different then, or something (e.g. defrost, emergency heat) is calling aux.",
            None, {"events": aux_warm[:10]}, "medium")

    # ---- compressor to aux delta
    delta = _num(s.get("compressor_to_aux_delta"))
    if delta is not None and ctl:
        worst = abs(ctl["p05"]) if ctl["p05"] is not None and ctl["p05"] < 0 else 0
        add("compressor_to_aux_delta", "Compressor to Aux Temperature Delta", OK if aux_h == 0 else INFO,
            f"Aux engages only when the house is {delta:.0f}°F below setpoint; in steady-state heating it rarely "
            f"drops more than {worst:.1f}°F below (5th percentile), so this has not been triggering aux."
            + (" Recoveries (Sleep→Home) are the most likely trigger, so check the Recovery table." if aux_h else ""),
            "Keep it. A wider delta favors the heat pump (cheaper), a narrower one favors comfort.",
            {"p05_below_setpoint_F": ctl["p05"], "aux_hours": aux_h}, "medium")

    # ---- recoveries
    rec = perf.get("recoveries") or []
    if rec:
        rates = [r["rate_f_per_h"] for r in rec if r["rate_f_per_h"]]
        with_aux = sum(1 for r in rec if r["aux_min"] > 0)
        med = statistics.median(rates) if rates else None
        med_rise = statistics.median(r["rise_f"] for r in rec)
        med_min = statistics.median(r["minutes"] for r in rec)
        add("aux_reverse_staging", "Setback recovery", INFO,
            f"{len(rec)} recoveries after a setpoint increase: median {med_rise:.1f}°F to make up in "
            f"{med_min:.0f} min"
            + (f" ({med:.1f}°F/h)" if med else "")
            + (f"; {with_aux} used aux." if with_aux else "; none needed aux."),
            "If you deepen the night setback later, watch whether recoveries start pulling in aux.",
            {"recoveries": len(rec), "median_rate_F_per_h": med, "with_aux": with_aux}, "medium")

    # ---- compressor min outdoor
    cmo = _num(s.get("compressor_min_outdoor"))
    if cmo is not None:
        add("compressor_min_outdoor", "Compressor Min Outdoor Temp", INFO,
            f"Compressor is allowed down to {cmo:.0f}°F (coldest seen in your data: {t['out_min']}°F). "
            "This is a lockout for equipment protection and low-temperature efficiency, not comfort.",
            "Keep it at or above the lowest outdoor operating temperature on your heat pump's spec sheet. "
            "Cold-climate models are built to run well below 0°F; standard models lose much of their capacity "
            "in the single digits, where aux does most of the work anyway.", {"coldest_outdoor_F": t["out_min"]}, "low")

    # ---- auto changeover flip-flop
    flip_days = [d["date"] for d in perf["daily"] if d["heat_h"] > 0.1 and d["cool_h"] > 0.1]
    mind = _num(s.get("heat_cool_min_delta"))
    if flip_days:
        add("heat_cool_min_delta", "Heat and cool on the same day", CONSIDER if len(flip_days) >= 3 else INFO,
            f"{len(flip_days)} days ran both heat and cool, which wastes energy fighting itself.",
            f"Widen the gap between heat and cool setpoints in your comfort settings (min delta is {mind}°F).",
            {"days": flip_days[:15]}, "medium")
    elif mind is not None:
        add("heat_cool_min_delta", "Auto changeover", OK,
            "No day ran both heating and cooling, so the Heat/Cool Min Delta isn't causing heat/cool fights.",
            None, {}, "high")

    # ---- cooling (season-dependent)
    cc, cs = perf.get("cool_cycles"), perf.get("cool_swing")
    if cc and cc["count"] >= 20:
        if cc["median_min"] < 10:
            add("cool_differential", "Cooling short cycles", CONSIDER,
                f"Median cooling cycle {cc['median_min']} min. Short AC cycles remove little humidity.",
                "Raise Cool Differential by 0.5°F.", {"cool_cycles": cc["count"]}, "medium")
        else:
            add("cool_differential", "Cooling cycles", OK,
                f"Median cooling cycle {cc['median_min']} min over {cc['count']} cycles.", None,
                {"cool_cycles": cc["count"], "swing": cs}, "medium")
    else:
        add("cool_differential", "Cooling settings", WATCH,
            f"Only {cc['count'] if cc else 0} cooling cycles in the loaded data, too few to judge Cool Differential, "
            "AC Overcool Max or Cool Dissipation Time. Revisit with summer data.", None, {}, "low")

    # ---- humidity
    h = perf["humidity"]
    hcorr = _num(s.get("humidity_correction"))
    if h["mean"] is not None:
        if (h["pct_below_30"] or 0) > 10:
            add(None, "Dry indoor air", CONSIDER,
                f"Indoor RH is below 30% {h['pct_below_30']}% of the time (min {h['min']}%).",
                "Consider a humidifier, or check for air leakage; very dry air makes 68°F feel colder.",
                h, "medium")
        elif (h["pct_above_60"] or 0) > 10:
            add("ac_overcool_max", "Humid indoor air", CONSIDER,
                f"Indoor RH is above 60% {h['pct_above_60']}% of the time.",
                "Enable/raise AC Overcool Max or longer cooling cycles to dehumidify.", h, "medium")
        else:
            add(None, "Indoor humidity", OK,
                f"Indoor RH averages {h['mean']:.0f}% (range {h['min']:.0f}–{h['max']:.0f}%).", None, h, "high")
    if hcorr:
        add("humidity_correction", "Humidity Correction", INFO,
            f"A {hcorr:+.0f}% correction is applied, so every humidity number here already includes it.",
            "Spot-check against the Govee next to the thermostat at a few different times of day. If they agree, "
            "the correction is right; if the gap changes with humidity level, a fixed offset can't fully fix it.",
            {}, "high")

    # ---- holds / schedule fit
    if (t["hold_pct"] or 0) >= 15:
        add(None, "Schedule vs. holds", CONSIDER,
            f"A hold is active {t['hold_pct']}% of the time, so the schedule doesn't match how the house is used.",
            "Adjust the comfort-setting temperatures or schedule times to what you keep holding to; holds bypass "
            "Smart Recovery and make the data harder to read.", {"hold_pct": t["hold_pct"]}, "medium")

    order = {CONSIDER: 0, WATCH: 1, INFO: 2, OK: 3}
    out.sort(key=lambda r: order[r["status"]])
    return out
