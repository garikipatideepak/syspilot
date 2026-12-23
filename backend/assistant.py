"""Local deterministic diagnostic engine and PC health report generator (Phase 6)."""

from __future__ import annotations

import json
import re
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from typing import Any, Literal

from backend import history, monitor, network, performance, system_health

ReportFormat = Literal["json", "md"]

SUGGESTED_QUESTIONS: list[str] = [
    "Why is my laptop slow?",
    "What is consuming my RAM?",
    "Is my CPU overloaded?",
    "Is my disk causing a bottleneck?",
    "Which processes should I investigate?",
    "Is my network healthy?",
    "What is the overall condition of my computer?",
    "What should I investigate first?",
]

_INTENT_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("priority", ("first", "priority", "start with", "most important", "order")),
    ("slow", ("slow", "lag", "sluggish", "freeze", "stutter", "hang")),
    ("memory", ("ram", "memory", "paging", "swap")),
    ("cpu", ("cpu", "processor", "core", "overloaded", "hot", "temp")),
    ("disk", ("disk", "storage", "drive", "ssd", "hdd", "space", "io", "i/o")),
    ("processes", ("process", "app", "program", "running", "task", "investigate")),
    ("network", ("network", "wifi", "wi-fi", "internet", "dns", "ping", "latency")),
    ("startup", ("startup", "boot", "login", "service")),
    ("overview", ("overall", "health", "condition", "status", "summary", "how is")),
]

_USER_PATH_RE = re.compile(r"[A-Za-z]:\\Users\\[^\\/\s\"']+", re.IGNORECASE)
_SECRET_KV_RE = re.compile(r"(?i)\b(token|password|passwd|secret|api[_-]?key)=([^\s&\"']+)")

_CACHE_TTL_SEC = 15.0
_cache_lock = threading.Lock()
_cached_ctx: tuple[float, dict[str, Any]] | None = None


def _redact_text(text: str) -> str:
    """Defense-in-depth redaction for user profile paths and key=value secrets."""
    cleaned = _USER_PATH_RE.sub("[redacted-path]", str(text))
    cleaned = _SECRET_KV_RE.sub(r"\1=[redacted]", cleaned)
    return cleaned


def classify_intent(question: str) -> tuple[str, bool]:
    low = question.strip().lower()
    for intent, words in _INTENT_KEYWORDS:
        if any(re.search(rf"\b{re.escape(word)}\b", low) for word in words):
            return intent, True
    return "overview", False


def _unavailable_metrics(ctx: dict[str, Any]) -> list[str]:
    items: list[str] = []
    cpu = ctx["performance"]["cpu"]
    if not cpu.get("temperatureAvailable"):
        items.append("CPU temperature (not exposed via standard Windows psutil APIs)")
    if ctx["performance"]["disk"].get("responseTimeMs") is None:
        items.append("Per-IO disk response time (not reliably exposed via psutil on Windows)")
    if ctx["boot"].get("bootDurationMs") is None:
        items.append("Boot duration from Windows Event ID 100 (requires elevated access or no event)")
    bat = ctx.get("battery") or {}
    if bat.get("available") and bat.get("designCapacityMwh") is None:
        items.append("Battery design capacity / health % (not exposed by firmware/WMI)")
    return items


def gather_context(
    perf_collector: performance.PerformanceCollector,
    history_store: history.HistoryStore,
    refresh: bool = False,
) -> dict[str, Any]:
    """Gather one unified read-only context concurrently (15s cache to avoid repeated scans)."""
    global _cached_ctx
    now = time.monotonic()
    with _cache_lock:
        if not refresh and _cached_ctx is not None and (now - _cached_ctx[0]) < _CACHE_TTL_SEC:
            return _cached_ctx[1]

    # Run independent read-only Windows collectors concurrently instead of ~11s sequentially.
    with ThreadPoolExecutor(max_workers=5) as pool:
        f_perf = pool.submit(perf_collector.collect)
        f_hw = pool.submit(monitor.get_hardware)
        f_bat = pool.submit(monitor.get_battery)
        f_net = pool.submit(network.get_network_overview)
        f_boot = pool.submit(system_health.get_boot_health)
        startup = system_health.get_startup_entries()
        services = system_health.get_services_overview(status_filter="all", limit=1)
        ctx: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "hardware": f_hw.result(),
            "battery": f_bat.result(),
            "performance": f_perf.result(),
            "network": f_net.result(),
            "startup": startup,
            "services": services,
            "boot": f_boot.result(),
            "perfHistory": history_store.get_performance_history(limit=60),
            "netHistory": history_store.get_network_history(limit=20),
            "procHistory": history_store.get_history(limit=40),
        }

    with _cache_lock:
        _cached_ctx = (now, ctx)
    return ctx


