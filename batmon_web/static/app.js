(() => {
  "use strict";
  const $ = (s) => document.querySelector(s);
  const esc = (s) =>
    String(s ?? "").replace(
      /[&<>"']/g,
      (c) =>
        ({
          "&": "&amp;",
          "<": "&lt;",
          ">": "&gt;",
          '"': "&quot;",
          "'": "&#39;",
        })[c]
    );
  const num = (v, digits = 1, unit = "") =>
    v == null || !Number.isFinite(Number(v)) ? "Unavailable" : Number(v).toFixed(digits) + unit;
  const wh = (v) => num(v, 2, " Wh");
  const signed = (v, unit = "%") =>
    v == null ? "Insufficient data" : (v > 0 ? "+" : "") + num(v, 1, unit);
  const duration = (m) =>
    m == null ? "Unavailable" : `${Math.floor(Math.round(m) / 60)}h ${Math.round(m) % 60}m`;
  const tsLabel = (ts) =>
    ts == null
      ? "Unavailable"
      : new Date(ts * 1000).toLocaleString(undefined, {
          month: "short",
          day: "numeric",
          hour: "2-digit",
          minute: "2-digit",
        });
  const dayLabel = (day) =>
    new Date(day + "T12:00:00").toLocaleDateString(undefined, {
      month: "short",
      day: "numeric",
    });

  const saved = (key, fallback) => {
    try {
      return JSON.parse(localStorage.getItem("batmon." + key)) ?? fallback;
    } catch (_) {
      return fallback;
    }
  };
  const save = (key, value) => {
    try {
      localStorage.setItem("batmon." + key, JSON.stringify(value));
      return true;
    } catch (_) {
      return false;
    }
  };

  function themeColors() {
    const root = document.documentElement;
    const style = window.getComputedStyle ? window.getComputedStyle(root) : null;
    const get = (k, fb) => (style ? style.getPropertyValue(k).trim() : "") || fb;
    const isLight = root?.dataset?.theme === "light";
    return {
      accent: get("--accent", isLight ? "#14694d" : "#7fd4b3"),
      warm: get("--warm", isLight ? "#8a5610" : "#e4be7e"),
      blue: get("--blue", isLight ? "#1b5780" : "#90bde0"),
      danger: get("--danger", isLight ? "#a52f25" : "#eb8f86"),
      muted: get("--muted", isLight ? "#495c59" : "#9fb0ad"),
      line: get("--line", isLight ? "#d3dedb" : "#2b3a3d"),
    };
  }

  let themeMode = ["auto", "dark", "light"].includes(saved("theme", "auto")) ? saved("theme", "auto") : "auto";
  function applyTheme(next, rerender = false) {
    themeMode = ["auto", "dark", "light"].includes(next) ? next : "auto";
    if (document.documentElement?.dataset) {
      document.documentElement.dataset.theme = themeMode;
    }
    save("theme", themeMode);
    document.querySelectorAll("[data-theme-mode]").forEach((btn) => {
      const on = btn.dataset.themeMode === themeMode;
      btn.classList.toggle("active", on);
      btn.setAttribute("aria-pressed", String(on));
    });
    if (rerender && renderId > 0) refresh(++renderId);
  }
  applyTheme(themeMode, false);
  document.querySelectorAll("[data-theme-mode]").forEach((btn) => {
    btn.addEventListener("click", () => applyTheme(btn.dataset.themeMode, true));
  });

  if (window.Chart) {
    Chart.defaults.font.family = '-apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif';
  }

  let reserve = [10, 20, 30].includes(saved("reserve", 20)) ? saved("reserve", 20) : 20;
  let goalMinutes = Number(saved("goalMinutes", 120)) || 120;
  let goalUnit = saved("goalUnit", "hours") === "minutes" ? "minutes" : "hours";
  let purpose = saved("purpose", "care") === "runtime" ? "runtime" : "care";
  let appSource = ["all", "battery", "ac"].includes(saved("appSource", "all")) ? saved("appSource", "all") : "all";
  let experiment = saved("experiment", null);
  let experimentReady = false;
  let lastNow;

  const storedObject = (key) => {
    const value = saved(key, {});
    return value && typeof value === "object" && !Array.isArray(value) ? value : {};
  };
  const journal = storedObject("journal");
  const acknowledged = storedObject("acknowledged");
  let careTracker = storedObject("careTracker");
  let installEpoch = saved("installEpoch", null);
  if (!experiment || typeof experiment !== "object" || !Number.isFinite(experiment.start)) experiment = null;

  let reportData, reportExport = null;
  let usageLens = ["apps", "sleep", "energy", "anomalies", "experiment"].includes(saved("usageLens", "apps"))
    ? saved("usageLens", "apps")
    : "apps";

  const ranges = {
    usage: "24h",
    health: "24h",
    history: "24h",
    apps: "24h",
    energy: "24h",
    anomalies: "24h",
    report: "7d",
  };
  const rangeOptions = {
    usage: ["24h", "7d", "30d", "90d"],
    health: ["24h", "7d", "30d", "90d", "1y"],
    history: ["24h", "7d", "30d", "90d"],
    apps: ["1h", "8h", "24h", "7d", "30d"],
    energy: ["24h", "7d", "30d", "90d"],
    anomalies: ["24h", "7d", "all"],
    report: ["7d", "30d", "90d"],
  };
  for (const key of Object.keys(ranges)) {
    const value = saved("range." + key, ranges[key]);
    if (rangeOptions[key].includes(value)) ranges[key] = value;
  }

  let tab = "now",
    renderId = 0,
    timer,
    charts = [],
    includeSystem = saved("includeSystem", false) === true,
    appSearch = "",
    showAllApps = saved("showAllApps", false) === true,
    hideShort = saved("hideShort", false) === true;
  const dismissed = new Set();

  const attributionNote =
    "Estimated chip energy, allocated from relative Energy Impact during 5-second samples each minute, on both AC and battery. This excludes display and peripherals and cannot be compared directly with battery discharge.";
  const coverageNote =
    "Coverage is observed awake collection, not device uptime. Unobserved time includes sleep and missing telemetry; zero energy is fabricated across gaps.";

  async function json(url, options) {
    const r = await fetch(url, options);
    if (!r.ok) {
      const error = new Error(`Request failed (${r.status})`);
      error.status = r.status;
      throw error;
    }
    return r.json();
  }

  function destroyCharts() {
    charts.forEach((c) => c.destroy());
    charts = [];
  }

  function detailsKey(el, idx) {
    return el.id || el.querySelector?.("summary")?.textContent?.trim() || String(idx);
  }

  function paint(id, html) {
    if (id !== renderId) return false;
    const prevScroll = window.scrollY || 0;
    const active = document.activeElement;
    const focusId = $("#content").contains(active) ? active.id : null;
    const focusData = $("#content").contains(active) && active.tagName === "BUTTON" ? { ...active.dataset } : null;
    const openSet = new Set();
    document.querySelectorAll("#content details").forEach((d, i) => {
      if (d.open) openSet.add(detailsKey(d, i));
    });
    const hadDetails = document.querySelectorAll("#content details").length > 0;
    destroyCharts();
    $("#content").innerHTML = html;
    if (hadDetails) {
      document.querySelectorAll("#content details").forEach((d, i) => {
        const k = detailsKey(d, i);
        if (openSet.has(k)) d.open = true;
      });
    }
    if (focusId) document.getElementById(focusId)?.focus({ preventScroll: true });
    else if (focusData) {
      [...document.querySelectorAll("#content button")]
        .find((b) => Object.entries(focusData).every(([k, v]) => b.dataset[k] === v))
        ?.focus({ preventScroll: true });
    }
    if (window.scrollTo && prevScroll > 0) {
      try { window.scrollTo(0, prevScroll); } catch (_) {}
    }
    $("#content").setAttribute("aria-busy", "false");
    return true;
  }

  const heading = (title, sub, eyebrow = "Battery insights") =>
    `<p class="eyebrow">${esc(eyebrow)}</p><h1>${title}</h1><p class="subtitle">${sub}</p>`;
  const card = (label, value, note = "") =>
    `<div class="card"><div class="k">${esc(label)}</div><div class="v">${esc(value)}</div>${note ? `<p class="note">${esc(note)}</p>` : ""}</div>`;
  const bentoCard = (span, label, value, note = "", extraHtml = "") =>
    `<div class="bento-card span-${span}"><div><div class="k">${esc(label)}</div><div class="v">${esc(value)}</div></div><div>${note ? `<p class="note">${esc(note)}</p>` : ""}${extraHtml}</div></div>`;
  const empty = (text) => `<p class="empty">${esc(text)}</p>`;

  let sensors = {};
  let supportSummary = "";
  const unsupported = (key) => sensors[key] === "unsupported";
  const osLabel = () => `macOS ${sensors.os_version || "version"}`;
  const sensorValue = (value, key, digits, unit) =>
    value == null && unsupported(key) ? "Not supported" : num(value, digits, unit);
  const sensorInline = (value, key, digits, unit) =>
    value == null && unsupported(key) ? `not supported on ${osLabel()}` : num(value, digits, unit);
  const sensorNote = (value, key, fallback) =>
    value == null && unsupported(key) ? `Not reported by ${osLabel()}. Other readings are unaffected.` : fallback;

  const table = (headers, rows, caption = "") =>
    `<div class="table-scroll"><table>${caption ? `<caption>${esc(caption)}</caption>` : ""}<thead><tr>${headers.map((h) => `<th scope="col">${h}</th>`).join("")}</tr></thead><tbody>${rows || `<tr><td colspan="${headers.length}">No observations in this range.</td></tr>`}</tbody></table></div>`;
  const rangebar = (name) =>
    `<div class="rangebar" aria-label="Time range">${rangeOptions[name].map((r) => `<button type="button" data-range="${r}" data-range-owner="${name}" aria-pressed="${ranges[name] === r}" class="${ranges[name] === r ? "active" : ""}">${r === "all" ? "All history" : r}</button>`).join("")}</div>`;
  const canvas = (id, label) =>
    `<div class="chart-wrap"><canvas id="${id}" role="img" aria-label="${esc(label)}">${esc(label)}</canvas></div>`;

  function series(rows, key, gap, divisor = 1) {
    const points = [];
    let prev;
    for (const r of rows || []) {
      if (prev != null && r.ts - prev > gap) points.push({ x: prev + 1, y: null });
      points.push({ x: r.ts, y: r[key] == null ? null : r[key] / divisor });
      prev = r.ts;
    }
    return points;
  }

  function isolatedRadius(pts) {
    const validCount = (pts || []).filter((p) => p && p.y != null).length;
    if (validCount > 0 && validCount < 3) return 3.5;
    return (ctx) => {
      const data = ctx?.dataset?.data || [];
      const i = ctx?.dataIndex ?? -1;
      const pt = data[i];
      if (!pt || pt.y == null) return 0;
      const prev = i > 0 ? data[i - 1] : null;
      const next = i + 1 < data.length ? data[i + 1] : null;
      return !(prev && prev.y != null) && !(next && next.y != null) ? 3.5 : 0;
    };
  }

  function chart(id, datasets, options = {}, type = "line", labels) {
    if (!window.Chart) return;
    const el = $("#" + id);
    if (!el) return;
    const pal = themeColors();
    const paletteList = [pal.accent, pal.warm, pal.blue, pal.danger];
    charts.push(
      new Chart(el, {
        type,
        data: {
          labels,
          datasets: datasets.map((d, i) => ({
            borderColor: paletteList[i % paletteList.length],
            backgroundColor: paletteList[i % paletteList.length],
            borderWidth: 2,
            pointRadius: type === "line" ? isolatedRadius(d.data) : 0,
            pointHitRadius: 8,
            tension: 0,
            spanGaps: false,
            ...d,
          })),
        },
        options: {
          responsive: true,
          maintainAspectRatio: false,
          animation: false,
          plugins: {
            legend: { labels: { color: pal.muted, boxWidth: 12 } },
            tooltip: { mode: "nearest", intersect: false },
          },
          ...options,
        },
      })
    );
  }

  function timeOptions(unit, extra = {}) {
    const pal = themeColors();
    return {
      scales: {
        x: {
          type: "linear",
          ticks: { color: pal.muted, maxTicksLimit: 7, callback: tsLabel },
          grid: { color: pal.line },
        },
        y: {
          title: { display: true, text: unit, color: pal.muted },
          ticks: { color: pal.muted },
          grid: { color: pal.line },
          ...extra,
        },
      },
      plugins: {
        legend: { labels: { color: pal.muted, boxWidth: 12 } },
        tooltip: {
          callbacks: { title: (items) => (items[0] ? tsLabel(items[0].parsed.x) : "") },
        },
      },
    };
  }

  const timelineWidgets = window.BatmonTimeline.create({
    esc,
    num,
    duration,
    tsLabel,
    saved,
    save,
    registerChart: (c) => charts.push(c),
  });
  const chargerWidgets = window.BatmonChargers.create({
    esc,
    num,
    wh,
    duration,
    tsLabel,
    card,
    table,
    canvas,
    chart,
    timeOptions,
    saved,
    save,
  });

  function processNote(name) {
    if (/windowserver/i.test(name)) return "Display compositing for apps, windows and external monitors.";
    if (/^node(?:\b|$)/i.test(name)) return "Runtime used by development tools and local servers.";
    if (/daemon|^(__|kernel|launchd|airportd|mds|cloudd|bird|mDNSResponder|powerd)/i.test(name)) {
      return "Background system service; review related activity rather than terminating it.";
    }
    return "";
  }

  function appRows(rows, showShare = true) {
    return (rows || [])
      .map(
        (a) =>
          `<tr><td>${esc(a.app)}<span class="process-note">${esc(processNote(a.app))}</span></td><td class="num">${wh(a.attributed_wh)}</td>${showShare ? `<td class="num"><span class="bar-track"><span class="bar" style="width:${Math.max(0, Math.min(100, a.share_pct || 0))}%"></span></span>${num(a.share_pct, 1, "%")}</td>` : ""}</tr>`
      )
      .join("");
  }

  function syncInstallEpoch(installTs) {
    if (!Number.isFinite(installTs) || installTs <= 0) return false;
    if (installEpoch === installTs) return false;
    const isFreshReset = installEpoch == null || installEpoch !== installTs;
    if (isFreshReset) {
      for (const k of Object.keys(journal)) {
        if (installEpoch != null || journal[k] < installTs - 60) delete journal[k];
      }
      for (const k of Object.keys(acknowledged)) {
        if (installEpoch != null || acknowledged[k] < installTs - 60) delete acknowledged[k];
      }
      for (const k of Object.keys(careTracker)) {
        const ts = careTracker[k]?.adopted_ts;
        if (installEpoch != null || (Number.isFinite(ts) && ts < installTs - 60)) delete careTracker[k];
      }
      if (installEpoch != null) {
        chargerWidgets.resetLabels?.();
        save("chargerLabels", {});
      }
      if (experiment && (installEpoch != null || experiment.start < installTs - 60)) {
        experiment = null;
        save("experiment", null);
      }
      save("journal", journal);
      save("acknowledged", acknowledged);
      save("careTracker", careTracker);
    }
    installEpoch = installTs;
    save("installEpoch", installEpoch);
    return true;
  }

  /* Local 7-day follow-up Care Tracker */
  let lastCareCardsById = new Map();

  function adoptCareCard(cardObj) {
    if (!cardObj) return;
    const cid = cardObj.id || cardObj.title;
    if (!cid) return;
    if (careTracker[cid]) {
      delete careTracker[cid];
    } else {
      careTracker[cid] = {
        adopted_ts: Math.floor(Date.now() / 1000),
        metric_key: cardObj.metric_key || null,
        baseline_value: cardObj.metric_value ?? null,
        metric_unit: cardObj.metric_unit || "",
        title: cardObj.title || cid,
      };
    }
    save("careTracker", careTracker);
  }

  function careFollowupMarkup(r) {
    const cid = r.id || r.title;
    const rec = cid ? careTracker[cid] : null;
    if (!rec) return "";
    const daysElapsed = Math.max(0, (Date.now() / 1000 - (rec.adopted_ts || 0)) / 86400);
    const unit = rec.metric_unit ? " " + rec.metric_unit : "";
    if (daysElapsed >= 7 && rec.baseline_value != null && r.metric_value != null) {
      const delta = r.metric_value - rec.baseline_value;
      if (delta < -0.05) {
        return `<span class="pill ok">Improved (${num(rec.baseline_value, 1)}${esc(unit)} -&gt; ${num(r.metric_value, 1)}${esc(unit)} after ${Math.floor(daysElapsed)}d)</span>`;
      }
      if (Math.abs(delta) <= 0.05) {
        return `<span class="pill info">Steady (${num(r.metric_value, 1)}${esc(unit)} after ${Math.floor(daysElapsed)}d)</span>`;
      }
      return `<span class="pill warn">Needs attention (${num(rec.baseline_value, 1)}${esc(unit)} -&gt; ${num(r.metric_value, 1)}${esc(unit)})</span>`;
    }
    return `<span class="pill info">Tracking (${Math.floor(daysElapsed)}d / 7d${rec.baseline_value != null ? `, baseline ${num(rec.baseline_value, 1)}${esc(unit)}` : ""})</span>`;
  }

  function careCardsMarkup(rows, legacyJournal = false) {
    if (!rows?.length) {
      return empty(
        "No risky charging or thermal pattern detected in observed windows. Keep macOS Optimized Battery Charging or an 80% desk limit active."
      );
    }
    rows.forEach((r) => {
      const cid = r.id || r.title;
      if (cid) lastCareCardsById.set(cid, r);
    });
    return `<div class="care-grid">${rows
      .map((r) => {
        const cid = r.id || r.title || "care";
        const tracked = !!careTracker[cid];
        const url = /^https:\/\//.test(r.source_url || "")
          ? `<a href="${esc(r.source_url)}" target="_blank" rel="noopener noreferrer">Source guidance</a>`
          : "";
        const target = Object.hasOwn(renderers, r.target_tab)
          ? `<button type="button" data-go="${esc(r.target_tab)}">Open ${esc(r.target_tab)}</button>`
          : "";
        const trackBtn = `<button type="button" data-care-adopt="${esc(cid)}" aria-pressed="${tracked}">${tracked ? "Stop 7d tracking" : "Adopt & track (7d)"}</button>`;
        const journalBtn = legacyJournal
          ? `<button type="button" data-journal="${esc(r.title)}" aria-pressed="${!!journal[r.title]}">${journal[r.title] ? "Undo completion" : "Mark complete"}</button>${journal[r.title] ? `<span class="muted">Completed ${tsLabel(journal[r.title])}</span>` : ""}`
          : "";
        const sev = r.severity || "info";
        return `<article class="care-card ${esc(sev)}">
          <div class="care-head">
            <h3>${esc(r.title)}</h3>
            <div>
              ${careFollowupMarkup(r)}
              <span class="pill ${sev === "high" ? "warn" : "info"}">${esc(sev === "high" ? "Priority" : sev === "medium" ? "Recommended" : "Context")}</span>
            </div>
          </div>
          ${r.avoid_rule ? `<div class="avoid-banner">What to avoid: ${esc(r.avoid_rule)}</div>` : ""}
          <p class="note">${esc(r.body || "")}</p>
          ${r.action ? `<p>${esc(r.action)}</p>` : ""}
          <div class="care-actions">${trackBtn}${target}${journalBtn}${url}</div>
        </article>`;
      })
      .join("")}</div>`;
  }

  function updateControls(d) {
    if (!$("#awake").disabled) $("#awake").checked = !!d.awake;
    const c = d.charge_limit || {};
    $("#cl-status").textContent =
      c.holding === true
        ? c.level != null
          ? `Charge limit ${c.level}% active`
          : "Charge-holding policy active"
        : c.holding === false
          ? "Charge-holding policy inactive"
          : c.source === "on_battery"
            ? "Charge limit reported only on AC"
            : "Charging policy unavailable";
    $("#cl-status").title =
      c.level != null
        ? `Native macOS charge limit: ${c.level}%.`
        : "Configured charge percentage is not available. Open Battery settings to check it.";
  }

  function warningCards(d) {
    const rows = [
      ...(d.radio_warnings || []).map((r) => ({
        ...r,
        key: `radio-${r.ts}`,
        label: "Radio observation",
        text: r.reason,
      })),
      ...(d.dark_wakes || []).map((r) => ({
        ...r,
        key: `wake-${r.ts}`,
        label: "Sleep-gap drain",
        text: `${r.reason || "Observed battery use during a sleep gap"}. ${wh(r.wh_drained)} estimated gap energy from charge-level drop${r.duration_sec >= 60 ? ` over ${duration(r.duration_sec / 60)}` : ""}. ${(r.culprits || []).map((c) => `${c.proc}: ${c.why}`).join("; ")}`,
      })),
    ];
    return rows
      .filter((r) => !dismissed.has(r.key))
      .slice(0, 5)
      .map(
        (r) =>
          `<div class="notice"><button type="button" data-dismiss="${esc(r.key)}" aria-label="Dismiss ${esc(r.label)}">Dismiss</button><strong>${esc(r.label)}</strong><p>${esc(r.text)}</p><span class="muted">${tsLabel(r.ts)}. Associated activity is evidence, not proof of cause.</span></div>`
      )
      .join("");
  }

  async function renderNow(id) {
    const d = await json("/api/now?reserve=" + reserve);
    if (id !== renderId) return;
    lastNow = d;
    updateControls(d);
    const s = d.sample || {},
      c = d.component || {},
      h = d.health || {},
      r = d.runtime || {},
      chg = d.charger_current,
      sw = d.latest_sleep_window;
    const componentFresh = c.ts_minute != null && Date.now() / 1000 - c.ts_minute <= 180;
    const componentNote =
      c.ts_minute == null
        ? "No chip reading is available."
        : `Chip reading ${tsLabel(c.ts_minute)}${componentFresh ? "" : "; older than 3 minutes, not current"}.`;
    const direction =
      s.watts == null
        ? "Battery power unavailable"
        : s.watts > 0
          ? `${num(s.watts, 1, " W")} entering the battery`
          : s.watts < 0
            ? `${num(Math.abs(s.watts), 1, " W")} leaving the battery`
            : "No net battery power (0.0 W)";
    const states = {
      warming_up: "Collecting a continuous 5-minute battery window",
      stale: "Recent battery readings are unavailable",
      on_ac: "Runtime estimate pauses while connected to AC",
      at_reserve: `At or below the ${reserve}% reserve`,
      unavailable: "Not enough usable discharge data",
    };
    const runtime =
      r.status === "ok" ? `${duration(r.minutes_low)} - ${duration(r.minutes_high)}` : states[r.status] || "Runtime unavailable";

    const liveChargerBanner =
      chg?.on_ac && (chg.workload_verdict || chg.speed_verdict)
        ? `<section class="evidence-details" style="margin-bottom:18px"><div class="charger-title"><strong>Connected source: ${esc(chg.description || "External power")} (${num(chg.capability_w, 0, " W")})</strong><button type="button" data-go="charging">Inspect setup</button></div>${chargerWidgets.verdictPairHtml(chg.workload_verdict, chg.speed_verdict)}</section>`
        : "";

    const sleepNote =
      sw && sw.pct_per_hour != null
        ? `<p class="note">Last recorded sleep standby: <strong>${num(sw.pct_per_hour, 2, "%/h")}</strong> over ${duration((sw.sleep_sec || sw.wall_sec || 0) / 60)}. <button type="button" data-go="report">Open Battery Report</button></p>`
        : "";

    paint(
      id,
      heading(
        "Right now",
        `${s.ts == null ? "Awaiting first battery reading" : s.on_ac ? (s.is_charging ? "Connected to AC, charging" : "Connected to AC, holding") : "Running on battery"} | Last reading ${tsLabel(s.ts)}`
      ) +
        `<section class="hero"><div class="charge-visual" role="img" aria-label="Battery ${num(s.soc_pct, 0, "%")}, reserve ${reserve}%"><div class="battery-track"><div class="battery-fill" style="height:${Math.max(0, Math.min(100, s.soc_pct || 0))}%"></div><div class="reserve-line" style="bottom:${reserve}%"></div></div><div class="charge-value"><div class="number">${num(s.soc_pct, 0, "%")}</div><p class="muted">${direction}</p></div></div><div class="runtime-panel"><div class="k">Estimated time to ${reserve}% reserve</div><div class="runtime">${runtime}</div><p class="note">${r.status === "ok" ? `Recent-load scenarios over ${num(r.window_minutes, 1)} minutes; median ${duration(r.minutes_median)}. Scenario range, not a guarantee.` : "An estimate appears after enough uninterrupted battery use."}</p><div class="rangebar compact"><span class="k">Keep in reserve</span>${[10, 20, 30].map((v) => `<button type="button" data-reserve="${v}" aria-pressed="${v === reserve}" class="${v === reserve ? "active" : ""}">${v}%</button>`).join("")}</div></div></section>` +
        liveChargerBanner +
        `<div class="goal-strip"><label for="goal-duration">I need to keep going for</label><input id="goal-duration" type="number" min="${goalUnit === "hours" ? 0.25 : 15}" max="${goalUnit === "hours" ? 24 : 1440}" step="${goalUnit === "hours" ? 0.25 : 15}" value="${goalUnit === "hours" ? goalMinutes / 60 : goalMinutes}"><select id="goal-unit" aria-label="Duration unit"><option value="hours" ${goalUnit === "hours" ? "selected" : ""}>hours</option><option value="minutes" ${goalUnit === "minutes" ? "selected" : ""}>minutes</option></select><p id="goal-result" class="note">${goalResult(d)}</p></div>` +
        `<div class="bento-grid">
          ${bentoCard(4, "Current raw capacity", num(h.max_capacity_pct, 1, "%"), "Relative to design capacity; single readings fluctuate.")}
          ${bentoCard(4, "Battery temperature", sensorValue(s.temp_c, "battery_temp", 1, " C"), s.temp_c == null ? sensorNote(null, "battery_temp", "Sensor not currently reported.") : "Pack sensor; sustained >=35 C at high SoC accelerates wear.")}
          ${bentoCard(4, componentFresh ? "Chip package power" : "Last chip package power", num(c.package_mw == null ? null : c.package_mw / 1000, 1, " W"), componentNote + " Excludes display and ports.")}
          ${bentoCard(6, "Display brightness", num(s.brightness_pct, 0, "%"), d.display_context?.external_display_count ? `${d.display_context.external_display_count} external display(s) attached${d.display_context.clamshell_closed ? " (clamshell closed)" : ""}.` : "Built-in display backlight setting.")}
          ${bentoCard(6, "Cell voltage balance", h.cell_voltage_mv?.length ? num(Math.max(...h.cell_voltage_mv) - Math.min(...h.cell_voltage_mv), 0, " mV spread") : sensorValue(null, "cells"), h.cell_voltage_mv?.length ? `Cells ${h.cell_voltage_mv.map(volts).join(" / ")}.` : sensorNote(null, "cells", "Cell voltages not reported yet."))}
        </div>` +
        sleepNote +
        `<p class="note">${esc(componentNote)} Chip temperature: ${sensorInline(c.soc_temp_c, "chip_temp", 1, " C")}. SSD: ${sensorInline(c.ssd_temp_c, "ssd_temp", 1, " C")}. Thermal pressure: ${esc(c.thermal_pressure || "unavailable")}.</p>` +
        (d.devices?.length
          ? `<p class="note">Connected Bluetooth peripherals: ${d.devices.map((x) => `${esc(x.name)} ${num(x.battery_pct, 0, "%")}`).join("; ")}.</p>`
          : "") +
        warningCards(d) +
        `<h2>App activity in the last hour</h2><p class="note">${attributionNote}</p>${table(["App or process", "Estimated chip energy"], appRows(d.top_apps || [], false))}<button type="button" data-go="usage">Explore full Usage &amp; Timeline</button>`
    );
  }

  function goalResult(d) {
    const r = d?.runtime || {};
    if (r.status !== "ok") return "A goal comparison needs a current battery runtime estimate. No guaranteed runtime.";
    if (goalMinutes <= r.minutes_low) {
      return `Recent-load scenarios cover your ${duration(goalMinutes)} goal before the ${reserve}% reserve. Workload can change; this is not a guarantee.`;
    }
    if (goalMinutes <= r.minutes_high) {
      return `Your ${duration(goalMinutes)} goal is within the scenario range. Lighter use may help; runtime is not guaranteed.`;
    }
    return `Your ${duration(goalMinutes)} goal exceeds the recent-load range. Reduce activity or plan a charge; runtime is not guaranteed.`;
  }

  function experimentMarkup() {
    const x = experiment;
    const phase = !x ? 0 : !x.split ? 1 : !x.end ? 2 : 3;
    const elapsed = x ? Math.max(0, (Date.now() / 1000 - (x.split || x.start)) / 60) : 0;
    return `<section class="experiment"><div><p class="eyebrow">Controlled A/B check</p><h2>Does one change make a difference?</h2><p class="note">Stay on battery. Keep the same workload and display brightness in both intervals; change just one thing between them. Each interval needs at least 5 minutes.</p></div><ol class="steps">${["Baseline", "Make one change", "Observe after", "Compare"].map((v, i) => `<li class="${i <= (phase === 1 ? 0 : phase) ? "current" : ""}">${v}</li>`).join("")}</ol>${phase === 0 ? `<label class="check-line"><input id="experiment-ready" type="checkbox" ${experimentReady ? "checked" : ""}> I can keep the workload and brightness comparable</label><button type="button" id="experiment-start" ${experimentReady ? "" : "disabled"}>Start baseline</button>` : `<p class="note">Baseline started ${tsLabel(x.start)}${x.split ? `. After-change interval started ${tsLabel(x.split)}` : ""}. ${phase < 3 ? `${num(elapsed, 1)} minutes in this interval.` : "Both intervals complete."}</p>${phase === 1 ? `<button type="button" data-experiment="split" ${elapsed < 5 ? "disabled" : ""}>I made one change - start after interval</button>` : phase === 2 ? `<button type="button" data-experiment="finish" ${elapsed < 5 ? "disabled" : ""}>Finish and compare</button>` : `<div id="experiment-result" role="status">Loading comparison...</div>`}<button type="button" data-experiment="cancel">${phase === 3 ? "Start over" : "Cancel experiment"}</button>`}<p class="local-note">Boundaries are saved only in this browser. Telemetry is retained for 48 hours.</p></section>`;
  }

  async function loadExperimentResult(id) {
    if (!experiment?.end) return;
    const x = experiment;
    if (Date.now() / 1000 - x.start > 48 * 3600) {
      if (id === renderId && $("#experiment-result")) {
        $("#experiment-result").textContent =
          "This experiment is outside the 48-hour telemetry retention window. Start over to collect a new comparison.";
      }
      return;
    }
    try {
      const d = await json(`/api/experiment?start=${x.start}&split=${x.split}&end=${x.end}`);
      if (id !== renderId || !$("#experiment-result")) return;
      $("#experiment-result").innerHTML = `<div class="grid cols-3">${card("Before", num(d.before?.average_watts, 1, " W"), `${num((d.before?.observed_h || 0) * 60, 1)} observed minutes`)}${card("After", num(d.after?.average_watts, 1, " W"), `${num((d.after?.observed_h || 0) * 60, 1)} observed minutes`)}${card("Observed power change", d.status === "comparable" ? signed(d.power_change_pct) : "Comparison withheld", "Different activity may explain any difference.")}</div><p class="note">${esc((d.reasons || []).join(" "))} Brightness: ${num(d.before?.avg_brightness, 0, "%")} before / ${num(d.after?.avg_brightness, 0, "%")} after.</p>`;
    } catch (_) {
      if (id === renderId && $("#experiment-result")) {
        $("#experiment-result").textContent =
          "Comparison unavailable. Refresh this view to retry; saved boundaries are intact.";
      }
    }
  }

  async function renderAdvisor(id) {
    const d = await json("/api/advisor");
    if (id !== renderId) return;
    paint(
      id,
      heading(
        "Battery care & experiments",
        "Last 30 days. Evidence-backed actions to slow capacity wear, plus before/after power experiments."
      ) +
        `<div class="rangebar"><span class="k">My priority</span><button type="button" data-purpose="runtime" aria-pressed="${purpose === "runtime"}" class="${purpose === "runtime" ? "active" : ""}">Longer today</button><button type="button" data-purpose="care" aria-pressed="${purpose === "care"}" class="${purpose === "care" ? "active" : ""}">Battery longevity</button></div>` +
        (purpose === "runtime"
          ? `<article class="care-card info"><h3>Reduce active load, then verify</h3><p class="note">Review top chip consumers, lower display brightness if practical, and run a 5-minute experiment below.</p><div class="care-actions"><button type="button" data-go="now">Check runtime</button><button type="button" data-go="apps">Review app activity</button></div></article>`
          : "") +
        `<h2>What to avoid &amp; care actions</h2>` +
        careCardsMarkup(d.care_cards || d.recommendations || [], true) +
        `<details class="evidence-details"><summary>Habit factor breakdown (${num(d.observed_h ?? d.habits?.observed_h, 1, " h")} observed)</summary>${table(["Factor", "Points", "Observed evidence"], (d.components || []).map((c) => `<tr><td>${esc(c.name)}</td><td>${c.points == null ? "Unavailable" : `${num(c.points, 0)} / ${num(c.max, 0)}`}</td><td>${esc(c.why)}</td></tr>`).join(""))}</details>` +
        `<details class="evidence-details"><summary>Completed action journal (${Object.keys(journal).length})</summary>${Object.entries(journal).sort((x, y) => y[1] - x[1]).map(([key, ts]) => `<p class="note"><strong>${esc(key)}</strong> | ${tsLabel(ts)} <button type="button" data-journal="${esc(key)}">Undo</button></p>`).join("") || empty("No completed actions yet.")}</details><p class="local-note">Action journal and 7-day care tracking stay only in this browser.</p>${experimentMarkup()}`
    );
    await loadExperimentResult(id);
  }

  async function renderHistory(id) {
    const d = await json("/api/history?range=" + ranges.history);
    if (id !== renderId) return;
    if (
      !paint(
        id,
        heading(
          "Power & temperature timeline",
          "Proportional time axis with corroborated sleep/gap bands and isolated-point visibility."
        ) +
          rangebar("history") +
          timelineWidgets.markup(d, { range: ranges.history, showDetailLanes: true })
      )
    ) {
      return;
    }
    timelineWidgets.bind(d, { range: ranges.history, showDetailLanes: true });
  }

  function bindAppsControls(d) {
    const update = () => {
      const rows = (d || []).filter((a) => a.app.toLowerCase().includes(appSearch.toLowerCase()));
      const visible = showAllApps ? rows : rows.slice(0, 25);
      const container = $("#app-results");
      if (!container) return;
      container.innerHTML =
        table(
          ["App or process", "Estimated chip energy", "Share of selected total"],
          appRows(visible),
          `Showing ${visible.length} of ${rows.length} matching processes (${(d || []).length} total).`
        ) +
        (rows.length > 25
          ? `<button type="button" id="app-count-toggle" aria-expanded="${showAllApps}">${showAllApps ? "Show top 25" : "Show all"}</button>`
          : "");
    };
    update();
    $("#app-results")?.addEventListener("click", (e) => {
      if (!e.target.closest("#app-count-toggle")) return;
      showAllApps = !showAllApps;
      save("showAllApps", showAllApps);
      update();
    });
    $("#app-search")?.addEventListener("input", (e) => {
      appSearch = e.target.value;
      update();
    });
    $("#system-toggle")?.addEventListener("change", (e) => {
      includeSystem = e.target.checked;
      save("includeSystem", includeSystem);
      refresh(++renderId);
    });
  }

  function appsLensMarkup(recent, response) {
    return (
      (recent
        ? `<div class="rangebar compact"><span class="k">Power source filter (24h)</span>${[
            ["all", "All sources"],
            ["battery", "Battery"],
            ["ac", "AC"],
          ]
            .map(
              ([v, lbl]) =>
                `<button type="button" data-source="${v}" aria-pressed="${appSource === v}" class="${appSource === v ? "active" : ""}">${lbl}</button>`
            )
            .join("")}</div><p class="note">${esc(response?.apps_note || "Source-separated estimates use retained 24h samples; uncertain transitions stay in All sources.")}</p>`
        : `<p class="note">Historical rollups combine AC and battery. Switch to 24h for source-separated app estimates.</p>`) +
      `<div class="rangebar"><label for="app-search">Find an app</label><input id="app-search" type="search" value="${esc(appSearch)}" placeholder="App or process name">${recent ? "" : `<label><input id="system-toggle" type="checkbox" ${includeSystem ? "checked" : ""}> Include system categories</label>`}</div><p class="note">${attributionNote}</p><div id="app-results"></div>`
    );
  }

  async function renderApps(id) {
    const recent = ranges.apps === "24h";
    const response = await json(recent ? "/api/workbench?hours=24" : `/api/apps?range=${ranges.apps}&include_system=${includeSystem}`);
    const d = recent ? response.apps?.[appSource] || [] : response;
    if (
      !paint(
        id,
        heading(
          "Where chip energy goes",
          "Rank sampled CPU/GPU/ANE consumers and inspect background services."
        ) +
          rangebar("apps") +
          appsLensMarkup(recent, response)
      )
    ) {
      return;
    }
    bindAppsControls(d);
  }

  function visibleDailyRows(rows, installTs) {
    const list = rows || [];
    if (!Number.isFinite(installTs) || !list.length) return list;
    const minDay = new Date(installTs * 1000).toLocaleDateString("sv-SE");
    const filtered = list.filter((r) => r.day >= minDay || r.observed_h > 0);
    return filtered.length ? filtered : list;
  }

  function dailyChart(rows, installTs) {
    const vis = visibleDailyRows(rows, installTs);
    chart(
      "daily",
      [
        { label: "Battery out (Wh)", data: vis.map((r) => (r.observed_h > 0 ? r.wh_out : null)) },
        { label: "Battery in (Wh)", data: vis.map((r) => (r.observed_h > 0 ? r.wh_in : null)) },
      ],
      { scales: { y: { beginAtZero: true, title: { display: true, text: "Wh" } } } },
      "bar",
      vis.map((r) => dayLabel(r.day))
    );
  }

  async function renderEnergy(id) {
    const [d, recent] = await Promise.all([
      json("/api/insights?range=" + ranges.energy),
      json("/api/workbench?hours=24"),
    ]);
    const p = d.current, m = recent.matched || {};
    if (
      !paint(
        id,
        heading(
          "Energy through the battery",
          "Duration-weighted battery pack energy vs paired chip package power."
        ) +
          rangebar("energy") +
          `<div class="bento-grid">
            ${bentoCard(3, "Battery energy out", wh(p.wh_out), p.efc_out != null ? `${num(p.efc_out, 2)} eq. full cycles` : "")}
            ${bentoCard(3, "Battery energy in", wh(p.wh_in))}
            ${bentoCard(3, "Observed split", `${num(p.on_battery_h, 1)}h bat / ${num(p.on_ac_h, 1)}h AC`)}
            ${bentoCard(3, "Observed coverage", num(p.coverage_pct, 1, "%"), `${num(p.observed_h, 1)} hours collected`)}
          </div>` +
          `<p class="note">${coverageNote} ${esc(p.power_method || "")}</p>` +
          `<section class="evidence-panel"><p class="eyebrow">Paired observations | Last 24 hours</p><h2>Battery pack vs chip package</h2><div class="grid cols-3">${card("Battery discharge", num(m.battery_watts, 1, " W"), "Measured at the battery pack.")}${card("Chip package estimate", num(m.chip_watts, 1, " W"), "Sampled CPU+GPU+ANE activity.")}${card("Paired battery window", num(m.observed_h, 2, " h"), "Matched pure-battery collection.")}</div><p class="note">${esc(m.note || "Battery and chip sensors use different sampling cadences; display, SSD, Wi-Fi and USB ports account for non-chip draw.")}</p></section>` +
          (p.has_data
            ? `<h2>Daily observed energy</h2>${canvas("daily", "Daily battery charge and discharge energy in watt-hours")}<p class="note">Blank days have no observations. Low bars can reflect partial coverage rather than lighter load.</p>`
            : empty("No completed hourly observations in this range."))
      )
    ) {
      return;
    }
    if (p.has_data) dailyChart(p.daily);
  }

  function anomalyLabel(a) {
    const map = {
      __SYSTEM_THERMAL__: ["Thermal pressure", num(a.wh_today, 0, " min")],
      __SYSTEM_SLEEP_DRAIN__: ["Sleep-gap battery drop", num(a.wh_today, 1, "%")],
      __SYSTEM_RAPID_DISCHARGE__: ["High battery discharge", num(a.wh_today, 1, " W")],
      __SYSTEM_WEAK_CHARGER__: ["Battery drains while on AC", num(a.wh_today, 1, " W")],
      __SYSTEM_FULL_PLUGGED__: ["Extended high-charge hold", num(a.wh_today, 1, " h")],
      __SYSTEM_HOT_CHARGE__: ["Elevated charging temperature", num(a.wh_today, 1, " C")],
    };
    return map[a.app] || [a.app, `${wh(a.wh_today)} vs ${wh(a.wh_baseline)} baseline (${num(a.ratio, 1)}x)`];
  }

  function anomalyGroups(d, rng = ranges.anomalies) {
    const since = rng === "all" ? 0 : Date.now() / 1000 - (rng === "7d" ? 604800 : 86400);
    const grouped = new Map();
    (d || [])
      .filter((a) => a.ts >= since)
      .forEach((a) => {
        if (!grouped.has(a.app)) grouped.set(a.app, []);
        grouped.get(a.app).push(a);
      });
    return [...grouped.entries()]
      .map(([key, items]) => {
        items.sort((x, y) => y.ts - x.ts);
        return { key, items, latest: items[0].ts, first: items[items.length - 1].ts };
      })
      .sort((x, y) => y.latest - x.latest);
  }

  function updateAnomalyBadge(groups) {
    const open = groups.filter((g) => !(acknowledged[g.key] >= g.latest)).length;
    if ($("#anombadge")) $("#anombadge").textContent = open ? `(${open})` : "";
  }

  function anomaliesTableMarkup(groups) {
    const rows = groups
      .map((g) => {
        const a = g.items[0], [lbl, val] = anomalyLabel(a), ack = acknowledged[g.key] >= g.latest;
        return `<tr class="${ack ? "acknowledged" : ""}"><td><strong>${esc(lbl)}</strong><span class="process-note">${esc(processNote(a.app))}</span><span class="incident-state">${ack ? "Acknowledged" : "Needs review"}</span></td><td class="num">${g.items.length}</td><td>${tsLabel(g.first)}<span class="process-note">Latest ${tsLabel(g.latest)}</span></td><td>${esc(val)}</td><td><button type="button" data-ack="${esc(g.key)}" data-latest="${g.latest}" aria-pressed="${ack}">${ack ? "Undo" : "Acknowledge"}</button><details><summary>Evidence</summary>${g.items.map((item) => `<p class="note">${tsLabel(item.ts)}: ${esc(anomalyLabel(item)[1])}${item.detail?.culprits?.length ? `. Associated activity: ${item.detail.culprits.map((c) => esc(c.app)).join(", ")}` : ""}</p>`).join("")}</details></td></tr>`;
      })
      .join("");
    return table(["Event group", "Count", "First / latest", "Latest observation", "Review"], rows);
  }

  async function renderAnomalies(id) {
    const d = await json("/api/anomalies?since=0");
    if (id !== renderId) return;
    const groups = anomalyGroups(d);
    updateAnomalyBadge(groups);
    paint(
      id,
      heading("Events worth reviewing", "Grouped by app or system detector. Correlations are evidence, not a fault diagnosis.") +
        rangebar("anomalies") +
        `<p class="local-note">Acknowledgements stay in this browser. A newer event reopens the group.</p>` +
        anomaliesTableMarkup(groups)
    );
  }

  /* Consolidated Usage View (Timeline + Apps / Sleep & Gaps / Energy / Anomalies / Experiment lenses) */
  async function renderUsage(id) {
    const rng = ranges.usage;
    const recent24 = rng === "24h";
    const [hist, insightsData, workbenchData, appsList, anomList] = await Promise.all([
      json("/api/history?range=" + rng),
      json("/api/insights?range=" + rng),
      json("/api/workbench?hours=24"),
      recent24 ? Promise.resolve([]) : json(`/api/apps?range=${rng === "90d" ? "30d" : rng}&include_system=${includeSystem}`),
      json("/api/anomalies?since=0"),
    ]);
    if (id !== renderId) return;

    const groups = anomalyGroups(anomList, rng === "24h" ? "24h" : "7d");
    updateAnomalyBadge(anomalyGroups(anomList, "24h"));

    const sublensBar = `<div class="sublens-bar" role="tablist" aria-label="Usage detail lens">
      ${[
        ["apps", "Top apps & processes"],
        ["sleep", `Sleep & gaps (${(hist.sleep_windows || []).length})`],
        ["energy", "Energy & chip split"],
        ["anomalies", `Anomalies (${groups.length})`],
        ["experiment", "A/B experiment"],
      ]
        .map(
          ([k, lbl]) =>
            `<button type="button" data-usage-lens="${k}" aria-pressed="${usageLens === k}" class="${usageLens === k ? "active" : ""}">${esc(lbl)}</button>`
        )
        .join("")}
    </div>`;

    let lensHtml = "";
    const p = insightsData.current;
    const m = workbenchData.matched || {};
    if (usageLens === "apps") {
      lensHtml = `<h2>Where chip energy goes</h2>${appsLensMarkup(recent24, workbenchData)}`;
    } else if (usageLens === "sleep") {
      const swRows = (hist.sleep_windows || [])
        .map(
          (w) =>
            `<tr><td>${tsLabel(w.start_ts)}</td><td>${tsLabel(w.end_ts)}</td><td class="num">${duration((w.sleep_sec || w.wall_sec || 0) / 60)}</td><td class="num">${num(w.soc_start, 0, "%")} -&gt; ${num(w.soc_end, 0, "%")}</td><td class="num">${num(w.pct_per_hour, 2, "%/h")}</td><td>${esc(w.top_reason || "Normal standby")}</td></tr>`
        )
        .join("");
      lensHtml = `<h2>Standby sleep windows</h2><p class="note">Corroborated via kernel monotonic vs wall-clock delta so true Mac sleep is separated from collector restarts.</p>${table(["Slept at", "Woke at", "Sleep duration", "SoC change", "Standby rate", "Wake context"], swRows)}`;
    } else if (usageLens === "energy") {
      lensHtml = `<h2>Energy balance &amp; paired power</h2>
        <div class="bento-grid">
          ${bentoCard(3, "Battery energy out", wh(p.wh_out), p.efc_out != null ? `${num(p.efc_out, 2)} eq. cycles` : "")}
          ${bentoCard(3, "Battery energy in", wh(p.wh_in))}
          ${bentoCard(3, "Battery vs chip (24h)", `${num(m.battery_watts, 1, " W")} / ${num(m.chip_watts, 1, " W")}`, `${num(m.observed_h, 2)} h paired pure-battery window`)}
          ${bentoCard(3, "Observed coverage", num(p.coverage_pct, 1, "%"), `${num(p.observed_h, 1)} h collected`)}
        </div>
        ${p.has_data ? canvas("daily", "Daily battery charge and discharge energy in watt-hours") : empty("No completed hourly observations yet.")}`;
    } else if (usageLens === "anomalies") {
      lensHtml = `<h2>Observed anomalies</h2>${anomaliesTableMarkup(groups)}`;
    } else {
      lensHtml = experimentMarkup();
    }

    if (
      !paint(
        id,
        heading(
          "Usage, timeline & diagnostics",
          "Inspect synchronized charge, power, chip domains, temperatures, standby sleep, and process attribution across one shared window."
        ) +
          rangebar("usage") +
          timelineWidgets.markup(hist, { range: rng, showDetailLanes: true }) +
          sublensBar +
          lensHtml
      )
    ) {
      return;
    }

    timelineWidgets.bind(hist, { range: rng, showDetailLanes: true });
    if (usageLens === "apps") {
      const appData = recent24 ? workbenchData.apps?.[appSource] || [] : appsList;
      bindAppsControls(appData);
    } else if (usageLens === "energy" && p.has_data) {
      dailyChart(p.daily);
    } else if (usageLens === "experiment") {
      await loadExperimentResult(id);
    }
  }

  const volts = (mv) => num(mv == null ? null : mv / 1000, 3, " V");
  const amps = (ma) => num(ma == null ? null : Math.abs(ma) / 1000, 2, " A");

  function batteryRecord(h) {
    const c = h.cells || {}, l = h.lifetime;
    const cells = c.voltages_mv?.length
      ? c.voltages_mv.map((mv, i) => card(`Cell ${i + 1}`, volts(mv))).join("") +
        card("Cell spread", num(c.spread_mv, 0, " mV"), "Highest minus lowest cell right now.")
      : card("Cell voltages", sensorValue(null, "cells"), sensorNote(null, "cells", "Not reported yet."));
    const years = l?.operating_time_hours == null ? null : l.operating_time_hours / 24 / 365.25;
    const life = l
      ? [
          card("Temperature range", `${num(l.lifetime_temp_min, 0, " C")} to ${num(l.lifetime_temp_max, 0, " C")}`, `Average ${num(l.lifetime_temp_avg, 1, " C")}.`),
          card("Gauge operating time", num(l.operating_time_hours, 0, " h"), years == null ? "Counts every hour, including sleep." : `About ${num(years, 1)} years; includes sleep.`),
          card("Highest currents", `${amps(l.lifetime_max_charge_ma)} in / ${amps(l.lifetime_max_discharge_ma)} out`, "Peak charge and discharge current."),
          card("Pack voltage range", `${volts(l.lifetime_pack_min_mv)} to ${volts(l.lifetime_pack_max_mv)}`),
          card("Cell voltage range", `${volts(l.lifetime_cell_min_mv)} to ${volts(l.lifetime_cell_max_mv)}`, "Lowest and highest single-cell voltage."),
        ].join("")
      : card("Lifetime record", sensorValue(null, "lifetime"), sensorNote(null, "lifetime", "Not reported yet."));
    return `<details id="health-record-details" class="evidence-details"><summary>Battery cells &amp; controller lifetime record</summary><h2>Battery cells</h2><div class="grid cols-4">${cells}</div><p class="note">Instant cell voltages from the battery controller (SMC). Spread naturally widens under load and high-current charging.</p><h2>Lifetime record</h2><div class="grid cols-3">${life}</div><p class="note">Controller extremes across the pack's life, including before batmon was installed.</p></details>`;
  }

  function healthCards(h) {
    const checked =
      h.macos_checked_ts == null
        ? "macOS assessment check time unavailable."
        : `macOS assessment checked ${tsLabel(h.macos_checked_ts)}.`;
    const seriesBadge =
      (h.battery_series_count || 1) > 1
        ? ` Segmented to active battery pack (${esc(h.battery_id || "current")}; ${h.battery_series_count} packs in history).`
        : "";
    return `<div class="bento-grid">
      ${bentoCard(6, "macOS maximum capacity", num(h.macos_capacity_pct, 0, "%"), `Condition: ${h.macos_condition || "Unavailable"}. ${checked}`)}
      ${bentoCard(6, "7-day raw sensor median", num(h.median_7d_pct ?? h.current_raw_pct, 1, "%"), `Latest raw reading: ${num(h.current_raw_pct, 1, "%")} (${signed(h.change_pp, " pp")} vs prior week).`)}
      ${bentoCard(4, "Current raw sensor capacity", num(h.current_raw_pct, 1, "%"), "Instant AppleSmartBattery NominalChargeCapacity / DesignCapacity.")}
      ${bentoCard(4, "macOS battery condition", h.macos_condition || "Unavailable", "System Settings > Battery diagnostic state.")}
      ${bentoCard(4, "Cycle count", `${num(h.cycle_count, 0)}${h.design_cycle_count ? ` / ${h.design_cycle_count}` : ""}`, "Cumulative 100% discharge equivalents, not plug events.")}
    </div>
    <p class="note">${esc(checked)}${seriesBadge} Raw sensor capacity moves +/-1-2% with temperature and fuel-gauge recalibration; follow multi-week medians rather than single-day dips.</p>`;
  }

  function cellHistoryMarkup(d) {
    const rows = d.points || [], valid = rows.filter((r) => r.spread_avg_mv != null);
    const last = valid.at(-1);
    return `<details id="health-cells-details" class="evidence-details" open><summary>Cell voltage balance &amp; C-rate diagnostics</summary><section class="evidence-panel" style="border-top:0;margin-top:8px;padding-top:4px"><h2>Cell history</h2>${rangebar("health")}
      <p class="note">${esc(d.note || "Validated cell balance history across low-load and active intervals.")}</p>
      <div class="grid cols-4">${card("Latest bucket mean", num(last?.spread_avg_mv, 1, " mV"), last ? `Bucket starts ${tsLabel(last.ts)}.` : "Waiting for validated cell readings.")}${card("Cell readings", num(d.cell_samples, 0), `Of ${num(d.sample_count, 0)} recorded samples.`)}${card("Low-load readings", num(d.low_load_samples, 0), "Rest-like comparison subset.")}${card("Internal resistance", "Not verified", d.resistance?.note || "Withheld until controller units are cross-checked.")}</div>
      ${d.status === "awaiting_collector" ? `<div class="notice">The collector needs the updated version before it can store cell history.</div>` : ""}
      ${d.status === "service_update_required" ? `<div class="notice">The running web service has not loaded cell history. Restart batmon to enable it.</div>` : ""}
      ${valid.length ? canvas("cell-spread", "Cell voltage spread: mean, sampled maximum and low-load subset in millivolts") : empty("No cell history in this range. Missing readings are not zero imbalance.")}
      ${rows.some((r) => r.cell1_mv != null) ? `<h3>Individual cell voltages</h3>${canvas("cell-volts", "Average voltage of each reported cell")}` : ""}
      ${rows.some((r) => r.c_rate_avg != null) ? `<h3>Load and charge context</h3>${canvas("cell-load", "Design-normalized current in C and state of charge in percent")}` : ""}
      ${rows.some((r) => r.temp_avg_c != null) ? `<h3>Battery sensor temperature</h3>${canvas("cell-temp", "Mean and sampled maximum battery temperature")}` : ""}
    </section></details>`;
  }

  function cellHistoryCharts(d) {
    const rows = d.points || [], gap = d.resolution_sec || 300;
    const draw = (id, specs, unit, opts) =>
      chart(
        id,
        specs.map(([lbl, key]) => ({ label: lbl, data: series(rows, key, gap), pointRadius: 2 })),
        opts || timeOptions(unit)
      );
    if (rows.some((r) => r.spread_avg_mv != null)) {
      draw("cell-spread", [["Mean spread", "spread_avg_mv"], ["Sampled maximum", "spread_max_mv"], ["Low-load mean", "low_load_avg_mv"]], "mV", timeOptions("mV", { beginAtZero: true }));
    }
    if (rows.some((r) => r.cell1_mv != null)) {
      const specs = [1, 2, 3, 4].filter((i) => rows.some((r) => r[`cell${i}_mv`] != null)).map((i) => [`Cell ${i}`, `cell${i}_mv`]);
      draw("cell-volts", specs, "mV");
    }
    if (rows.some((r) => r.c_rate_avg != null)) {
      const options = timeOptions("Design C-rate", { beginAtZero: true });
      options.scales.soc = { position: "right", min: 0, max: 100, title: { display: true, text: "Charge %" }, grid: { drawOnChartArea: false } };
      chart("cell-load", [{ label: "Mean |current| / design", data: series(rows, "c_rate_avg", gap), pointRadius: 2 }, { label: "Sampled maximum C-rate", data: series(rows, "c_rate_max", gap), pointRadius: 2 }, { label: "Mean charge %", data: series(rows, "soc_avg_pct", gap), yAxisID: "soc", borderDash: [4, 4], pointRadius: 2 }], options);
    }
    if (rows.some((r) => r.temp_avg_c != null)) {
      draw("cell-temp", [["Mean battery temperature", "temp_avg_c"], ["Sampled maximum", "temp_max_c"]], "C");
    }
  }

  function healthDiagnostics(d = {}) {
    const bt = d.backtest || {};
    return `<details class="evidence-details"><summary>Capacity step context &amp; forecast validation</summary><p class="note">${esc(d.note || "Capacity shifts often reflect SMC recalibration after macOS updates or full cycles rather than sudden chemical wear.")}</p>${table(["Observed shift", "Raw change", "Context"], (d.shifts || []).map((s) => `<tr><td>${esc(s.day)}</td><td>${signed(s.change_pp, " pp")}</td><td>${esc(s.reason)}</td></tr>`).join(""))}<div class="grid cols-3">${card("Out-of-sample validation", bt.mae_pp != null ? num(bt.mae_pp, 2, " pp mean error") : "Withheld", bt.note || "A stable observed trend is required.")}${card("Constant-median baseline", num(bt.baseline_mae_pp, 2, " pp mean error"), bt.status === "not_improved" ? "Trend did not beat flat median baseline." : "Held-out comparison error.")}${card("Validation windows", num(bt.windows, 0))}</div></details>`;
  }

  async function renderHealth(id) {
    const [d, advice, cells] = await Promise.all([
      json("/api/insights?range=7d"),
      json("/api/advisor"),
      json("/api/health/cells?range=" + ranges.health).catch((error) => {
        if (error.status !== 404) throw error;
        return { status: "service_update_required", points: [] };
      }),
    ]);
    if (id !== renderId) return;
    const h = d.health;
    const hasCapHistory = (h.weekly?.length || 0) > 0 || (h.daily_raw?.length || 0) > 0;
    const osPinsNote = (h.os_markers || []).length
      ? ` macOS build markers recorded: ${h.os_markers.map((m) => `${esc(m.os_build)} (${esc(m.day)})`).join(", ")}.`
      : "";
    const cycleRef = h.design_cycle_count || 1000;

    if (
      !paint(
        id,
        heading(
          "Battery health & longevity",
          "Compare macOS Battery Health with raw SMC capacity medians, cycle trajectory, and cell balance."
        ) +
          healthCards(h) +
          `<p class="note">${num(h.points, 0)} daily snapshots spanning ${num(h.span_days, 0)} days.${osPinsNote}</p>` +
          (hasCapHistory
            ? `<h2>Weekly raw sensor median &amp; capacity trajectory</h2>${canvas("health", "Battery capacity history: weekly raw median, daily raw snapshots and macOS reported capacity")}`
            : empty("Capacity trajectory will appear after the first daily health snapshot.")) +
          `<div class="notice"><strong>Long-term forecast: ${h.forecast_status === "ok" ? "trend passes quality gate" : "withheld"}</strong><p>${esc(h.forecast_reason || "Not enough multi-week observations to extrapolate reliably.")}</p><span class="muted">Withholding noisy extrapolation protects against false alarms during gauge recalibration.</span></div>` +
          (h.cycle_history?.length
            ? `<h2>Charge cycle count</h2>${canvas("cycles", "Observed battery charge cycle count over time")}<p class="note">Apple lists a ${cycleRef}-cycle design reference for this Mac generation. <a href="https://support.apple.com/en-ie/102888" target="_blank" rel="noopener noreferrer">Apple cycle guidance</a> | <a href="https://support.apple.com/en-in/108376" target="_blank" rel="noopener noreferrer">Battery service guidance</a></p>`
            : empty("Cycle count history will appear as daily snapshots accumulate.")) +
          cellHistoryMarkup(cells) +
          batteryRecord(h) +
          healthDiagnostics(h.diagnostics) +
          `<h2>Care actions to slow capacity wear</h2>${careCardsMarkup(advice.care_cards || advice.recommendations || [])}`
      )
    ) {
      return;
    }

    if (hasCapHistory) {
      const capDatasets = [];
      if (h.weekly?.length) {
        capDatasets.push({
          label: "Weekly raw sensor median %",
          data: series(h.weekly.map((r) => ({ ts: Date.parse(r.day + "T12:00:00") / 1000, capacity_pct: r.capacity_pct })), "capacity_pct", 8 * 86400),
          pointRadius: h.weekly.length < 3 ? 3.5 : 2,
        });
      }
      if (h.native_history?.length) {
        capDatasets.push({
          label: "macOS reported %",
          data: series(h.native_history.map((r) => ({ ts: Date.parse(r.day + "T12:00:00") / 1000, macos_capacity_pct: r.macos_capacity_pct })), "macos_capacity_pct", 8 * 86400),
          stepped: true,
          pointRadius: h.native_history.length < 3 ? 3.5 : 0,
        });
      }
      if (h.daily_raw?.length) {
        capDatasets.push({
          label: "Daily raw reading %",
          data: h.daily_raw.map((r) => ({ x: Date.parse(r.day + "T12:00:00") / 1000, y: r.capacity_pct })),
          showLine: false,
          pointRadius: 2.5,
        });
      }
      chart("health", capDatasets, timeOptions("% of design"));
    }

    if (h.cycle_history?.length) {
      chart(
        "cycles",
        [
          {
            label: "Observed cycle count",
            data: series(h.cycle_history.map((r) => ({ ts: Date.parse(r.day + "T12:00:00") / 1000, cycle_count: r.cycle_count })), "cycle_count", 2 * 86400),
            pointRadius: h.cycle_history.length < 3 ? 3.5 : 2,
          },
        ],
        timeOptions("Cycles", { beginAtZero: true })
      );
    }
    cellHistoryCharts(cells);
  }

  let chargerDays = 30;
  async function renderCharging(id) {
    const [d, h, recent, chargerData] = await Promise.all([
      json("/api/charging"),
      json("/api/habits"),
      json("/api/workbench?hours=24"),
      json(`/api/chargers?days=${chargerDays}`).catch((error) => {
        if (error.status !== 404) throw error;
        return { available: false, service_update_required: true, current: null, sessions: [], patterns: [], days: chargerDays };
      }),
    ]);
    if (id !== renderId) return;
    const ex = recent.exposure || {};
    const a = d.aggregates || {};
    const sessions = (d.sessions || []).filter((s) => !hideShort || s.ended == null || s.ended - s.started >= 300);
    const rows = sessions
      .slice(0, 100)
      .map(
        (s) =>
          `<tr><td>${esc({ battery: "Battery", charging: "AC, charging", full: "AC, holding" }[s.kind] || s.kind)}</td><td>${tsLabel(s.started)}</td><td>${s.ended == null ? "Open segment" : duration((s.ended - s.started) / 60)}</td><td>${num(s.soc_start, 0, "%")} to ${num(s.soc_end, 0, "%")}</td><td class="num">${wh(s.wh)}</td></tr>`
      )
      .join("");

    if (
      !paint(
        id,
        heading(
          "Charging setups & dual verdicts",
          "Evaluate each monitor, dock, MagSafe or USB-C adapter separately for workload support and recharge speed."
        ) +
          chargerWidgets.markup(chargerData) +
          `<details id="charging-legacy" class="evidence-details"><summary>30-day charge-level exposure &amp; power-state segments</summary>` +
          `<div class="grid cols-3">${card("Observed battery segments", num((a.battery_sec || 0) / 3600, 1, " h"))}${card("Observed AC segments", num((a.ac_sec || 0) / 3600, 1, " h"))}${card("High-charge exposure (>=95%)", num(h.full_pct_of_ac, 1, "% of AC"), h.high_soc_warm_h != null ? `${num(h.high_soc_warm_h, 1, " h")} warm (>=35 C) at >=90%` : "Noncharging AC >=95%.")}${card("Low-charge episodes (<10%)", num(h.deep_discharges, 0), "Re-arms after recovery to 20%.")}${card("Cycles added (30d)", num(h.cycles_30d, 0))}${card("Average charging power", num(a.avg_charge_watts, 1, " W"))}</div>` +
          `<section class="evidence-panel"><p class="eyebrow">Observed charge exposure | Last 24 hours</p><h2>Time at higher state of charge</h2><div class="grid cols-4">${card("At least 80%", num(ex.above_80_h, 2, " h"))}${card("At least 90%", num(ex.above_90_h, 2, " h"))}${card("At least 95%", num(ex.above_95_h, 2, " h"))}${card("Charging temperature", sensorValue(ex.avg_charging_temp_c, "battery_temp", 1, " C"), sensorNote(ex.avg_charging_temp_c, "battery_temp", `${num(ex.charging_temp_observed_h, 2)} charging hours with sensor`))}</div></section>` +
          `<h2>Recent segments</h2><label><input id="short-toggle" type="checkbox" ${hideShort ? "checked" : ""}> Hide closed segments shorter than 5 minutes</label>${table(["Power state", "Start", "Duration", "Charge", "Battery energy"], rows)}</details>`
      )
    ) {
      return;
    }
    if (!chargerData.available && $("#charging-legacy")) $("#charging-legacy").open = true;
    await chargerWidgets.bind(chargerData, {
      json,
      isCurrent: () => id === renderId,
      refresh: () => refresh(++renderId),
      setDays: (n) => (chargerDays = n),
    });
    if (id !== renderId) return;
    $("#short-toggle")?.addEventListener("change", (e) => {
      hideShort = e.target.checked;
      save("hideShort", hideShort);
      switchTab("charging");
    });
  }

  async function renderReport(id) {
    const d = await json("/api/report?range=" + ranges.report),
      a = d.analysis,
      p = a.current,
      prev = a.previous,
      comp = a.comparison || {},
      fullDaysComp = a.complete_days_comparison || {};
    if (id !== renderId) return;
    reportData = d;

    const daysNum = ranges.report === "90d" ? 90 : ranges.report === "30d" ? 30 : 7;
    const periodLabel = `${daysNum}-day`;
    const windowHours = Math.max(1, Math.round(((p.end_ts || 0) - (p.start_ts || 0)) / 3600) || daysNum * 24);
    const covTone = (p.coverage_pct || 0) >= 50 ? "ok" : (p.coverage_pct || 0) >= 15 ? "info" : "warn";

    const summary =
      comp.status === "ok" && comp.power_change_pct != null
        ? `Observed battery-only power averaged ${num(p.battery_only_watts, 1, " W")} in this window versus ${num(prev.battery_only_watts, 1, " W")} previously (${signed(comp.power_change_pct)}); workload and collection coverage can differ between windows.`
        : "There are not enough comparable battery-only hours to assess the power change between these windows.";

    const patterns = d.charger_setups?.patterns || [];
    const attnCount = patterns.filter((pt) =>
      ["underpowered", "unstable_link", "peak_assist"].includes(pt.workload_verdict?.code)
    ).length;
    const chargerTileVal = !patterns.length
      ? "No AC sessions"
      : attnCount > 0
        ? `${attnCount} of ${patterns.length} need review`
        : `${patterns.length} setup${patterns.length > 1 ? "s" : ""} OK`;
    const chargerTileNote = !patterns.length
      ? "Connect external power to evaluate workload support & speed."
      : attnCount > 0
        ? "Battery assist or unstable link observed on AC."
        : "Sustained observed Mac load without battery drain.";

    const chargerSetupsSection = patterns.length
      ? `<h2>Charging setup verdicts</h2><p class="note">Evaluated independently for (1) sustaining your Mac's workload and (2) active battery refill speed.</p>${patterns
          .slice(0, 4)
          .map(
            (pt) =>
              `<div class="charger-panel" style="margin:12px 0;padding:16px 18px"><div class="charger-title"><strong>${esc(pt.descriptor?.description || "External power")} (${num(pt.descriptor?.capability_w, 0, " W")})</strong><span class="muted">${pt.sessions} session${pt.sessions === 1 ? "" : "s"} | ${duration((pt.observed_sec || 0) / 60)} observed</span></div>${chargerWidgets.verdictPairHtml(pt.workload_verdict, pt.speed_verdict)}</div>`
          )
          .join("")}<button type="button" data-go="charging">Label &amp; compare setups in Charging</button>`
      : "";

    const compareRows = [
      ["Battery energy out", wh(p.wh_out), wh(prev.wh_out), signed(comp.energy_change_pct)],
      ["Observed collection", num(p.observed_h, 1, " h"), num(prev.observed_h, 1, " h"), signed(comp.observed_hours_change_pct)],
      ["Observed battery-only average power", num(p.battery_only_watts, 1, " W"), num(prev.battery_only_watts, 1, " W"), signed(comp.power_change_pct)],
    ];

    const meta = d.export_meta || {};
    const instTs = p.install_started_ts ?? meta.install_started_ts;
    const isFreshInWindow = Number.isFinite(instTs) && instTs > (p.start_ts || 0);
    const activeCovPct = isFreshInWindow && p.since_install_coverage_pct != null ? p.since_install_coverage_pct : p.coverage_pct;
    const activeCovTone = (activeCovPct || 0) >= 50 ? "ok" : (activeCovPct || 0) >= 15 ? "info" : "warn";
    const covPillText = isFreshInWindow
      ? `${num(p.observed_h, 1)} h collected since install (${num(activeCovPct, 1)}% observed; ${num(p.coverage_pct, 1)}% of ${daysNum}d)`
      : `${num(p.observed_h, 1)} h of ${windowHours} h collected (${num(p.coverage_pct, 1)}% observed)`;
    const spanPillText = isFreshInWindow
      ? `Fresh install: ${tsLabel(instTs)} to ${tsLabel(p.end_ts)}`
      : `${tsLabel(p.start_ts)} to ${tsLabel(p.end_ts)}`;
    const methodLabel = meta.method_version === "legacy_v1" ? "v6 hourly rollups" : meta.method_version;

    if (
      !paint(
        id,
        `<div class="report-header-bar">
          <div>
            <p class="eyebrow">Unified battery report</p>
            <h1>Your ${periodLabel} battery report</h1>
            <div class="coverage-strip">
              <span class="pill ${activeCovTone}">${esc(covPillText)}</span>
              <span class="pill">${esc(spanPillText)}</span>
              ${methodLabel ? `<span class="pill info">Rollups: ${esc(methodLabel)}</span>` : ""}
            </div>
          </div>
          <div>
            ${rangebar("report")}
            <div class="report-actions">
              <button type="button" class="print-button" id="print-report">Print / Save as PDF</button>
              <button type="button" data-export="json">Export JSON</button>
              <button type="button" data-export="csv">Export daily CSV</button>
            </div>
          </div>
        </div>` +
          `<p id="print-status" class="note" role="status"></p><div id="report-export-panel">${exportMarkup()}</div>` +
          `<div class="bento-grid">
            ${bentoCard(3, "Usage & battery energy", `${wh(p.wh_out)} out`, `${wh(p.wh_in)} in | ${num(p.on_battery_h, 1)}h bat / ${num(p.on_ac_h, 1)}h AC`)}
            ${bentoCard(3, "Standby sleep drain", p.standby?.median_pct_per_h != null ? num(p.standby.median_pct_per_h, 2, "%/h") : "No sleep windows", `${num(p.standby?.window_count ?? 0, 0)} corroborated sleep windows`)}
            ${bentoCard(3, "Health & eq. cycles", a.health?.macos_capacity_pct != null ? num(a.health.macos_capacity_pct, 0, "% macOS") : num(a.health?.median_7d_pct ?? a.health?.current_raw_pct, 1, "% raw"), `${p.efc_out != null ? `${num(p.efc_out, 2)} EFC` : "EFC pending"} | ${num(a.health?.cycle_count, 0)} cycles`)}
            ${bentoCard(3, "Charging setups", chargerTileVal, chargerTileNote)}
          </div>` +
          timelineWidgets.markup(d.timeline || { battery: [] }, {
            range: ranges.report,
            showDetailLanes: false,
            title: `${periodLabel} charge, power & gap timeline`,
          }) +
          `<h2>What to avoid &amp; battery care</h2><p class="note">Recommendations trigger only from observed thermal, high-SoC, deep-discharge, standby, or charger-deficit patterns on this Mac. Track any adopted change over 7 days locally.</p>` +
          careCardsMarkup(d.care_cards || d.recommendations || []) +
          chargerSetupsSection +
          `<h2>Period comparison</h2><p>${esc(summary)}</p>${table(["Measure", "Current window", "Previous window", "Change"], compareRows.map((r) => `<tr>${r.map((v, i) => `<${i ? "td" : "th"}${i ? ' class="num"' : ' scope="row"'}>${esc(v)}</${i ? "td" : "th"}>`).join("")}</tr>`).join(""))}<p class="note">Previous coverage: ${num(prev.coverage_pct, 1, "%")}${fullDaysComp.complete_days != null ? ` (${fullDaysComp.complete_days} complete local calendar days compared)` : ""}. Battery-only average power requires at least 2 hours of pure-battery collection in each window (${num(p.pure_battery_h, 1)} h current; ${num(prev.pure_battery_h, 1)} h previous). ${esc(p.power_method || "")}</p>` +
          (p.has_data
            ? `<h2>Daily observed energy</h2>${canvas("daily", "Daily battery charge and discharge for this report window")}`
            : empty("No completed hourly observations for this window.")) +
          `<h2>Most active apps in this window</h2><p class="note">${attributionNote}</p>${table(["App or process", "Estimated chip energy"], appRows(d.top_apps || [], false))}` +
          (supportSummary
            ? `<details class="evidence-details"><summary>Compatibility &amp; support summary (redacted for GitHub issues)</summary><pre class="note" style="white-space:pre-wrap;margin:8px 0">${esc(supportSummary)}</pre><p class="local-note">Contains zero app names, file paths, or hardware serial numbers.</p></details>`
            : "") +
          `<p class="local-note">Methodology &amp; privacy: ${coverageNote} Timezone ${esc(meta.timezone || "local")}; active pack hash ${esc(meta.battery_id || "legacy")}; raw hardware serial numbers are never stored or exported.</p>`
      )
    ) {
      return;
    }

    $("#print-report")?.addEventListener("click", () => {
      try { window.print(); } catch (_) {}
      $("#print-status").textContent =
        "Print dialog requested. If your browser does not open it, open this page in Safari or Chrome and use Print.";
    });
    timelineWidgets.bind(d.timeline || { battery: [] }, { range: ranges.report, showDetailLanes: false });
    if (p.has_data) dailyChart(p.daily, instTs);
  }

  const renderers = {
    now: renderNow,
    report: renderReport,
    usage: renderUsage,
    health: renderHealth,
    charging: renderCharging,
    advisor: renderAdvisor,
    history: renderHistory,
    apps: renderApps,
    energy: renderEnergy,
    anomalies: renderAnomalies,
  };

  function primaryNavFor(t) {
    if (["usage", "history", "apps", "energy", "anomalies", "advisor"].includes(t)) return "usage";
    return t;
  }

  function parseInitialHash() {
    const raw = String(location?.hash || "").replace(/^#/, "");
    if (!raw) return "now";
    const [viewPart, queryPart] = raw.split("?");
    if (queryPart) {
      const params = new URLSearchParams(queryPart);
      const r = params.get("range");
      const lens = params.get("lens");
      if (lens && ["apps", "sleep", "energy", "anomalies", "experiment"].includes(lens)) {
        usageLens = lens;
      }
      if (r && rangeOptions[viewPart]?.includes(r)) {
        ranges[viewPart] = r;
      }
    }
    return Object.hasOwn(renderers, viewPart) ? viewPart : "now";
  }

  function syncUrlHash() {
    try {
      let h = "#" + tab;
      if (tab === "report") h += `?range=${ranges.report}`;
      else if (tab === "usage") h += `?range=${ranges.usage}&lens=${usageLens}`;
      history?.replaceState?.(null, "", h);
    } catch (_) {}
  }

  async function refresh(id) {
    try {
      await renderers[tab](id);
    } catch (e) {
      if (id !== renderId) return;
      paint(
        id,
        heading(
          "This view is unavailable",
          "The local service may be starting, or observations may not be available yet."
        ) + `<p class="note">${esc(e.message)}. Your saved data is unchanged.</p><button type="button" data-retry>Try again</button>`
      );
    }
  }

  function isEditingControl(element) {
    return (
      !!element &&
      (element.tagName === "TEXTAREA" ||
        element.tagName === "SELECT" ||
        (element.tagName === "INPUT" && !["range", "checkbox", "radio", "button", "submit"].includes(element.type)))
    );
  }

  function switchTab(next) {
    if (!Object.hasOwn(renderers, next)) return;
    clearReportExport();
    reportData = null;
    tab = next;
    syncUrlHash();
    const navTarget = primaryNavFor(tab);
    const id = ++renderId;
    clearInterval(timer);
    destroyCharts();
    document.querySelectorAll("#tabs button").forEach((b) => {
      const active = b.dataset.tab === navTarget;
      b.classList.toggle("active", active);
      if (active) b.setAttribute("aria-current", "page");
      else b.removeAttribute("aria-current");
    });
    $("#content").innerHTML = '<p class="empty" role="status">Loading observations...</p>';
    $("#content").setAttribute("aria-busy", "true");
    refresh(id);
    timer = setInterval(
      () => {
        if (document.hidden || ($("#content").contains(document.activeElement) && isEditingControl(document.activeElement))) {
          return;
        }
        refresh(++renderId);
      },
      tab === "now" ? 5000 : tab === "charging" ? 15000 : 60000
    );
  }

  async function status() {
    try {
      const s = await json("/api/status"),
        age = s.last_sample_ts == null ? null : Math.max(0, s.now_ts - s.last_sample_ts),
        ok = age != null && age <= 180;
      $("#livetext").textContent =
        age == null ? "Awaiting first reading" : `${ok ? "Updated" : "Last reading"} ${duration(age / 60)} ago`;
      $("#live").classList.toggle("down", !ok);
      $("#stale").hidden = ok;
      sensors = s.sensors || {};
      supportSummary = s.support_summary || "";
      if (s.install_started_ts != null) syncInstallEpoch(s.install_started_ts);
      json("/api/anomalies?since=0")
        .then((d) => updateAnomalyBadge(anomalyGroups(d, "24h")))
        .catch(() => {});
    } catch (_) {
      $("#livetext").textContent = "Local service unavailable";
      $("#live").classList.add("down");
      $("#stale").hidden = false;
    }
  }

  $("#tabs").addEventListener("click", (e) => {
    const b = e.target.closest("button[data-tab]");
    if (b) switchTab(b.dataset.tab);
  });

  $("#content").addEventListener("click", (e) => {
    const b = e.target.closest("button");
    if (!b) return;
    if (b.dataset.range) {
      const owner = b.dataset.rangeOwner || tab;
      ranges[owner] = b.dataset.range;
      save("range." + owner, ranges[owner]);
      syncUrlHash();
      refresh(++renderId);
    } else if (b.dataset.usageLens) {
      usageLens = b.dataset.usageLens;
      save("usageLens", usageLens);
      syncUrlHash();
      refresh(++renderId);
    } else if (b.dataset.careAdopt) {
      const cardObj = lastCareCardsById.get(b.dataset.careAdopt) || { id: b.dataset.careAdopt };
      adoptCareCard(cardObj);
      refresh(++renderId);
    } else if (b.dataset.reserve) {
      reserve = Number(b.dataset.reserve);
      save("reserve", reserve);
      refresh(++renderId);
    } else if (b.dataset.purpose) {
      purpose = b.dataset.purpose;
      save("purpose", purpose);
      refresh(++renderId);
    } else if (b.dataset.source) {
      appSource = b.dataset.source;
      save("appSource", appSource);
      refresh(++renderId);
    } else if (b.dataset.journal) {
      const key = b.dataset.journal;
      if (journal[key]) delete journal[key];
      else journal[key] = Math.floor(Date.now() / 1000);
      save("journal", journal);
      refresh(++renderId);
    } else if (b.dataset.ack) {
      const key = b.dataset.ack;
      if (acknowledged[key] >= Number(b.dataset.latest)) delete acknowledged[key];
      else acknowledged[key] = Number(b.dataset.latest);
      save("acknowledged", acknowledged);
      refresh(++renderId);
    } else if (b.id === "experiment-start") {
      if (!$("#experiment-ready")?.checked) return;
      experiment = { start: Math.floor(Date.now() / 1000) };
      save("experiment", experiment);
      refresh(++renderId);
    } else if (b.dataset.experiment) {
      const action = b.dataset.experiment, now = Math.floor(Date.now() / 1000);
      if (action === "finish" && experiment?.split && now - experiment.split >= 300) return finishExperiment(now);
      if (action === "cancel") {
        experiment = null;
        experimentReady = false;
      } else if (action === "split" && experiment && now - experiment.start >= 300) {
        experiment.split = now;
      }
      save("experiment", experiment);
      refresh(++renderId);
    } else if (b.dataset.export) {
      exportReport(b.dataset.export);
    } else if (b.id === "copy-export") {
      copyExport();
    } else if (b.dataset.go) {
      const target = b.dataset.go;
      if (["apps", "energy", "anomalies"].includes(target)) {
        usageLens = target;
        save("usageLens", usageLens);
        switchTab("usage");
      } else if (target === "advisor") {
        usageLens = "experiment";
        save("usageLens", usageLens);
        switchTab("usage");
      } else {
        switchTab(target);
      }
    } else if (b.hasAttribute("data-retry")) {
      switchTab(tab);
    } else if (b.dataset.dismiss) {
      dismissed.add(b.dataset.dismiss);
      refresh(++renderId);
    }
  });

  $("#content").addEventListener("input", (e) => {
    if (e.target.id === "goal-duration") {
      const value = Number(e.target.value) * (goalUnit === "hours" ? 60 : 1);
      if (!Number.isFinite(value) || value < 15 || value > 1440) {
        $("#goal-result").textContent = "Choose a duration between 15 minutes and 24 hours.";
        return;
      }
      goalMinutes = value;
      save("goalMinutes", goalMinutes);
      $("#goal-result").textContent = goalResult(lastNow);
    }
  });

  $("#content").addEventListener("change", (e) => {
    if (e.target.id === "goal-unit") {
      goalUnit = e.target.value;
      save("goalUnit", goalUnit);
      const input = $("#goal-duration");
      input.value = goalUnit === "hours" ? goalMinutes / 60 : goalMinutes;
      input.min = input.step = goalUnit === "hours" ? 0.25 : 15;
      input.max = goalUnit === "hours" ? 24 : 1440;
    }
    if (e.target.id === "experiment-ready") {
      experimentReady = e.target.checked;
      $("#experiment-start").disabled = !experimentReady;
    }
  });

  async function finishExperiment(now) {
    try {
      const st = await json("/api/status");
      const end = Math.min(now, st.last_sample_ts ?? 0);
      if (!experiment?.split || end - experiment.split < 300) {
        $("#control-status").textContent = "Waiting for a newer battery reading. Try Finish again shortly.";
        return;
      }
      experiment.end = end;
      save("experiment", experiment);
      refresh(++renderId);
    } catch (_) {
      $("#control-status").textContent = "Could not read the latest battery reading. Try Finish again.";
    }
  }

  function updateExperimentClock() {
    if ((tab !== "advisor" && !(tab === "usage" && usageLens === "experiment")) || !experiment || experiment.end) return;
    const elapsed = (Date.now() / 1000 - (experiment.split || experiment.start)) / 60;
    const button = $(experiment.split ? '[data-experiment="finish"]' : '[data-experiment="split"]');
    if (button) button.disabled = elapsed < 5;
  }
  setInterval(updateExperimentClock, 5000);

  function clearReportExport() {
    if (reportExport) URL.revokeObjectURL(reportExport.url);
    reportExport = null;
  }

  function exportMarkup() {
    if (!reportExport) return "";
    const x = reportExport;
    return `<details class="export-preview evidence-details" open><summary>Export ready: ${esc(x.filename)}</summary><p class="note">Redacted snapshot of ${tsLabel(x.start)} to ${tsLabel(x.end)}. Hardware serial numbers are excluded. This preview stays fixed until you export again or leave the view.</p><div class="report-actions"><a id="report-download" href="${esc(x.url)}" download="${esc(x.filename)}">Download ${esc(x.format.toUpperCase())}</a><button type="button" id="copy-export">Copy data</button></div><label for="export-data">${esc(x.format.toUpperCase())} data</label><textarea id="export-data" readonly spellcheck="false" rows="9">${esc(x.data)}</textarea><p id="export-status" class="note" role="status">The data is ready. Your browser controls whether the file is downloaded.</p></details>`;
  }

  function exportReport(format) {
    if (!reportData || !["json", "csv"].includes(format)) return;
    const data =
      format === "json"
        ? JSON.stringify(reportData, null, 2)
        : "day,observed_hours,battery_energy_out_wh,battery_energy_in_wh\n" +
          (reportData.analysis.current.daily || [])
            .map((r) =>
              [r.day, r.observed_h, r.observed_h > 0 ? r.wh_out : null, r.observed_h > 0 ? r.wh_in : null]
                .map((v) => (v == null ? "" : String(v)))
                .join(",")
            )
            .join("\n");
    clearReportExport();
    reportExport = {
      data,
      format,
      filename: `batmon-${ranges.report}-${new Date().toISOString().slice(0, 10)}.${format}`,
      start: reportData.analysis.current.start_ts,
      end: reportData.analysis.current.end_ts,
      url: URL.createObjectURL(
        new Blob([data], { type: format === "json" ? "application/json" : "text/csv;charset=utf-8" })
      ),
    };
    $("#report-export-panel").innerHTML = exportMarkup();
    $("#report-download").click();
  }

  async function copyExport() {
    const snapshot = reportExport;
    if (!snapshot) return;
    try {
      await navigator.clipboard.writeText(snapshot.data);
      if (reportExport === snapshot && $("#export-status")) {
        $("#export-status").textContent = "Data copied to the clipboard.";
      }
    } catch (_) {
      if (reportExport !== snapshot || !$("#export-data")) return;
      $("#export-data").focus();
      $("#export-data").select();
      $("#export-status").textContent =
        "Clipboard access is unavailable. The data is selected; press Command+C on Mac or Control+C to copy it.";
    }
  }

  $("#awake").addEventListener("change", async (e) => {
    const input = e.target, previous = !input.checked;
    input.disabled = true;
    try {
      const d = await json("/api/awake", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ on: input.checked }),
      });
      input.checked = d.awake;
      $("#control-status").textContent = d.awake ? "Keep awake enabled." : "Normal idle sleep restored.";
    } catch (_) {
      input.checked = previous;
      $("#control-status").textContent = "Could not change keep awake. Try again.";
    } finally {
      input.disabled = false;
    }
  });

  $("#cl-settings").addEventListener("click", async () => {
    try {
      await json("/api/open_battery_settings", {
        method: "POST",
        headers: { "X-Batmon-Client": "1" },
      });
      $("#control-status").textContent = "Battery settings opened.";
    } catch (_) {
      $("#control-status").textContent = "Could not open settings. Open System Settings > Battery.";
    }
  });

  window.addEventListener?.("hashchange", () => {
    const next = parseInitialHash();
    if (next !== tab) switchTab(next);
  });

  const initialTab = parseInitialHash();
  switchTab(initialTab);
  status();
  setInterval(status, 30000);
})();
