"""Read-only Windows startup, services, boot, and system health diagnostics (Phase 4)."""

from __future__ import annotations

import os
import platform
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

import psutil

from backend import monitor, network

try:
    import winreg
except ImportError:  # pragma: no cover - non-Windows fallback
    winreg = None  # type: ignore[assignment]

ServiceFilter = Literal["all", "running", "stopped", "disabled", "attention"]

_SCRIPT_HOSTS = {"wscript.exe", "cscript.exe", "mshta.exe", "powershell.exe", "pwsh.exe", "cmd.exe"}
_OPTIONAL_HELPER_RE = re.compile(
    r"(update|updater|launcher|tray|helper|agent|discord|steam|spotify|teams|onedrive|telegram|slack|epic)",
    re.IGNORECASE,
)

STARTUP_RULES_NOTE = (
    "Startup flags use transparent heuristics (missing target, temp/downloads folder, script host, "
    "or common optional helper names). Impact labels are estimates only — Windows does not expose "
    "exact per-app boot delay via read-only APIs. Nothing is labeled malicious without evidence."
)


def _location_category(raw_path: str) -> str:
    low = raw_path.lower().replace("/", "\\")
    if "\\temp\\" in low or "\\tmp\\" in low:
        return "Temp folder"
    if "\\downloads\\" in low:
        return "Downloads folder"
    if "\\windows\\system32\\" in low or "\\windows\\syswow64\\" in low:
        return "System32"
    if "\\windows\\" in low:
        return "Windows directory"
    if "\\program files (x86)\\" in low:
        return "Program Files (x86)"
    if "\\program files\\" in low:
        return "Program Files"
    if "\\appdata\\" in low:
        return "User AppData"
    if "\\startup\\" in low:
        return "Startup folder"
    return "Other location"


def _extract_target_path(raw_command: str) -> str:
    cleaned = raw_command.strip()
    if not cleaned:
        return ""
    if cleaned.startswith('"'):
        end = cleaned.find('"', 1)
        return cleaned[1:end].strip() if end > 1 else cleaned.strip('"')
    # Handle unquoted Windows paths ending in .exe/.lnk/.bat/.cmd/.ps1 before arguments.
    m = re.match(r"^(.+?\.(?:exe|lnk|bat|cmd|ps1|vbs|msi))(?:\s|$)", cleaned, re.IGNORECASE)
    if m:
        return m.group(1).strip()
    return cleaned.split()[0]


def _sanitize_startup_command(raw_command: str) -> dict[str, Any]:
    """Extract only executable basename and generic location category (no args or usernames)."""
    target = _extract_target_path(raw_command)
    expanded = os.path.expandvars(target) if target else ""
    exe_name = Path(expanded).name if expanded else "unknown"
    loc = _location_category(expanded) if expanded else "Other location"
    exists: bool | None = None
    if expanded and (":" in expanded or expanded.startswith("\\")):
        try:
            exists = Path(expanded).exists()
        except OSError:
            exists = None
    return {
        "executable": exe_name or "unknown",
        "locationCategory": loc,
        "exists": exists,
    }


def _decode_startup_approved(raw_bytes: Any) -> str:
    if not isinstance(raw_bytes, (bytes, bytearray)) or len(raw_bytes) == 0:
        return "unknown"
    first = raw_bytes[0]
    # In Windows StartupApproved\Run, even values (0x02/0x06) mean enabled, odd (0x03/0x07) disabled.
    if first in (0x02, 0x06):
        return "enabled"
    if first in (0x03, 0x07):
        return "disabled"
    return "unknown"


def _read_startup_approved_map(hive: Any, subkey: str) -> dict[str, str]:
    approved: dict[str, str] = {}
    if winreg is None:
        return approved
    try:
        with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
            idx = 0
            while True:
                try:
                    name, value, _vtype = winreg.EnumValue(key, idx)
                except OSError:
                    break
                approved[name.lower()] = _decode_startup_approved(value)
                idx += 1
    except OSError:
        return approved
    return approved