def build_history_comparison(ctx: dict[str, Any]) -> dict[str, Any]:
    """Compare live readings against SQLite history; clearly flag insufficient data."""
    perf_hist = ctx.get("perfHistory") or []
    cur_cpu = float(ctx["performance"]["cpu"]["percent"])
    cur_mem = float(ctx["performance"]["memory"]["percent"])

    if len(perf_hist) < 2:
        return {
            "sufficient": False,
            "sampleCount": len(perf_hist),
            "note": (
                f"Not enough historical performance samples yet ({len(perf_hist)} saved; "
                "at least 2 required). Open the Performance Intelligence tab briefly to build history."
            ),
            "cpuAvgPercent": None,
            "cpuDeltaPercent": None,
            "memoryAvgPercent": None,
            "memoryDeltaPercent": None,
            "diskAvgReadMbPerSec": None,
            "diskAvgWriteMbPerSec": None,
        }

    cpu_avg = round(sum(float(s["cpuPercent"]) for s in perf_hist) / len(perf_hist), 1)
    mem_avg = round(sum(float(s["memoryPercent"]) for s in perf_hist) / len(perf_hist), 1)
    reads = [float(s["diskReadMbPerSec"]) for s in perf_hist if s.get("diskReadMbPerSec") is not None]
    writes = [float(s["diskWriteMbPerSec"]) for s in perf_hist if s.get("diskWriteMbPerSec") is not None]

    # Detect tracked process changes if history exists.
    proc_changes: list[str] = []
    proc_hist = ctx.get("procHistory") or []
    by_name: dict[str, list[dict[str, Any]]] = {}
    for row in proc_hist:
        by_name.setdefault(row["name"], []).append(row)
    for name, rows in by_name.items():
        if len(rows) >= 2:
            delta_mb = round(rows[-1]["memoryMb"] - rows[0]["memoryMb"], 1)
            if abs(delta_mb) >= 50.0:
                sign = "+" if delta_mb > 0 else ""
                proc_changes.append(f"{name}: {sign}{delta_mb:.0f} MB over {len(rows)} samples")

    return {
        "sufficient": True,
        "sampleCount": len(perf_hist),
        "note": f"Compared against {len(perf_hist)} saved SQLite samples.",
        "cpuAvgPercent": cpu_avg,
        "cpuDeltaPercent": round(cur_cpu - cpu_avg, 1),
        "memoryAvgPercent": mem_avg,
        "memoryDeltaPercent": round(cur_mem - mem_avg, 1),
        "diskAvgReadMbPerSec": round(sum(reads) / len(reads), 2) if reads else None,
        "diskAvgWriteMbPerSec": round(sum(writes) / len(writes), 2) if writes else None,
        "trackedProcessChanges": proc_changes,
    }


def _finding(
    finding: str,
    measurements: list[str],
    explanation: str,
    severity: str,
    recommendation: str,
) -> dict[str, Any]:
    return {
        "finding": _redact_text(finding),
        "supportingMeasurements": [_redact_text(m) for m in measurements],
        "explanation": _redact_text(explanation),
        "severity": severity,
        "recommendation": _redact_text(recommendation),
    }


