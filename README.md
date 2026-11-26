<p align="center">
  <img src="docs/batmon-cover.svg" alt="batmon - Know your battery. Own your workday." width="100%">
</p>

<h1 align="center">batmon: battery monitor for Apple Silicon MacBooks</h1>

<p align="center">
  <strong>Find the activity behind the drain. Plan your time away from a charger.<br>Understand how your MacBook's battery changes over time.</strong>
</p>

<p align="center">
  Free, open-source battery monitoring with a native menu bar app and a local dashboard.<br>
  App energy estimates. Runtime forecasts. Charger checks. Battery health history.<br>
  No account. No cloud service. No subscription.
</p>

<p align="center">
  <a href="#install">Install batmon</a> ·
  <a href="#a-better-answer-to-three-everyday-questions">Explore the features</a> ·
  <a href="#private-by-design">Privacy</a> ·
  <a href="LICENSE">GPL-3.0</a>
</p>

---

## A better answer to three everyday questions

### "Will I make it through the next meeting?"

Choose a **10%, 20% or 30% reserve**, set how long you need to keep going, and compare your goal with a runtime range based on recent battery use. Keep charge and power in your menu bar; open the dashboard when you want the full picture.

The estimate adapts to your recent load. It pauses on AC and waits for enough continuous battery readings before making a prediction.

### "What is keeping my Mac busy?"

Explore a searchable app activity ranking, CPU/GPU/Neural Engine power, and charge history on a shared timeline. In the recent 24-hour view, filter app estimates by **battery or AC** to see how the picture changes away from your desk.

Then try one change. The Advisor walks you through a **before/after experiment**, checks measurement coverage and brightness, and compares observed power under the conditions you control.

### "Is this a busy week, or a battery problem?"

See the **macOS battery assessment** alongside raw capacity trends, weekly medians and cycle history. Review time spent at higher charge levels, recurring events and changes between equal **7-day or 30-day windows**.

The Health view also checks short-term capacity predictions against later historical readings. You can see how well a model performed before putting weight on its forecast.

> **Useful numbers, with their meaning attached.** App energy is an estimate of chip activity, not a direct measurement of an app's share of the whole battery. Missing readings stay unknown. An unreliable long-term forecast stays withheld.

## Small in the menu bar. Detailed when you need it.

Five focused views take you from a quick glance to a full diagnostic report, with Dark, Light, Auto and Print themes.

| View | What you can do |
| :--- | :--- |
| **Now** | Check charge, power, live charger verdicts, sensor temperatures, reserve and runtime goal. |
| **Report** | Review your 7-, 30- or 90-day battery report with collection coverage up front, evidence-based care cards ("what to avoid" + 7-day local follow-up), standby sleep drain, dual charger verdicts, and redacted JSON/CSV/PDF exports. |
| **Usage** | Inspect synchronized multi-lane charge, power, chip domains and temperature timelines with corroborated sleep/gap bands, plus sub-lenses for Apps, Standby Sleep, Energy Balance, Anomalies and A/B Experiments. |
| **Health** | Compare macOS Battery Health against 7-day raw SMC capacity medians, pack-segmented history (`battery_id`), cycle counts, OS update pins, and collapsible cell-voltage/lifetime diagnostics. |
| **Charging** | Evaluate every monitor, dock, MagSafe or USB-C PD setup on two independent axes - **1. Workload Support** (with `SystemLoad` headroom) and **2. Recharge Speed** - and compare labelled sessions under matched conditions. |

A **Keep awake** switch is there for long-running work. It prevents idle sleep while leaving lid-close and manual sleep behavior intact. Native charge-limit status appears when macOS exposes it; Battery settings are one click away.

## Install

**Built for Apple Silicon MacBooks.** Developed and checked on MacBook Pro M4 Pro (`Mac16,8`) and M5 Pro (`Mac17,8`) across macOS 26.5 through 27.2, with reference profiles for MacBook Air and MacBook Pro `M1` through `M5`. Other Apple Silicon/macOS combinations may expose different sensors and degrade gracefully when a sensor is absent. Intel Macs are not supported.

You need Git, a persistent Python `3.10+` installation (for example via Homebrew or `uv python install 3.13`) for the local web dashboard and menu bar app, and Apple's Command Line Tools Python at `/usr/bin/python3` for the system collector. If Command Line Tools are missing, run `xcode-select --install` and finish Apple's installer first.

```bash
git clone https://github.com/m1l0rdz/batmon.git
cd batmon
./install.sh
```

Run the installer as your normal user. It requests administrator access for the system collector, installs Python dependencies in a local virtual environment, and starts the collector, web service and menu bar app.

