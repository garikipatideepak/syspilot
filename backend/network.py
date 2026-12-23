"""Read-only network diagnostics for SysPilot Phase 3 (stdlib + psutil + safe Windows queries)."""

from __future__ import annotations

import ipaddress
import os
import platform
import random
import re
import shutil
import socket
import struct
import subprocess
import time
from datetime import datetime, timezone
from typing import Any

import psutil

DEFAULT_PING_TARGET = "1.1.1.1"
DEFAULT_DNS_DOMAIN = "example.com"
_LABEL_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?$")
_PING_EXE = shutil.which("ping.exe") or shutil.which("ping")
_NETSH_EXE = shutil.which("netsh.exe") or shutil.which("netsh")
_IPCONFIG_EXE = shutil.which("ipconfig.exe") or shutil.which("ipconfig")


def validate_host(raw: str) -> str:
    """Validate an IPv4 address or RFC-style hostname (blocks flags and shell characters)."""
    if not isinstance(raw, str):
        raise ValueError("Target must be text.")
    cleaned = raw.strip()
    if not cleaned or len(cleaned) > 253:
        raise ValueError("Target must be 1 to 253 characters.")
    if "\x00" in cleaned or cleaned.startswith("-"):
        raise ValueError("Invalid target host.")

    # Check numeric IPv4 first so invalid octets like 999.999.999.999 are rejected.
    if re.fullmatch(r"[0-9.]+", cleaned):
        try:
            ipaddress.IPv4Address(cleaned)
            return cleaned
        except ipaddress.AddressValueError as exc:
            raise ValueError("Invalid IPv4 address.") from exc

    labels = cleaned.rstrip(".").split(".")
    if not labels or not all(_LABEL_RE.match(lbl) for lbl in labels):
        raise ValueError("Invalid hostname format.")
    if cleaned.endswith("."):
        cleaned = cleaned[:-1]
    return cleaned


def _parse_netsh_wifi(output: str) -> dict[str, Any] | None:
    """Parse non-identifying Wi-Fi signal/rate fields only (omits SSID/BSSID)."""
    if not output or not re.search(r"^\s*State\s*:\s*connected\b", output, re.IGNORECASE | re.MULTILINE):
        return None

    sig = re.search(r"^\s*Signal\s*:\s*(\d+)%", output, re.IGNORECASE | re.MULTILINE)
    radio = re.search(r"^\s*Radio type\s*:\s*(.+)$", output, re.IGNORECASE | re.MULTILINE)
    rx = re.search(r"^\s*Receive rate \(Mbps\)\s*:\s*([0-9.]+)", output, re.IGNORECASE | re.MULTILINE)
    tx = re.search(r"^\s*Transmit rate \(Mbps\)\s*:\s*([0-9.]+)", output, re.IGNORECASE | re.MULTILINE)

    if not sig and not radio:
        return None

    return {
        "signalPercent": int(sig.group(1)) if sig else None,
        "radioType": radio.group(1).strip() if radio else None,
        "receiveRateMbps": float(rx.group(1)) if rx else None,
        "transmitRateMbps": float(tx.group(1)) if tx else None,
    }