def _evaluate_cpu(ctx: dict[str, Any]) -> dict[str, Any]:
    cpu = ctx["performance"]["cpu"]
    top_cpu = ctx["performance"]["processes"]["topCpu"]
    pct = float(cpu["percent"])
    pattern = cpu.get("loadPattern", "normal")
    lead = f"{top_cpu[0]['name']} ({top_cpu[0]['cpuPercent']:.1f}% per-core sum)" if top_cpu else "no dominant single process"
    measurements = [
        f"Overall CPU: {pct:.1f}% ({pattern})",
        f"Logical cores: {cpu['logicalCores']}" + (f", Freq: {cpu['frequencyMhz'] / 1000:.2f} GHz" if cpu.get("frequencyMhz") else ""),
    ]
    if top_cpu:
        measurements.append(f"Top CPU process: {lead}")

    if pattern == "sustained" or pct >= 85.0:
        return _finding(
            "High CPU utilization detected",
            measurements,
            f"CPU usage is elevated alongside {lead}. This correlation suggests that workload may be driving CPU pressure, though other background threads can also contribute.",
            "high",
            "Inspect whether that process is expected (e.g., build, video, scan) and close it manually if unneeded.",
        )
    if pattern == "spike" or pct >= 70.0:
        return _finding(
            "Moderate or temporary CPU spike",
            measurements,
            f"CPU reached {pct:.1f}% while {lead} led activity. Short spikes are common when apps launch and do not prove a sustained bottleneck.",
            "low",
            "Recheck after a few seconds to confirm whether utilization settles back down.",
        )
    return _finding(
        "CPU utilization looks healthy",
        measurements,
        "Overall CPU usage is within normal limits with headroom available.",
        "informational",
        "No CPU action needed right now.",
    )


def _evaluate_memory(ctx: dict[str, Any]) -> dict[str, Any]:
    mem = ctx["performance"]["memory"]
    top_mem = ctx["performance"]["processes"]["topMemory"]
    pct = float(mem["percent"])
    pressure = mem.get("pressure", "normal")
    top_list = ", ".join(f"{p['name']} ({p['memoryMb']:.0f} MB)" for p in top_mem[:3]) or "none reported"
    measurements = [
        f"RAM used: {mem['usedGb']:.2f} GB ({mem['usedMb']:.0f} MB) / {mem['totalGb']:.2f} GB ({pct:.1f}%)",
        f"RAM available: {mem['availableGb']:.2f} GB ({mem['availableMb']:.0f} MB)",
        f"Largest consumers: {top_list}",
    ]

    if pressure == "sustained" or pct >= 85.0:
        return _finding(
            "High memory pressure detected",
            measurements,
            f"RAM usage is high and correlates with {top_list}. High memory usage can trigger Windows paging to disk, which slows switching between apps.",
            "high",
            "Review memory-heavy apps and unused browser tabs, or track steady growth in Process Intelligence.",
        )
    if pct >= 70.0:
        return _finding(
            "Elevated memory usage",
            measurements,
            f"RAM is moderately full, led by {top_list}. This is usable now, though headroom is tighter if you open large tools.",
            "medium",
            "Keep an eye on the largest consumers if multitasking starts feeling sluggish.",
        )
    return _finding(
        "Memory usage looks healthy",
        measurements,
        f"RAM has {mem['availableGb']:.2f} GB available; current consumers ({top_list}) fit comfortably in physical memory.",
        "informational",
        "No memory action needed right now.",
    )


