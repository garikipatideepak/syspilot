"""Phase 3 tests for read-only network diagnostics, DNS checks, and SQLite history."""

import socket
import struct
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import history, network  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


# --- Input validation ---


def test_validate_host_accepts_ipv4_and_hostnames():
    assert network.validate_host("1.1.1.1") == "1.1.1.1"
    assert network.validate_host("8.8.8.8") == "8.8.8.8"
    assert network.validate_host("example.com") == "example.com"
    assert network.validate_host("  dns.google  ") == "dns.google"


@pytest.mark.parametrize(
    "bad",
    [
        "",
        "   ",
        "-n 1 1.1.1.1",
        "1.1.1.1 && whoami",
        "1.1.1.1;dir",
        "http://example.com",
        "bad host",
        "a" * 260,
        "example.com\x00.evil",
        "999.999.999.999",
    ],
)
def test_validate_host_rejects_unsafe_or_invalid_inputs(bad: str):
    with pytest.raises(ValueError):
        network.validate_host(bad)


# --- Ping output parsing & stability ---


def test_parse_ping_output_healthy_and_sub_millisecond():
    sample = """
Pinging 1.1.1.1 with 32 bytes of data:
Reply from 1.1.1.1: bytes=32 time<1ms TTL=57
Reply from 1.1.1.1: bytes=32 time=14ms TTL=57
Reply from 1.1.1.1: bytes=32 time=20ms TTL=57
Reply from 1.1.1.1: bytes=32 time=10ms TTL=57

Ping statistics for 1.1.1.1:
    Packets: Sent = 4, Received = 4, Lost = 0 (0% loss),
Approximate round trip times in milli-seconds:
    Minimum = 0ms, Maximum = 20ms, Average = 11ms
"""
    res = network.parse_ping_output(sample, count=4)
    assert res["sent"] == 4
    assert res["received"] == 4
    assert res["lossPercent"] == 0.0
    assert res["minMs"] == 0.0
    assert res["maxMs"] == 20.0
    assert res["avgMs"] == 11.0
    assert res["stability"] == "good"


def test_parse_ping_output_partial_loss_and_offline():
    partial = """
Reply from 1.1.1.1: bytes=32 time=45ms TTL=57
Request timed out.
Reply from 1.1.1.1: bytes=32 time=180ms TTL=57
Request timed out.
    Packets: Sent = 4, Received = 2, Lost = 2 (50% loss),
"""
    res_partial = network.parse_ping_output(partial, count=4)
    assert res_partial["received"] == 2
    assert res_partial["lossPercent"] == 50.0
    assert res_partial["minMs"] == 45.0
    assert res_partial["maxMs"] == 180.0
    assert res_partial["stability"] == "unstable"

    offline = """
Request timed out.
Destination host unreachable.
    Packets: Sent = 4, Received = 0, Lost = 4 (100% loss),
"""
    res_off = network.parse_ping_output(offline, count=4)
    assert res_off["received"] == 0
    assert res_off["lossPercent"] == 100.0
    assert res_off["avgMs"] is None
    assert res_off["stability"] == "offline"


# --- DNS wire parser & comparison ---


def _build_fake_dns_response(tx_id: int, ip: str | None, rcode: int = 0) -> bytes:
    flags = 0x8180 | (rcode & 0x0F)
    ancount = 1 if ip else 0
    header = struct.pack("!HHHHHH", tx_id, flags, 1, ancount, 0, 0)
    question = b"\x07example\x03com\x00" + struct.pack("!HH", 1, 1)
    if not ip:
        return header + question
    answer = b"\xc0\x0c" + struct.pack("!HHIH", 1, 1, 60, 4) + socket.inet_aton(ip)
    return header + question + answer


