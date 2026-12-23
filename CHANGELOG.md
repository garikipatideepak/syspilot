# Changelog

All notable changes to SysPilot are documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and versions follow [Semantic Versioning](https://semver.org/).

## [0.6.0] - 2026-12-23

Initial public release of SysPilot (Phases 1–6 completed across 7 dashboard tabs).

### Added

- **Phase 1 — Overview:** Live read-only CPU (overall and per-core), RAM, and swap monitoring with SVG sparklines; fixed disk partition usage; OS/hardware specs (`psutil` with optional read-only CIM fallback); battery charge and WMI capacity health where available; sortable, server-searchable running processes (`sortBy`, `limit`, `q`).
- **Phase 2 — Process Intelligence:** Top 10 resource consumers with transparent CPU/RAM thresholds (`System Idle Process` excluded), core-normalized CPU%, plain-English explanations, and optional local SQLite tracking (`data/syspilot.db`, rate-limited to 1 write per 10 seconds, 24-hour retention, 5,000-row cap) with inline-confirmed clearing.
- **Phase 2 — Storage Intelligence:** User-initiated, cancellable, read-only directory scanner with safe folder presets (opaque IDs/labels only), extension category breakdown, largest 15 folders, largest 20 files, and review-only temporary/log file detection. Skips protected Windows system directories, symlinks, and directory junctions.
- **Phase 3 — Network Intelligence:** Active adapter, connection status, local IPv4, default gateway and IPv4 DNS via `ipconfig /all`, link speed, Wi-Fi signal and link rates via `netsh` (omits SSID/BSSID), bounded `ping` latency/packet loss/stability checks, pure-stdlib UDP DNS comparison, and SQLite latency history.
- **Phase 4 — System Health:** Combined 7-dimension health summary (CPU, RAM, storage, battery, network, startup, services); last boot time and uptime with honest Event ID `100` unavailability fallback; read-only `winreg`/Startup-folder audit separating verified status from estimated impact; fast `psutil.win_service_iter()` overview omitting `binpath` and service accounts.
- **Phase 5 — Performance Intelligence:** Single-pass CPU/RAM/disk I/O delta collector (`MB/s`, IOPS — separated from storage capacity), temporary spike vs. sustained load detection, Top 10 CPU/Memory/Disk I/O views, consistently heavy process streaks, SQLite history, and evidence-backed recommendations. Polls only while the tab is active and visible.
- **Phase 6 — AI PC Assistant:** Local deterministic diagnostic engine (no cloud calls, no external AI models) correlating Phase 1–5 data and SQLite history with word-boundary intent matching, severity ratings, correlation-vs-causation explanations, session results, and on-demand sanitized PC Health Reports (`.md` / `.json`).
- **Hardening & Testing:** Loopback-only binding (`127.0.0.1`), strict CSP (`default-src 'self'`), `textContent`-only DOM rendering (no `innerHTML`), parameterized SQLite queries, defense-in-depth path/token redaction, MIT `LICENSE`, `.gitignore`, root `requirements.txt`, and pytest suite across Phases 1–6.
