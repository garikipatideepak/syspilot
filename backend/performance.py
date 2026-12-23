"""Read-only Performance Intelligence collector with delta disk I/O & bottleneck checks (Phase 5)."""

from __future__ import annotations

import threading
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any

import psutil

CPU_HIGH_THRESHOLD = 80.0
MEM_HIGH_THRESHOLD = 85.0
DISK_HIGH_MB_S = 100.0
DISK_CAP_WARN_PCT = 85.0
SUSTAINED_SAMPLE_COUNT = 3
_HISTORY_WINDOW = 12


def _read_capacity_volumes() -> list[dict[str, Any]]:
    volumes: list[dict[str, Any]] = []
    for part in psutil.disk_partitions(all=False):
        opts = (part.opts or "").lower()
        if "cdrom" in opts or not part.fstype:
            continue
        try:
            usage = psutil.disk_usage(part.mountpoint)
        except (PermissionError, OSError):
            continue
        volumes.append(
            {
                "mountpoint": part.mountpoint,
                "percent": round(float(usage.percent), 1),
                "freeGb": round(usage.free / (1024**3), 2),
                "totalGb": round(usage.total / (1024**3), 2),
            }
        )
    return volumes


def _read_temperature() -> tuple[float | None, bool, str]:
    """Read CPU temperature only when reliably exposed; never fabricates values."""
    if not hasattr(psutil, "sensors_temperatures"):
        return None, False, "CPU temperature is not exposed via standard Windows psutil APIs."
    try:
        sensors = psutil.sensors_temperatures()  # type: ignore[attr-defined]
    except (OSError, AttributeError, NotImplementedError):
        return None, False, "CPU temperature sensor query failed."
    if not sensors:
        return None, False, "No readable CPU temperature sensors reported."
    for key in ("coretemp", "k10temp", "cpu_thermal", "acpitz"):
        entries = sensors.get(key)
        if entries and entries[0].current is not None:
            return round(float(entries[0].current), 1), True, f"Sensor: {key}"
    return None, False, "No supported CPU temperature sensor found."