def assess_startup_entry(
    name: str,
    source: str,
    command_info: dict[str, Any],
    enabled_status: str = "unknown",
    exists: bool | None = None,
) -> dict[str, Any]:
    """Classify a startup entry transparently, separating verified facts from estimates."""
    exe = str(command_info.get("executable") or "unknown")
    loc = str(command_info.get("locationCategory") or "Other location")
    exe_low = exe.lower()

    flags: list[str] = []
    notes: list[str] = []

    if exists is False:
        flags.append("MISSING_TARGET")
        notes.append("Target file was not found on disk (possible leftover entry).")
    if loc == "Temp folder":
        flags.append("TEMP_LOCATION")
        notes.append("Configured to launch from a temporary directory — verify origin.")
    if loc == "Downloads folder":
        flags.append("USER_WRITABLE_LOCATION")
        notes.append("Configured to launch from Downloads — verify it was intentional.")
    if exe_low in _SCRIPT_HOSTS:
        flags.append("SCRIPT_HOST")
        notes.append(f"Uses script host ({exe}) at login — verify you recognize the task.")
    if _OPTIONAL_HELPER_RE.search(name) or _OPTIONAL_HELPER_RE.search(exe):
        flags.append("OPTIONAL_HELPER")
        notes.append("Matches common background helper/updater/launcher name — often optional at login.")

    if enabled_status == "disabled":
        est_impact = "none (disabled)"
    elif "SCRIPT_HOST" in flags or loc in ("Temp folder", "Downloads folder"):
        est_impact = "review"
    elif "OPTIONAL_HELPER" in flags:
        est_impact = "medium (est.)"
    elif loc in ("System32", "Windows directory"):
        est_impact = "low (est.)"
    else:
        est_impact = "low (est.)"

    review_status = "review" if flags else "normal"
    explanation = " ".join(notes) if notes else "Standard startup entry; no review rules triggered."

    return {
        "name": name,
        "source": source,
        "verified": {
            "enabledStatus": enabled_status,
            "executable": exe,
            "locationCategory": loc,
            "exists": exists,
        },
        "impactType": "estimate",
        "estimatedImpact": est_impact,
        "reviewStatus": review_status,
        "flags": flags,
        "explanation": explanation,
    }


def _scan_run_registry_entries() -> list[dict[str, Any]]:
    if platform.system() != "Windows" or winreg is None:
        return []

    hkcu_approved = _read_startup_approved_map(
        winreg.HKEY_CURRENT_USER,
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
    )
    hklm_approved = _read_startup_approved_map(
        winreg.HKEY_LOCAL_MACHINE,
        r"Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\Run",
    )

    locations = [
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKCU\\Run", hkcu_approved),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\CurrentVersion\RunOnce", "HKCU\\RunOnce", {}),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\Run", "HKLM\\Run", hklm_approved),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\Microsoft\Windows\CurrentVersion\RunOnce", "HKLM\\RunOnce", {}),
        (winreg.HKEY_LOCAL_MACHINE, r"Software\WOW6432Node\Microsoft\Windows\CurrentVersion\Run", "HKLM\\WOW6432\\Run", hklm_approved),
    ]

    entries: list[dict[str, Any]] = []
    for hive, subkey, label, approved_map in locations:
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as key:
                idx = 0
                while True:
                    try:
                        name, value, _vtype = winreg.EnumValue(key, idx)
                    except OSError:
                        break
                    idx += 1
                    if not isinstance(value, str):
                        continue
                    cmd_info = _sanitize_startup_command(value)
                    enabled = approved_map.get(name.lower(), "unknown")
                    entries.append(
                        assess_startup_entry(
                            name=str(name),
                            source=label,
                            command_info=cmd_info,
                            enabled_status=enabled,
                            exists=cmd_info["exists"],
                        )
                    )
        except OSError:
            continue
    return entries


def _scan_startup_folders() -> list[dict[str, Any]]:
    if platform.system() != "Windows":
        return []
    entries: list[dict[str, Any]] = []
    folders = [
        ("Startup folder (User)", os.path.join(os.environ.get("APPDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup")),
        ("Startup folder (All Users)", os.path.join(os.environ.get("PROGRAMDATA", ""), r"Microsoft\Windows\Start Menu\Programs\Startup")),
    ]
    for label, folder_str in folders:
        if not folder_str:
            continue
        folder = Path(folder_str)
        if not folder.is_dir():
            continue
        try:
            with os.scandir(folder) as it:
                for item in it:
                    if item.name.lower() == "desktop.ini":
                        continue
                    entries.append(
                        assess_startup_entry(
                            name=Path(item.name).stem,
                            source=label,
                            command_info={"executable": item.name, "locationCategory": "Startup folder"},
                            enabled_status="enabled",
                            exists=True,
                        )
                    )
        except OSError:
            continue
    return entries


def get_startup_entries() -> dict[str, Any]:
    """Return read-only Windows startup entries, counts, and heuristic review rules."""
    entries = _scan_run_registry_entries() + _scan_startup_folders()
    entries.sort(key=lambda e: (0 if e["reviewStatus"] == "review" else 1, e["name"].lower()))

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": "winreg+startup_folders" if platform.system() == "Windows" else "unavailable",
        "rulesNote": STARTUP_RULES_NOTE,
        "counts": {
            "total": len(entries),
            "enabled": sum(1 for e in entries if e["verified"]["enabledStatus"] == "enabled"),
            "disabled": sum(1 for e in entries if e["verified"]["enabledStatus"] == "disabled"),
            "flagged": sum(1 for e in entries if e["reviewStatus"] == "review"),
        },
        "entries": entries,
    }