def _evaluate_disk(ctx: dict[str, Any]) -> dict[str, Any]:
    disk = ctx["performance"]["disk"]
    top_disk = ctx["performance"]["processes"]["topDisk"]
    vols = disk.get("capacityVolumes") or []
    measurements: list[str] = []
    if disk.get("throughputAvailable"):
        measurements.append(f"Disk I/O: {disk['readMbPerSec']:.2f} MB/s read, {disk['writeMbPerSec']:.2f} MB/s write")
    else:
        measurements.append("Disk I/O throughput: baseline only (second sample required for MB/s)")
    if top_disk and top_disk[0].get("ioRateMbPerSec") is not None:
        measurements.append(f"Top I/O process: {top_disk[0]['name']} ({top_disk[0]['ioRateMbPerSec']:.2f} MB/s)")
    for v in vols:
        measurements.append(f"Capacity {v['mountpoint']}: {v['percent']:.1f}% used ({v['freeGb']:.1f} GB free)")

    total_io = disk.get("totalMbPerSec") or 0.0
    if disk.get("throughputAvailable") and total_io >= 100.0:
        culprit = top_disk[0]["name"] if top_disk else "unattributed process"
        return _finding(
            "Heavy disk read/write activity",
            measurements,
            f"Combined disk throughput is high and correlates most closely with {culprit}. High I/O is distinct from free disk space.",
            "medium",
            "Check if a backup, update, indexer, or large file transfer is running.",
        )
    worst = max(vols, key=lambda v: v["percent"]) if vols else None
    if worst and worst["percent"] >= 90.0:
        return _finding(
            f"Low free storage space on {worst['mountpoint']}",
            measurements,
            f"{worst['mountpoint']} is {worst['percent']:.1f}% full. This is a capacity warning (not a live I/O bottleneck), which can limit updates and paging headroom.",
            "high",
            "Inspect large folders and temporary files in the Storage Intelligence tab.",
        )
    if worst and worst["percent"] >= 80.0:
        return _finding(
            f"Elevated storage usage on {worst['mountpoint']}",
            measurements,
            f"{worst['mountpoint']} is {worst['percent']:.1f}% full with {worst['freeGb']:.1f} GB free. Disk I/O itself is currently light.",
            "low",
            "Review large files in Storage Intelligence before free space drops below 15%.",
        )
    return _finding(
        "Disk I/O and capacity look healthy",
        measurements,
        "Measured disk activity and available storage space show no immediate bottleneck.",
        "informational",
        "No disk action needed right now.",
    )


def _evaluate_network(ctx: dict[str, Any]) -> dict[str, Any]:
    net = ctx["network"]
    net_hist = ctx.get("netHistory") or []
    if not net.get("connected"):
        return _finding(
            "No active network connection detected",
            ["Active adapter: none", "Local IPv4: unavailable"],
            "No connected network adapter with an IPv4 address was found.",
            "high",
            "Check Wi-Fi toggle, airplane mode, or Ethernet cable.",
        )

    wifi = net.get("wifi") or {}
    sig = wifi.get("signalPercent")
    measurements = [
        f"Active adapter: {net.get('activeAdapter')} ({net.get('ipv4') or 'IP unavailable'})",
        f"Gateway: {net.get('gateway') or 'unavailable'}",
    ]
    if sig is not None:
        measurements.append(f"Wi-Fi signal: {sig}% ({wifi.get('radioType') or 'unknown radio'})")
    if net_hist:
        latest = net_hist[-1]
        measurements.append(f"Last diagnostic: avg {latest.get('avgMs')} ms, loss {latest.get('lossPercent')}%, DNS {latest.get('dnsStatus')}")

    if sig is not None and sig < 35:
        return _finding(
            "Weak Wi-Fi signal detected",
            measurements,
            f"Signal strength is {sig}%, which often correlates with higher latency or occasional packet drops.",
            "medium",
            "Move closer to the router or run Network Intelligence diagnostics to check latency and packet loss.",
        )
    return _finding(
        "Network connection looks healthy",
        measurements,
        "Active interface is up with normal local metadata. Run Network Intelligence for fresh internet ping and DNS checks.",
        "informational",
        "Run Network Intelligence if you experience slow websites or dropped calls.",
    )


def _evaluate_processes_and_startup(ctx: dict[str, Any]) -> dict[str, Any]:
    heavy = ctx["performance"]["processes"].get("consistentlyHeavy") or []
    sc = ctx["startup"]["counts"]
    svc_c = ctx["services"]["counts"]
    measurements = [
        f"Startup entries: {sc['total']} ({sc['flagged']} flagged for review)",
        f"Windows services: {svc_c['running']} running, {svc_c['stopped']} stopped ({svc_c['autoStopped']} auto-stopped)",
    ]
    if heavy:
        names = ", ".join(f"{h['name']} ({h['consecutiveSamples']} samples)" for h in heavy[:4])
        measurements.append(f"Consistently heavy: {names}")
        return _finding(
            "Consistently resource-heavy processes observed",
            measurements,
            f"These processes stayed above high CPU/RAM thresholds across multiple samples: {names}. Correlation indicates sustained load, not necessarily a defect.",
            "low",
            "Check whether those apps are actively in use and review flagged startup entries in System Health.",
        )
    if sc["flagged"] > 0:
        return _finding(
            "Startup entries flagged for manual review",
            measurements,
            f"{sc['flagged']} startup entries matched heuristic review rules (such as common background helpers or missing targets).",
            "low",
            "Review the Startup Intelligence table in System Health; SysPilot never disables entries automatically.",
        )
    return _finding(
        "No unusual startup or service patterns flagged",
        measurements,
        "No processes showed sustained overload and no startup review rules triggered.",
        "informational",
        "No process or startup action needed right now.",
    )


