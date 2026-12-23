"""Phase 6 tests for local deterministic AI PC Assistant and downloadable health reports."""

import sys
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import assistant  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


def _sample_ctx(
    cpu_pct=20.0,
    cpu_pattern="normal",
    mem_pct=50.0,
    mem_pressure="normal",
    disk_mb_s=4.0,
    disk_cap_pct=55.0,
    net_connected=True,
    wifi_sig=75,
    perf_history=None,
    proc_history=None,
    startup_flagged=0,
    auto_stopped=2,
):
    return {
        "timestamp": "2026-12-21T13:00:00+00:00",
        "hardware": {
            "os": "Windows 11",
            "osVersion": "10.0.26200",
            "architecture": "AMD64",
            "cpuName": "Test CPU",
            "physicalCores": 4,
            "logicalCores": 8,
            "totalMemoryGb": 16.0,
            "manufacturer": "Example Corp",
            "model": "TestBook-1",
            "uptimeSeconds": 7200,
        },
        "battery": {
            "available": True,
            "percent": 95.0,
            "powerPlugged": True,
            "fullChargeCapacityMwh": 40000,
            "designCapacityMwh": None,
            "healthPercent": None,
            "cycleCount": 300,
        },
        "performance": {
            "cpu": {
                "percent": cpu_pct,
                "frequencyMhz": 3187.0,
                "logicalCores": 8,
                "physicalCores": 4,
                "temperatureAvailable": False,
                "temperatureC": None,
                "temperatureNote": "Unavailable on Windows psutil.",
                "loadPattern": cpu_pattern,
            },
            "memory": {
                "totalGb": 16.0,
                "usedGb": round(16.0 * mem_pct / 100.0, 2),
                "availableGb": round(16.0 * (1 - mem_pct / 100.0), 2),
                "usedMb": round(16384 * mem_pct / 100.0, 1),
                "availableMb": round(16384 * (1 - mem_pct / 100.0), 1),
                "percent": mem_pct,
                "pressure": mem_pressure,
            },
            "disk": {
                "throughputAvailable": True,
                "readMbPerSec": disk_mb_s / 2,
                "writeMbPerSec": disk_mb_s / 2,
                "totalMbPerSec": disk_mb_s,
                "readIops": 10.0,
                "writeIops": 10.0,
                "responseTimeMs": None,
                "responseTimeNote": "Not reliably exposed.",
                "capacityVolumes": [{"mountpoint": "C:\\", "percent": disk_cap_pct, "freeGb": 90.0, "totalGb": 475.0}],
            },
            "processes": {
                "totalReadable": 200,
                "skipped": 0,
                "topCpu": [{"pid": 101, "name": "encoder.exe", "cpuPercent": 140.0 if cpu_pct >= 80 else 4.0, "memoryMb": 250.0, "memoryPercent": 1.5, "ioRateMbPerSec": 1.0}],
                "topMemory": [{"pid": 202, "name": "chrome.exe", "cpuPercent": 2.0, "memoryMb": 4200.0 if mem_pct >= 80 else 700.0, "memoryPercent": 26.0 if mem_pct >= 80 else 4.3, "ioRateMbPerSec": 0.5}],
                "topDisk": [{"pid": 303, "name": "backup.exe", "cpuPercent": 5.0, "memoryMb": 200.0, "memoryPercent": 1.2, "ioRateMbPerSec": disk_mb_s * 0.8}],
                "consistentlyHeavy": [{"name": "encoder.exe", "consecutiveSamples": 4}] if cpu_pattern == "sustained" else [],
            },
        },
        "network": {
            "connected": net_connected,
            "activeAdapter": "Wi-Fi" if net_connected else None,
            "ipv4": "192.168.1.10" if net_connected else None,
            "gateway": "192.168.1.1" if net_connected else None,
            "dnsServers": ["192.168.1.1"] if net_connected else [],
            "speedMbps": 300 if net_connected else None,
            "wifi": {"signalPercent": wifi_sig, "radioType": "802.11ac"} if net_connected else None,
        },
        "startup": {
            "counts": {"total": 8, "enabled": 5, "disabled": 3, "flagged": startup_flagged},
            "entries": [],
        },
        "services": {
            "counts": {"total": 290, "running": 130, "stopped": 160, "disabled": 10, "autoStopped": auto_stopped},
        },
        "boot": {
            "bootTime": "2026-12-21T06:00:00+00:00",
            "uptimeSeconds": 7200,
            "bootDurationMs": None,
            "bootPerformanceSource": "unavailable",
        },
        "perfHistory": perf_history or [],
        "netHistory": [],
        "procHistory": proc_history or [],
    }


def test_intent_classification_and_unknown_fallback():
    assert assistant.classify_intent("Why is my laptop slow?") == ("slow", True)
    assert assistant.classify_intent("What is consuming my RAM?") == ("memory", True)
    assert assistant.classify_intent("Is my CPU overloaded?") == ("cpu", True)
    assert assistant.classify_intent("Is my disk causing a bottleneck?") == ("disk", True)
    assert assistant.classify_intent("Which processes should I investigate?") == ("processes", True)
    assert assistant.classify_intent("Is my network healthy?") == ("network", True)
    assert assistant.classify_intent("What is the overall condition of my computer?") == ("overview", True)
    assert assistant.classify_intent("What should I investigate first?") == ("priority", True)
    assert assistant.classify_intent("Tell me a bedtime story") == ("overview", False)