def build_recommendations(
    cpu: dict[str, Any],
    memory: dict[str, Any],
    disk: dict[str, Any],
    processes: dict[str, Any],
) -> list[dict[str, str]]:
    """Generate transparent, evidence-backed recommendations from actual measurements."""
    recs: list[dict[str, str]] = []
    top_cpu = processes.get("topCpu") or []
    top_mem = processes.get("topMemory") or []
    top_disk = processes.get("topDisk") or []

    if cpu.get("loadPattern") == "sustained":
        culprit = f"{top_cpu[0]['name']} ({top_cpu[0]['cpuPercent']:.1f}% CPU)" if top_cpu else "multiple processes"
        recs.append(
            {
                "severity": "high",
                "area": "cpu",
                "title": "Sustained high CPU load detected",
                "observed": f"CPU at {cpu['percent']:.1f}% across {SUSTAINED_SAMPLE_COUNT}+ consecutive samples; top consumer: {culprit}.",
                "reason": "Sustained high CPU can slow UI responsiveness, increase fan noise, and drain battery faster.",
                "action": "Inspect the top CPU process and close or pause non-essential workloads if unexpected.",
            }
        )
    elif cpu.get("loadPattern") == "spike":
        culprit = f"{top_cpu[0]['name']} ({top_cpu[0]['cpuPercent']:.1f}% CPU)" if top_cpu else "active tasks"
        recs.append(
            {
                "severity": "info",
                "area": "cpu",
                "title": "Temporary CPU spike observed",
                "observed": f"CPU reached {cpu['percent']:.1f}% in the latest sample (top: {culprit}).",
                "reason": "Short bursts are normal when opening apps or compiling; sustained load matters more.",
                "action": "Monitor for a few more samples to see whether usage returns to baseline.",
            }
        )

    if memory.get("pressure") == "sustained":
        culprit = f"{top_mem[0]['name']} ({top_mem[0]['memoryMb']:.0f} MB)" if top_mem else "running apps"
        recs.append(
            {
                "severity": "high",
                "area": "memory",
                "title": "Sustained high memory pressure",
                "observed": f"RAM at {memory['percent']:.1f}% across {SUSTAINED_SAMPLE_COUNT}+ consecutive samples; largest: {culprit}.",
                "reason": "High RAM usage forces Windows to page memory to disk, noticeably slowing multitasking.",
                "action": "Review memory-heavy applications and unused browser tabs, or check for steady growth in Process History.",
            }
        )
    elif memory.get("pressure") == "elevated":
        culprit = f"{top_mem[0]['name']} ({top_mem[0]['memoryMb']:.0f} MB)" if top_mem else "running apps"
        recs.append(
            {
                "severity": "warning",
                "area": "memory",
                "title": "Elevated memory usage",
                "observed": f"RAM currently at {memory['percent']:.1f}% (largest: {culprit}).",
                "reason": "Approaching high pressure reduces free cache headroom.",
                "action": "Keep an eye on memory trend if launching additional heavy tools.",
            }
        )

    total_io = disk.get("totalMbPerSec")
    if disk.get("throughputAvailable") and total_io is not None and total_io >= DISK_HIGH_MB_S:
        culprit = f"{top_disk[0]['name']} ({top_disk[0]['ioRateMbPerSec']:.1f} MB/s)" if top_disk else "unknown process"
        recs.append(
            {
                "severity": "warning",
                "area": "disk_io",
                "title": "High disk read/write activity",
                "observed": f"Combined throughput {total_io:.1f} MB/s (top process: {culprit}).",
                "reason": "Heavy disk I/O can make app launches and file access feel sluggish.",
                "action": "Check whether a backup, update, indexer, or large copy is actively running.",
            }
        )

    for vol in disk.get("capacityVolumes") or []:
        if vol["percent"] >= DISK_CAP_WARN_PCT:
            recs.append(
                {
                    "severity": "warning",
                    "area": "storage_capacity",
                    "title": f"Low free space on {vol['mountpoint']} (storage capacity)",
                    "observed": f"{vol['mountpoint']} is {vol['percent']:.1f}% full ({vol['freeGb']:.1f} GB free).",
                    "reason": "This is a storage capacity issue (separate from disk I/O speed). Very low free space limits virtual memory and updates.",
                    "action": "Use the Storage Intelligence tab to inspect large folders and review old temporary files manually.",
                }
            )

    if not recs:
        recs.append(
            {
                "severity": "healthy",
                "area": "overall",
                "title": "No performance bottleneck detected",
                "observed": f"CPU {cpu['percent']:.1f}%, RAM {memory['percent']:.1f}%, and disk activity appear within normal limits.",
                "reason": "Measured live indicators show healthy headroom.",
                "action": "No action needed. Continue normal use or review historical trends if a slowdown occurred earlier.",
            }
        )
    return recs


