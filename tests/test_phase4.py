"""Phase 4 tests for read-only startup, services, boot health, and system summary."""

import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import system_health  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


# --- Startup parsing, sanitization & flagging ---


def test_parse_command_extracts_executable_without_leaking_args_or_username():
    raw = r'"C:\Users\alice\AppData\Local\Programs\App\helper.exe" --token=secret123 --user=alice'
    parsed = system_health._sanitize_startup_command(raw)

    assert parsed["executable"] == "helper.exe"
    assert parsed["locationCategory"] == "User AppData"
    assert "secret123" not in str(parsed)
    assert "--token" not in str(parsed)
    assert "alice" not in str(parsed).lower()


def test_parse_command_flags_temp_and_script_host():
    temp_cmd = r"C:\Users\bob\AppData\Local\Temp\setup_updater.exe --silent"
    p_temp = system_health._sanitize_startup_command(temp_cmd)
    assessed_temp = system_health.assess_startup_entry(
        name="SetupUpdater",
        source="HKCU\\Run",
        command_info=p_temp,
        enabled_status="enabled",
        exists=True,
    )
    assert "TEMP_LOCATION" in assessed_temp["flags"]
    assert "OPTIONAL_HELPER" in assessed_temp["flags"]
    assert assessed_temp["impactType"] == "estimate"
    assert "malicious" not in assessed_temp["explanation"].lower()

    script_cmd = r"C:\Windows\System32\wscript.exe //B C:\Users\bob\script.vbs"
    p_script = system_health._sanitize_startup_command(script_cmd)
    assessed_script = system_health.assess_startup_entry(
        name="MyScript",
        source="HKCU\\Run",
        command_info=p_script,
        enabled_status="unknown",
        exists=True,
    )
    assert "SCRIPT_HOST" in assessed_script["flags"]
    assert "script.vbs" not in str(assessed_script)


def test_assess_startup_entry_flags_missing_target_and_does_not_accuse():
    info = {"executable": "gone.exe", "locationCategory": "Program Files"}
    entry = system_health.assess_startup_entry(
        name="OldApp",
        source="HKLM\\Run",
        command_info=info,
        enabled_status="enabled",
        exists=False,
    )
    assert "MISSING_TARGET" in entry["flags"]
    assert entry["reviewStatus"] == "review"
    assert entry["verified"]["exists"] is False


def test_startup_approved_byte_decoding():
    assert system_health._decode_startup_approved(bytes([0x02, 0x00, 0x00])) == "enabled"
    assert system_health._decode_startup_approved(bytes([0x06, 0x00, 0x00])) == "enabled"
    assert system_health._decode_startup_approved(bytes([0x03, 0x00, 0x00])) == "disabled"
    assert system_health._decode_startup_approved(bytes([0x07, 0x00, 0x00])) == "disabled"
    assert system_health._decode_startup_approved(b"") == "unknown"
    assert system_health._decode_startup_approved(None) == "unknown"


# --- Windows Services Intelligence ---


def test_services_overview_filters_omits_binpath_and_flags_auto_stopped():
    class FakeSvc:
        def __init__(self, data):
            self._data = data

        def as_dict(self):
            return self._data

    fake_svcs = [
        FakeSvc({
            "name": "WinDefend",
            "display_name": "Microsoft Defender",
            "status": "running",
            "start_type": "automatic",
            "description": "Protects against malware.",
            "binpath": r"C:\secret\service.exe --key=abc",
            "username": "LocalSystem",
        }),
        FakeSvc({
            "name": "Spooler",
            "display_name": "Print Spooler",
            "status": "stopped",
            "start_type": "automatic",
            "description": "Loads files to memory for printing.",
            "binpath": r"C:\Windows\System32\spoolsv.exe",
            "username": "LocalSystem",
        }),
        FakeSvc({
            "name": "RemoteRegistry",
            "display_name": "Remote Registry",
            "status": "stopped",
            "start_type": "disabled",
            "description": "Allows remote registry changes.",
            "binpath": r"C:\Windows\System32\svchost.exe -k localService",
            "username": "NT AUTHORITY\\LocalService",
        }),
    ]

    with patch("backend.system_health.psutil.win_service_iter", return_value=fake_svcs):
        all_res = system_health.get_services_overview(status_filter="all", limit=50)
        attn_res = system_health.get_services_overview(status_filter="attention", limit=50)
        search_res = system_health.get_services_overview(query="defender", limit=50)

    assert all_res["counts"]["total"] == 3
    assert all_res["counts"]["running"] == 1
    assert all_res["counts"]["stopped"] == 2
    assert all_res["counts"]["disabled"] == 1
    assert all_res["counts"]["autoStopped"] == 1

    # Ensure sensitive fields are never exposed.
    for svc in all_res["services"]:
        assert "binpath" not in svc
        assert "username" not in svc
        assert "secret" not in str(svc)

    assert len(attn_res["services"]) == 1
    assert attn_res["services"][0]["name"] == "Spooler"
    assert attn_res["services"][0]["flag"] == "AUTO_NOT_RUNNING"

    assert len(search_res["services"]) == 1
    assert search_res["services"][0]["name"] == "WinDefend"