def test_diagnose_cpu_ram_disk_correlation_and_healthy_report():
    heavy = _sample_ctx(cpu_pct=91.0, cpu_pattern="sustained", mem_pct=90.0, mem_pressure="sustained", disk_mb_s=140.0)
    res_cpu = assistant.diagnose("Is my CPU overloaded?", heavy)
    assert res_cpu["findings"][0]["severity"] == "high"
    assert "encoder.exe" in res_cpu["findings"][0]["explanation"]
    assert "correlat" in res_cpu["findings"][0]["explanation"].lower()

    res_mem = assistant.diagnose("What is consuming my RAM?", heavy)
    assert res_mem["findings"][0]["severity"] == "high"
    assert "chrome.exe" in res_mem["findings"][0]["explanation"]

    res_disk = assistant.diagnose("Is my disk causing a bottleneck?", heavy)
    assert any("backup.exe" in f["explanation"] for f in res_disk["findings"])

    healthy = _sample_ctx()
    res_ok = assistant.diagnose("Why is my laptop slow?", healthy)
    assert all(f["severity"] in ("informational", "low") for f in res_ok["findings"])
    assert "normal" in res_ok["summary"].lower() or "healthy" in res_ok["summary"].lower()


def test_diagnose_network_offline_and_weak_wifi():
    offline_ctx = _sample_ctx(net_connected=False)
    res_off = assistant.diagnose("Is my network healthy?", offline_ctx)
    assert res_off["findings"][0]["severity"] == "high"

    weak_ctx = _sample_ctx(net_connected=True, wifi_sig=22)
    res_weak = assistant.diagnose("Is my network healthy?", weak_ctx)
    assert res_weak["findings"][0]["severity"] == "medium"


def test_historical_comparison_insufficient_and_sufficient():
    empty_ctx = _sample_ctx(perf_history=[])
    cmp_empty = assistant.build_history_comparison(empty_ctx)
    assert cmp_empty["sufficient"] is False
    assert "insufficient" in cmp_empty["note"].lower() or "not enough" in cmp_empty["note"].lower()

    hist = [
        {"recordedAt": "2026-12-21T12:00:00+00:00", "cpuPercent": 20.0, "memoryPercent": 50.0, "diskReadMbPerSec": 1.0, "diskWriteMbPerSec": 2.0},
        {"recordedAt": "2026-12-21T12:05:00+00:00", "cpuPercent": 25.0, "memoryPercent": 55.0, "diskReadMbPerSec": 2.0, "diskWriteMbPerSec": 3.0},
        {"recordedAt": "2026-12-21T12:10:00+00:00", "cpuPercent": 30.0, "memoryPercent": 60.0, "diskReadMbPerSec": 3.0, "diskWriteMbPerSec": 4.0},
    ]
    ctx = _sample_ctx(cpu_pct=50.0, mem_pct=70.0, perf_history=hist)
    cmp_ok = assistant.build_history_comparison(ctx)
    assert cmp_ok["sufficient"] is True
    assert cmp_ok["cpuAvgPercent"] == 25.0
    assert cmp_ok["cpuDeltaPercent"] == 25.0
    assert cmp_ok["memoryAvgPercent"] == 55.0
    assert cmp_ok["memoryDeltaPercent"] == 15.0


def test_redaction_and_health_report_generation():
    leaked = assistant._redact_text(r"Error in C:\Users\alice\secret\file.txt token=abcd1234")
    assert "alice" not in leaked.lower()
    assert "[redacted-path]" in leaked.lower()

    ctx = _sample_ctx(cpu_pct=35.0, mem_pct=60.0)
    md = assistant.build_health_report(ctx, fmt="md")
    assert "# SysPilot PC Health Report" in md
    assert "Known Unavailable Metrics" in md
    assert "CPU temperature" in md
    assert "C:\\Users\\" not in md

    js = assistant.build_health_report(ctx, fmt="json")
    assert js["reportType"] == "syspilot-pc-health-report"
    assert "hardware" in js
    assert "findings" in js
    assert "unavailableMetrics" in js


def test_assistant_api_validation_and_report_download():
    q = client.get("/api/assistant/questions")
    assert q.status_code == 200
    assert q.json()["mode"] == "local-deterministic"
    assert q.json()["cloudCalls"] is False
    assert len(q.json()["questions"]) >= 8

    assert client.post("/api/assistant/diagnose", json={"question": ""}).status_code == 422
    assert client.post("/api/assistant/diagnose", json={"question": "a" * 405}).status_code == 422

    ctx = _sample_ctx()
    with patch("backend.assistant.gather_context", return_value=ctx):
        diag = client.post("/api/assistant/diagnose", json={"question": "What is consuming my RAM?"})
        assert diag.status_code == 200
        body = diag.json()
        assert body["matchedIntent"] == "memory"
        assert body["mode"] == "local-deterministic"
        assert isinstance(body["findings"], list)

        rep_md = client.get("/api/reports/health?format=md")
        assert rep_md.status_code == 200
        assert "attachment" in rep_md.headers.get("content-disposition", "")
        assert "SysPilot PC Health Report" in rep_md.text

        rep_json = client.get("/api/reports/health?format=json")
        assert rep_json.status_code == 200
        assert "attachment" in rep_json.headers.get("content-disposition", "")
        assert rep_json.json()["reportType"] == "syspilot-pc-health-report"

    bad_fmt = client.get("/api/reports/health?format=pdf")
    assert bad_fmt.status_code == 422
