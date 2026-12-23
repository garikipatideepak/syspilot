"""Phase 5 tests for performance intelligence, disk I/O deltas, recommendations, and history."""

import sys
from pathlib import Path
from unittest.mock import patch

import psutil
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import history, performance  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


def _make_fake_proc(pid, name, cpu, rss_mb, mem_pct, read_b=0, write_b=0, raise_err=False):
    class FakeProc:
        def __init__(self):
            self.pid = pid

        @property
        def info(self):
            if raise_err:
                raise raise_err(pid=pid)
            return {
                "pid": pid,
                "name": name,
                "status": "running",
                "cpu_percent": cpu,
                "memory_info": type("Mem", (), {"rss": int(rss_mb * 1024 * 1024)})(),
                "memory_percent": mem_pct,
                "io_counters": type("IO", (), {"read_bytes": read_b, "write_bytes": write_b})(),
            }

    return FakeProc()


def test_collector_handles_baseline_deltas_disappearing_procs_and_no_temp():
    collector = performance.PerformanceCollector()
    disk1 = type("DiskIO", (), {"read_bytes": 100 * 1024**2, "write_bytes": 50 * 1024**2, "read_count": 100, "write_count": 50})()
    disk2 = type("DiskIO", (), {"read_bytes": 120 * 1024**2, "write_bytes": 70 * 1024**2, "read_count": 140, "write_count": 90})()
    mem = type("Mem", (), {"total": 16 * 1024**3, "used": 8 * 1024**3, "available": 8 * 1024**3, "percent": 50.0})()
    freq = type("Freq", (), {"current": 3200.0})()
    part = type("Part", (), {"device": "C:\\", "mountpoint": "C:\\", "fstype": "NTFS", "opts": "rw,fixed"})()
    usage = type("Usage", (), {"total": 500 * 1024**3, "used": 250 * 1024**3, "free": 250 * 1024**3, "percent": 50.0})()

    procs_1 = [
        _make_fake_proc(0, "System Idle Process", 700.0, 0.0, 0.0),
        _make_fake_proc(10, "worker.exe", 90.0, 512.0, 3.2, read_b=1000, write_b=2000),
        _make_fake_proc(11, "gone.exe", 0.0, 0.0, 0.0, raise_err=psutil.NoSuchProcess),
        _make_fake_proc(12, "secret.exe", 0.0, 0.0, 0.0, raise_err=psutil.AccessDenied),
    ]
    procs_2 = [
        _make_fake_proc(10, "worker.exe", 92.0, 512.0, 3.2, read_b=1000 + 4 * 1024**2, write_b=2000 + 2 * 1024**2),
    ]

    with (
        patch("backend.performance.psutil.cpu_percent", return_value=[90.0, 88.0]),
        patch("backend.performance.psutil.cpu_freq", return_value=freq),
        patch("backend.performance.psutil.cpu_count", side_effect=lambda logical=True: 2 if logical else 2),
        patch("backend.performance.psutil.virtual_memory", return_value=mem),
        patch("backend.performance.psutil.disk_io_counters", side_effect=[disk1, disk2]),
        patch("backend.performance.psutil.disk_partitions", return_value=[part]),
        patch("backend.performance.psutil.disk_usage", return_value=usage),
        patch("backend.performance.psutil.process_iter", side_effect=[procs_1, procs_2]),
    ):
        snap1 = collector.collect(now=100.0)
        snap2 = collector.collect(now=102.0)

    assert snap1["cpu"]["perCorePercent"] == [90.0, 88.0]
    assert snap1["cpu"]["frequencyMhz"] == 3200.0
    assert snap1["cpu"]["temperatureAvailable"] is False
    assert snap1["cpu"]["temperatureC"] is None
    assert snap1["disk"]["throughputAvailable"] is False
    assert snap1["processes"]["skipped"] == 2
    assert snap1["processes"]["topCpu"][0]["name"] == "worker.exe"
    assert snap1["cpu"]["loadPattern"] == "spike"  # only 1 high sample

    # Sensitive fields must never appear.
    for row in snap1["processes"]["topCpu"] + snap1["processes"]["topMemory"]:
        assert "cmdline" not in row
        assert "username" not in row
        assert "environ" not in row

    assert snap2["disk"]["throughputAvailable"] is True
    assert snap2["disk"]["readMbPerSec"] == 10.0
    assert snap2["disk"]["writeMbPerSec"] == 10.0
    assert snap2["disk"]["readIops"] == 20.0
    assert snap2["processes"]["topDisk"][0]["name"] == "worker.exe"
    assert snap2["processes"]["topDisk"][0]["ioRateMbPerSec"] == 3.0