_SEVERITY_RANK = {"high": 3, "medium": 2, "low": 1, "informational": 0}


def diagnose(question: str, ctx: dict[str, Any]) -> dict[str, Any]:
    """Produce a structured, evidence-backed local diagnosis for a user question."""
    intent, matched_explicit = classify_intent(question)
    cpu_f = _evaluate_cpu(ctx)
    mem_f = _evaluate_memory(ctx)
    disk_f = _evaluate_disk(ctx)
    net_f = _evaluate_network(ctx)
    proc_f = _evaluate_processes_and_startup(ctx)

    intent_map = {
        "cpu": [cpu_f, proc_f],
        "memory": [mem_f, proc_f],
        "disk": [disk_f],
        "network": [net_f],
        "processes": [proc_f, cpu_f, mem_f],
        "startup": [proc_f],
        "slow": [cpu_f, mem_f, disk_f, proc_f],
        "priority": sorted([cpu_f, mem_f, disk_f, net_f, proc_f], key=lambda f: _SEVERITY_RANK[f["severity"]], reverse=True),
        "overview": [cpu_f, mem_f, disk_f, net_f, proc_f],
    }
    findings = intent_map.get(intent, intent_map["overview"])
    worst = max(findings, key=lambda f: _SEVERITY_RANK[f["severity"]])
    if worst["severity"] == "informational":
        summary = "Current measurements look healthy and normal — no bottleneck detected."
    else:
        summary = f"Highest priority: {worst['finding']} ({worst['severity']} severity)."

    matched_note = (
        None
        if matched_explicit
        else "Your question did not match a specific topic, so I ran a general system health diagnosis. Try asking about CPU, RAM, disk, network, processes, or startup."
    )

    return {
        "timestamp": ctx["timestamp"],
        "mode": "local-deterministic",
        "cloudCalls": False,
        "question": _redact_text(question.strip()),
        "matchedIntent": intent,
        "matchedNote": matched_note,
        "summary": summary,
        "findings": findings,
        "historyComparison": build_history_comparison(ctx),
        "unavailableMetrics": _unavailable_metrics(ctx),
    }


