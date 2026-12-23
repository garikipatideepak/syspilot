"""Phase 1 tests for SysPilot monitor collectors and read-only API."""

import sys
from pathlib import Path
from unittest.mock import patch

import psutil
import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import monitor  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


def test_health_endpoint_reports_readonly_mode():
    res = client.get("/api/health")
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "ok"
    assert body["mode"] == "read-only"
    assert "version" in body


def test_security_headers_present_on_api_and_index():
    for path in ("/api/health", "/"):
        res = client.get(path)
        assert res.status_code == 200
        assert res.headers["x-content-type-options"] == "nosniff"
        assert res.headers["x-frame-options"] == "DENY"
        assert res.headers["referrer-policy"] == "no-referrer"
        assert "default-src 'self'" in res.headers["content-security-policy"]


def test_snapshot_returns_valid_real_metrics():
    res = client.get("/api/system/snapshot")
    assert res.status_code == 200
    data = res.json()

    assert "timestamp" in data
    cpu = data["cpu"]
    assert 0.0 <= cpu["percent"] <= 100.0
    assert isinstance(cpu["perCorePercent"], list)
    assert cpu["logicalCores"] >= 1

    mem = data["memory"]
    assert mem["totalBytes"] > 0
    assert 0.0 <= mem["percent"] <= 100.0
    assert "swap" in data

    assert isinstance(data["disks"], list)
    assert len(data["disks"]) >= 1
    disk = data["disks"][0]
    assert disk["totalBytes"] > 0
    assert 0.0 <= disk["percent"] <= 100.0


def test_processes_validates_query_params_with_consistent_error_shape():
    bad_sort = client.get("/api/system/processes?sortBy=invalid")
    assert bad_sort.status_code == 422
    assert bad_sort.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_limit = client.get("/api/system/processes?limit=500")
    assert bad_limit.status_code == 422
    assert bad_limit.json()["error"]["code"] == "VALIDATION_ERROR"

    zero_limit = client.get("/api/system/processes?limit=0")
    assert zero_limit.status_code == 422
    assert zero_limit.json()["error"]["code"] == "VALIDATION_ERROR"


def test_processes_respects_limit_sort_and_omits_sensitive_fields():
    res = client.get("/api/system/processes?sortBy=memory&limit=5")
    assert res.status_code == 200
    body = res.json()

    assert body["sortBy"] == "memory"
    assert body["limit"] == 5
    assert body["totalProcesses"] >= len(body["processes"])
    assert len(body["processes"]) <= 5

    mem_values = [p["memoryMb"] for p in body["processes"]]
    assert mem_values == sorted(mem_values, reverse=True)

    for proc in body["processes"]:
        assert "cmdline" not in proc
        assert "username" not in proc
        assert "environ" not in proc
        assert set(proc.keys()) == {
            "pid",
            "name",
            "status",
            "cpuPercent",
            "memoryMb",
            "memoryPercent",
        }


def test_processes_skips_inaccessible_process_errors():
    class FakeProc:
        def __init__(self, pid: int, name: str = "ok.exe", raise_err: bool = False):
            self.pid = pid
            self._name = name
            self._raise = raise_err

        @property
        def info(self):
            if self._raise:
                raise psutil.AccessDenied(pid=self.pid)
            return {
                "pid": self.pid,
                "name": self._name,
                "status": "running",
                "cpu_percent": 1.2,
                "memory_info": type("Mem", (), {"rss": 10 * 1024 * 1024})(),
                "memory_percent": 0.5,
            }

    fake_procs = [
        FakeProc(1, name="alpha.exe", raise_err=False),
        FakeProc(2, raise_err=True),
        FakeProc(42, name="python.exe", raise_err=False),
    ]
    with patch("backend.monitor.psutil.process_iter", return_value=fake_procs):
        result = monitor.get_processes(sort_by="memory", limit=10)
        filtered = monitor.get_processes(sort_by="memory", limit=1, query="python")

    assert len(result["processes"]) == 2
    assert result["totalProcesses"] == 2
    assert result["skippedProcesses"] == 1
    assert filtered["matchedProcesses"] == 1
    assert filtered["totalProcesses"] == 2
    assert filtered["processes"][0]["name"] == "python.exe"


