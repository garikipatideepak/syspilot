# SysPilot

**Local, read-only Windows PC diagnostics and troubleshooting dashboard.**

[![Tests](https://github.com/garikipatideepak/syspilot/actions/workflows/tests.yml/badge.svg)](https://github.com/garikipatideepak/syspilot/actions/workflows/tests.yml)
![Version](https://img.shields.io/badge/version-v0.6.0-blue)
![Platform](https://img.shields.io/badge/platform-Windows%2010%2F11-lightgrey)
![Python](https://img.shields.io/badge/python-3.12%2B-3776AB)
![License](https://img.shields.io/badge/license-MIT-green)

SysPilot runs completely locally on `127.0.0.1` using **FastAPI**, **psutil**, Python's standard library (`sqlite3`, `winreg`, `socket`, `struct`, `subprocess` with `shell=False`), and plain **HTML/CSS/JavaScript**. No Node.js, no cloud APIs, and no external AI models are required.

---

## Technology Stack

| Layer | Technology | Official Documentation |
|---|---|---|
| Language | Python 3.12+ (`sqlite3`, `winreg`, `socket`, `struct`, `concurrent.futures`, `venv`) | https://docs.python.org/3/ |
| API Framework | FastAPI (`0.168.3`) | https://fastapi.tiangolo.com/ |
| ASGI Server | Uvicorn (`0.58.0`) | https://www.uvicorn.org/ |
| System Metrics | psutil (`7.2.2`) | https://psutil.readthedocs.io/ |
| Local History | SQLite (Python stdlib `sqlite3`) | https://www.sqlite.org/docs.html |
| Frontend | Plain HTML5, CSS3, and JavaScript (no build step, no Node.js) | https://developer.mozilla.org/en-US/docs/Web |
| Testing | pytest (`9.2.0`) & HTTPX (`0.29.0`) | https://docs.pytest.org/ / https://www.python-httpx.org/ |

---

## Features & Completed Phases

| Tab | Phase | Capabilities |
|---|---|---|
| **Overview** | Phase 1 | Live CPU (overall + per-core), RAM, and swap with SVG sparklines; fixed storage volumes; OS/hardware specs (`psutil` + optional read-only CIM); battery status & WMI capacity health; sortable, server-searchable running processes. |
| **Process Intelligence** | Phase 2 | Top 10 resource consumers with transparent CPU/RAM thresholds (`System Idle Process` excluded), normalized CPU%, plain-English explanations, and optional local SQLite tracking (`data/syspilot.db`). |
| **Storage Intelligence** | Phase 2 | User-initiated, cancellable, read-only directory scanner with safe folder presets, category breakdown, largest 15 folders, largest 20 files, and review-only temporary/log file detection. Skips protected Windows system directories, symlinks, and directory junctions. |
| **Network Intelligence** | Phase 3 | Active adapter, connection status, local IPv4, default gateway & IPv4 DNS (`ipconfig /all`), link speed, Wi-Fi signal/rate (`netsh`, omits SSID/BSSID), bounded `ping` latency/packet loss/stability, pure-stdlib UDP DNS comparison, and SQLite latency history. |
| **System Health** | Phase 4 | Combined 7-dimension health summary, last boot time & uptime (honest Event ID `100` fallback), read-only `winreg`/Startup-folder audit separating verified status from estimated impact, and fast `psutil.win_service_iter()` overview. |
| **Performance Intelligence** | Phase 5 | Single-pass CPU/RAM/disk I/O delta collector (`MB/s`, IOPS — separated from storage capacity), spike vs. sustained load detection, Top 10 CPU/Memory/Disk I/O, consistently heavy process streaks, SQLite history, and evidence-backed recommendations. Polls only while tab is active and visible. |
| **AI PC Assistant** | Phase 6 | Local deterministic diagnostic engine (zero cloud calls, zero fake typing animations) correlating Phase 1–5 data and SQLite history with severity ratings, correlation-vs-causation explanations, session results, and on-demand sanitized PC Health Reports (`.md` / `.json`). |

---

## Windows Requirements

- Windows 10 or Windows 11 (64-bit recommended)
- Python 3.12+ (uses stdlib `sqlite3`, `winreg`, `socket`, `venv`)
- Modern desktop or mobile browser (Edge, Chrome, Firefox)
- Optional: no Node.js or administrator privileges required (restricted Windows sensors/logs fall back gracefully and report `unavailable` honestly)

---

## Installation & Setup

```powershell
git clone <your-repo-url>
cd syspilot

python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

## Run Locally

```powershell
.\.venv\Scripts\python.exe -m uvicorn backend.main:app --host 127.0.0.1 --port 8000
```

Open `http://127.0.0.1:8000` in your browser.

*(If port `8000` is already in use, choose another loopback port such as `--port 8001`.)*

## Run Tests

```powershell
.\.venv\Scripts\python.exe -m pytest tests -v
```

---

## API Overview

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/api/health` | Health check (`status`, `version`, `mode`) |
| `GET` | `/api/system/snapshot` | Live CPU, RAM, swap, disks, battery summary |
| `GET` | `/api/system/processes` | Processes (`sortBy=memory\|cpu\|name`, `limit=1..100`, `q`) |
| `GET` | `/api/system/hardware` | Non-sensitive OS/hardware summary |
| `GET` | `/api/system/battery` | Battery status and WMI capacity health |
| `GET` | `/api/processes/intelligence` | Top 10 consumers, thresholds, and explanations |
| `GET` / `POST` / `DELETE` | `/api/processes/history*` | Tracked process SQLite history (clearing requires `confirm=true`) |
| `GET` / `POST` | `/api/storage/presets`, `/api/storage/scans*` | Safe presets and cancellable read-only storage scans |
| `GET` / `POST` / `DELETE` | `/api/network/*` | Overview, bounded ping/DNS checks, SQLite history |
| `GET` | `/api/health/summary`, `/api/health/boot` | Combined 7-dimension summary and boot health |
| `GET` | `/api/startup/entries`, `/api/services` | Read-only startup entries and Windows services |
| `GET` / `DELETE` | `/api/performance/snapshot`, `/api/performance/history` | Live deltas, recommendations, SQLite history |
| `GET` | `/api/assistant/questions` | Suggested questions and local engine metadata |
| `POST` | `/api/assistant/diagnose` | Local correlated diagnosis (`question`, `refresh`) |
| `GET` | `/api/reports/health?format=md\|json` | On-demand sanitized PC Health Report download |

---

## Security & Privacy Design

- **Strictly read-only diagnostics:** Never terminates or suspends processes, disables startup entries, alters Windows services/registry/power/firewall/DNS settings, deletes user files, scans ports, or captures packets.
- **Loopback-only binding:** Serves locally on `127.0.0.1` with no cloud API calls or external telemetry.
- **No arbitrary command execution:** External Windows utilities (`ping.exe`, `ipconfig.exe`, `netsh.exe`, read-only PowerShell CIM queries) use fixed argument lists with `shell=False`, strict host/path validation, and short timeouts.
- **Privacy by omission & redaction:** Omits process command-line arguments, environment variables, usernames, service account names, Wi-Fi SSID/BSSID, hardware serial numbers, and file contents. Storage scans return relative paths only; assistant outputs and reports apply defense-in-depth path and secret redaction.
- **Web hardening:** Strict Content Security Policy (`default-src 'self'`), `X-Content-Type-Options: nosniff`, `X-Frame-Options: DENY`, `Referrer-Policy: no-referrer`, parameterized SQLite queries, and `textContent`-only DOM rendering (no `innerHTML`).

---

## Project Structure

```text
syspilot/
├── backend/
│   ├── main.py            # FastAPI routes, validation, security headers
│   ├── monitor.py         # Phase 1 & 2 system/process collectors
│   ├── storage.py         # Phase 2 read-only directory analyzer
│   ├── history.py         # SQLite store (gitignored data/syspilot.db)
│   ├── network.py         # Phase 3 overview, ping, and DNS checks
│   ├── system_health.py   # Phase 4 startup, services, boot, summary
│   ├── performance.py     # Phase 5 CPU/RAM/disk deltas & recommendations
│   ├── assistant.py       # Phase 6 local deterministic assistant & reports
│   └── requirements.txt
├── frontend/
│   ├── index.html         # 7-tab accessible SPA shell
│   ├── styles.css         # Responsive light/dark theme tokens
│   └── *.js               # Tab modules (CSP-safe, zero innerHTML)
├── tests/                 # Unit & API tests (Phases 1–6)
├── .gitignore
├── LICENSE
├── requirements.txt
└── README.md
```

---

## Known Limitations

- CPU temperature is not exposed via standard Windows `psutil` APIs.
- Per-IO disk response time (ms) is not reliably exposed via `psutil` on Windows.
- Windows boot duration (Event ID `100`) may be unavailable without elevated permissions.
- Some laptop firmware does not expose battery design capacity over WMI, so battery health percentage is reported as unavailable when missing.
- Direct DNS server comparison queries use UDP port 53 (no TCP/DoH fallback).
- Rolling CPU spike/sustained streaks and disk I/O throughput baselines live in memory and reset on server restart (SQLite history persists locally in `data/syspilot.db`).

## Documentation & License

- [CHANGELOG.md](CHANGELOG.md) — Release history (`v0.6.0`)
- [SECURITY.md](SECURITY.md) — Responsible vulnerability reporting and security model
- [LICENSE](LICENSE) — MIT License