**Open [127.0.0.1:8899](http://127.0.0.1:8899/) and you're in.** Keep the cloned folder in place: the web service and menu bar app run from it.

### Your first few minutes

1. **Open Now.** Check your first live readings, connected power source status, and choose your reserve.
2. **Use your Mac normally.** A runtime range needs at least five minutes of continuous battery observations.
3. **Explore Usage, Health and Charging.** Label your desk monitor, dock or travel adapter in **Charging** to track workload support and refill speed separately; longer-range summaries build automatically as collection hours complete.
4. **Return to Report.** Review your 7-, 30- or 90-day report with collection coverage up front, evidence-based battery care actions, and local 7-day follow-up tracking.

<details>
<summary><strong>Updating and uninstalling</strong></summary>

To update an unmodified checkout, pull the latest code and rerun the installer. Your history stays in the local database.

```bash
git pull --ff-only
./install.sh
```

To remove the background services and installed collector while keeping your history:

```bash
./uninstall.sh
```

To also **permanently delete the collected history**, use `./uninstall.sh --purge` instead. The cloned project folder and its virtual environment remain in place.

</details>

<details>
<summary><strong>Installer stopped with "Python 3.10+" or "Failed building wheel for pyobjc-core"</strong></summary>

Both mean the only `python3` on the Mac is Apple's Xcode/Command Line Tools Python 3.9. It still runs the system collector, but the dashboard and menu bar app need Python 3.10 or newer. Installers from before this check reached `pip` and failed while compiling `pyobjc-core` with `-Wdefault-const-init-var-unsafe` errors.

Install a newer Python with one of these options:

```bash
brew install python                                   # Homebrew
# or the macOS installer from https://www.python.org/downloads/macos/
# or uv:
curl -LsSf https://astral.sh/uv/install.sh | sh && ~/.local/bin/uv python install 3.13
```

Then update and rerun the installer from the cloned folder. It replaces the old `.venv` automatically.

```bash
git pull --ff-only
./install.sh
```

</details>

## Help test your MacBook

Trying batmon on another Apple Silicon MacBook? [Share a compatibility report](https://github.com/m1l0rdz/batmon/issues/new?title=Compatibility%20report). Include your Mac model and chip, macOS version, whether installation succeeded, and any missing readings. A successful install is useful feedback too.

If something fails, include the error message and what you expected to happen. Review logs and screenshots for personal information before sharing; you do not need to upload your battery database.

## Private by design

Your battery history belongs on your Mac.

- **Local storage.** Measurements stay in SQLite. There is no account, cloud backend or usage analytics service.
- **Local access.** The dashboard listens on `127.0.0.1`, not your network interface. Its scripts, charts and fonts need no CDN.
- **A narrow collector.** The privileged process uses macOS tools and opens no network sockets. The dashboard reads the database without writing to it.
- **Your choices stay yours.** Goals, the action journal and event acknowledgements are stored in your browser. They do not silently change macOS settings.

Installation downloads Python dependencies. Optional guidance links open external websites; collected telemetry is not uploaded by batmon.

<details>
<summary><strong>How the measurements work</strong></summary>

| Signal | Collection and scope |
| :--- | :--- |
| Battery charge, current and voltage | `ioreg` (`AppleSmartBattery`) plus read-only `AppleSMC` cell/lifetime fallback every 15 seconds. |
| Charger & USB-C PD telemetry | Negotiated `AdapterDetails`, `PowerTelemetryData` (`SystemLoad` & input W), and port detach counters, with raw serials SHA-256 hashed locally. |
| Sleep & collection gaps | Kernel `CLOCK_UPTIME_RAW` + `kern.boottime` corroboration separating true Mac standby (`%/h`) from reboots and restarts without holding wake assertions. |
| Chip and app activity | A short `powermetrics` sample each minute; app energy is allocated from relative Energy Impact. |
| Battery condition | The macOS assessment, shown alongside raw SMC capacity medians and segmented by active `battery_id`. |
| History | Raw samples for 48 hours, hourly summaries for 90 days, daily summaries retained indefinitely. |

Recent app source filters use estimated time alignment. Historical app summaries combine AC and battery. Chip and battery readings have different sampling intervals, so their difference cannot identify display, Wi-Fi or SSD consumption.

The habits score describes available charging observations, not battery health or remaining lifespan. Before/after comparisons are observational; workload and other unmeasured conditions can still explain a change.

Data is stored at `/usr/local/var/batmon/batmon.db`. The stack is Python, FastAPI, SQLite, a native `rumps` menu bar app and a vanilla JavaScript dashboard with bundled Chart.js.

</details>

<details>
<summary><strong>If a reading or export is unavailable</strong></summary>

- **Missing temperature or charge limit:** sensor and policy availability varies with macOS and hardware. Unavailable values are not treated as zero.
- **No runtime yet:** use battery power and allow at least five uninterrupted minutes of usable observations. Sleep gaps or a change of power source restart the window.
- **No long-term forecast:** enough stable history is required. An observed trend can still be shown without extrapolating it into a replacement date.
- **An embedded browser does not download:** JSON and CSV exports include a readable preview and a Copy data button. For Print / Save as PDF, use a browser that supports printing, such as Safari or Chrome.
- **Dashboard does not open:** check `~/Library/Logs/batmon/batmon-web.log` and `/usr/local/var/batmon/batmond.out.log`, then report the error with your Mac model and macOS version. Review logs before sharing them.

</details>

---

<p align="center">
  <strong>Make your next battery decision with a little more clarity.</strong><br>
  <a href="#install">Install batmon</a> ·
  <a href="https://github.com/m1l0rdz/batmon/issues">Report an issue</a> ·
  <a href="LICENSE">Read the license</a>
</p>