def test_parse_dns_response_extracts_ipv4_and_detects_nxdomain():
    ok_pkt = _build_fake_dns_response(0x1234, "93.184.216.34", rcode=0)
    assert network._parse_dns_a_response(ok_pkt, 0x1234) == (["93.184.216.34"], 0)

    nx_pkt = _build_fake_dns_response(0x1234, None, rcode=3)
    assert network._parse_dns_a_response(nx_pkt, 0x1234) == ([], 3)


def test_check_dns_detects_mismatch_and_timeout():
    with (
        patch(
            "backend.network.socket.getaddrinfo",
            return_value=[(socket.AF_INET, socket.SOCK_STREAM, 0, "", ("93.184.216.34", 0))],
        ),
        patch(
            "backend.network._udp_dns_query_a",
            side_effect=[
                {"server": "1.1.1.1", "ok": True, "addresses": ["93.184.216.34"], "responseMs": 12.4, "error": None},
                {"server": "8.8.8.8", "ok": True, "addresses": ["1.2.3.4"], "responseMs": 15.0, "error": None},
                {"server": "9.9.9.9", "ok": False, "addresses": [], "responseMs": None, "error": "Timeout"},
            ],
        ),
    ):
        dns = network.check_dns("example.com", servers=["1.1.1.1", "8.8.8.8", "9.9.9.9"])

    assert dns["status"] == "partial"
    assert dns["mismatchDetected"] is True
    assert "mismatch" in dns["explanation"].lower() or "differ" in dns["explanation"].lower()


def test_check_dns_reports_failed_when_system_and_servers_fail():
    with (
        patch("backend.network.socket.getaddrinfo", side_effect=socket.gaierror("Name not resolved")),
        patch(
            "backend.network._udp_dns_query_a",
            return_value={"server": "1.1.1.1", "ok": False, "addresses": [], "responseMs": None, "error": "Timeout"},
        ),
    ):
        dns = network.check_dns("example.com", servers=["1.1.1.1"])

    assert dns["status"] == "failed"
    assert dns["system"]["ok"] is False


# --- Disconnected & partial connectivity scenarios ---


def test_run_diagnostics_handles_no_active_adapter():
    no_adapter = {
        "connected": False,
        "activeAdapter": None,
        "ipv4": None,
        "speedMbps": None,
        "gateway": None,
        "dnsServers": [],
        "wifi": None,
        "adapters": [],
        "source": "psutil",
    }
    with patch("backend.network.get_network_overview", return_value=no_adapter):
        res = network.run_diagnostics("1.1.1.1", "example.com", count=2)

    assert res["localNetwork"] == "no_adapter"
    assert res["internet"] == "offline"
    assert res["dns"]["status"] == "skipped"


def test_run_diagnostics_distinguishes_gateway_ok_but_internet_offline():
    ov = {
        "connected": True,
        "activeAdapter": "Wi-Fi",
        "ipv4": "192.168.1.25",
        "speedMbps": 300,
        "gateway": "192.168.1.1",
        "dnsServers": ["192.168.1.1"],
        "wifi": {"signalPercent": 84, "radioType": "802.11ax", "receiveRateMbps": 600, "transmitRateMbps": 600},
        "adapters": [],
        "source": "psutil+cim",
    }

    def fake_ping(target: str, count: int = 4, timeout_ms: int = 1000):
        if target == "192.168.1.1":
            return {"target": target, "sent": 2, "received": 2, "lossPercent": 0.0, "minMs": 1.0, "maxMs": 2.0, "avgMs": 1.5, "stability": "good", "error": None}
        return {"target": target, "sent": count, "received": 0, "lossPercent": 100.0, "minMs": None, "maxMs": None, "avgMs": None, "stability": "offline", "error": None}

    with (
        patch("backend.network.get_network_overview", return_value=ov),
        patch("backend.network.measure_ping", side_effect=fake_ping),
        patch("backend.network.check_dns", return_value={"domain": "example.com", "status": "failed", "mismatchDetected": False, "system": {"ok": False, "addresses": [], "responseMs": None, "error": "DNS failed"}, "servers": [], "explanation": "DNS failed."}),
    ):
        res = network.run_diagnostics("1.1.1.1", "example.com", count=2)

    assert res["localNetwork"] == "connected"
    assert res["internet"] == "offline"
    assert "router" in res["summary"].lower() or "gateway" in res["summary"].lower()