# --- Boot & startup health ---


def test_boot_health_reports_unavailable_honestly_when_event_log_blocked():
    with patch("backend.system_health._read_boot_duration_event", return_value=(None, "unavailable", "Access denied")):
        boot = system_health.get_boot_health()

    assert boot["bootTime"]
    assert boot["uptimeSeconds"] >= 0
    assert boot["bootDurationMs"] is None
    assert boot["bootPerformanceSource"] == "unavailable"
    assert boot["bootPerformanceNote"] == "Access denied"


# --- System health summary ---


def test_system_health_summary_aggregates_all_dimensions():
    fake_snap = {
        "timestamp": "2026-12-21T12:00:00+00:00",
        "cpu": {"percent": 22.0, "logicalCores": 8},
        "memory": {"percent": 60.0, "usedBytes": 9 * 1024**3, "totalBytes": 16 * 1024**3},
        "disks": [{"mountpoint": "C:\\", "percent": 92.0, "freeBytes": 30 * 1024**3, "totalBytes": 475 * 1024**3}],
        "battery": {"available": True, "percent": 80.0, "powerPlugged": True},
    }
    fake_net = {"connected": True, "activeAdapter": "Wi-Fi", "ipv4": "192.168.1.5", "wifi": {"signalPercent": 70}}
    fake_startup = {"counts": {"total": 5, "enabled": 4, "disabled": 1, "flagged": 1}}
    fake_services = {"counts": {"total": 200, "running": 100, "stopped": 100, "disabled": 10, "autoStopped": 2}}
    fake_boot = {"bootTime": "2026-12-21T06:00:00+00:00", "uptimeSeconds": 3600, "bootDurationMs": None, "bootPerformanceSource": "unavailable", "bootPerformanceNote": "Unavailable"}

    with (
        patch("backend.system_health.monitor.get_snapshot", return_value=fake_snap),
        patch("backend.system_health.network.get_network_overview", return_value=fake_net),
        patch("backend.system_health.get_startup_entries", return_value=fake_startup),
        patch("backend.system_health.get_services_overview", return_value=fake_services),
        patch("backend.system_health.get_boot_health", return_value=fake_boot),
    ):
        summary = system_health.get_health_summary()

    assert summary["overallStatus"] == "critical"
    assert summary["dimensions"]["storage"]["status"] == "critical"
    assert summary["dimensions"]["cpu"]["status"] == "healthy"
    assert summary["dimensions"]["network"]["status"] == "healthy"
    assert summary["dimensions"]["startup"]["status"] == "warning"


# --- API validation & read-only enforcement ---


def test_phase4_api_endpoints_and_validation():
    bad_status = client.get("/api/services?status=restart")
    assert bad_status.status_code == 422
    assert bad_status.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_limit = client.get("/api/services?limit=1000")
    assert bad_limit.status_code == 422

    # Ensure strictly read-only (no write methods allowed).
    assert client.post("/api/services").status_code == 405
    assert client.delete("/api/startup/entries").status_code == 405

    for path in ("/api/startup/entries", "/api/services?limit=10", "/api/health/boot", "/api/health/summary"):
        res = client.get(path)
        assert res.status_code == 200
        assert isinstance(res.json(), dict)