def build_health_report(ctx: dict[str, Any], fmt: ReportFormat = "md") -> Any:
    """Build a sanitized, downloadable PC health report (JSON dict or Markdown text)."""
    diag = diagnose("What is the overall condition of my computer?", ctx)
    hw = ctx["hardware"]
    bat = ctx.get("battery") or {}
    payload: dict[str, Any] = {
        "reportType": "syspilot-pc-health-report",
        "generatedAt": ctx["timestamp"],
        "hardware": {
            "os": hw.get("os"),
            "osVersion": hw.get("osVersion"),
            "architecture": hw.get("architecture"),
            "cpuName": hw.get("cpuName"),
            "physicalCores": hw.get("physicalCores"),
            "logicalCores": hw.get("logicalCores"),
            "totalMemoryGb": hw.get("totalMemoryGb"),
            "manufacturer": hw.get("manufacturer"),
            "model": hw.get("model"),
            "uptimeSeconds": hw.get("uptimeSeconds"),
        },
        "battery": {
            "available": bat.get("available"),
            "percent": bat.get("percent"),
            "powerPlugged": bat.get("powerPlugged"),
            "fullChargeCapacityMwh": bat.get("fullChargeCapacityMwh"),
            "cycleCount": bat.get("cycleCount"),
            "healthPercent": bat.get("healthPercent"),
        },
        "performance": {
            "cpuPercent": ctx["performance"]["cpu"]["percent"],
            "cpuLoadPattern": ctx["performance"]["cpu"]["loadPattern"],
            "memoryPercent": ctx["performance"]["memory"]["percent"],
            "memoryUsedGb": ctx["performance"]["memory"]["usedGb"],
            "memoryAvailableGb": ctx["performance"]["memory"]["availableGb"],
            "diskThroughputAvailable": ctx["performance"]["disk"]["throughputAvailable"],
            "diskReadMbPerSec": ctx["performance"]["disk"]["readMbPerSec"],
            "diskWriteMbPerSec": ctx["performance"]["disk"]["writeMbPerSec"],
            "storageVolumes": ctx["performance"]["disk"]["capacityVolumes"],
        },
        "network": {
            "connected": ctx["network"].get("connected"),
            "activeAdapter": ctx["network"].get("activeAdapter"),
            "speedMbps": ctx["network"].get("speedMbps"),
            "wifiSignalPercent": (ctx["network"].get("wifi") or {}).get("signalPercent"),
        },
        "startupCounts": ctx["startup"]["counts"],
        "servicesCounts": ctx["services"]["counts"],
        "summary": diag["summary"],
        "findings": diag["findings"],
        "historyComparison": diag["historyComparison"],
        "unavailableMetrics": diag["unavailableMetrics"],
    }

    sanitized_json = json.loads(_redact_text(json.dumps(payload)))
    if fmt == "json":
        return sanitized_json

    lines = [
        "# SysPilot PC Health Report",
        "",
        f"- Generated: {sanitized_json['generatedAt']}",
        f"- Summary: {sanitized_json['summary']}",
        "",
        "## Hardware Overview",
        f"- OS: {hw.get('os')} ({hw.get('osVersion')})",
        f"- Model: {hw.get('manufacturer') or 'Unknown'} {hw.get('model') or ''}".strip(),
        f"- CPU: {hw.get('cpuName')} ({hw.get('physicalCores')}C / {hw.get('logicalCores')}T)",
        f"- Memory: {hw.get('totalMemoryGb')} GB",
        "",
        "## Current Performance",
        f"- CPU: {sanitized_json['performance']['cpuPercent']}% ({sanitized_json['performance']['cpuLoadPattern']})",
        f"- RAM: {sanitized_json['performance']['memoryPercent']}% ({sanitized_json['performance']['memoryUsedGb']} GB used, {sanitized_json['performance']['memoryAvailableGb']} GB free)",
        f"- Disk I/O: {sanitized_json['performance']['diskReadMbPerSec']} MB/s read / {sanitized_json['performance']['diskWriteMbPerSec']} MB/s write"
        if sanitized_json["performance"]["diskThroughputAvailable"]
        else "- Disk I/O: baseline only (no delta yet)",
        "",
        "## Startup & Services",
        f"- Startup entries: {ctx['startup']['counts']['total']} ({ctx['startup']['counts']['flagged']} flagged for review)",
        f"- Windows services: {ctx['services']['counts']['running']} running, {ctx['services']['counts']['stopped']} stopped ({ctx['services']['counts']['autoStopped']} auto-stopped)",
        "",
        "## Diagnostic Findings & Recommendations",
    ]
    for f in sanitized_json["findings"]:
        lines.append(f"### [{f['severity'].upper()}] {f['finding']}")
        for m in f["supportingMeasurements"]:
            lines.append(f"- Measurement: {m}")
        lines.append(f"- Explanation: {f['explanation']}")
        lines.append(f"- Recommended check: {f['recommendation']}")
        lines.append("")

    lines.append("## Historical Comparison")
    lines.append(f"- {sanitized_json['historyComparison']['note']}")
    lines.append("")
    lines.append("## Known Unavailable Metrics")
    if sanitized_json["unavailableMetrics"]:
        for item in sanitized_json["unavailableMetrics"]:
            lines.append(f"- {item}")
    else:
        lines.append("- None")
    lines.append("")
    lines.append("_Privacy note: usernames, credentials, tokens, command-line arguments, SSIDs/BSSIDs, and private file paths are excluded._")
    return "\n".join(lines) + "\n"
