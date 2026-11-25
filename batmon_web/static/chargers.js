/* Charger evidence widgets with Dual Verdicts (Workload Support + Recharge Speed) and setup presets. */
(() => {
  "use strict";

  const PRESETS = [
    { label: "Monitor USB-C", adapter: "Monitor USB-C PD", cable: "Monitor USB-C cable", port: "Thunderbolt / USB-C" },
    { label: "Desk Dock", adapter: "Thunderbolt / USB-C Dock", cable: "Dock host cable", port: "Thunderbolt port" },
    { label: "MagSafe", adapter: "Apple USB-C Power Adapter", cable: "MagSafe 3 cable", port: "MagSafe 3" },
    { label: "Travel PD", adapter: "Compact USB-C PD Adapter", cable: "USB-C PD cable", port: "Direct USB-C" },
  ];

  window.BatmonChargers = {
    create(H) {
      const { esc, num, wh, duration, tsLabel, card, table, canvas, chart, timeOptions, saved, save } = H;
      const $ = (s) => document.querySelector(s);
      const stored = saved("chargerLabels", {});
      const labels = stored && typeof stored === "object" && !Array.isArray(stored) ? stored : {};
      let selected = null, a = null, b = null, filter = "", page = 0, message = "";

      const label = (s) => {
        if (!s || s.id == null) return {};
        const value = labels[String(s.id)];
        return value && typeof value === "object" ? value : {};
      };
      const descriptor = (s) =>
        `${s?.descriptor?.description || "Unidentified source"} / ${num(s?.descriptor?.capability_w, 0, " W")}`;
      const title = (s) => label(s).adapter || descriptor(s);
      const setup = (s) =>
        [label(s).cable, label(s).port].filter(Boolean).join(" / ") || "Cable and port not labelled";
      const option = (s, currentId) =>
        `<option value="${s.id}" ${s.id === currentId ? "selected" : ""}>#${s.id} ${esc(title(s))} | ${esc(tsLabel(s.started))}</option>`;
      const selectedSession = (d) => (d.sessions || []).find((s) => s.id === selected) || (d.sessions || [])[0];

      const statusNames = {
        observing: "Observing",
        stale: "Readings are stale",
        disconnected: "On battery",
        policy_hold: "Holding at charge limit",
        charging: "Charging under current load",
        paused: "Charging paused",
        battery_assisting: "Battery assists the source",
      };

      function verdictTone(code) {
        if (["sustains_load", "fast_or_normal"].includes(code)) return "ok";
        if (["underpowered", "unstable_link", "peak_assist", "thermally_limited"].includes(code)) return "warn";
        return "info";
      }

      function verdictPairHtml(wv, sv) {
        if (!wv && !sv) return "";
        const w = wv || { code: "insufficient_data", label: "Insufficient workload observation", detail: "Waiting for AC telemetry." };
        const sp = sv || { code: "insufficient_data", label: "Insufficient charging window", detail: "Waiting for active charging below hold limit." };
        return `<div class="verdict-pair">
          <div class="verdict-box ${verdictTone(w.code)}">
            <div class="verdict-k">Workload support</div>
            <div class="verdict-v">${esc(w.label)}</div>
            <p class="note">${esc(w.detail || "")}</p>
          </div>
          <div class="verdict-box ${verdictTone(sp.code)}">
            <div class="verdict-k">Recharge speed</div>
            <div class="verdict-v">${esc(sp.label)}</div>
            <p class="note">${esc(sp.detail || "")}</p>
          </div>
        </div>`;
      }

      function contextBadgesHtml(item) {
        if (!item) return "";
        const pills = [];
        if (item.load_p50_w != null && item.load_p95_w != null) {
          pills.push(`<span class="pill">System load p50 ${num(item.load_p50_w, 1, " W")} / p95 ${num(item.load_p95_w, 1, " W")}</span>`);
        }
        if ((item.renegotiation_count || 0) > 0) {
          pills.push(`<span class="pill ${item.renegotiation_count >= 3 ? "warn" : "info"}">${num(item.renegotiation_count, 0)} PD profile drops</span>`);
        }
        if ((item.ext_display_sec || 0) >= 60) {
          const names = (item.display_names || []).length ? ` (${item.display_names.map(esc).join(", ")})` : "";
          pills.push(`<span class="pill info">External display ${duration(item.ext_display_sec / 60)}${names}</span>`);
        }
        if ((item.clamshell_sec || 0) >= 60) {
          pills.push(`<span class="pill">Clamshell ${duration(item.clamshell_sec / 60)}</span>`);
        }
        return pills.length ? `<div class="coverage-strip">${pills.join("")}</div>` : "";
      }

      function current(d) {
        const c = d.current;
        if (d.service_update_required) {
          return '<section class="charger-panel"><h2>Charger monitoring needs a service restart</h2><p class="note">The running web service has not loaded the charger update. Restart batmon to enable it. Existing battery history remains available below.</p></section>';
        }
        if (!c) {
          return `<section class="charger-panel"><h2>Connected source</h2><p class="empty">No charger observations yet. ${d.available ? "Connect a charger to begin collecting." : "Update the collector to begin recording source history."}</p></section>`;
        }
        const st = c.assessment || {}, connected = c.on_ac, live = st.code !== "stale";
        const s = (d.sessions || []).find((x) => x.id === c.session_id);
        return `<section class="charger-panel charger-current">
          <div class="charger-title">
            <div>
              <p class="eyebrow">Connected source</p>
              <h2>${connected ? esc(s ? title(s) : c.description || "Unidentified source") : "Running on battery"}</h2>
            </div>
            <span class="charger-status ${["battery_assisting", "stale"].includes(st.code) ? "attention" : ""}">${esc(statusNames[st.code] || "Observing")}</span>
          </div>
          <p>${esc(st.message || "")}</p>
          ${connected && (c.workload_verdict || c.speed_verdict) ? verdictPairHtml(c.workload_verdict, c.speed_verdict) : ""}
          ${live && c.recent_disconnects >= 2 ? `<p class="charger-observation">${c.recent_disconnects} observed power disconnections in the last 15 minutes. If these were not intentional, check the cable, port, dock or adapter. Sleep gaps are excluded.</p>` : ""}
          ${
            connected
              ? `<div class="charger-flow">
                  ${card("Source capability", num(c.capability_w, 0, " W"), "Negotiated PD / adapter ceiling reported by macOS.")}
                  ${card("Into the Mac", num(live ? c.input_w : null, 1, " W"), c.system_load_w != null ? `System demand ${num(c.system_load_w, 1, " W")}.` : "Cross-checked OS input telemetry.")}
                  ${card(c.watts < 0 ? "From the battery" : "Into the battery", num(live && c.watts != null ? Math.abs(c.watts) : null, 1, " W"), c.watts < 0 ? "The battery is assisting the power source." : "Net battery power; distinct from adapter rating.")}
                </div>
                ${s ? contextBadgesHtml(s) : ""}
                <p class="note">Profile ${num(c.profile_v, 1, " V")} / ${num(c.profile_a, 2, " A")}. Battery ${num(c.soc, 0, "%")} / ${num(c.temp, 1, " C")}. Last observed ${tsLabel(c.ts)}.</p>
                ${s ? `<p class="note">Session #${s.id}: ${esc(setup(s))}. <button type="button" data-charger-inspect="${s.id}">Inspect and label</button></p>` : ""}
                ${c.model?.fast_charge_reference_w ? `<p class="note">${esc(c.model.name)}: Apple lists a ${num(c.model.fast_charge_reference_w, 0, " W")} adapter with a suitable cable for fast charging. ${c.capability_w != null && c.capability_w < c.model.fast_charge_reference_w ? "This source is below that fast-charge reference; see the two verdicts above for workload support vs refill speed." : ""} <a href="https://support.apple.com/en-us/102378" target="_blank" rel="noopener noreferrer">Apple guidance</a></p>` : ""}
                <details><summary>Source identity and available PD profiles</summary><p class="note">${c.identity_kind === "reported_identifier" ? "macOS supplies a hardware identifier, stored as a local hash. It is not proof of authenticity." : "No unique serial reported (common on USB-C PD monitors and hubs). Matching descriptors can belong to different physical setups."} Source fingerprint ${esc(c.source_key)}. Label each setup below to distinguish monitor, dock, cable and port.</p><p class="note">${(c.profiles || []).map((p) => `${num(p.v, 1, " V")} / ${num(p.a, 2, " A")}`).join(" | ") || "No power profiles reported."}</p></details>`
              : ""
          }
          <p class="note">Evaluates observed power delivery and thermal/load behavior. It cannot certify electrical safety or cable authenticity.</p>
        </section>`;
      }

      function history(d) {
        const s = selectedSession(d);
        if (s) selected = s.id;
        const filtered = (d.sessions || []).filter(
          (x) => !filter || [title(x), setup(x), String(x.id)].join(" ").toLowerCase().includes(filter.toLowerCase())
        );
        page = Math.min(page, Math.max(0, Math.ceil(filtered.length / 10) - 1));
        const rows = filtered
          .slice(page * 10, page * 10 + 10)
          .map(
            (x) =>
              `<tr class="${x.id === selected ? "selected-row" : ""}">
                <td><button type="button" data-charger-inspect="${x.id}" aria-pressed="${x.id === selected}">#${x.id} ${esc(title(x))}</button><div class="note">${esc(setup(x))}</div><div class="note">${esc(descriptor(x))}</div></td>
                <td>${tsLabel(x.started)}<div class="note">${x.ended == null ? (d.current?.session_id === x.id && d.current?.assessment?.code !== "stale" ? "Recording" : "Awaiting collector") : "Closed"} | ${duration(x.observed_sec / 60)} observed</div></td>
                <td>${esc(x.workload_verdict?.label || "-")}<div class="note">${esc(x.speed_verdict?.label || `${num(x.avg_charge_w, 1, " W")} while charging`)}</div></td>
                <td>${num(x.soc_start, 0, "%")} to ${num(x.soc_end, 0, "%")}<div class="note">${wh(x.battery_in_wh)} in | ${duration((x.deficit_sec || 0) / 60)} assist</div></td>
              </tr>`
          )
          .join("");

        const presetButtons = PRESETS.map(
          (p, idx) => `<button type="button" data-charger-preset="${idx}">${esc(p.label)}</button>`
        ).join("");

        return `<section class="charger-panel">
          <h2>Connection history</h2>
          <p class="note">Full sessions observed in the last ${d.days || 30} days. Sleep gaps (&gt;90 s) and source changes start new sessions. Transient 1-tick PD jitter is absorbed cleanly.</p>
          <div class="charger-toolbar">
            <label for="charger-days">History <select id="charger-days">${[7, 30, 90].map((n) => `<option value="${n}" ${n === (d.days || 30) ? "selected" : ""}>${n} days</option>`).join("")}</select></label>
            <label for="charger-search">Find a setup <input id="charger-search" type="search" value="${esc(filter)}" placeholder="Monitor, adapter, cable, port or #id"></label>
          </div>
          ${table(["Source and setup", "Observed session", "Dual verdict", "Battery charge & energy"], rows)}
          <div class="charger-toolbar">
            <button type="button" id="charger-prev" ${page === 0 ? "disabled" : ""}>Previous</button>
            <span>${filtered.length ? `${page * 10 + 1}-${Math.min(filtered.length, page * 10 + 10)}` : "0"} of ${filtered.length} sessions${d.truncated ? ` (latest 500 of ${d.total_sessions})` : ""}</span>
            <button type="button" id="charger-next" ${(page + 1) * 10 >= filtered.length ? "disabled" : ""}>Next</button>
          </div>
          ${
            s
              ? `<div class="charger-detail">
                  <h3>Session #${s.id}: ${esc(title(s))}</h3>
                  ${verdictPairHtml(s.workload_verdict, s.speed_verdict)}
                  ${contextBadgesHtml(s)}
                  <div class="preset-chips"><span class="k">Quick setup presets:</span>${presetButtons}</div>
                  <form id="charger-label-form" class="charger-labels">
                    ${[
                      ["adapter", "Adapter or monitor", "Monitor USB-C PD"],
                      ["cable", "Cable", "USB-C cable, 1 m"],
                      ["port", "Port or dock", "Left Thunderbolt, direct"],
                    ]
                      .map(
                        ([k, name, placeholder]) =>
                          `<label for="charger-${k}">${name}<input id="charger-${k}" name="${k}" maxlength="80" value="${esc(label(s)[k] || "")}" placeholder="${placeholder}"></label>`
                      )
                      .join("")}
                    <button type="submit">Save setup labels</button>
                  </form>
                  <p class="note">Labels stay in this browser only. Labelling distinguishes a monitor's 65 W USB-C port from a standalone 65 W travel brick.</p>
                  <p id="charger-label-status" role="status">${esc(message)}</p>
                  <div id="charger-session-detail" aria-live="polite"><p class="note">Loading session details...</p></div>
                </div>`
              : '<p class="empty">Connect a charger to record your first session. Earlier battery history has no adapter identity.</p>'
          }
        </section>`;
      }

      function comparator(d) {
        const list = d.sessions || [];
        if (!list.some((s) => s.id === a)) a = list[1]?.id || null;
        if (!list.some((s) => s.id === b)) b = list[0]?.id || null;
        return `<section class="charger-panel">
          <h2>Compare two sessions</h2>
          <p>See how two setups charged under matched state-of-charge, temperature, and system-load conditions.</p>
          <div class="charger-compare-controls">
            <label for="charger-a">A / Baseline<select id="charger-a"><option value="">Select a session</option>${list.map((s) => option(s, a)).join("")}</select></label>
            <label for="charger-b">B / Alternative<select id="charger-b"><option value="">Select a session</option>${list.map((s) => option(s, b)).join("")}</select></label>
          </div>
          <div id="charger-comparison" aria-live="polite"><p class="note">${a && b ? "Comparing observed conditions..." : "Record and select two sessions to compare."}</p></div>
          <details><summary>How to compare a monitor, dock, cable or brick fairly</summary><ol><li>Connect the first setup and label its adapter/monitor, cable and port above.</li><li>Use an ordinary steady workload for 10-15 minutes while charging between 20% and 70% SoC.</li><li>Switch one part of the setup, label the new session, and observe at a similar battery level.</li><li>Select both sessions above. Only overlapping 10% SoC, 2 C temperature, and 5 W system-load strata are compared.</li></ol><p class="note">Comparison intervals use contiguous 45-second measurements in 20-70% SoC and 20-38 C pack temperature. Do not artificially deep-discharge your battery just to benchmark a charger.</p></details>
        </section>`;
      }

      function patterns(d) {
        const backendPatterns = new Map((d.patterns || []).map((p) => [p.source_key, p]));
        const groups = new Map();
        for (const s of d.sessions || []) {
          const l = label(s), hasName = !!(l.adapter || l.cable || l.port);
          const key = JSON.stringify([s.source_key, hasName ? l.adapter || "" : "", hasName ? l.cable || "" : "", hasName ? l.port || "" : ""]);
          if (!groups.has(key)) {
            groups.set(key, {
              source: s,
              hasName,
              n: 0,
              sec: 0,
              charge: 0,
              hold: 0,
              assist: 0,
              wh: 0,
              known: false,
              assistSessions: 0,
              reneg: 0,
              extDisplaySec: 0,
            });
          }
          const g = groups.get(key);
          g.n++;
          g.sec += s.observed_sec || 0;
          g.charge += s.charge_sec || 0;
          g.hold += s.hold_sec || 0;
          g.assist += s.deficit_sec || 0;
          g.assistSessions += s.deficit_sec >= 540 ? 1 : 0;
          g.reneg += s.renegotiation_count || 0;
          g.extDisplaySec += s.ext_display_sec || 0;
          if (s.battery_in_wh != null) {
            g.wh += s.battery_in_wh;
            g.known = true;
          }
        }

        const sorted = [...groups.values()].sort((x, y) => y.sec - x.sec);
        const rows = sorted
          .map((g) => {
            const bp = !g.hasName ? backendPatterns.get(g.source.source_key) : null;
            const wv = bp?.workload_verdict || g.source.workload_verdict;
            const sv = bp?.speed_verdict || g.source.speed_verdict;
            return `<tr>
              <td><strong>${esc(title(g.source))}</strong><div class="note">${esc(setup(g.source))}</div><div class="note">${g.hasName ? "User-labelled setup" : "Descriptor group; physical identity unlabelled"}${g.extDisplaySec >= 60 ? ` | External display ${duration(g.extDisplaySec / 60)}` : ""}</div></td>
              <td>${g.n}<div class="note">${duration(g.sec / 60)} observed</div></td>
              <td>${esc(wv?.label || "-")}<div class="note">${g.assistSessions ? `${g.assistSessions} sessions &gt;=9m assist` : "No sustained deficit"}</div></td>
              <td>${esc(sv?.label || "-")}<div class="note">${wh(g.known ? g.wh : null)} into pack</div></td>
              <td>${duration(g.hold / 60)}<div class="note">${g.reneg ? `${g.reneg} PD drops` : "Stable link"}</div></td>
            </tr>`;
          })
          .join("");

        const recurrent = sorted.filter((g) => g.assistSessions >= 3);
        return `<section class="charger-panel">
          <h2>Usage patterns</h2>
          <p class="note">Each setup receives two independent verdicts: whether it sustains your Mac's workload without draining the pack, and how fast it refills the battery when charging is active.</p>
          ${table(["Setup / source profile", "Sessions", "1. Workload support", "2. Recharge speed", "At limit / link"], rows)}
          ${recurrent.map((g) => `<p class="charger-observation">${esc(title(g.source))}: battery assistance recurred in ${g.assistSessions} sessions. Use a higher-wattage source during heavy work or compare cables above.</p>`).join("")}
          <p class="note">Zero battery gain during an active macOS charge limit (80% hold) is normal and never penalized as slow charging. Raw readings keep 48 h, minute traces 90 d, and session summaries long-term.</p>
        </section>`;
      }

      function markup(d = {}) {
        d = { sessions: [], patterns: [], ...d };
        if (!d.available) return `<div id="charger-widgets">${current(d)}</div>`;
        return `<div id="charger-widgets">${current(d)}${history(d)}${comparator(d)}${patterns(d)}</div>`;
      }

      async function bind(d, controls) {
        const { json, isCurrent, refresh, setDays } = controls;
        document.querySelectorAll("[data-charger-inspect]").forEach((el) =>
          el.addEventListener("click", () => {
            selected = Number(el.dataset.chargerInspect);
            message = "";
            refresh();
          })
        );
        document.querySelectorAll("[data-charger-preset]").forEach((el) =>
          el.addEventListener("click", () => {
            const p = PRESETS[Number(el.dataset.chargerPreset)];
            if (!p) return;
            if ($("#charger-adapter")) $("#charger-adapter").value = p.adapter;
            if ($("#charger-cable")) $("#charger-cable").value = p.cable;
            if ($("#charger-port")) $("#charger-port").value = p.port;
          })
        );
        $("#charger-prev")?.addEventListener("click", () => { page--; refresh(); });
        $("#charger-next")?.addEventListener("click", () => { page++; refresh(); });
        $("#charger-days")?.addEventListener("change", (e) => { page = 0; setDays(Number(e.target.value)); refresh(); });
        $("#charger-search")?.addEventListener("change", (e) => { filter = e.target.value; page = 0; refresh(); });
        $("#charger-label-form")?.addEventListener("submit", (e) => {
          e.preventDefault();
          const s = selectedSession(d);
          if (!s) return;
          labels[String(s.id)] = {
            adapter: $("#charger-adapter").value.trim().slice(0, 80),
            cable: $("#charger-cable").value.trim().slice(0, 80),
            port: $("#charger-port").value.trim().slice(0, 80),
          };
          const persisted = save("chargerLabels", labels);
          message =
            persisted === false
              ? "Browser storage is unavailable. Labels are kept for this page session only."
              : "Setup labels saved in this browser.";
          refresh();
        });
        $("#charger-a")?.addEventListener("change", (e) => { a = Number(e.target.value) || null; refresh(); });
        $("#charger-b")?.addEventListener("change", (e) => { b = Number(e.target.value) || null; refresh(); });

        const tasks = [];
        const s = selectedSession(d);
        if (s) {
          tasks.push(
            (async () => {
              try {
                const detail = await json(`/api/chargers/sessions/${s.id}`);
                if (!isCurrent() || selected !== s.id) return;
                const reason = {
                  observation_gap: "Observation gap (sleep or missing readings)",
                  disconnected: "External power disconnected",
                  profile_renegotiated: "USB-C PD power profile renegotiated without physical disconnect",
                  source_or_profile_changed: "Source or power profile changed",
                };
                $("#charger-session-detail").innerHTML = `<p class="note">${tsLabel(detail.started)} to ${tsLabel(detail.last_ts)}. ${esc(reason[detail.end_reason] || "Session remains open")}. Coverage ${num(detail.coverage_pct, 0, "%")} of this span.</p><div class="grid cols-4">${card("Battery received", wh(detail.battery_in_wh), `${duration((detail.power_observed_sec || 0) / 60)} with power readings`)}${card("Battery supplied", wh(detail.battery_out_wh), detail.load_p95_w != null ? `p95 load ${num(detail.load_p95_w, 1, " W")}` : "")}${card("Charging power", num(detail.avg_charge_w, 1, " W"), "Average during positive charging intervals.")}${card("Battery temperature", num(detail.avg_temp_c, 1, " C"), `Peak ${num(detail.max_temp_c, 1, " C")}`)}</div>${detail.points?.length ? canvas("charger-power", "Selected session: input power, system load and net battery power") + canvas("charger-soc", "Selected session: battery charge level") : '<p class="note">Minute traces are not available yet or have expired. Session totals remain available.</p>'}<p class="note">Charts show minute observations${detail.points_truncated ? "; only the latest 1,440 points are shown" : ""}. Net battery power is positive when charging and negative when assisting the adapter.</p>`;
                if (detail.points?.length) {
                  chart(
                    "charger-power",
                    [
                      { label: "Into Mac (W)", data: detail.points.map((p) => ({ x: p.minute, y: p.avg_input_w })) },
                      { label: "System load (W)", data: detail.points.map((p) => ({ x: p.minute, y: p.avg_load_w })) },
                      { label: "Net battery (W)", data: detail.points.map((p) => ({ x: p.minute, y: p.avg_battery_w })) },
                    ],
                    timeOptions("W")
                  );
                  chart(
                    "charger-soc",
                    [{ label: "Battery charge (%)", data: detail.points.map((p) => ({ x: p.minute, y: p.soc })) }],
                    timeOptions("%", { min: 0, max: 100 })
                  );
                }
              } catch (e) {
                if (isCurrent() && $("#charger-session-detail")) {
                  $("#charger-session-detail").innerHTML = `<p class="note">Session details unavailable: ${esc(e.message)}. Refresh to retry.</p>`;
                }
              }
            })()
          );
        }
        if (a && b) {
          tasks.push(
            (async () => {
              try {
                const result = await json(`/api/chargers/compare?a=${a}&b=${b}`);
                if (!isCurrent() || !$("#charger-comparison")) return;
                $("#charger-comparison").innerHTML =
                  result.status === "comparable"
                    ? `<div class="charger-flow">${card("A / Matched charging power", num(result.a_w, 1, " W"))}${card("B / Matched charging power", num(result.b_w, 1, " W"))}${card("B compared with A", (result.delta_w > 0 ? "+" : "") + num(result.delta_w, 1, " W"))}</div><p>${esc(result.reason)}</p><p class="note">${duration(result.matched_sec / 60)} matched in each session across ${result.strata.length} shared condition bands. A eligible: ${duration(result.a_eligible_sec / 60)}. B eligible: ${duration(result.b_eligible_sec / 60)}.</p>`
                    : `<p class="charger-observation">Comparison withheld</p><p>${esc(result.reason)}</p><p class="note">Shared conditions so far: ${duration(result.matched_sec / 60)}. At least 5 minutes are needed.</p>`;
              } catch (e) {
                if (isCurrent() && $("#charger-comparison")) {
                  $("#charger-comparison").innerHTML = `<p class="note">Comparison unavailable: ${esc(e.message)}. Refresh to retry.</p>`;
                }
              }
            })()
          );
        }
        await Promise.all(tasks);
      }

      function resetLabels() {
        for (const k of Object.keys(labels)) delete labels[k];
        selected = null;
        a = null;
        b = null;
        message = "";
      }

      return { markup, bind, verdictPairHtml, title, setup, resetLabels };
    },
  };
})();