def test_processes_rejects_overlong_filter_query():
    res = client.get("/api/system/processes?q=" + ("a" * 65))
    assert res.status_code == 422
    assert res.json()["error"]["code"] == "VALIDATION_ERROR"


def test_hardware_falls_back_cleanly_when_cim_unavailable():
    with patch("backend.monitor._run_readonly_ps_json", return_value=None):
        hw = monitor.get_hardware()

    assert hw["os"]
    assert hw["architecture"]
    assert hw["logicalCores"] >= 1
    assert hw["totalMemoryGb"] > 0
    assert hw["uptimeSeconds"] >= 0
    assert hw["detailsSource"] == "psutil"
    assert "serialNumber" not in hw


def test_hardware_keeps_psutil_source_when_cim_fields_are_all_null():
    with patch(
        "backend.monitor._run_readonly_ps_json",
        return_value={"cpuName": None, "manufacturer": None, "model": None},
    ):
        hw = monitor.get_hardware()

    assert hw["detailsSource"] == "psutil"


def test_battery_reports_unavailable_when_no_battery_present():
    with (
        patch("backend.monitor.psutil.sensors_battery", return_value=None),
        patch("backend.monitor._run_readonly_ps_json", return_value=None),
    ):
        bat = monitor.get_battery()

    assert bat["available"] is False
    assert bat["percent"] is None
    assert bat["healthPercent"] is None


def test_snapshot_degrades_gracefully_when_swap_counters_fail():
    with patch("backend.monitor.psutil.swap_memory", side_effect=RuntimeError("PDH failed")):
        snap = monitor.get_snapshot()

    assert snap["cpu"]["logicalCores"] >= 1
    assert snap["memory"]["totalBytes"] > 0
    assert snap["swap"]["available"] is False
    assert snap["swap"]["totalBytes"] == 0
    assert snap["swap"]["percent"] == 0.0


def test_battery_computes_health_percent_from_cim_capacities():
    fake_bat = type(
        "SBat",
        (),
        {"percent": 82.0, "power_plugged": True, "secsleft": -2},
    )()

    with (
        patch("backend.monitor.psutil.sensors_battery", return_value=fake_bat),
        patch(
            "backend.monitor._run_readonly_ps_json",
            return_value={
                "designCapacity": 50000,
                "fullChargeCapacity": 40000,
                "cycleCount": 120,
            },
        ),
    ):
        bat = monitor.get_battery()

    assert bat["available"] is True
    assert bat["percent"] == 82.0
    assert bat["powerPlugged"] is True
    assert bat["secondsLeft"] is None
    assert bat["designCapacityMwh"] == 50000
    assert bat["fullChargeCapacityMwh"] == 40000
    assert bat["healthPercent"] == 80.0
    assert bat["cycleCount"] == 120
    assert bat["source"] == "psutil+wmi"


def test_unknown_api_route_returns_consistent_error_shape():
    res = client.get("/api/does-not-exist")
    assert res.status_code == 404
    body = res.json()
    assert body["error"]["code"] == "NOT_FOUND"
    assert "message" in body["error"]


def test_static_frontend_served_and_no_write_endpoints():
    index = client.get("/")
    assert index.status_code == 200
    assert "SysPilot" in index.text

    post_res = client.post("/api/system/snapshot")
    assert post_res.status_code == 405
    assert post_res.json()["error"]["code"] == "METHOD_NOT_ALLOWED"


@pytest.mark.parametrize("path", ["/api/system/hardware", "/api/system/battery"])
def test_hardware_and_battery_endpoints_respond_ok(path: str):
    res = client.get(path)
    assert res.status_code == 200
    assert isinstance(res.json(), dict)