def test_sustained_load_detection_and_recommendations():
    collector = performance.PerformanceCollector()
    disk = type("DiskIO", (), {"read_bytes": 0, "write_bytes": 0, "read_count": 0, "write_count": 0})()
    mem = type("Mem", (), {"total": 16 * 1024**3, "used": 14.4 * 1024**3, "available": 1.6 * 1024**3, "percent": 90.0})()
    part = type("Part", (), {"device": "C:\\", "mountpoint": "C:\\", "fstype": "NTFS", "opts": "rw,fixed"})()
    usage = type("Usage", (), {"total": 500 * 1024**3, "used": 450 * 1024**3, "free": 50 * 1024**3, "percent": 90.0})()

    def make_procs():
        return [_make_fake_proc(55, "render.exe", 180.0, 4096.0, 25.0)]

    with (
        patch("backend.performance.psutil.cpu_percent", return_value=[92.0, 88.0]),
        patch("backend.performance.psutil.cpu_freq", return_value=None),
        patch("backend.performance.psutil.cpu_count", return_value=2),
        patch("backend.performance.psutil.virtual_memory", return_value=mem),
        patch("backend.performance.psutil.disk_io_counters", return_value=disk),
        patch("backend.performance.psutil.disk_partitions", return_value=[part]),
        patch("backend.performance.psutil.disk_usage", return_value=usage),
        patch("backend.performance.psutil.process_iter", side_effect=lambda *a, **kw: make_procs()),
    ):
        collector.collect(now=10.0)
        collector.collect(now=15.0)
        snap3 = collector.collect(now=20.0)

    assert snap3["cpu"]["loadPattern"] == "sustained"
    assert snap3["memory"]["pressure"] == "sustained"
    heavy_names = [p["name"] for p in snap3["processes"]["consistentlyHeavy"]]
    assert "render.exe" in heavy_names

    areas = {r["area"] for r in snap3["recommendations"]}
    assert "cpu" in areas
    assert "memory" in areas
    assert "storage_capacity" in areas
    for rec in snap3["recommendations"]:
        assert rec["observed"]
        assert rec["reason"]
        assert rec["action"]


def test_recommendations_report_healthy_when_no_bottleneck():
    recs = performance.build_recommendations(
        cpu={"percent": 15.0, "loadPattern": "normal"},
        memory={"percent": 45.0, "pressure": "normal"},
        disk={"throughputAvailable": True, "totalMbPerSec": 5.0, "capacityVolumes": [{"mountpoint": "C:\\", "percent": 50.0, "freeGb": 200.0}]},
        processes={"topCpu": [], "topMemory": [], "topDisk": []},
    )
    assert len(recs) == 1
    assert recs[0]["severity"] == "healthy"
    assert "bottleneck" in recs[0]["title"].lower() and "no " in recs[0]["title"].lower()


def test_history_store_performance_samples_rate_limits_and_clears(tmp_path: Path):
    store = history.HistoryStore(db_path=tmp_path / "perf.db", min_write_interval_sec=10.0)
    sample = {
        "cpu": {"percent": 25.0, "frequencyMhz": 3187.0},
        "memory": {"percent": 62.5, "usedMb": 10000.0},
        "disk": {"readMbPerSec": 4.2, "writeMbPerSec": 1.8},
    }

    assert store.record_performance_sample(sample, now=100.0) is True
    assert store.record_performance_sample(sample, now=105.0) is False
    assert store.record_performance_sample(sample, now=115.0) is True

    rows = store.get_performance_history(limit=20)
    assert len(rows) == 2
    assert rows[0]["cpuPercent"] == 25.0
    assert rows[0]["diskReadMbPerSec"] == 4.2

    assert store.clear_performance_history() == 2
    assert store.get_performance_history(limit=20) == []


def test_performance_api_validation_and_readonly(tmp_path: Path, monkeypatch):
    store = history.HistoryStore(db_path=tmp_path / "api_perf.db", min_write_interval_sec=0.0)
    monkeypatch.setattr("backend.main.history_store", store)

    bad_limit = client.get("/api/performance/history?limit=9999")
    assert bad_limit.status_code == 422
    assert bad_limit.json()["error"]["code"] == "VALIDATION_ERROR"

    refused = client.delete("/api/performance/history")
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "CONFIRMATION_REQUIRED"

    assert client.post("/api/performance/snapshot").status_code == 405

    snap = client.get("/api/performance/snapshot")
    assert snap.status_code == 200
    body = snap.json()
    assert body["cpu"]["temperatureAvailable"] is False
    assert isinstance(body["recommendations"], list)

    hist = client.get("/api/performance/history?limit=10")
    assert hist.status_code == 200
    assert "samples" in hist.json()

    cleared = client.delete("/api/performance/history?confirm=true")
    assert cleared.status_code == 200
    assert cleared.json()["cleared"] is True