class PerformanceCollector:
    """Thread-safe, single-pass collector computing real CPU, RAM, and disk I/O deltas."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._prev_ts: float | None = None
        self._prev_disk_io: Any = None
        self._prev_proc_io: dict[int, tuple[int, int]] = {}
        self._cpu_samples: deque[float] = deque(maxlen=_HISTORY_WINDOW)
        self._mem_samples: deque[float] = deque(maxlen=_HISTORY_WINDOW)
        self._heavy_streaks: dict[str, int] = {}

    def collect(self, now: float | None = None) -> dict[str, Any]:
        ts = time.monotonic() if now is None else now
        per_core = [round(float(v), 1) for v in psutil.cpu_percent(interval=0.1, percpu=True)]
        cpu_pct = round(sum(per_core) / len(per_core), 1) if per_core else 0.0
        try:
            freq = psutil.cpu_freq()
            freq_mhz = round(float(freq.current), 1) if freq and freq.current else None
        except (RuntimeError, OSError, NotImplementedError):
            freq_mhz = None
        temp_c, temp_ok, temp_note = _read_temperature()

        mem = psutil.virtual_memory()
        try:
            cur_disk = psutil.disk_io_counters()
        except (RuntimeError, OSError):
            cur_disk = None
        volumes = _read_capacity_volumes()

        # Single process_iter pass collects CPU, RAM, and I/O counters without duplicate overhead.
        active_procs: list[dict[str, Any]] = []
        skipped = 0
        cur_proc_io: dict[int, tuple[int, int]] = {}

        for proc in psutil.process_iter(
            attrs=["pid", "name", "status", "cpu_percent", "memory_info", "memory_percent", "io_counters"]
        ):
            try:
                info = proc.info
                pid = int(info.get("pid") or proc.pid)
                if pid == 0:
                    continue
                mem_info = info.get("memory_info")
                rss_bytes = int(mem_info.rss) if mem_info is not None else 0
                io = info.get("io_counters")
                r_bytes = int(io.read_bytes) if io is not None else 0
                w_bytes = int(io.write_bytes) if io is not None else 0
                cur_proc_io[pid] = (r_bytes, w_bytes)
                active_procs.append(
                    {
                        "pid": pid,
                        "name": str(info.get("name") or "unknown"),
                        "status": str(info.get("status") or "unknown"),
                        "cpuPercent": round(float(info.get("cpu_percent") or 0.0), 1),
                        "memoryMb": round(rss_bytes / (1024 * 1024), 1),
                        "memoryPercent": round(float(info.get("memory_percent") or 0.0), 1),
                        "ioTotalBytes": r_bytes + w_bytes,
                    }
                )
            except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                skipped += 1

        with self._lock:
            dt = (ts - self._prev_ts) if (self._prev_ts is not None and ts > self._prev_ts) else None
            throughput_ok = False
            read_mb_s: float | None = None
            write_mb_s: float | None = None
            total_mb_s: float | None = None
            read_iops: float | None = None
            write_iops: float | None = None

            if dt and cur_disk is not None and self._prev_disk_io is not None:
                dr = max(0, cur_disk.read_bytes - self._prev_disk_io.read_bytes)
                dw = max(0, cur_disk.write_bytes - self._prev_disk_io.write_bytes)
                read_mb_s = round((dr / (1024 * 1024)) / dt, 2)
                write_mb_s = round((dw / (1024 * 1024)) / dt, 2)
                total_mb_s = round(read_mb_s + write_mb_s, 2)
                read_iops = round(max(0, cur_disk.read_count - self._prev_disk_io.read_count) / dt, 1)
                write_iops = round(max(0, cur_disk.write_count - self._prev_disk_io.write_count) / dt, 1)
                throughput_ok = True

            for p in active_procs:
                prev_rw = self._prev_proc_io.get(p["pid"])
                if dt and prev_rw is not None:
                    r_cur, w_cur = cur_proc_io[p["pid"]]
                    delta = max(0, r_cur - prev_rw[0]) + max(0, w_cur - prev_rw[1])
                    p["ioRateMbPerSec"] = round((delta / (1024 * 1024)) / dt, 2)
                else:
                    p["ioRateMbPerSec"] = None

            self._cpu_samples.append(cpu_pct)
            self._mem_samples.append(round(float(mem.percent), 1))

            # Sustained vs spike classification across last N samples.
            recent_cpu = list(self._cpu_samples)[-SUSTAINED_SAMPLE_COUNT:]
            if len(recent_cpu) >= SUSTAINED_SAMPLE_COUNT and all(v >= CPU_HIGH_THRESHOLD for v in recent_cpu):
                load_pattern = "sustained"
            elif cpu_pct >= CPU_HIGH_THRESHOLD:
                load_pattern = "spike"
            else:
                load_pattern = "normal"

            recent_mem = list(self._mem_samples)[-SUSTAINED_SAMPLE_COUNT:]
            if len(recent_mem) >= SUSTAINED_SAMPLE_COUNT and all(v >= MEM_HIGH_THRESHOLD for v in recent_mem):
                mem_pressure = "sustained"
            elif mem.percent >= MEM_HIGH_THRESHOLD:
                mem_pressure = "elevated"
            else:
                mem_pressure = "normal"

            # Track consistently heavy process names (excluding System Idle PID 0).
            seen_heavy_now: set[str] = set()
            for p in active_procs:
                if p["cpuPercent"] >= 50.0 or p["memoryPercent"] >= 10.0:
                    seen_heavy_now.add(p["name"])
            for name in list(self._heavy_streaks.keys()):
                if name in seen_heavy_now:
                    self._heavy_streaks[name] += 1
                else:
                    del self._heavy_streaks[name]
            for name in seen_heavy_now:
                self._heavy_streaks.setdefault(name, 1)

            consistently_heavy = [
                {"name": name, "consecutiveSamples": count}
                for name, count in sorted(self._heavy_streaks.items(), key=lambda kv: kv[1], reverse=True)
                if count >= SUSTAINED_SAMPLE_COUNT
            ][:8]

            self._prev_ts = ts
            self._prev_disk_io = cur_disk
            self._prev_proc_io = cur_proc_io

        # Drop raw cumulative byte counter before sorting/returning if preferred, or keep clean fields.
        def strip(p: dict[str, Any]) -> dict[str, Any]:
            return {
                "pid": p["pid"],
                "name": p["name"],
                "status": p["status"],
                "cpuPercent": p["cpuPercent"],
                "memoryMb": p["memoryMb"],
                "memoryPercent": p["memoryPercent"],
                "ioRateMbPerSec": p["ioRateMbPerSec"],
            }

        top_cpu = [strip(p) for p in sorted(active_procs, key=lambda p: (p["cpuPercent"], p["memoryMb"]), reverse=True)[:10]]
        top_mem = [strip(p) for p in sorted(active_procs, key=lambda p: (p["memoryMb"], p["cpuPercent"]), reverse=True)[:10]]
        top_disk = [
            strip(p)
            for p in sorted(
                active_procs,
                key=lambda p: (p["ioRateMbPerSec"] if p["ioRateMbPerSec"] is not None else -1.0, p["ioTotalBytes"]),
                reverse=True,
            )[:10]
        ]

        cpu_out = {
            "percent": cpu_pct,
            "perCorePercent": per_core,
            "logicalCores": psutil.cpu_count(logical=True) or len(per_core) or 1,
            "physicalCores": psutil.cpu_count(logical=False),
            "frequencyMhz": freq_mhz,
            "temperatureC": temp_c,
            "temperatureAvailable": temp_ok,
            "temperatureNote": temp_note,
            "loadPattern": load_pattern,
        }
        mem_out = {
            "totalGb": round(mem.total / (1024**3), 2),
            "usedGb": round(mem.used / (1024**3), 2),
            "availableGb": round(mem.available / (1024**3), 2),
            "usedMb": round(mem.used / (1024**2), 1),
            "availableMb": round(mem.available / (1024**2), 1),
            "percent": round(float(mem.percent), 1),
            "pressure": mem_pressure,
        }
        disk_out = {
            "throughputAvailable": throughput_ok,
            "readMbPerSec": read_mb_s,
            "writeMbPerSec": write_mb_s,
            "totalMbPerSec": total_mb_s,
            "readIops": read_iops,
            "writeIops": write_iops,
            "responseTimeMs": None,
            "responseTimeNote": "Per-IO disk latency is not reliably exposed via psutil on Windows.",
            "throughputNote": None if throughput_ok else "Collecting baseline sample — throughput appears on next poll.",
            "capacityVolumes": volumes,
        }
        procs_out = {
            "totalReadable": len(active_procs),
            "skipped": skipped,
            "topCpu": top_cpu,
            "topMemory": top_mem,
            "topDisk": top_disk,
            "consistentlyHeavy": consistently_heavy,
            "diskSortMode": "delta_mb_s" if throughput_ok else "cumulative_baseline",
        }

        return {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "cpu": cpu_out,
            "memory": mem_out,
            "disk": disk_out,
            "processes": procs_out,
            "recommendations": build_recommendations(cpu_out, mem_out, disk_out, procs_out),
        }
