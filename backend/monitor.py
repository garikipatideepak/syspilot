"""Read-only system monitoring collectors for SysPilot Phase 1."""

from __future__ import annotations

import json
import platform
import shutil
import subprocess
import time
from datetime import datetime, timezone
from typing import Any, Literal

import psutil

SortField = Literal["memory", "cpu", "name"]

_POWERSHELL_TIMEOUT_SEC = 5
_PS_EXE = shutil.which("powershell.exe") or shutil.which("powershell")


def _run_readonly_ps_json(script: str) -> dict[str, Any] | list[Any] | None:
    """Run a fixed, read-only PowerShell snippet and parse its JSON output."""
    if platform.system() != "Windows" or not _PS_EXE:
        return None
    try:
        proc = subprocess.run(
            [_PS_EXE, "-NoProfile", "-NonInteractive", "-Command", script],
            capture_output=True,
            text=True,
            timeout=_POWERSHELL_TIMEOUT_SEC,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None

    if proc.returncode != 0 or not proc.stdout.strip():
        return None

    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        return None

    if isinstance(data, (dict, list)):
        return data
    return None


def _first_dict(payload: dict[str, Any] | list[Any] | None) -> dict[str, Any] | None:
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        return payload[0]
    return None


def _positive_int(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and value > 0:
        return int(value)
    return None


def _get_disks() -> list[dict[str, Any]]:
    disks: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        opts = (part.opts or "").lower()
        if "cdrom" in opts or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        disks.append(
            {
                "device": part.device,
                "mountpoint": part.mountpoint,
                "filesystem": part.fstype,
                "totalBytes": usage.total,
                "usedBytes": usage.used,
                "freeBytes": usage.free,
                "percent": round(float(usage.percent), 1),
            }
        )
    return disks


def get_snapshot() -> dict[str, Any]:
    """Return a real-time read-only snapshot of CPU, memory, swap, disks, and battery."""
    per_core = [round(float(v), 1) for v in psutil.cpu_percent(interval=0.1, percpu=True)]
    overall_cpu = round(sum(per_core) / len(per_core), 1) if per_core else 0.0
    try:
        freq = psutil.cpu_freq()
    except (RuntimeError, OSError, NotImplementedError):
        freq = None
    mem = psutil.virtual_memory()
    # Windows PDH swap counters can fail in restricted or misconfigured environments.
    try:
        swap = psutil.swap_memory()
        swap_summary = {
            "available": True,
            "totalBytes": swap.total,
            "usedBytes": swap.used,
            "freeBytes": swap.free,
            "percent": round(float(swap.percent), 1),
        }
    except (RuntimeError, OSError):
        swap_summary = {
            "available": False,
            "totalBytes": 0,
            "usedBytes": 0,
            "freeBytes": 0,
            "percent": 0.0,
        }
    bat = psutil.sensors_battery()

    battery_summary: dict[str, Any]
    if bat is None:
        battery_summary = {
            "available": False,
            "percent": None,
            "powerPlugged": None,
            "secondsLeft": None,
        }
    else:
        secs = int(bat.secsleft) if bat.secsleft is not None and bat.secsleft >= 0 else None
        battery_summary = {
            "available": True,
            "percent": round(float(bat.percent), 1),
            "powerPlugged": bool(bat.power_plugged) if bat.power_plugged is not None else None,
            "secondsLeft": secs,
        }

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "cpu": {
            "percent": overall_cpu,
            "perCorePercent": per_core,
            "physicalCores": psutil.cpu_count(logical=False),
            "logicalCores": psutil.cpu_count(logical=True) or len(per_core) or 1,
            "frequencyMhz": round(float(freq.current), 1) if freq and freq.current else None,
        },
        "memory": {
            "totalBytes": mem.total,
            "usedBytes": mem.used,
            "availableBytes": mem.available,
            "percent": round(float(mem.percent), 1),
        },
        "swap": swap_summary,
        "disks": _get_disks(),
        "battery": battery_summary,
    }


def get_processes(
    sort_by: SortField = "memory",
    limit: int = 25,
    query: str | None = None,
) -> dict[str, Any]:
    """Return running processes without sensitive fields (no cmdline, env, or username)."""
    entries: list[dict[str, Any]] = []
    skipped = 0
    needle = query.strip().lower() if query else ""

    for proc in psutil.process_iter(
        attrs=["pid", "name", "status", "cpu_percent", "memory_info", "memory_percent"]
    ):
        try:
            info = proc.info
            mem_info = info.get("memory_info")
            rss_bytes = int(mem_info.rss) if mem_info is not None else 0
            entries.append(
                {
                    "pid": int(info.get("pid") or proc.pid),
                    "name": str(info.get("name") or "unknown"),
                    "status": str(info.get("status") or "unknown"),
                    "cpuPercent": round(float(info.get("cpu_percent") or 0.0), 1),
                    "memoryMb": round(rss_bytes / (1024 * 1024), 1),
                    "memoryPercent": round(float(info.get("memory_percent") or 0.0), 1),
                }
            )
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            skipped += 1

    total = len(entries)
    if needle:
        entries = [
            p for p in entries
            if needle in p["name"].lower() or needle in str(p["pid"])
        ]

    if sort_by == "cpu":
        entries.sort(key=lambda p: (p["cpuPercent"], p["memoryMb"]), reverse=True)
    elif sort_by == "name":
        entries.sort(key=lambda p: p["name"].lower())
    else:
        entries.sort(key=lambda p: (p["memoryMb"], p["cpuPercent"]), reverse=True)

    return {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "sortBy": sort_by,
        "limit": limit,
        "query": needle or None,
        "totalProcesses": total,
        "matchedProcesses": len(entries),
        "skippedProcesses": skipped,
        "processes": entries[:limit],
    }


PROCESS_THRESHOLDS: dict[str, float] = {
    "cpuElevatedPercent": 50.0,
    "cpuHighPercent": 100.0,
    "memoryElevatedPercent": 8.0,
    "memoryHighPercent": 15.0,
    "memoryElevatedMb": 1024.0,
    "memoryHighMb": 2048.0,
}


def assess_process(proc: dict[str, Any], logical_cores: int = 1) -> dict[str, Any]:
    """Evaluate a process against transparent CPU/RAM thresholds."""
    cores = max(1, int(logical_cores or 1))
    cpu = float(proc.get("cpuPercent") or 0.0)
    mem_mb = float(proc.get("memoryMb") or 0.0)
    mem_pct = float(proc.get("memoryPercent") or 0.0)
    flags: list[str] = []
    notes: list[str] = []
    severity = "normal"

    if cpu >= PROCESS_THRESHOLDS["cpuHighPercent"]:
        flags.append("HIGH_CPU")
        notes.append(f"Using {cpu:.1f}% CPU (at least 1 full logical core).")
        severity = "high"
    elif cpu >= PROCESS_THRESHOLDS["cpuElevatedPercent"]:
        flags.append("ELEVATED_CPU")
        notes.append(f"Using {cpu:.1f}% CPU (over half a logical core).")
        severity = "elevated"

    if (
        mem_pct >= PROCESS_THRESHOLDS["memoryHighPercent"]
        or mem_mb >= PROCESS_THRESHOLDS["memoryHighMb"]
    ):
        flags.append("HIGH_MEMORY")
        notes.append(f"Holding {mem_mb:.0f} MB ({mem_pct:.1f}% of system RAM).")
        severity = "high"
    elif (
        mem_pct >= PROCESS_THRESHOLDS["memoryElevatedPercent"]
        or mem_mb >= PROCESS_THRESHOLDS["memoryElevatedMb"]
    ):
        flags.append("ELEVATED_MEMORY")
        notes.append(f"Holding {mem_mb:.0f} MB ({mem_pct:.1f}% of system RAM).")
        if severity == "normal":
            severity = "elevated"

    return {
        **proc,
        "cpuNormalizedPercent": round(cpu / cores, 1),
        "severity": severity,
        "flags": flags,
        "explanation": " ".join(notes) if notes else "Within typical CPU and RAM limits.",
    }


def get_process_intelligence(sort_by: Literal["memory", "cpu"] = "memory") -> dict[str, Any]:
    """Return top 10 resource consumers, threshold-flagged processes, and rules."""
    snapshot = get_processes(sort_by=sort_by, limit=500)
    logical_cores = psutil.cpu_count(logical=True) or 1

    # Exclude System Idle Process (PID 0) so free CPU capacity isn't flagged as load.
    active = [p for p in snapshot["processes"] if p["pid"] != 0]
    assessed = [assess_process(p, logical_cores=logical_cores) for p in active]
    flagged = [p for p in assessed if p["severity"] != "normal"]

    return {
        "timestamp": snapshot["timestamp"],
        "sortBy": sort_by,
        "logicalCores": logical_cores,
        "totalProcesses": snapshot["totalProcesses"],
        "skippedProcesses": snapshot["skippedProcesses"],
        "thresholds": PROCESS_THRESHOLDS,
        "topProcesses": assessed[:10],
        "flaggedProcesses": flagged[:20],
    }


def get_hardware() -> dict[str, Any]:
    """Return non-sensitive OS and hardware specifications with safe CIM fallback."""
    mem = psutil.virtual_memory()
    boot_ts = psutil.boot_time()
    boot_dt = datetime.fromtimestamp(boot_ts, tz=timezone.utc)
    uptime_sec = max(0, int(time.time() - boot_ts))

    # Fixed read-only query; intentionally excludes serial numbers and usernames.
    cpu_name = platform.processor() or "Unknown"
    manufacturer: str | None = None
    model: str | None = None
    source = "psutil"

    cim = _first_dict(
        _run_readonly_ps_json(
            "$c = try { Get-CimInstance -ClassName Win32_Processor -ErrorAction Stop | Select-Object -First 1 Name } catch { $null }; "
            "$s = try { Get-CimInstance -ClassName Win32_ComputerSystem -ErrorAction Stop | Select-Object -First 1 Manufacturer,Model } catch { $null }; "
            "[pscustomobject]@{ cpuName=if($c){$c.Name}else{$null}; manufacturer=if($s){$s.Manufacturer}else{$null}; model=if($s){$s.Model}else{$null} } | ConvertTo-Json -Compress"
        )
    )
    if cim:
        got_cim_field = False
        if isinstance(cim.get("cpuName"), str) and cim["cpuName"].strip():
            cpu_name = cim["cpuName"].strip()
            got_cim_field = True
        if isinstance(cim.get("manufacturer"), str) and cim["manufacturer"].strip():
            manufacturer = cim["manufacturer"].strip()
            got_cim_field = True
        if isinstance(cim.get("model"), str) and cim["model"].strip():
            model = cim["model"].strip()
            got_cim_field = True
        if got_cim_field:
            source = "psutil+cim"

    return {
        "os": f"{platform.system()} {platform.release()}",
        "osVersion": platform.version(),
        "architecture": platform.machine(),
        "cpuName": cpu_name,
        "physicalCores": psutil.cpu_count(logical=False),
        "logicalCores": psutil.cpu_count(logical=True) or 1,
        "totalMemoryGb": round(mem.total / (1024**3), 2),
        "manufacturer": manufacturer,
        "model": model,
        "bootTime": boot_dt.isoformat(),
        "uptimeSeconds": uptime_sec,
        "detailsSource": source,
    }


def get_battery() -> dict[str, Any]:
    """Return battery state and read-only WMI capacity health metrics when available."""
    bat = psutil.sensors_battery()
    if bat is None:
        return {
            "available": False,
            "percent": None,
            "powerPlugged": None,
            "secondsLeft": None,
            "designCapacityMwh": None,
            "fullChargeCapacityMwh": None,
            "healthPercent": None,
            "cycleCount": None,
            "source": "unavailable",
        }

    secs = int(bat.secsleft) if bat.secsleft is not None and bat.secsleft >= 0 else None
    wmi = _first_dict(
        _run_readonly_ps_json(
            "$d = try { (Get-CimInstance -Namespace root/wmi -ClassName BatteryStaticData -ErrorAction Stop | Select-Object -First 1).DesignedCapacity } catch { $null }; "
            "$f = try { (Get-CimInstance -Namespace root/wmi -ClassName BatteryFullChargedCapacity -ErrorAction Stop | Select-Object -First 1).FullChargedCapacity } catch { $null }; "
            "$k = try { (Get-CimInstance -Namespace root/wmi -ClassName BatteryCycleCount -ErrorAction Stop | Select-Object -First 1).CycleCount } catch { $null }; "
            "[pscustomobject]@{ designCapacity=$d; fullChargeCapacity=$f; cycleCount=$k } | ConvertTo-Json -Compress"
        )
    )

    design = _positive_int(wmi.get("designCapacity")) if wmi else None
    full = _positive_int(wmi.get("fullChargeCapacity")) if wmi else None
    cycles = _positive_int(wmi.get("cycleCount")) if wmi else None
    health = round((full / design) * 100.0, 1) if (design and full) else None
    source = "psutil+wmi" if (design or full or cycles) else "psutil"

    return {
        "available": True,
        "percent": round(float(bat.percent), 1),
        "powerPlugged": bool(bat.power_plugged) if bat.power_plugged is not None else None,
        "secondsLeft": secs,
        "designCapacityMwh": design,
        "fullChargeCapacityMwh": full,
        "healthPercent": health,
        "cycleCount": cycles,
        "source": source,
    }
