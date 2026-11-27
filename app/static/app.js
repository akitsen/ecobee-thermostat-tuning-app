/* Ecobee Tuner front end: vanilla JS + ECharts, no build step. */
(() => {
  "use strict";

  // ------------------------------------------------------------ helpers
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const css = (v) => getComputedStyle(document.documentElement).getPropertyValue(v).trim();
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  const fmt = (v, d = 1, unit = "") => (v === null || v === undefined || Number.isNaN(v) ? "–" : `${(+v).toFixed(d)}${unit}`);
  const addDays = (iso, n) => { const d = new Date(iso + "T00:00:00Z"); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); };
  const diffDays = (a, b) => Math.round((new Date(b + "T00:00:00Z") - new Date(a + "T00:00:00Z")) / 86400000);
  const store = {
    get(k, d) { try { const v = localStorage.getItem("ecobee-tuner:" + k); return v === null ? d : JSON.parse(v); } catch { return d; } },
    set(k, v) { try { localStorage.setItem("ecobee-tuner:" + k, JSON.stringify(v)); } catch { /* ignore */ } },
  };

  async function api(path, opts) {
    const r = await fetch(path, opts);
    if (!r.ok) {
      let msg = r.statusText;
      try { msg = (await r.json()).detail || msg; } catch { /* ignore */ }
      throw new Error(msg);
    }
    return r.headers.get("content-type")?.includes("json") ? r.json() : r.text();
  }
  function toast(msg) {
    const t = document.createElement("div");
    t.className = "toast"; t.textContent = msg; document.body.appendChild(t);
    setTimeout(() => t.remove(), 3500);
  }
  const qs = () => {
    const p = new URLSearchParams();
    if (state.start) p.set("start", state.start);
    if (state.end) p.set("end", state.end);
    return p.toString();
  };

  // ------------------------------------------------------------ state
  const state = {
    tab: store.get("tab", "overview"),
    preset: store.get("preset", 30),
    start: null, end: null,
    status: null,
    loaded: {},            // tab -> range key it was rendered for
    charts: {},
  };

  // ------------------------------------------------------------ chart plumbing
  const C = () => ({
    indoor: css("--s-indoor"), heat: css("--s-heat"), outdoor: css("--s-outdoor"),
    cool: css("--s-cool"), aux: css("--s-aux"), fan: css("--s-fan"),
    text: css("--text"), text2: css("--text-2"), grid: css("--grid"), surface: css("--surface"), border: css("--border"),
  });

  function chart(id) {
    const el = document.getElementById(id);
    if (!state.charts[id]) state.charts[id] = echarts.init(el, null, { renderer: "canvas" });
    return state.charts[id];
  }
  function base(extra = {}) {
    const c = C();
    return {
      animation: false,
      textStyle: { color: c.text2, fontFamily: "system-ui, -apple-system, Segoe UI, Roboto, sans-serif" },
      grid: { left: 44, right: 16, top: 36, bottom: 28, containLabel: false },
      legend: { top: 0, left: 0, icon: "roundRect", itemWidth: 12, itemHeight: 4, textStyle: { color: c.text2, fontSize: 12 } },
      tooltip: {
        trigger: "axis", backgroundColor: c.surface, borderColor: c.border, textStyle: { color: c.text, fontSize: 12 },
        axisPointer: { type: "line", lineStyle: { color: c.text2, width: 1 } },
        confine: true,
      },
      ...extra,
    };
  }
  const axisCommon = () => {
    const c = C();
    return {
      axisLine: { lineStyle: { color: c.border } },
      axisTick: { show: false },
      axisLabel: { color: c.text2, fontSize: 11 },
      splitLine: { lineStyle: { color: c.grid } },
    };
  };
  const line = (name, data, color, opts = {}) => ({
    name, type: "line", data, showSymbol: false, symbolSize: 8, connectNulls: false,
    lineStyle: { width: 2, color, ...(opts.lineStyle || {}) }, itemStyle: { color },
    emphasis: { focus: "series" }, ...opts,
  });
  const bar = (name, data, color, opts = {}) => ({
    name, type: "bar", data, itemStyle: { color, borderRadius: [4, 4, 0, 0] }, barMaxWidth: 22,
    emphasis: { focus: "series" }, ...opts,
  });
  window.addEventListener("resize", () => Object.values(state.charts).forEach((ch) => ch.resize()));
  matchMedia("(prefers-color-scheme: dark)").addEventListener?.("change", () => { state.loaded = {}; render(); });

  // ------------------------------------------------------------ tabs & filters
  const TABS = ["overview", "timeline", "performance", "recs", "settings", "data"];
  function setTab(tab) {
    if (!TABS.includes(tab)) tab = "overview";
    state.tab = tab; store.set("tab", tab);
    if (location.hash !== "#" + tab) history.replaceState(null, "", "#" + tab);
    $$(".tabs button").forEach((b) => b.classList.toggle("active", b.dataset.tab === tab));
    $$(".tab").forEach((s) => s.classList.toggle("active", s.id === "tab-" + tab));
    $("#filters").classList.toggle("hidden", tab === "settings" || tab === "data");
    render();
  }
  $$(".tabs button").forEach((b) => b.addEventListener("click", () => setTab(b.dataset.tab)));
  document.addEventListener("click", (e) => { const g = e.target.closest("[data-goto]"); if (g) setTab(g.dataset.goto); });

  function applyPreset(days) {
    state.preset = days; store.set("preset", days);
    const cov = state.status?.coverage;
    if (!cov?.last_date) return;
    state.end = cov.last_date;
    state.start = days ? (addDays(cov.last_date, -(days - 1)) > cov.first_date ? addDays(cov.last_date, -(days - 1)) : cov.first_date) : cov.first_date;
    syncFilterUI();
  }
  function syncFilterUI() {
    $("#f-start").value = state.start || "";
    $("#f-end").value = state.end || "";
    $$("#presets button").forEach((b) => b.classList.toggle("active", +b.dataset.days === state.preset));
  }
  $$("#presets button").forEach((b) => b.addEventListener("click", () => { applyPreset(+b.dataset.days); render(); }));
  ["#f-start", "#f-end"].forEach((s) => $(s).addEventListener("change", () => {
    state.start = $("#f-start").value || null; state.end = $("#f-end").value || null; state.preset = -1;
    store.set("preset", -1); syncFilterUI(); render();
  }));

  async function loadStatus() {
    state.status = await api("api/status");
    const cov = state.status.coverage;
    $("#sub").textContent = cov.rows
      ? `${state.status.location} · ${cov.first_date} → ${cov.last_date} · ${cov.rows.toLocaleString()} readings`
      : `${state.status.location} · no data yet`;
    if (state.preset >= 0) applyPreset(state.preset);
    else { state.start ??= cov.first_date; state.end ??= cov.last_date; syncFilterUI(); }
  }

  async function render() {
    const key = `${state.start}|${state.end}`;
    if (state.loaded[state.tab] === key) { Object.values(state.charts).forEach((c) => c.resize()); return; }
    state.loaded[state.tab] = key;
    try {
      await ({ overview: renderOverview, timeline: renderTimeline, performance: renderPerformance, recs: renderRecs, settings: renderSettings, data: renderData }[state.tab])();
    } catch (e) {
      console.error(e); toast("Error: " + e.message); state.loaded[state.tab] = null;
    }
    requestAnimationFrame(() => Object.values(state.charts).forEach((c) => c.resize()));
  }
  const invalidate = () => { state.loaded = {}; };

  // ------------------------------------------------------------ overview
  async function renderOverview() {
    const empty = !state.status?.coverage?.rows;
    $("#empty").classList.toggle("hidden", !empty);
    $$("#tab-overview .card, #tiles").forEach((el) => el.classList.toggle("hidden", empty));
    if (empty) return;
    const p = await api("api/performance?" + qs());
    if (p.empty) return;
    const t = p.totals, hc = p.heat_cycles || {}, ctl = p.heat_control || {};
    const tiles = [
      ["Heat pump runtime", fmt(t.heat_h, 1), "h", t.hdd ? `${fmt((60 * t.heat_h) / t.hdd, 1)} min per heating degree-day` : ""],
      ["Aux heat (strips)", fmt(t.aux_h, 1), "h", (p.aux_events || []).length ? `${p.aux_events.length} events` : "never engaged"],
      ["Cooling runtime", fmt(t.cool_h, 1), "h", t.cdd ? `${fmt((60 * t.cool_h) / t.cdd, 1)} min per cooling degree-day` : ""],
      ["Median heat cycle", fmt(hc.median_min, 0), "min", hc.count ? `${hc.count} cycles · ${hc.short_lt10} under 10 min` : ""],
      ["Time ≥1°F under setpoint", fmt(ctl.pct_cold_1, 1), "%", "while heat pump active"],
      ["Indoor humidity", fmt(p.humidity.mean, 0), "%", `range ${fmt(p.humidity.min, 0)}–${fmt(p.humidity.max, 0)}%`],
      ["Outdoor range", `${fmt(t.out_min, 0)}–${fmt(t.out_max, 0)}`, "°F", `${t.hdd} HDD · ${t.cdd} CDD`],
      ["On hold", fmt(t.hold_pct, 0), "%", "of the time"],
    ];
    $("#tiles").innerHTML = tiles.map(([k, v, u, d]) => `<div class="tile"><div class="k">${esc(k)}</div><div class="v">${esc(v)}<small>${esc(u)}</small></div><div class="d">${esc(d)}</div></div>`).join("");

    const c = C(), days = p.daily, x = days.map((d) => d.date);
    const anyCool = days.some((d) => d.cool_h > 0), anyAux = days.some((d) => d.aux_h > 0);
    const series = [bar("Heat pump", days.map((d) => d.heat_h), c.heat, { stack: "rt" })];
    if (anyAux) series.push(bar("Aux strips", days.map((d) => d.aux_h), c.aux, { stack: "rt" }));
    if (anyCool) series.push(bar("Cooling", days.map((d) => d.cool_h), c.cool, { stack: "rt" }));
    // only the top segment of a stack gets rounded corners
    series.forEach((s, i) => { s.itemStyle.borderRadius = i === series.length - 1 ? [4, 4, 0, 0] : 0; s.itemStyle.borderColor = c.surface; s.itemStyle.borderWidth = series.length > 1 ? 1 : 0; });
    chart("c-daily-runtime").setOption(base({
      legend: { ...base().legend, show: series.length > 1 },
      xAxis: { type: "category", data: x, ...axisCommon(), splitLine: { show: false } },
      yAxis: { type: "value", name: "h", nameTextStyle: { color: c.text2 }, ...axisCommon() },
      tooltip: { ...base().tooltip, axisPointer: { type: "shadow" }, valueFormatter: (v) => fmt(v, 2, " h") },
      series,
    }), true);

    chart("c-daily-out").setOption(base({
      xAxis: { type: "category", data: x, ...axisCommon(), splitLine: { show: false } },
      yAxis: { type: "value", scale: true, ...axisCommon() },
      tooltip: { ...base().tooltip, valueFormatter: (v) => fmt(v, 1, "°F") },
      series: [
        line("High", days.map((d) => d.out_max), c.outdoor, { lineStyle: { width: 1, type: "dashed", color: c.outdoor } }),
        line("Mean", days.map((d) => d.out_mean), c.outdoor),
        line("Low", days.map((d) => d.out_min), c.outdoor, { lineStyle: { width: 1, type: "dotted", color: c.outdoor } }),
      ],
    }), true);
  }

  // ------------------------------------------------------------ timeline
  async function renderTimeline() {
    const ts = await api("api/timeseries?" + qs());
    const pts = ts.points || [];
    const c = C();
    const per = ts.bucket === 3600 ? "hour" : "5 min";
    $("#tl-note").textContent = pts.length
      ? (ts.ecobee_outdoor_trusted_from && pts.length && pts[0].t < ts.ecobee_outdoor_trusted_from.t
          ? `"Outdoor (ecobee)" before ${ts.ecobee_outdoor_trusted_from.local} is another city's weather (wrong thermostat location); trust the Open-Meteo line there. `
          : "") + `${pts.length.toLocaleString()} points, ${ts.bucket === 3600 ? "hourly averages (pick ≤21 days for 5-minute detail)" : "5-minute resolution"}. Drag on a chart or use the slider to zoom; all three charts move together.`
      : "No data in this range.";
    $("#rt-hint").textContent = `minutes of runtime per ${per}`;
    const T = (k) => pts.map((p) => [p.t, p[k]]);
    const hasCool = pts.some((p) => p.cool_set !== null), hasHeat = pts.some((p) => p.heat_set !== null);
    const xAxis = { type: "time", ...axisCommon(), splitLine: { show: false } };
    const zoom = [{ type: "inside", xAxisIndex: 0, filterMode: "none" }];
    const tip = (unit, d = 1) => ({ ...base().tooltip, valueFormatter: (v) => fmt(v, d, unit) });

    const tempSeries = [line("Indoor", T("temp"), c.indoor)];
    if (hasHeat) tempSeries.push(line("Heat setpoint", T("heat_set"), c.heat, { step: "end" }));
    if (hasCool) tempSeries.push(line("Cool setpoint", T("cool_set"), c.cool, { step: "end" }));
    const fix = ts.ecobee_outdoor_trusted_from;
    const showFix = fix && pts.length && fix.t > pts[0].t && fix.t <= pts[pts.length - 1].t + 86400000;
    tempSeries.push(line("Outdoor (ecobee)", T("out"), c.outdoor, showFix ? {
      markLine: { symbol: "none", silent: true, lineStyle: { color: c.text2, type: "dashed", width: 1 },
        label: { formatter: "ecobee location fixed", color: c.text2, fontSize: 11, position: "insideEndTop" },
        data: [{ xAxis: fix.t }] },
    } : {}));
    tempSeries.push(line("Outdoor (Open-Meteo)", T("wx"), c.text2, { lineStyle: { width: 1.5, type: "dashed", color: c.text2 } }));

    const temp = chart("c-temp");
    temp.setOption(base({
      grid: { ...base().grid, bottom: 60 },
      xAxis, yAxis: { type: "value", scale: true, ...axisCommon() },
      tooltip: tip("°F"),
      dataZoom: [...zoom, { type: "slider", height: 18, bottom: 8, borderColor: c.border, textStyle: { color: c.text2 }, filterMode: "none" }],
      series: tempSeries,
    }), true);

    const rtSeries = [bar("Heat pump", T("heat"), c.heat, { stack: "rt", barMaxWidth: 8 })];
    if (pts.some((p) => p.aux > 0)) rtSeries.push(bar("Aux strips", T("aux"), c.aux, { stack: "rt", barMaxWidth: 8 }));
    if (pts.some((p) => p.cool > 0)) rtSeries.push(bar("Cooling", T("cool"), c.cool, { stack: "rt", barMaxWidth: 8 }));
    rtSeries.push(line("Fan", T("fan"), c.fan, { lineStyle: { width: 1, color: c.fan } }));
    rtSeries.forEach((s) => { if (s.type === "bar") s.itemStyle.borderRadius = 0; });
    chart("c-runtime").setOption(base({
      xAxis, yAxis: { type: "value", max: ts.bucket === 3600 ? 60 : 5, ...axisCommon() },
      tooltip: tip(" min"), dataZoom: zoom, series: rtSeries,
    }), true);

    chart("c-rh").setOption(base({
      xAxis, yAxis: { type: "value", scale: true, ...axisCommon() },
      tooltip: tip("%", 0), dataZoom: zoom,
      series: [line("Indoor", T("rh"), c.indoor), line("Outdoor (Open-Meteo)", T("wx_rh"), c.text2, { lineStyle: { width: 1.5, type: "dashed", color: c.text2 } })],
    }), true);
    echarts.connect([chart("c-temp"), chart("c-runtime"), chart("c-rh")]);
  }

  // ------------------------------------------------------------ performance
  function table(el, cols, rows, emptyMsg = "None in this range.") {
    if (!rows.length) { el.innerHTML = `<tr><td class="hint">${esc(emptyMsg)}</td></tr>`; return; }
    el.innerHTML = `<thead><tr>${cols.map((c) => `<th class="${c.num ? "num" : ""}">${esc(c.label)}</th>`).join("")}</tr></thead><tbody>${rows
      .map((r) => `<tr>${cols.map((c) => `<td class="${c.num ? "num" : ""} ${c.wrap ? "wrap" : ""}">${c.html ? c.html(r) : esc(c.fmt ? c.fmt(r[c.key], r) : r[c.key] ?? "–")}</td>`).join("")}</tr>`)
      .join("")}</tbody>`;
  }

  async function renderPerformance() {
    const p = await api("api/performance?" + qs());
    if (p.empty) return;
    const c = C();

    // duty by outdoor temp
    const bins = p.heat_duty_by_outdoor;
    const labels = bins.map((b) => `${b.out_lo}–${b.out_hi}`);
    const dutySeries = [
      bar("Avg runtime", bins.map((b) => b.duty_pct), c.heat),
      { name: "90th pct hour", type: "scatter", data: bins.map((b) => b.p90_pct), symbol: "rect", symbolSize: [14, 3], itemStyle: { color: c.text2 } },
    ];
    if (bins.some((b) => b.aux_pct > 0)) dutySeries.splice(1, 0, bar("Aux", bins.map((b) => b.aux_pct), c.aux));
    chart("c-duty").setOption(base({
      grid: { ...base().grid, bottom: 44 },
      xAxis: { type: "category", data: labels, name: "outdoor °F", nameLocation: "middle", nameGap: 28, ...axisCommon(), splitLine: { show: false } },
      yAxis: { type: "value", max: 100, axisLabel: { ...axisCommon().axisLabel, formatter: "{value}%" }, ...axisCommon() },
      tooltip: {
        ...base().tooltip, axisPointer: { type: "shadow" },
        formatter: (ps) => { const b = bins[ps[0].dataIndex]; return `<b>${b.out_lo}–${b.out_hi}°F outdoors</b><br>${b.hours} hours in heat mode<br>Avg runtime ${b.duty_pct}%<br>90th pct hour ${b.p90_pct}%${b.aux_pct ? `<br>Aux ${b.aux_pct}%` : ""}`; },
      },
      series: dutySeries,
    }), true);

    // capacity model
    const cap = p.capacity;
    const capEl = $("#cap-note");
    if (!cap.ok) {
      capEl.textContent = cap.reason;
      chart("c-capacity").clear();
    } else {
      capEl.innerHTML = cap.reliable
        ? `Each dot is a full heating day. Projected: the heat pump alone runs <b>100% of the time at about ${fmt(cap.outdoor_at_100pct, 0)}°F</b> outdoors (setpoint ${cap.setpoint}°F; R² ${cap.r2}). Below that, the house needs aux.`
        : `Each dot is a full heating day. ${esc(cap.unreliable_reason)} Coldest full day so far: ${fmt(cap.coldest_day_seen, 0)}°F.`;
      const a = cap.slope_pct_per_f / 100, b = cap.intercept, sp = cap.setpoint;
      const xs = cap.scatter.map((d) => d.out);
      const lo = cap.reliable ? Math.min(cap.outdoor_at_100pct, ...xs) - 2 : Math.min(...xs) - 2;
      const hi = Math.max(...xs) + 2;
      const fitPts = [lo, hi].map((x) => [x, Math.max(0, Math.min(100, 100 * (a * (sp - x) + b)))]);
      chart("c-capacity").setOption(base({
        grid: { ...base().grid, bottom: 44 },
        tooltip: { ...base().tooltip, trigger: "item", formatter: (pt) => pt.seriesName === "Day" ? `<b>${pt.data[2]}</b><br>Mean outdoor ${fmt(pt.data[0], 1)}°F<br>Heat runtime ${fmt(pt.data[1], 1)}%` : "Fit line" },
        xAxis: { type: "value", name: "daily mean outdoor °F", nameLocation: "middle", nameGap: 28, min: Math.floor(lo), max: Math.ceil(hi), ...axisCommon() },
        yAxis: { type: "value", min: 0, max: 100, axisLabel: { ...axisCommon().axisLabel, formatter: "{value}%" }, ...axisCommon() },
        series: [
          { name: "Day", type: "scatter", symbolSize: 9, data: cap.scatter.map((d) => [d.out, d.duty, d.date]), itemStyle: { color: c.heat, borderColor: c.surface, borderWidth: 2 } },
          { name: "Fit", type: "line", data: fitPts, showSymbol: false, itemStyle: { color: c.text2 }, lineStyle: { color: c.text2, width: 1.5, type: cap.reliable ? "solid" : "dashed" } },
        ],
      }), true);
    }

    // cycle length histogram
    const hc = p.heat_cycles;
    const sw = p.heat_swing;
    $("#cyc-note").textContent = hc
      ? `${hc.count} heat cycles. Median ${hc.median_min} min (10th–90th pct ${hc.p10_min}–${hc.p90_min}). At most ${p.max_heat_cycles_in_an_hour} cycles in any hour.` +
        (sw ? ` Typical swing per cycle: ${sw.start_lag_median}°F below setpoint before starting, ${sw.overshoot_median}°F above at the end.` : "") +
        " Cycles come from 5-minute data, so two very short cycles in one interval count as one."
      : "No heat cycles in this range.";
    if (hc) {
      chart("c-cycles").setOption(base({
        grid: { ...base().grid, bottom: 44 },
        xAxis: { type: "category", data: hc.length_hist.map(([b]) => (b >= 60 ? "60+" : `${b}–${b + 5}`)), name: "minutes", nameLocation: "middle", nameGap: 28, ...axisCommon(), splitLine: { show: false } },
        yAxis: { type: "value", minInterval: 1, ...axisCommon() },
        tooltip: { ...base().tooltip, axisPointer: { type: "shadow" }, valueFormatter: (v) => `${v} cycles` },
        series: [bar("Cycles", hc.length_hist.map(([, n]) => n), c.heat)],
      }), true);
    } else chart("c-cycles").clear();

    // control histogram
    const ctl = p.heat_control;
    $("#ctl-note").textContent = ctl
      ? `5-minute readings during hours the heat pump ran, excluding 2 h after setpoint changes. Mean ${fmt(ctl.mean, 2)}°F; ${ctl.pct_cold_1}% of the time ≥1°F under, ${ctl.pct_over_1}% ≥1°F over.`
      : "No heating data in this range.";
    if (ctl) {
      const n = ctl.hist.reduce((s, [, k]) => s + k, 0);
      chart("c-control").setOption(base({
        grid: { ...base().grid, bottom: 44 },
        xAxis: { type: "category", data: ctl.hist.map(([d]) => (d > 0 ? "+" : "") + d.toFixed(1)), name: "indoor minus setpoint (°F)", nameLocation: "middle", nameGap: 28, ...axisCommon(), splitLine: { show: false } },
        yAxis: { type: "value", axisLabel: { ...axisCommon().axisLabel, formatter: "{value}%" }, ...axisCommon() },
        tooltip: { ...base().tooltip, axisPointer: { type: "shadow" }, valueFormatter: (v) => fmt(v, 1, "% of time") },
        series: [bar("Share of time", ctl.hist.map(([d, k]) => ({ value: +(100 * k / n).toFixed(2), itemStyle: { color: d < 0 ? c.indoor : c.heat, borderRadius: [4, 4, 0, 0] } })), c.indoor)],
      }), true);
    } else chart("c-control").clear();

    table($("#t-recov"), [
      { label: "Start", key: "start" }, { label: "Comfort", key: "program" },
      { label: "Setpoint", key: "to_set", num: 1, fmt: (v, r) => `${r.from_set} → ${v}` },
      { label: "Indoor at start", key: "start_temp", num: 1 }, { label: "To recover", key: "rise_f", num: 1, fmt: (v) => fmt(v, 1, "°F") },
      { label: "Took", key: "minutes", num: 1, fmt: (v) => `${v} min` }, { label: "Rate", key: "rate_f_per_h", num: 1, fmt: (v) => fmt(v, 1, "°F/h") },
      { label: "Outdoor", key: "out", num: 1, fmt: (v) => fmt(v, 0, "°F") }, { label: "Aux", key: "aux_min", num: 1, fmt: (v) => `${v} min` },
    ], (p.recoveries || []).slice().reverse());

    table($("#t-programs"), [
      { label: "Comfort setting", key: "program" }, { label: "Share of time", key: "pct_time", num: 1, fmt: (v) => fmt(v, 0, "%") },
      { label: "Avg heat set", key: "heat_set", num: 1, fmt: (v) => fmt(v, 1, "°F") }, { label: "Avg cool set", key: "cool_set", num: 1, fmt: (v) => fmt(v, 1, "°F") },
      { label: "Avg indoor", key: "in_mean", num: 1, fmt: (v) => fmt(v, 1, "°F") },
    ], p.programs);

    table($("#t-aux"), [
      { label: "Start", key: "start" }, { label: "Minutes", key: "minutes", num: 1 }, { label: "Outdoor", key: "out", num: 1, fmt: (v) => fmt(v, 0, "°F") },
    ], (p.aux_events || []).slice().reverse(), "Aux heat never ran in this range.");
  }

  // ------------------------------------------------------------ recommendations
  const STATUS = {
    consider: { label: "Consider changing", color: "--serious", icon: "▲" },
    watch: { label: "Watch", color: "--warning", icon: "◆" },
    info: { label: "Context", color: "--info", icon: "i" },
    ok: { label: "Looks good", color: "--good", icon: "✓" },
  };
  const LIVE_NOTE = "Rules compare measured behaviour in the selected date range with the settings snapshot in force at the end of that range. They're deliberately conservative: change one setting at a time, give it 1–2 weeks, then compare on the Settings tab.";
  async function loadArchiveList(selected = "") {
    const list = await api("api/recommendations/archives");
    $("#arch-pick").innerHTML = `<option value="">Live (selected date range)</option>` + list.map((a) =>
      `<option value="${a.id}" ${String(a.id) === String(selected) ? "selected" : ""}>${esc(a.label)} · ${a.range_start} → ${a.range_end}</option>`).join("");
  }
  async function renderRecs() {
    const archId = $("#arch-pick").value;
    await loadArchiveList(archId);
    const r = archId ? await api("api/recommendations/archives/" + archId) : await api("api/recommendations?" + qs());
    $("#arch-del").classList.toggle("hidden", !archId);
    $("#arch-save").disabled = !!archId;
    $("#filters").classList.toggle("hidden", !!archId);
    $("#recs-note").innerHTML = archId
      ? `<b>Archived ${esc(r.label)}</b>, saved ${new Date(r.created_at * 1000).toLocaleString()}. Data ${r.range_start} → ${r.range_end}, judged against the settings in force from ${esc(r.settings_effective_from || "–")}. This is a frozen copy; it won't change as you upload more data.`
      : LIVE_NOTE + (r.effective_from ? ` Judged against the snapshot effective ${esc(r.effective_from)}.` : "");
    const catalog = (await getSettings()).catalog;
    const label = Object.fromEntries(catalog.map((c) => [c.key, c]));
    $("#recs").innerHTML = r.recommendations.length ? r.recommendations.map((x) => {
      const st = STATUS[x.status], cat = label[x.setting];
      const cur = cat && x.current !== undefined && x.current !== null ? `${cat.label}: <b>${esc(x.current)}${esc(cat.unit && !isNaN(+x.current) ? " " + cat.unit : "")}</b>` : "";
      return `<article class="rec ${x.status}">
        <div class="rec-h"><span class="chip"><span class="dot" style="background:var(${st.color})"></span>${st.icon} ${st.label}</span><h3>${esc(x.title)}</h3><span class="cur">${cur}</span></div>
        <p>${esc(x.finding)}</p>
        ${x.suggestion ? `<p class="sugg">→ ${esc(x.suggestion)}</p>` : ""}
        <details><summary>Evidence · confidence: ${esc(x.confidence)}</summary><pre>${esc(JSON.stringify(x.evidence, null, 2))}</pre></details>
      </article>`;
    }).join("") : `<p class="note">No data in range.</p>`;
  }
  $("#arch-pick").addEventListener("change", () => { state.loaded.recs = null; render(); });
  $("#arch-save").addEventListener("click", async () => {
    const label = $("#arch-label").value.trim() || `Recommendations ${state.start} → ${state.end}`;
    const r = await api("api/recommendations/archives", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ label, start: state.start, end: state.end }) });
    $("#arch-label").value = "";
    toast(`Archived ${r.count} recommendations (${r.range.start} → ${r.range.end})`);
    await loadArchiveList(r.id); state.loaded.recs = null; render();
  });
  $("#arch-del").addEventListener("click", async () => {
    const id = $("#arch-pick").value;
    if (!id || !confirm("Delete this archived set? This can't be undone.")) return;
    await api("api/recommendations/archives/" + id, { method: "DELETE" });
    $("#arch-pick").value = ""; state.loaded.recs = null; render();
  });

  // ------------------------------------------------------------ settings
  let settingsCache = null;
  async function getSettings(force) {
    if (!settingsCache || force) settingsCache = await api("api/settings");
    return settingsCache;
  }
  async function renderSettings() {
    const s = await getSettings(true);
    const latest = s.snapshots[0];
    $("#set-eff").textContent = latest ? `Current snapshot effective ${latest.effective_from}` : "No snapshot yet";
    let html = "", group = null;
    const gOrder = [...new Set(s.catalog.map((f) => f.group))];
    const fields = [...s.catalog].sort((a, b) => gOrder.indexOf(a.group) - gOrder.indexOf(b.group));
    for (const f of fields) {
      if (f.group !== group) { group = f.group; html += `<div class="group">${esc(group)}</div>`; }
      const v = latest?.values?.[f.key] ?? "";
      let input;
      if (f.kind.startsWith("enum:")) {
        const opts = f.kind.slice(5).split("|");
        if (v && !opts.includes(String(v))) opts.push(String(v));
        input = `<select name="${f.key}"><option value=""></option>${opts.map((o) => `<option ${String(v) === o ? "selected" : ""}>${esc(o)}</option>`).join("")}</select>`;
      } else if (f.kind === "number") {
        input = `<input type="number" step="0.5" name="${f.key}" value="${esc(v)}">`;
      } else {
        input = `<input type="text" name="${f.key}" value="${esc(v)}">`;
      }
      html += `<label>${esc(f.label)}<span class="inline">${input}<span class="unit">${esc(f.unit)}</span></span><span class="help">${esc(f.help)}</span></label>`;
    }
    $("#set-fields").innerHTML = html;
    $("#set-date").value = new Date().toLocaleDateString("en-CA");

    $("#cmp-snap").innerHTML = s.snapshots.map((x) => `<option value="${x.effective_from}">${x.effective_from}${x.note ? " · " + esc(x.note.slice(0, 50)) : ""}</option>`).join("");

    table($("#t-snaps"), [
      { label: "Effective", key: "effective_from" },
      { label: "Note", key: "note", wrap: 1 },
      { label: "Changes vs. previous", key: "id", wrap: 1, html: (r) => {
        const i = s.snapshots.indexOf(r), prev = s.snapshots[i + 1];
        if (!prev) return "<span class='hint'>first snapshot</span>";
        const ch = s.catalog.filter((f) => String(r.values[f.key] ?? "") !== String(prev.values[f.key] ?? ""))
          .map((f) => `${esc(f.label)}: ${esc(prev.values[f.key] ?? "–")} → <b>${esc(r.values[f.key] ?? "–")}</b>`);
        return ch.length ? ch.join("<br>") : "<span class='hint'>no changes</span>";
      } },
      { label: "", key: "id", html: (r) => `<button data-del="${r.id}">Delete</button>` },
    ], s.snapshots);
  }
  $("#set-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const values = {};
    const s = await getSettings();
    for (const f of s.catalog) {
      const el = $(`[name="${f.key}"]`, $("#set-fields"));
      if (!el || el.value === "") continue;
      values[f.key] = f.kind === "number" ? +el.value : el.value;
    }
    await api("api/settings", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ effective_from: $("#set-date").value, note: $("#set-note").value, values }) });
    $("#set-note").value = ""; toast("Snapshot saved"); invalidate(); render();
  });
  $("#t-snaps").addEventListener("click", async (e) => {
    const id = e.target.dataset?.del;
    if (!id || !confirm("Delete this settings snapshot?")) return;
    await api("api/settings/" + id, { method: "DELETE" }); invalidate(); render();
  });
  $("#cmp-go").addEventListener("click", async () => {
    const eff = $("#cmp-snap").value, n = +$("#cmp-days").value;
    if (!eff) return;
    const r = await api(`api/compare?a_start=${addDays(eff, -n)}&a_end=${addDays(eff, -1)}&b_start=${eff}&b_end=${addDays(eff, n - 1)}`);
    const rows = [
      ["Days with data", "days", 0, null],
      ["Mean outdoor temp", "out_mean", 1, null, "°F"],
      ["Heating degree-days", "hdd", 0, null],
      ["Heat pump runtime", "heat_h", 1, null, " h"],
      ["Heat runtime per HDD", "heat_min_per_hdd", 1, "lower", " min"],
      ["Aux heat runtime", "aux_h", 1, "lower", " h"],
      ["Heat cycles per day", "heat_cycles_per_day", 1, "lower"],
      ["Median heat cycle", "heat_median_cycle_min", 0, "higher", " min"],
      ["Time ≥1°F under heat setpoint", "heat_pct_cold_1", 1, "lower", "%"],
      ["Time ≥1°F over heat setpoint", "heat_pct_over_1", 1, "lower", "%"],
      ["Cooling runtime per CDD", "cool_min_per_cdd", 1, "lower", " min"],
      ["Median cool cycle", "cool_median_cycle_min", 0, "higher", " min"],
      ["Indoor RH", "rh_mean", 0, null, "%"],
    ];
    const A = r.a, B = r.b;
    const nr = (v) => (v === null || v === undefined ? "not recorded" : v);
    const corr = r.setting_changes.find((c) => c.key === "temperature_correction");
    const notes = [];
    if (B.empty || (B.days || 0) < 7) notes.push(`Only ${B.days || 0} day(s) after this snapshot so far. Keep uploading; a fair comparison needs a week or two.`);
    if (corr && corr.before !== null && corr.after !== null) {
      const sh = corr.after - corr.before;
      notes.push(`⚠ Temperature Correction changed ${corr.before} → ${corr.after}°F between these periods, so the same setpoint now holds the house ~${Math.abs(sh)}°F ${sh > 0 ? "cooler" : "warmer"}. Runtime and absolute indoor temps aren't apples-to-apples; setpoint-relative comfort rows still are.`);
    }
    const changes = r.setting_changes.length
      ? `Settings that differ (${esc(r.settings_before || "none recorded")} → ${esc(r.settings_after)}): ` +
        r.setting_changes.map((c) => `${esc(c.label)}: ${esc(nr(c.before))} → <b>${esc(nr(c.after))}</b>`).join(" · ")
      : "No recorded setting differences between these periods.";
    const warn = `<caption class="hint" style="text-align:left;caption-side:top">${notes.map(esc).join("<br>")}${notes.length ? "<br>" : ""}${changes}</caption>`;
    $("#t-compare").innerHTML = warn + `<thead><tr><th>Metric</th><th class="num">Before<br><span class="hint">${A.start} → ${A.end}</span></th><th class="num">After<br><span class="hint">${B.start} → ${B.end}</span></th><th class="num">Change</th></tr></thead><tbody>` +
      rows.map(([lab, k, d, better, u = ""]) => {
        const a = A[k], b = B[k];
        let ch = "–", cls = "";
        if (a != null && b != null && typeof a === "number") {
          const delta = b - a; ch = (delta > 0 ? "+" : "") + delta.toFixed(d) + u;
          if (better && Math.abs(delta) > 1e-9) cls = (better === "lower") === (delta < 0) ? "better" : "worse";
        }
        return `<tr><td>${lab}</td><td class="num">${fmt(a, d, u)}</td><td class="num">${fmt(b, d, u)}</td><td class="num ${cls}">${ch}</td></tr>`;
      }).join("") + "</tbody>";
  });

  // ------------------------------------------------------------ data
  async function renderData() {
    const [cov, ups, bks] = await Promise.all([api("api/coverage"), api("api/uploads"), api("api/backups")]);
    const wx = state.status.weather;
    const tf = await api("api/config/ecobee-outdoor");
    $("#wx-trusted").value = tf.local;
    $("#wx-status").textContent = wx.enabled
      ? `${wx.hours.toLocaleString()} hourly observations for ${wx.location} (${wx.lat}, ${wx.lon}) from Open-Meteo. ${wx.forecast_hours ? wx.forecast_hours + " recent hours are preliminary and get replaced by archive data after ~6 days. " : ""}Refreshes automatically.`
      : "Weather fetching is disabled (WEATHER_ENABLED=0).";

    // calendar
    $("#cov-hint").textContent = cov.rows ? `${cov.days.length} days · ${cov.gaps.length} gap(s) · ${cov.partial_days.length} partial day(s)` : "";
    const byDate = Object.fromEntries(cov.days.map((d) => [d.date, d.rows]));
    let html = "";
    if (cov.first_date) {
      let m = cov.first_date.slice(0, 7) + "-01";
      while (m <= cov.last_date) {
        const d0 = new Date(m + "T00:00:00Z");
        const name = d0.toLocaleString("en-US", { month: "short", year: "numeric", timeZone: "UTC" });
        let cells = Array(d0.getUTCDay()).fill('<span class="blank"></span>').join("");
        for (let d = m; d.slice(0, 7) === m.slice(0, 7); d = addDays(d, 1)) {
          const n = byDate[d];
          cells += `<span class="${n ? (n >= 276 ? "full" : "part") : ""}" title="${d}: ${n ? n + " readings" : "no data"}"></span>`;
        }
        html += `<div class="cal-month"><h4>${name}</h4><div class="cal-grid">${cells}</div></div>`;
        const nx = new Date(d0); nx.setUTCMonth(nx.getUTCMonth() + 1); m = nx.toISOString().slice(0, 10);
      }
    }
    $("#calendar").innerHTML = html || '<p class="hint">No data yet.</p>';
    $("#gaps").innerHTML = (cov.rows ? `<div class="legend-inline"><span><i style="background:var(--s-indoor)"></i>full day</span><span><i style="background:var(--warning)"></i>partial (thermostat offline or export cut off)</span><span><i style="background:var(--surface-2)"></i>no data</span></div>` : "") +
      (cov.gaps.length ? `<p class="hint">Missing ranges: ${cov.gaps.map((g) => `${g.from} → ${g.to} (${g.days}d)`).join(", ")}. Download those dates from ecobee and upload them.</p>` : "");

    table($("#t-uploads"), [
      { label: "#", key: "id", num: 1 },
      { label: "Uploaded", key: "uploaded_at", fmt: (v) => new Date(v * 1000).toLocaleString() },
      { label: "File", key: "filename" },
      { label: "Data", key: "data_start", fmt: (v, r) => `${(v || "").slice(0, 10)} → ${(r.data_end || "").slice(0, 10)}` },
      { label: "New", key: "inserted", num: 1 }, { label: "Updated", key: "updated", num: 1 }, { label: "Unchanged", key: "unchanged", num: 1 },
      { label: "Blank skipped", key: "skipped_empty", num: 1 },
      { label: "Warnings", key: "warnings", wrap: 1, fmt: (v) => (v || []).join(" · ") },
    ], ups, "Nothing uploaded yet.");
    table($("#t-backups"), [
      { label: "Backup", key: "name", html: (r) => `<a href="api/backups/${encodeURIComponent(r.name)}">${esc(r.name)}</a>` },
      { label: "Size", key: "bytes", num: 1, fmt: (v) => `${(v / 1048576).toFixed(1)} MB` },
    ], bks.slice(0, 8), "No backups yet (one is taken automatically before each upload).");
  }

  async function uploadFiles(files) {
    if (!files.length) return;
    const fd = new FormData();
    for (const f of files) fd.append("files", f);
    $("#t-upload-result").innerHTML = `<tr><td class="hint">Uploading ${files.length} file(s)…</td></tr>`;
    try {
      const r = await api("api/upload", { method: "POST", body: fd });
      table($("#t-upload-result"), [
        { label: "File", key: "filename" },
        { label: "Result", key: "error", wrap: 1, fmt: (v, x) => v ? "✗ " + v : `✓ ${x.data_start.slice(0, 10)} → ${x.data_end.slice(0, 10)}` },
        { label: "New rows", key: "inserted", num: 1 }, { label: "Updated", key: "updated", num: 1 },
        { label: "Unchanged (overlap)", key: "unchanged", num: 1 }, { label: "Blank skipped", key: "skipped_empty", num: 1 },
        { label: "Warnings", key: "warnings", wrap: 1, fmt: (v) => (v || []).join(" · ") },
      ], r.results);
      const ok = r.results.filter((x) => !x.error);
      toast(ok.length ? `Merged ${ok.length} file(s): +${ok.reduce((s, x) => s + x.inserted, 0).toLocaleString()} new rows` : "Nothing merged");
      settingsCache = null; invalidate();
      await loadStatus();
      // weather is fetched in the background after upload; refresh the status line shortly after
      setTimeout(async () => { await loadStatus(); invalidate(); render(); }, 6000);
      render();
    } catch (e) {
      $("#t-upload-result").innerHTML = `<tr><td>✗ ${esc(e.message)}</td></tr>`;
    }
  }
  const drop = $("#drop");
  $("#file").addEventListener("change", (e) => { uploadFiles([...e.target.files]); e.target.value = ""; });
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => uploadFiles([...e.dataTransfer.files].filter((f) => f.name.toLowerCase().endsWith(".csv"))));

  $("#wx-sync").addEventListener("click", async () => {
    $("#wx-sync").disabled = true;
    try { const r = await api("api/weather/sync", { method: "POST" }); toast(r.errors?.length ? "Weather: " + r.errors[0] : `Weather: ${r.fetched} hours fetched`); await loadStatus(); invalidate(); render(); }
    finally { $("#wx-sync").disabled = false; }
  });
  $("#wx-trusted-save").addEventListener("click", async () => {
    try {
      await api("api/config/ecobee-outdoor", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify({ local: $("#wx-trusted").value.trim() }) });
      toast("Saved. Analysis now uses ecobee's outdoor reading from then on."); invalidate();
    } catch (e) { toast(e.message); }
  });
  $("#bk-go").addEventListener("click", async () => { const r = await api("api/backup", { method: "POST" }); toast("Backup saved: " + r.path.split("/").pop()); invalidate(); render(); });

  // ------------------------------------------------------------ boot
  (async () => {
    try { await loadStatus(); } catch (e) { toast("Can't reach server: " + e.message); return; }
    const fromHash = location.hash.slice(1);
    setTab(!state.status.coverage.rows ? "data" : TABS.includes(fromHash) ? fromHash : state.tab);
    window.addEventListener("hashchange", () => setTab(location.hash.slice(1)));
  })();
})();