def get_services_overview(
    status_filter: ServiceFilter = "all",
    query: str | None = None,
    limit: int = 150,
) -> dict[str, Any]:
    """Return read-only Windows services overview (omits binpath and username)."""
    if platform.system() != "Windows":
        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "source": "unavailable",
            "counts": {"total": 0, "running": 0, "stopped": 0, "disabled": 0, "autoStopped": 0},
            "matched": 0,
            "services": [],
        }

    needle = query.strip().lower() if query else ""
    all_services: list[dict[str, Any]] = []
    running = stopped = disabled = auto_stopped = 0

    try:
        iterator = psutil.win_service_iter()
    except (OSError, AttributeError):
        iterator = iter(())

    for svc in iterator:
        try:
            d = svc.as_dict()
        except (psutil.Error, OSError):
            continue
        status = str(d.get("status") or "unknown").lower()
        start_type = str(d.get("start_type") or "unknown").lower()
        name = str(d.get("name") or "")
        display_name = str(d.get("display_name") or name)
        desc = str(d.get("description") or "").strip()

        if status == "running":
            running += 1
        elif status == "stopped":
            stopped += 1
        if start_type == "disabled":
            disabled += 1

        flag = None
        note = None
        if start_type == "automatic" and status != "running":
            auto_stopped += 1
            flag = "AUTO_NOT_RUNNING"
            note = "Automatic service is stopped. Often normal for delayed or trigger-start Windows services."

        all_services.append(
            {
                "name": name,
                "displayName": display_name,
                "status": status,
                "startType": start_type,
                "description": desc or "No description provided by Windows.",
                "flag": flag,
                "note": note,
            }
        )

    filtered = all_services
    if status_filter == "running":
        filtered = [s for s in filtered if s["status"] == "running"]
    elif status_filter == "stopped":
        filtered = [s for s in filtered if s["status"] == "stopped"]
    elif status_filter == "disabled":
        filtered = [s for s in filtered if s["startType"] == "disabled"]
    elif status_filter == "attention":
        filtered = [s for s in filtered if s["flag"] is not None]

    if needle:
        filtered = [
            s for s in filtered
            if needle in s["name"].lower()
            or needle in s["displayName"].lower()
            or needle in s["description"].lower()
        ]

    filtered.sort(key=lambda s: (0 if s["flag"] else 1, s["displayName"].lower()))

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "source": "psutil.win_service_iter",
        "counts": {
            "total": len(all_services),
            "running": running,
            "stopped": stopped,
            "disabled": disabled,
            "autoStopped": auto_stopped,
        },
        "matched": len(filtered),
        "services": filtered[:limit],
    }


def _read_boot_duration_event() -> tuple[int | None, str, str]:
    """Read Windows BootTime (Event ID 100) if accessible; never invents values."""
    if platform.system() != "Windows":
        return None, "unavailable", "Boot performance event log is Windows-only."

    payload = monitor._run_readonly_ps_json(
        "$e = try { Get-WinEvent -LogName 'Microsoft-Windows-Diagnostics-Performance/Operational' "
        "-FilterXPath '*[System[EventID=100]]' -MaxEvents 1 -ErrorAction Stop } catch { $null }; "
        "if (-not $e) { return $null }; "
        "$xml = [xml]$e.ToXml(); "
        "$bt = ($xml.Event.EventData.Data | Where-Object { $_.Name -eq 'BootTime' }).'#text'; "
        "[pscustomobject]@{ bootTimeMs=$bt; recordedAt=$e.TimeCreated.ToUniversalTime().ToString('o') } "
        "| ConvertTo-Json -Compress"
    )
    if not isinstance(payload, dict) or not payload.get("bootTimeMs"):
        return (
            None,
            "unavailable",
            "Windows Diagnostics-Performance event log (ID 100) requires elevated access or has no recorded boot event.",
        )
    try:
        ms = int(payload["bootTimeMs"])
        if ms <= 0:
            raise ValueError("non-positive")
        recorded = str(payload.get("recordedAt") or "")
        note = f"Recorded by Windows Event ID 100 ({recorded})." if recorded else "Recorded by Windows Event ID 100."
        return ms, "windows_event_log_id_100", note
    except (ValueError, TypeError):
        return None, "unavailable", "Windows Event ID 100 contained an unreadable boot duration."