def test_parse_ipconfig_all_extracts_ipv4_gateway_and_dns():
    sample = """
Wireless LAN adapter Wi-Fi:
   IPv4 Address. . . . . . . . . . . : 192.0.2.10(Preferred)
   Default Gateway . . . . . . . . . : fe80::1%1
                                       192.0.2.1
   DHCP Server . . . . . . . . . . . : 192.0.2.1
   DNS Servers . . . . . . . . . . . : 2001:db8::1
                                       192.0.2.1
                                       1.1.1.1
                                       2001:db8::1
"""
    parsed = network._parse_ipconfig_all(sample)
    assert parsed == {
        "alias": "Wi-Fi",
        "gateway": "192.0.2.1",
        "dns": ["192.0.2.1", "1.1.1.1"],
    }


def test_parse_netsh_wifi_extracts_signal_without_ssid():
    sample = """
There is 1 interface on the system:

    Name                   : Wi-Fi
    State                  : connected
    SSID                   : MyPrivateHomeWifi
    BSSID                  : aa:bb:cc:dd:ee:ff
    Radio type             : 802.11ax
    Receive rate (Mbps)    : 866.7
    Transmit rate (Mbps)   : 780
    Signal                 : 88%
"""
    parsed = network._parse_netsh_wifi(sample)
    assert parsed == {
        "signalPercent": 88,
        "radioType": "802.11ax",
        "receiveRateMbps": 866.7,
        "transmitRateMbps": 780.0,
    }
    assert "MyPrivateHomeWifi" not in str(parsed)
    assert "aa:bb:cc" not in str(parsed)


# --- SQLite network history & API ---


def test_history_store_network_samples_rate_limits_and_clears(tmp_path: Path):
    store = history.HistoryStore(db_path=tmp_path / "net_hist.db", min_write_interval_sec=10.0)
    sample = {
        "target": "1.1.1.1",
        "gatewayReachable": True,
        "internet": "online",
        "dns": {"status": "ok"},
        "ping": {"avgMs": 14.2, "minMs": 10.0, "maxMs": 20.0, "lossPercent": 0.0, "stability": "good"},
    }

    assert store.record_network_sample(sample, now=100.0) is True
    assert store.record_network_sample(sample, now=105.0) is False
    assert store.record_network_sample(sample, now=115.0) is True

    rows = store.get_network_history(limit=10)
    assert len(rows) == 2
    assert rows[0]["avgMs"] == 14.2
    assert rows[0]["stability"] == "good"

    assert store.clear_network_history() == 2
    assert store.get_network_history(limit=10) == []


def test_network_api_validation_and_clear_confirmation(tmp_path: Path, monkeypatch):
    store = history.HistoryStore(db_path=tmp_path / "api_net.db", min_write_interval_sec=0.0)
    monkeypatch.setattr("backend.main.history_store", store)

    bad_target = client.post("/api/network/diagnostics", json={"target": "1.1.1.1 && whoami"})
    assert bad_target.status_code == 400
    assert bad_target.json()["error"]["code"] == "INVALID_TARGET"

    bad_count = client.post("/api/network/diagnostics", json={"target": "1.1.1.1", "count": 99})
    assert bad_count.status_code == 422

    refused = client.delete("/api/network/history")
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "CONFIRMATION_REQUIRED"

    cleared = client.delete("/api/network/history?confirm=true")
    assert cleared.status_code == 200
    assert cleared.json()["cleared"] is True

    ov = client.get("/api/network/overview")
    assert ov.status_code == 200
    assert "connected" in ov.json()
