/* Synchronized multi-lane battery timeline with corroborated gap bands and isolated-point visibility. */
(() => {
  "use strict";

  const GAP_LABELS = {
    system_sleep: "System sleep",
    system_reboot: "Mac reboot or power-off",
    service_restart: "Collector restart",
    collector_stall: "Telemetry stall",
    unclassified_gap: "Unobserved window",
  };

  const STATE_LABELS = {
    battery: "On battery",
    charging: "AC charging",
    holding: "AC holding",
    full: "AC holding",
  };

  window.BatmonTimeline = {
    create(H) {
      const { esc, num, duration, tsLabel, registerChart, saved, save } = H;
      const $ = (s) => document.querySelector(s);
      let zoomMode = saved ? saved("tlZoom", "window") : "window";
      if (!["window", "data"].includes(zoomMode)) zoomMode = "window";
      let cursorTs = null;
      let selectedGapIdx = null;
      let activeCharts = [];

      function palette() {
        const root = document.documentElement;
        const style = window.getComputedStyle ? window.getComputedStyle(root) : null;
        const get = (prop, fallback) => {
          const val = style ? style.getPropertyValue(prop).trim() : "";
          return val || fallback;
        };
        const isLight = root?.dataset?.theme === "light";
        return {
          accent: get("--accent", isLight ? "#14694d" : "#7fd4b3"),
          warm: get("--warm", isLight ? "#8a5610" : "#e4be7e"),
          blue: get("--blue", isLight ? "#1b5780" : "#90bde0"),
          danger: get("--danger", isLight ? "#a52f25" : "#eb8f86"),
          muted: get("--muted", isLight ? "#495c59" : "#9fb0ad"),
          line: get("--line", isLight ? "#d3dedb" : "#2b3a3d"),
          sleepFill: isLight ? "rgba(27, 87, 128, 0.09)" : "rgba(144, 189, 224, 0.10)",
          stallFill: isLight ? "rgba(138, 86, 16, 0.10)" : "rgba(228, 190, 126, 0.11)",
          gapFill: isLight ? "rgba(73, 92, 89, 0.08)" : "rgba(159, 176, 173, 0.08)",
        };
      }

      function buildSeries(rows, key, gapSec, divisor = 1) {
        const points = [];
        let prev = null;
        for (const r of rows || []) {
          if (prev != null && r.ts - prev > gapSec) {
            points.push({ x: prev + 1, y: null });
          }
          const raw = r[key];
          points.push({ x: r.ts, y: raw == null ? null : raw / divisor });
          prev = r.ts;
        }
        return points;
      }

      function isolatedPointRadius(ctx) {
        const data = ctx?.dataset?.data || [];
        const i = ctx?.dataIndex ?? -1;
        const pt = data[i];
        if (!pt || pt.y == null) return 0;
        const prev = i > 0 ? data[i - 1] : null;
        const next = i + 1 < data.length ? data[i + 1] : null;
        const hasPrev = !!(prev && prev.y != null);
        const hasNext = !!(next && next.y != null);
        return !hasPrev && !hasNext ? 3.5 : 0;
      }

      function enrichGaps(data) {
        const rawGaps = data?.gaps || [];
        const sleeps = data?.sleep_windows || [];
        return rawGaps.map((g, idx) => {
          const kind = g.kind || g.reason || "unclassified_gap";
          const sw = sleeps.find(
            (w) => Math.abs((w.start_ts || 0) - g.start_ts) <= 120 && Math.abs((w.end_ts || 0) - g.end_ts) <= 120
          );
          const drop =
            g.soc_drop_pct != null
              ? g.soc_drop_pct
              : g.soc_start != null && g.soc_end != null
                ? g.soc_start - g.soc_end
                : sw && sw.soc_start != null && sw.soc_end != null
                  ? sw.soc_start - sw.soc_end
                  : null;
          const rate = g.pct_per_hour != null ? g.pct_per_hour : sw?.pct_per_hour ?? null;
          const note = g.detail || sw?.top_reason || "";
          return {
            idx,
            start_ts: g.start_ts,
            end_ts: g.end_ts,
            duration_sec: g.duration_sec ?? Math.max(0, (g.end_ts || 0) - (g.start_ts || 0)),
            kind,
            label: GAP_LABELS[kind] || "Unobserved window",
            soc_drop_pct: drop,
            pct_per_hour: rate,
            note,
          };
        });
      }

      function gapDetailHtml(g) {
        if (!g) return "";
        const dropPart =
          g.soc_drop_pct != null
            ? ` | Battery change: ${g.soc_drop_pct > 0 ? "-" : "+"}${num(Math.abs(g.soc_drop_pct), 1, "%")}`
            : "";
        const ratePart = g.pct_per_hour != null ? ` (${num(g.pct_per_hour, 2, "%/h")} standby)` : "";
        const notePart = g.note ? ` | Context: ${esc(g.note)}` : "";
        return `<strong>${esc(g.label)}</strong>: ${esc(tsLabel(g.start_ts))} to ${esc(tsLabel(g.end_ts))} (${esc(duration(g.duration_sec / 60))})${dropPart}${ratePart}${notePart}. Lines break cleanly here; zero energy is fabricated across missing telemetry.`;
      }

      function nearestAt(rows, ts, maxDist) {
        let best = null;
        let bestDist = Infinity;
        for (const r of rows || []) {
          const d = Math.abs(r.ts - ts);
          if (d <= maxDist && d < bestDist) {
            best = r;
            bestDist = d;
          }
        }
        return best;
      }

      function cursorSummary(data, ts, gapSec) {
        if (ts == null) return "Move across any lane or scrub to inspect exact readings.";
        const gaps = enrichGaps(data);
        const inGap = gaps.find((g) => ts > g.start_ts && ts < g.end_ts);
        if (inGap) {
          return `${tsLabel(ts)} | ${inGap.label} (${duration(inGap.duration_sec / 60)}) - no readings recorded`;
        }
        const b = nearestAt(data.battery, ts, gapSec);
        const t = nearestAt(data.temperature, ts, gapSec);
        const parts = [tsLabel(ts)];
        if (b) {
          const soc = b.soc_pct != null ? `${num(b.soc_pct, 0, "%")}` : b.soc_min != null ? `${num(b.soc_min, 0)}-${num(b.soc_max, 0, "%")}` : null;
          if (soc) parts.push(`Charge ${soc}`);
          if (b.watts != null) parts.push(`${b.watts > 0 ? "+" : ""}${num(b.watts, 1, " W")}`);
          if (b.on_ac != null) parts.push(b.on_ac ? (b.is_charging ? "AC charging" : "AC holding") : "Battery");
        }
        if (t?.temp_c != null) parts.push(`Pack ${num(t.temp_c, 1, " C")}`);
        return parts.join(" | ");
      }

      function markup(data = {}, opts = {}) {
        const b = data.battery || [];
        const gaps = enrichGaps(data);
        const events = data.events || [];
        const showDetailLanes = !!opts.showDetailLanes;
        const title = opts.title || "Synchronized battery timeline";
        const subtitle =
          opts.subtitle ||
          "Proportional time axis. Shaded bands explain sleep and missing telemetry; isolated samples render as visible points.";

        if (!b.length) {
          return `<section class="timeline-card"><div class="tl-toolbar"><div><p class="eyebrow">Timeline</p><h2>${esc(title)}</h2></div></div><p class="empty">No history in this range. Minute readings appear first; longer ranges use completed hourly rollups.</p></section>`;
        }

        const notableGaps = gaps.filter((g) => g.duration_sec >= 180).slice(0, 8);
        const gapChips = notableGaps.length
          ? `<div class="tl-gap-strip" aria-label="Unobserved intervals"><span class="k">Corroborated gaps:</span>${notableGaps
              .map(
                (g) =>
                  `<button type="button" class="tl-gap-chip ${g.kind === "system_sleep" ? "sleep" : "stall"}" data-tl-gap="${g.idx}">${esc(g.label)} (${esc(duration(g.duration_sec / 60))}${g.soc_drop_pct != null ? `, -${num(Math.abs(g.soc_drop_pct), 0, "%")}` : ""})</button>`
              )
              .join("")}</div><div id="timeline-gap-detail" class="tl-gap-detail" role="status">${selectedGapIdx != null && gaps[selectedGapIdx] ? gapDetailHtml(gaps[selectedGapIdx]) : gapDetailHtml(notableGaps[0])}</div>`
          : `<div id="timeline-gap-detail" class="tl-gap-detail" role="status"></div>`;

        const summaryRows = gaps
          .slice(0, 25)
          .map(
            (g) =>
              `<tr><td>${esc(tsLabel(g.start_ts))}</td><td>${esc(tsLabel(g.end_ts))}</td><td class="num">${esc(duration(g.duration_sec / 60))}</td><td>${esc(g.label)}${g.note ? `<span class="process-note">${esc(g.note)}</span>` : ""}</td><td class="num">${g.pct_per_hour != null ? num(g.pct_per_hour, 2, "%/h") : g.soc_drop_pct != null ? `-${num(Math.abs(g.soc_drop_pct), 1, "%")}` : "-"}</td></tr>`
          )
          .join("");

        const eventRows = events
          .slice()
          .reverse()
          .slice(0, 30)
          .map(
            (e) =>
              `<tr><td>${esc(tsLabel(e.ts))}</td><td>${esc(STATE_LABELS[e.kind] || e.kind)}</td></tr>`
          )
          .join("");

        return `<section class="timeline-card">
          <div class="tl-toolbar">
            <div>
              <p class="eyebrow">Observed telemetry</p>
              <h2>${esc(title)}</h2>
              <p class="note">${esc(subtitle)}</p>
            </div>
            <div class="tl-controls">
              <div class="rangebar compact tl-zoom-group" role="group" aria-label="Timeline x-axis scale">
                <button type="button" data-tl-zoom="window" aria-pressed="${zoomMode === "window"}" class="${zoomMode === "window" ? "active" : ""}">Full window</button>
                <button type="button" data-tl-zoom="data" aria-pressed="${zoomMode === "data"}" class="${zoomMode === "data" ? "active" : ""}">Zoom to collected data</button>
              </div>
            </div>
          </div>
          <div class="tl-legend" aria-label="Timeline legend">
            <span><i class="tl-swatch bat"></i>Battery</span>
            <span><i class="tl-swatch chg"></i>AC charging</span>
            <span><i class="tl-swatch hold"></i>AC holding</span>
            <span><i class="tl-swatch sleep"></i>Sleep / gap band</span>
            <span><i class="tl-swatch warm"></i>Pack &gt;= 35 C</span>
          </div>
          <div class="tl-readout-bar">
            <span id="history-cursor" class="tl-readout" aria-live="off">Move across any lane or scrub to inspect exact readings.</span>
            <label class="history-scrub" for="history-time">Inspect <input id="history-time" type="range" aria-label="Inspect the same time on all timeline charts"></label>
          </div>
          ${gapChips}
          <div class="tl-lanes">
            <div class="tl-lane">
              <div class="tl-lane-head"><strong>Battery charge (%)</strong><span class="muted">Bottom ribbon shows power state; warm intervals (&gt;= 35 C) highlighted</span></div>
              <div class="chart-wrap tl-wrap-soc"><canvas id="tl-soc" role="img" aria-label="Battery charge percentage over time"></canvas></div>
            </div>
            <div class="tl-lane">
              <div class="tl-lane-head"><strong>Net battery power (W)</strong><span class="muted">Positive charges pack, negative discharges pack, dashed 0 W = AC holding</span></div>
              <div class="chart-wrap tl-wrap-power"><canvas id="tl-power" role="img" aria-label="Signed battery power in watts over time"></canvas></div>
            </div>
            ${
              showDetailLanes
                ? `<div class="tl-lane">
                    <div class="tl-lane-head"><strong>Chip package &amp; domains (W)</strong><span class="muted">Sampled CPU, GPU, ANE and total package power</span></div>
                    <div class="chart-wrap tl-wrap-comp"><canvas id="tl-components" role="img" aria-label="Chip package and domain power in watts"></canvas></div>
                  </div>
                  <div class="tl-lane">
                    <div class="tl-lane-head"><strong>Temperatures (C)</strong><span class="muted">Decoupled battery pack sensor vs chip and SSD sensors</span></div>
                    <div class="chart-wrap tl-wrap-temp"><canvas id="tl-temp" role="img" aria-label="Battery, chip and SSD temperatures in Celsius"></canvas></div>
                  </div>`
                : ""
            }
          </div>
          <details class="evidence-details tl-summary-details">
            <summary>Accessible gap log (${gaps.length}) &amp; power-state transitions (${events.length})</summary>
            ${gaps.length ? `<div class="table-scroll"><table><caption>Unobserved intervals in this window</caption><thead><tr><th scope="col">Start</th><th scope="col">End</th><th scope="col" class="num">Duration</th><th scope="col">Classification</th><th scope="col" class="num">Standby / change</th></tr></thead><tbody>${summaryRows}</tbody></table></div>` : `<p class="note">Continuous coverage across this window.</p>`}
            ${events.length ? `<div class="table-scroll"><table><caption>Observed adjacent source transitions</caption><thead><tr><th scope="col">When</th><th scope="col">Changed to</th></tr></thead><tbody>${eventRows}</tbody></table></div>` : ""}
          </details>
        </section>`;
      }

      function makeBandPlugin(gaps, segments, tempRows, isPowerLane, isSocLane) {
        return {
          id: "gapAndStateBands",
          beforeDatasetsDraw(chart) {
            const xScale = chart.scales?.x;
            const yScale = chart.scales?.y;
            const area = chart.chartArea;
            const ctx = chart.ctx;
            if (!xScale || !area || !ctx) return;
            const pal = palette();
            ctx.save();

            // 1. Vertical corroborated gap bands
            for (const g of gaps) {
              const x0 = Math.max(area.left, xScale.getPixelForValue(g.start_ts));
              const x1 = Math.min(area.right, xScale.getPixelForValue(g.end_ts));
              if (x1 - x0 < 1.5) continue;
              ctx.fillStyle =
                g.kind === "system_sleep"
                  ? pal.sleepFill
                  : g.kind === "unclassified_gap"
                    ? pal.gapFill
                    : pal.stallFill;
              ctx.fillRect(x0, area.top, x1 - x0, area.bottom - area.top);
            }

            // 2. Crisp 0 W baseline on power lane
            if (isPowerLane && yScale) {
              const y0 = yScale.getPixelForValue(0);
              if (y0 >= area.top && y0 <= area.bottom) {
                ctx.strokeStyle = pal.muted;
                ctx.lineWidth = 1;
                ctx.setLineDash([4, 4]);
                ctx.beginPath();
                ctx.moveTo(area.left, y0);
                ctx.lineTo(area.right, y0);
                ctx.stroke();
                ctx.setLineDash([]);
              }
            }

            // 3. Source state ribbon + warm pack strip along bottom of SOC lane
            if (isSocLane) {
              const stripH = 5;
              const yStrip = area.bottom - stripH;
              for (const seg of segments) {
                const st = seg.state || seg.kind;
                const sx0 = Math.max(area.left, xScale.getPixelForValue(seg.start_ts));
                const sx1 = Math.min(area.right, xScale.getPixelForValue(seg.end_ts));
                if (sx1 <= sx0) continue;
                ctx.fillStyle =
                  st === "charging" ? pal.accent : st === "holding" || st === "full" ? pal.blue : pal.warm;
                ctx.fillRect(sx0, yStrip, Math.max(1.5, sx1 - sx0), stripH);
              }
              for (const t of tempRows) {
                const tc = t.max_temp_c ?? t.temp_c;
                if (tc != null && tc >= 35) {
                  const tx = xScale.getPixelForValue(t.ts);
                  if (tx >= area.left && tx <= area.right) {
                    ctx.fillStyle = pal.danger;
                    ctx.fillRect(tx - 1.5, area.top, 3, 4);
                  }
                }
              }
            }
            ctx.restore();
          },
          afterDraw(chart) {
            if (cursorTs == null || !chart.scales?.x || !chart.chartArea || !chart.ctx) return;
            const x = chart.scales.x.getPixelForValue(cursorTs);
            const area = chart.chartArea;
            if (x < area.left || x > area.right) return;
            const pal = palette();
            const ctx = chart.ctx;
            ctx.save();
            ctx.strokeStyle = pal.accent;
            ctx.lineWidth = 1;
            ctx.setLineDash([3, 3]);
            ctx.beginPath();
            ctx.moveTo(x, area.top);
            ctx.lineTo(x, area.bottom);
            ctx.stroke();
            ctx.restore();
          },
        };
      }

      function bind(data = {}, opts = {}) {
        activeCharts = [];
        const b = data.battery || [];
        if (!b.length || !window.Chart) return activeCharts;

        const c = data.components || [];
        const t = data.temperature || [];
        const gaps = enrichGaps(data);
        const segments = data.source_segments || [];
        const rng = opts.range || "24h";
        const gapSec = data.resolution_sec ? Math.max(90, Math.round(data.resolution_sec * 1.5)) : rng === "24h" ? 90 : 5400;
        const showDetailLanes = !!opts.showDetailLanes;
        const pal = palette();

        const allTs = [...b, ...c, ...t].map((r) => r.ts).filter(Number.isFinite);
        const obsMin = Math.min(...allTs);
        const obsMax = Math.max(...allTs);
        const winMin = Number.isFinite(data.window_start_ts) ? data.window_start_ts : obsMin;
        const winMax = Number.isFinite(data.window_end_ts) ? data.window_end_ts : obsMax;
        const effWinMin =
          Number.isFinite(data.install_started_ts) && data.install_started_ts > winMin
            ? Math.min(obsMin, data.install_started_ts)
            : winMin;

        const boundsFor = (mode) =>
          mode === "data" && obsMax > obsMin
            ? [obsMin, obsMax]
            : mode === "data" && obsMax === obsMin
              ? [obsMin - 300, obsMax + 300]
              : [effWinMin, winMax > effWinMin ? winMax : obsMax + 60];

        const [initMin, initMax] = boundsFor(zoomMode);

        function makeLaneChart(canvasId, datasets, unit, extraY = {}, flags = {}) {
          const el = $("#" + canvasId);
          if (!el) return null;
          const instance = new Chart(el, {
            type: "line",
            data: {
              datasets: datasets.map((ds) => ({
                borderWidth: 2,
                pointRadius: isolatedPointRadius,
                pointHoverRadius: 4,
                pointHitRadius: 8,
                tension: 0,
                spanGaps: false,
                ...ds,
              })),
            },
            plugins: [makeBandPlugin(gaps, segments, t, !!flags.power, !!flags.soc)],
            options: {
              responsive: true,
              maintainAspectRatio: false,
              animation: false,
              layout: { padding: { left: 0, right: 12, top: 4, bottom: 2 } },
              scales: {
                x: {
                  type: "linear",
                  min: initMin,
                  max: initMax,
                  ticks: { color: pal.muted, maxTicksLimit: 7, callback: tsLabel },
                  grid: { color: pal.line },
                },
                y: {
                  title: { display: true, text: unit, color: pal.muted },
                  ticks: { color: pal.muted },
                  grid: { color: pal.line },
                  afterFit: (axis) => {
                    axis.width = 58;
                  },
                  ...extraY,
                },
              },
              plugins: {
                legend: { labels: { color: pal.muted, boxWidth: 10, usePointStyle: true } },
                tooltip: {
                  mode: "nearest",
                  intersect: false,
                  callbacks: { title: (items) => (items[0] ? tsLabel(items[0].parsed.x) : "") },
                },
              },
            },
          });
          activeCharts.push(instance);
          if (registerChart) registerChart(instance);
          return instance;
        }

        const isHourly = b.some((r) => r.soc_min != null || r.soc_max != null) && b[0]?.soc_pct == null;
        const socDatasets = isHourly
          ? [
              { label: "Hourly max %", data: buildSeries(b, "soc_max", gapSec), borderColor: pal.accent, backgroundColor: pal.accent },
              { label: "Hourly min %", data: buildSeries(b, "soc_min", gapSec), borderColor: pal.blue, backgroundColor: pal.blue, borderDash: [3, 3] },
            ]
          : [{ label: "Charge %", data: buildSeries(b, "soc_pct", gapSec), borderColor: pal.accent, backgroundColor: pal.accent }];

        makeLaneChart("tl-soc", socDatasets, "%", { min: 0, max: 100 }, { soc: true });
        makeLaneChart(
          "tl-power",
          [{ label: "Net battery W", data: buildSeries(b, "watts", gapSec), borderColor: pal.warm, backgroundColor: pal.warm }],
          "W",
          {},
          { power: true }
        );

        if (showDetailLanes) {
          makeLaneChart(
            "tl-components",
            [
              { label: "Package", data: buildSeries(c, "package_mw", gapSec, 1000), borderColor: pal.accent, backgroundColor: pal.accent },
              { label: "CPU", data: buildSeries(c, "cpu_mw", gapSec, 1000), borderColor: pal.blue, backgroundColor: pal.blue },
              { label: "GPU", data: buildSeries(c, "gpu_mw", gapSec, 1000), borderColor: pal.warm, backgroundColor: pal.warm },
              { label: "ANE", data: buildSeries(c, "ane_mw", gapSec, 1000), borderColor: pal.danger, backgroundColor: pal.danger },
            ],
            "W",
            { beginAtZero: true }
          );
          makeLaneChart(
            "tl-temp",
            [
              { label: "Battery pack", data: buildSeries(t, "temp_c", gapSec), borderColor: pal.warm, backgroundColor: pal.warm },
              { label: "Chip SoC", data: buildSeries(t, "soc_temp_c", gapSec), borderColor: pal.danger, backgroundColor: pal.danger },
              { label: "SSD", data: buildSeries(t, "ssd_temp_c", gapSec), borderColor: pal.blue, backgroundColor: pal.blue },
            ],
            "C"
          );
        }

        const scrub = $("#history-time");
        const cursorEl = $("#history-cursor");
        if (scrub) {
          scrub.min = obsMin;
          scrub.max = obsMax > obsMin ? obsMax : obsMin + 60;
          scrub.step = rng === "24h" ? 60 : 3600;
          scrub.value = cursorTs == null ? obsMax : Math.max(obsMin, Math.min(obsMax, cursorTs));
          scrub.setAttribute("aria-valuetext", tsLabel(Number(scrub.value)));
          scrub.addEventListener("input", () => {
            cursorTs = Number(scrub.value);
            if (cursorEl) cursorEl.textContent = cursorSummary(data, cursorTs, gapSec);
            scrub.setAttribute("aria-valuetext", tsLabel(cursorTs));
            activeCharts.forEach((ch) => ch.draw());
          });
        }

        function applyZoom(nextMode) {
          zoomMode = nextMode;
          if (save) save("tlZoom", zoomMode);
          const [lo, hi] = boundsFor(zoomMode);
          document.querySelectorAll("[data-tl-zoom]").forEach((btn) => {
            const on = btn.dataset.tlZoom === zoomMode;
            btn.classList.toggle("active", on);
            btn.setAttribute("aria-pressed", String(on));
          });
          activeCharts.forEach((ch) => {
            ch.options.scales.x.min = lo;
            ch.options.scales.x.max = hi;
            ch.update("none");
          });
        }

        document.querySelectorAll("[data-tl-zoom]").forEach((btn) => {
          btn.addEventListener("click", () => applyZoom(btn.dataset.tlZoom));
        });

        document.querySelectorAll("[data-tl-gap]").forEach((btn) => {
          btn.addEventListener("click", () => {
            const idx = Number(btn.dataset.tlGap);
            selectedGapIdx = idx;
            const detailEl = $("#timeline-gap-detail");
            if (detailEl && gaps[idx]) detailEl.innerHTML = gapDetailHtml(gaps[idx]);
          });
        });

        activeCharts.forEach((ch) => {
          ch.canvas.addEventListener("mousemove", (event) => {
            const rect = ch.canvas.getBoundingClientRect();
            if (!rect.width) return;
            const px = ((event.clientX - rect.left) * ch.width) / rect.width;
            const [lo, hi] = boundsFor(zoomMode);
            cursorTs = Math.round(Math.max(lo, Math.min(hi, ch.scales.x.getValueForPixel(px))));
            if (cursorEl) cursorEl.textContent = cursorSummary(data, cursorTs, gapSec);
            if (scrub) {
              scrub.value = Math.max(obsMin, Math.min(obsMax, cursorTs));
              scrub.setAttribute("aria-valuetext", tsLabel(cursorTs));
            }
            activeCharts.forEach((other) => other.draw());
          });
          ch.canvas.addEventListener("mouseleave", () => {
            cursorTs = null;
            activeCharts.forEach((other) => other.draw());
          });
          ch.canvas.addEventListener("click", (event) => {
            const rect = ch.canvas.getBoundingClientRect();
            if (!rect.width) return;
            const px = ((event.clientX - rect.left) * ch.width) / rect.width;
            const clickedTs = ch.scales.x.getValueForPixel(px);
            const hit = gaps.find((g) => clickedTs >= g.start_ts && clickedTs <= g.end_ts);
            if (hit) {
              selectedGapIdx = hit.idx;
              const detailEl = $("#timeline-gap-detail");
              if (detailEl) detailEl.innerHTML = gapDetailHtml(hit);
            }
          });
        });

        return activeCharts;
      }

      return { markup, bind, isolatedPointRadius, buildSeries, enrichGaps };
    },
  };
})();