def _get_wifi_info() -> dict[str, Any] | None:
    if platform.system() != "Windows" or not _NETSH_EXE:
        return None
    try:
        proc = subprocess.run(
            [_NETSH_EXE, "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=3,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return _parse_netsh_wifi(proc.stdout)


def _parse_ipconfig_all(output: str) -> dict[str, Any] | None:
    """Parse active adapter alias, IPv4 default gateway, and IPv4 DNS servers from ipconfig /all."""
    current_alias: str | None = None
    section: str | None = None
    entries: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None

    for raw_line in output.splitlines():
        if raw_line and not raw_line[0].isspace() and raw_line.rstrip().endswith(":"):
            header = raw_line.strip().rstrip(":")
            m = re.search(r"adapter\s+(.+)$", header, re.IGNORECASE)
            current_alias = m.group(1).strip() if m else header
            current = {"alias": current_alias, "hasIpv4": False, "gateway": None, "dns": []}
            entries.append(current)
            section = None
            continue

        if current is None:
            continue

        if "IPv4 Address" in raw_line:
            current["hasIpv4"] = True
            section = None
        elif "Default Gateway" in raw_line:
            section = "gateway"
            val = raw_line.split(":", 1)[1].strip() if ":" in raw_line else ""
            if val:
                _assign_ipv4(current, "gateway", val)
        elif "DNS Servers" in raw_line:
            section = "dns"
            val = raw_line.split(":", 1)[1].strip() if ":" in raw_line else ""
            if val:
                _assign_ipv4(current, "dns", val)
        elif raw_line.startswith("   ") and ":" not in raw_line and section:
            _assign_ipv4(current, section, raw_line.strip())
        elif ":" in raw_line:
            section = None

    best = next((e for e in entries if e["hasIpv4"] and e["gateway"]), None)
    if best is None:
        best = next((e for e in entries if e["hasIpv4"] and e["dns"]), None)
    if best is None:
        return None
    return {
        "alias": best["alias"],
        "gateway": best["gateway"],
        "dns": list(dict.fromkeys(best["dns"])),
    }


def _assign_ipv4(target: dict[str, Any], field: str, candidate: str) -> None:
    try:
        ip = str(ipaddress.IPv4Address(candidate))
    except ipaddress.AddressValueError:
        return
    if field == "gateway" and target["gateway"] is None:
        target["gateway"] = ip
    elif field == "dns":
        target["dns"].append(ip)


def _get_windows_ip_config() -> dict[str, Any] | None:
    """Fast read-only ipconfig lookup (~40ms vs >5s for Get-NetIPConfiguration)."""
    if platform.system() != "Windows" or not _IPCONFIG_EXE:
        return None
    try:
        proc = subprocess.run(
            [_IPCONFIG_EXE, "/all"],
            capture_output=True,
            text=True,
            timeout=3,
            shell=False,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    if proc.returncode != 0:
        return None
    return _parse_ipconfig_all(proc.stdout)


def get_network_overview() -> dict[str, Any]:
    """Return active adapter, status, local IPv4, gateway, DNS servers, speed, and Wi-Fi signal."""
    addrs = psutil.net_if_addrs()
    stats = psutil.net_if_stats()
    adapters: list[dict[str, Any]] = []

    for name, st in stats.items():
        ipv4 = None
        for addr in addrs.get(name, []):
            if addr.family == socket.AF_INET and not addr.address.startswith("127."):
                ipv4 = addr.address
                break
        if ipv4 or (st.isup and "loopback" not in name.lower()):
            adapters.append(
                {
                    "name": name,
                    "isUp": bool(st.isup),
                    "ipv4": ipv4,
                    "speedMbps": int(st.speed) if st.speed and st.speed > 0 else None,
                }
            )

    win_cfg = _get_windows_ip_config()
    source = "psutil+ipconfig" if win_cfg else "psutil"

    active = None
    if win_cfg and win_cfg.get("alias"):
        active = next((a for a in adapters if a["name"] == win_cfg["alias"]), None)
    if active is None:
        active = next((a for a in adapters if a["isUp"] and a["ipv4"]), None)

    wifi = _get_wifi_info() if active else None

    return {
        "connected": active is not None,
        "activeAdapter": active["name"] if active else None,
        "ipv4": active["ipv4"] if active else None,
        "speedMbps": active["speedMbps"] if active else None,
        "gateway": win_cfg["gateway"] if win_cfg else None,
        "dnsServers": win_cfg["dns"] if win_cfg else [],
        "wifi": wifi,
        "adapters": adapters,
        "source": source,
    }


def _classify_stability(loss_pct: float, avg_ms: float | None, min_ms: float | None, max_ms: float | None) -> str:
    if loss_pct >= 100.0 or avg_ms is None:
        return "offline"
    jitter = (max_ms - min_ms) if (min_ms is not None and max_ms is not None) else 0.0
    if loss_pct >= 25.0 or jitter >= 100.0 or avg_ms >= 150.0:
        return "unstable"
    if loss_pct > 0.0 or jitter >= 40.0 or avg_ms >= 80.0:
        return "fair"
    return "good"


def parse_ping_output(output: str, count: int) -> dict[str, Any]:
    """Parse Windows ping.exe output into structured latency/loss/stability metrics."""
    times: list[float] = []
    for match in re.finditer(r"time\s*([=<])\s*([0-9]+)\s*ms", output, re.IGNORECASE):
        op, val = match.group(1), int(match.group(2))
        times.append(0.0 if op == "<" and val <= 1 else float(val))

    stat_match = re.search(
        r"Sent\s*=\s*(\d+),\s*Received\s*=\s*(\d+),\s*Lost\s*=\s*(\d+)\s*\((\d+)%\s*loss\)",
        output,
        re.IGNORECASE,
    )
    if stat_match:
        sent = int(stat_match.group(1))
        received = int(stat_match.group(2))
        loss_pct = float(stat_match.group(4))
    else:
        sent = max(1, count)
        received = len(times)
        loss_pct = round(((sent - received) / sent) * 100.0, 1)

    if times:
        min_ms = round(min(times), 1)
        max_ms = round(max(times), 1)
        avg_ms = round(sum(times) / len(times), 1)
    else:
        min_ms = max_ms = avg_ms = None

    return {
        "sent": sent,
        "received": received,
        "lossPercent": round(loss_pct, 1),
        "minMs": min_ms,
        "maxMs": max_ms,
        "avgMs": avg_ms,
        "stability": _classify_stability(loss_pct, avg_ms, min_ms, max_ms),
    }


def measure_ping(target: str, count: int = 4, timeout_ms: int = 1000) -> dict[str, Any]:
    """Run bounded read-only ping probes using fixed argument list (no shell)."""
    host = validate_host(target)
    bounded_count = max(1, min(5, int(count)))
    bounded_timeout = max(250, min(3000, int(timeout_ms)))

    if not _PING_EXE:
        return {
            "target": host,
            "sent": bounded_count,
            "received": 0,
            "lossPercent": 100.0,
            "minMs": None,
            "maxMs": None,
            "avgMs": None,
            "stability": "offline",
            "error": "Ping utility is unavailable on this system.",
        }

    args = (
        [_PING_EXE, "-n", str(bounded_count), "-w", str(bounded_timeout), host]
        if os.name == "nt"
        else [_PING_EXE, "-c", str(bounded_count), "-W", str(max(1, bounded_timeout // 1000)), host]
    )
    proc_timeout = (bounded_count * (bounded_timeout / 1000.0)) + 4.0
    try:
        proc = subprocess.run(
            args,
            capture_output=True,
            text=True,
            timeout=proc_timeout,
            shell=False,
            check=False,
        )
    except subprocess.TimeoutExpired:
        return {
            "target": host,
            "sent": bounded_count,
            "received": 0,
            "lossPercent": 100.0,
            "minMs": None,
            "maxMs": None,
            "avgMs": None,
            "stability": "offline",
            "error": "Ping timed out.",
        }
    except OSError:
        return {
            "target": host,
            "sent": bounded_count,
            "received": 0,
            "lossPercent": 100.0,
            "minMs": None,
            "maxMs": None,
            "avgMs": None,
            "stability": "offline",
            "error": "Could not execute ping.",
        }

    parsed = parse_ping_output(proc.stdout + "\n" + proc.stderr, bounded_count)
    return {"target": host, **parsed, "error": None}


def _skip_dns_name(data: bytes, offset: int) -> int:
    while offset < len(data):
        length = data[offset]
        if length == 0:
            return offset + 1
        if (length & 0xC0) == 0xC0:
            return offset + 2
        offset += 1 + length
    return len(data)


def _parse_dns_a_response(data: bytes, tx_id: int) -> tuple[list[str], int]:
    """Parse IPv4 A records and RCODE from a DNS UDP response packet."""
    if len(data) < 12:
        raise ValueError("Short DNS response.")
    resp_id, flags, qdcount, ancount, _nscount, _arcount = struct.unpack("!HHHHHH", data[:12])
    if resp_id != tx_id:
        raise ValueError("DNS transaction ID mismatch.")
    rcode = flags & 0x0F
    offset = 12
    for _ in range(qdcount):
        offset = _skip_dns_name(data, offset) + 4

    addresses: list[str] = []
    for _ in range(ancount):
        if offset >= len(data):
            break
        offset = _skip_dns_name(data, offset)
        if offset + 10 > len(data):
            break
        rtype, rclass, _ttl, rdlength = struct.unpack("!HHIH", data[offset : offset + 10])
        offset += 10
        if offset + rdlength > len(data):
            break
        if rtype == 1 and rclass == 1 and rdlength == 4:
            addresses.append(socket.inet_ntoa(data[offset : offset + 4]))
        offset += rdlength

    return sorted(set(addresses)), rcode


def _udp_dns_query_a(server_ip: str, domain: str, timeout: float = 2.0) -> dict[str, Any]:
    tx_id = random.randint(0, 65535)
    qname = b"".join(bytes([len(p)]) + p.encode("ascii") for p in domain.split(".")) + b"\x00"
    packet = struct.pack("!HHHHHH", tx_id, 0x0100, 1, 0, 0, 0) + qname + struct.pack("!HH", 1, 1)

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(timeout)
    started = time.perf_counter()
    try:
        sock.sendto(packet, (server_ip, 53))
        data, _addr = sock.recvfrom(4096)
        elapsed_ms = round((time.perf_counter() - started) * 1000.0, 1)
        addrs, rcode = _parse_dns_a_response(data, tx_id)
        if rcode != 0:
            code_map = {2: "SERVFAIL", 3: "NXDOMAIN", 5: "REFUSED"}
            return {
                "server": server_ip,
                "ok": False,
                "addresses": [],
                "responseMs": elapsed_ms,
                "error": code_map.get(rcode, f"RCODE {rcode}"),
            }
        return {
            "server": server_ip,
            "ok": bool(addrs),
            "addresses": addrs,
            "responseMs": elapsed_ms,
            "error": None if addrs else "No A record returned",
        }
    except socket.timeout:
        return {"server": server_ip, "ok": False, "addresses": [], "responseMs": None, "error": "Timeout"}
    except (OSError, ValueError) as exc:
        return {"server": server_ip, "ok": False, "addresses": [], "responseMs": None, "error": str(exc)}
    finally:
        sock.close()


def check_dns(domain: str = DEFAULT_DNS_DOMAIN, servers: list[str] | None = None) -> dict[str, Any]:
    """Compare system DNS resolution against configured DNS servers."""
    host = validate_host(domain)

    started = time.perf_counter()
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET)
        sys_ms = round((time.perf_counter() - started) * 1000.0, 1)
        sys_addrs = sorted({info[4][0] for info in infos})
        system_res = {"server": "System", "ok": bool(sys_addrs), "addresses": sys_addrs, "responseMs": sys_ms, "error": None}
    except OSError:
        system_res = {"server": "System", "ok": False, "addresses": [], "responseMs": None, "error": "Lookup failed"}

    server_results = [_udp_dns_query_a(srv, host) for srv in (servers or [])[:4]]
    all_checks = [system_res, *server_results]
    ok_checks = [r for r in all_checks if r["ok"]]
    unique_addr_sets = {tuple(r["addresses"]) for r in ok_checks if r["addresses"]}
    mismatch = len(unique_addr_sets) > 1

    if not ok_checks:
        status = "failed"
        explanation = "All DNS lookups failed. The DNS server may be unreachable, misconfigured, or offline."
    elif len(ok_checks) < len(all_checks) or mismatch:
        status = "partial"
        parts = []
        if len(ok_checks) < len(all_checks):
            failed_names = ", ".join(r["server"] for r in all_checks if not r["ok"])
            parts.append(f"Failed/timed out on: {failed_names}.")
        if mismatch:
            parts.append("Returned IPv4 addresses differ across resolvers (possible CDN geo-routing or DNS mismatch).")
        explanation = " ".join(parts)
    else:
        status = "ok"
        explanation = "All tested DNS resolvers returned consistent results."

    return {
        "domain": host,
        "status": status,
        "mismatchDetected": mismatch,
        "system": system_res,
        "servers": server_results,
        "explanation": explanation,
    }


def run_diagnostics(
    target: str = DEFAULT_PING_TARGET,
    dns_domain: str = DEFAULT_DNS_DOMAIN,
    count: int = 4,
) -> dict[str, Any]:
    """Run read-only local gateway, internet latency/loss, and DNS diagnostics."""
    clean_target = validate_host(target)
    clean_domain = validate_host(dns_domain)
    bounded_count = max(1, min(5, int(count)))

    overview = get_network_overview()
    timestamp = datetime.now(timezone.utc).isoformat()

    if not overview["connected"]:
        return {
            "timestamp": timestamp,
            "target": clean_target,
            "overview": overview,
            "localNetwork": "no_adapter",
            "gatewayReachable": None,
            "gatewayPing": None,
            "internet": "offline",
            "ping": {
                "target": clean_target,
                "sent": 0,
                "received": 0,
                "lossPercent": 100.0,
                "minMs": None,
                "maxMs": None,
                "avgMs": None,
                "stability": "offline",
                "error": "No active network adapter detected.",
            },
            "dns": {
                "domain": clean_domain,
                "status": "skipped",
                "mismatchDetected": False,
                "system": {"server": "System", "ok": False, "addresses": [], "responseMs": None, "error": "Offline"},
                "servers": [],
                "explanation": "Skipped because no active network adapter was detected.",
            },
            "summary": "No active network adapter is connected. Check Wi-Fi or Ethernet cable.",
        }

    gw = overview.get("gateway")
    gateway_ping = measure_ping(gw, count=2, timeout_ms=750) if gw else None
    gateway_reachable = (gateway_ping["received"] > 0) if gateway_ping else None

    if gateway_reachable is False:
        local_status = "unreachable"
    elif gateway_reachable is True:
        local_status = "connected"
    else:
        local_status = "unknown"

    ping = measure_ping(clean_target, count=bounded_count, timeout_ms=1000)
    dns_servers = list(overview.get("dnsServers") or [])
    if not dns_servers:
        dns_servers = ["1.1.1.1", "8.8.8.8"]
    dns = check_dns(clean_domain, servers=dns_servers)

    if ping["received"] == 0:
        internet_status = "offline"
    elif ping["lossPercent"] > 0 or ping["stability"] in ("fair", "unstable"):
        internet_status = "degraded"
    else:
        internet_status = "online"

    if internet_status == "offline":
        if gateway_reachable is True:
            summary = "Your router/gateway is reachable, but internet probes failed — likely an ISP, modem, or upstream firewall issue."
        elif gateway_reachable is False:
            summary = "Both local gateway and internet probes failed — check Wi-Fi/Ethernet link or router power."
        else:
            summary = "Internet probes failed and default gateway could not be verified."
    elif dns["status"] == "failed":
        summary = "Internet IP connectivity works, but DNS resolution failed — likely a DNS server outage or misconfiguration."
    elif internet_status == "degraded" or dns["status"] == "partial":
        summary = "Internet is reachable with minor issues (elevated latency, packet loss, or partial DNS failure)."
    else:
        summary = (
            "Local network, internet connectivity, and DNS resolution look healthy."
            if gateway_reachable is True
            else "Internet connectivity and DNS resolution look healthy (default gateway could not be verified)."
        )

    return {
        "timestamp": timestamp,
        "target": clean_target,
        "overview": overview,
        "localNetwork": local_status,
        "gatewayReachable": gateway_reachable,
        "gatewayPing": gateway_ping,
        "internet": internet_status,
        "ping": ping,
        "dns": dns,
        "summary": summary,
    }