def get_boot_health() -> dict[str, Any]:
    """Return last boot timestamp, uptime, and honest boot duration availability."""
    boot_ts = psutil.boot_time()
    boot_dt = datetime.fromtimestamp(boot_ts, tz=timezone.utc)
    uptime_sec = max(0, int(time.time() - boot_ts))
    duration_ms, source, note = _read_boot_duration_event()

    return {
        "bootTime": boot_dt.isoformat(),
        "uptimeSeconds": uptime_sec,
        "bootDurationMs": duration_ms,
        "bootPerformanceSource": source,
        "bootPerformanceNote": note,
    }


def _status_from_pct(pct: float, warn: float = 75.0, crit: float = 90.0) -> str:
    if pct >= crit:
        return "critical"
    if pct >= warn:
        return "warning"
    return "healthy"


def get_health_summary() -> dict[str, Any]:
    """Aggregate real Phase 1–4 diagnostics into a transparent system health overview."""
    snap = monitor.get_snapshot()
    net = network.get_network_overview()
    startup = get_startup_entries()
    services = get_services_overview(status_filter="all", limit=1)
    boot = get_boot_health()

    cpu_pct = float(snap["cpu"]["percent"])
    mem_pct = float(snap["memory"]["percent"])
    disks = snap.get("disks") or []
    worst_disk = max(disks, key=lambda d: d["percent"]) if disks else None
    bat = snap.get("battery") or {}

    if not bat.get("available"):
        bat_dim = {"status": "unavailable", "summary": "No battery detected (desktop or sensor unavailable).", "source": "psutil"}
    else:
        bp = float(bat.get("percent") or 0.0)
        plugged = bool(bat.get("powerPlugged"))
        b_status = "healthy" if (plugged or bp > 25) else ("critical" if bp <= 15 else "warning")
        bat_dim = {
            "status": b_status,
            "summary": f"{bp:.0f}% ({'AC connected' if plugged else 'on battery'}).",
            "source": "psutil",
        }

    if worst_disk is None:
        disk_dim = {"status": "unavailable", "summary": "No readable fixed disk volumes.", "source": "psutil"}
    else:
        free_gb = worst_disk["freeBytes"] / (1024**3)
        disk_dim = {
            "status": _status_from_pct(float(worst_disk["percent"]), warn=75.0, crit=90.0),
            "summary": f"{worst_disk['mountpoint']} at {worst_disk['percent']:.1f}% ({free_gb:.1f} GB free).",
            "source": "psutil",
        }

    if not net.get("connected"):
        net_dim = {"status": "warning", "summary": "No active network adapter connected.", "source": net.get("source", "psutil")}
    else:
        sig = net.get("wifi", {}).get("signalPercent") if isinstance(net.get("wifi"), dict) else None
        sig_note = f", Wi-Fi signal {sig}%" if sig is not None else ""
        net_dim = {
            "status": "warning" if (sig is not None and sig < 35) else "healthy",
            "summary": f"{net.get('activeAdapter') or 'Connected'} ({net.get('ipv4') or 'IP unavailable'}{sig_note}).",
            "source": net.get("source", "psutil"),
        }

    sc = startup["counts"]
    startup_dim = {
        "status": "warning" if sc["flagged"] > 0 else "healthy",
        "summary": f"{sc['total']} entries detected ({sc['flagged']} flagged for review).",
        "source": startup.get("source", "winreg"),
    }

    svc_c = services["counts"]
    svc_dim = {
        "status": "healthy" if svc_c["autoStopped"] <= 10 else "warning",
        "summary": f"{svc_c['running']} running, {svc_c['stopped']} stopped ({svc_c['autoStopped']} auto-stopped).",
        "source": services.get("source", "psutil.win_service_iter"),
    }

    dimensions = {
        "cpu": {
            "status": _status_from_pct(cpu_pct, warn=75.0, crit=90.0),
            "summary": f"{cpu_pct:.1f}% across {snap['cpu']['logicalCores']} logical cores.",
            "source": "psutil",
        },
        "memory": {
            "status": _status_from_pct(mem_pct, warn=80.0, crit=92.0),
            "summary": f"{mem_pct:.1f}% used ({snap['memory']['usedBytes'] / (1024**3):.1f} / {snap['memory']['totalBytes'] / (1024**3):.1f} GB).",
            "source": "psutil",
        },
        "storage": disk_dim,
        "battery": bat_dim,
        "network": net_dim,
        "startup": startup_dim,
        "services": svc_dim,
    }

    statuses = [d["status"] for d in dimensions.values()]
    if "critical" in statuses:
        overall = "critical"
    elif "warning" in statuses:
        overall = "attention"
    else:
        overall = "healthy"

    flagged_dims = [k for k, v in dimensions.items() if v["status"] in ("critical", "warning")]
    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "overallStatus": overall,
        "attentionAreas": flagged_dims,
        "boot": boot,
        "dimensions": dimensions,
    }
