"""Lightweight SQLite process history store for SysPilot Phase 2."""

from __future__ import annotations

import sqlite3
import threading
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

DEFAULT_DB_PATH = Path(__file__).resolve().parent.parent / "data" / "syspilot.db"
MAX_RETENTION_HOURS = 24
MAX_ROWS = 5000


def _validate_process_name(name: str) -> str:
    cleaned = name.strip()
    if not cleaned:
        raise ValueError("Process name is required.")
    if len(cleaned) > 128 or any(ord(ch) < 32 for ch in cleaned):
        raise ValueError("Invalid process name.")
    return cleaned


class HistoryStore:
    """Thread-safe, rate-limited SQLite store for selected process metrics."""

    def __init__(
        self,
        db_path: Path = DEFAULT_DB_PATH,
        min_write_interval_sec: float = 10.0,
    ) -> None:
        self._db_path = Path(db_path)
        self._min_interval = min_write_interval_sec
        self._lock = threading.Lock()
        self._last_write_ts = 0.0
        self._initialized = False
        self._last_net_write_ts = 0.0
        self._last_perf_write_ts = 0.0

    def _connect(self) -> sqlite3.Connection:
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        return conn

    def _ensure_schema(self, conn: sqlite3.Connection) -> None:
        if self._initialized:
            return
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS tracked_processes (
                name TEXT PRIMARY KEY,
                added_at TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS process_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recorded_at TEXT NOT NULL,
                pid INTEGER NOT NULL,
                name TEXT NOT NULL,
                cpu_percent REAL NOT NULL,
                memory_mb REAL NOT NULL,
                memory_percent REAL NOT NULL,
                status TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_proc_samples_name_time
                ON process_samples(name, recorded_at);
            CREATE INDEX IF NOT EXISTS idx_proc_samples_pid_time
                ON process_samples(pid, recorded_at);
            CREATE TABLE IF NOT EXISTS network_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recorded_at TEXT NOT NULL,
                target TEXT NOT NULL,
                gateway_reachable INTEGER,
                internet_status TEXT NOT NULL,
                dns_status TEXT NOT NULL,
                avg_latency_ms REAL,
                min_latency_ms REAL,
                max_latency_ms REAL,
                loss_percent REAL NOT NULL,
                stability TEXT NOT NULL
            );
            CREATE INDEX IF NOT EXISTS idx_net_samples_time
                ON network_samples(recorded_at);
            CREATE TABLE IF NOT EXISTS performance_samples (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                recorded_at TEXT NOT NULL,
                cpu_percent REAL NOT NULL,
                cpu_freq_mhz REAL,
                memory_percent REAL NOT NULL,
                memory_used_mb REAL NOT NULL,
                disk_read_mb_s REAL,
                disk_write_mb_s REAL
            );
            CREATE INDEX IF NOT EXISTS idx_perf_samples_time
                ON performance_samples(recorded_at);
            """
        )
        self._initialized = True

    def track_process(self, name: str) -> list[str]:
        clean = _validate_process_name(name)
        now_iso = datetime.now(timezone.utc).isoformat()
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                conn.execute(
                    "INSERT OR IGNORE INTO tracked_processes(name, added_at) VALUES (?, ?)",
                    (clean, now_iso),
                )
                rows = conn.execute(
                    "SELECT name FROM tracked_processes ORDER BY LOWER(name)"
                ).fetchall()
        return [r["name"] for r in rows]

    def untrack_process(self, name: str) -> list[str]:
        clean = _validate_process_name(name)
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                conn.execute(
                    "DELETE FROM tracked_processes WHERE LOWER(name) = LOWER(?)",
                    (clean,),
                )
                rows = conn.execute(
                    "SELECT name FROM tracked_processes ORDER BY LOWER(name)"
                ).fetchall()
        return [r["name"] for r in rows]

    def list_tracked(self) -> list[str]:
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                rows = conn.execute(
                    "SELECT name FROM tracked_processes ORDER BY LOWER(name)"
                ).fetchall()
        return [r["name"] for r in rows]

    def record_samples(
        self,
        processes: list[dict[str, Any]],
        now: float | None = None,
    ) -> int:
        """Record metrics for tracked processes, rate-limited to avoid excess DB writes."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if self._last_write_ts and (ts - self._last_write_ts) < self._min_interval:
                return 0

            with self._connect() as conn:
                self._ensure_schema(conn)
                tracked = {
                    r["name"].lower()
                    for r in conn.execute("SELECT name FROM tracked_processes").fetchall()
                }
                if not tracked:
                    return 0

                recorded_at = datetime.now(timezone.utc).isoformat()
                rows_to_insert = [
                    (
                        recorded_at,
                        int(proc["pid"]),
                        str(proc["name"]),
                        float(proc["cpuPercent"]),
                        float(proc["memoryMb"]),
                        float(proc["memoryPercent"]),
                        str(proc.get("status", "unknown")),
                    )
                    for proc in processes
                    if str(proc.get("name", "")).lower() in tracked
                ]

                if not rows_to_insert:
                    return 0

                conn.executemany(
                    """
                    INSERT INTO process_samples
                        (recorded_at, pid, name, cpu_percent, memory_mb, memory_percent, status)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    rows_to_insert,
                )
                cutoff = (
                    datetime.now(timezone.utc) - timedelta(hours=MAX_RETENTION_HOURS)
                ).isoformat()
                conn.execute("DELETE FROM process_samples WHERE recorded_at < ?", (cutoff,))
                conn.execute(
                    """
                    DELETE FROM process_samples WHERE id NOT IN (
                        SELECT id FROM process_samples ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (MAX_ROWS,),
                )
                self._last_write_ts = ts
                return len(rows_to_insert)

    def get_history(
        self,
        name: str | None = None,
        pid: int | None = None,
        limit: int = 120,
    ) -> list[dict[str, Any]]:
        clauses: list[str] = []
        params: list[Any] = []
        if name:
            clauses.append("LOWER(name) = LOWER(?)")
            params.append(name.strip())
        if pid is not None:
            clauses.append("pid = ?")
            params.append(int(pid))

        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        params.append(limit)

        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                rows = conn.execute(
                    f"""
                    SELECT recorded_at, pid, name, cpu_percent, memory_mb, memory_percent, status
                    FROM process_samples
                    {where}
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    params,
                ).fetchall()

        # Return chronologically ascending for trend charts.
        return [
            {
                "recordedAt": r["recorded_at"],
                "pid": r["pid"],
                "name": r["name"],
                "cpuPercent": round(float(r["cpu_percent"]), 1),
                "memoryMb": round(float(r["memory_mb"]), 1),
                "memoryPercent": round(float(r["memory_percent"]), 1),
                "status": r["status"],
            }
            for r in reversed(rows)
        ]

    def clear_history(self) -> int:
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                cur = conn.execute("DELETE FROM process_samples")
                self._last_write_ts = 0.0
                return int(cur.rowcount or 0)

    def record_network_sample(self, result: dict[str, Any], now: float | None = None) -> bool:
        """Store a lightweight network diagnostic snapshot (rate-limited)."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if self._last_net_write_ts and (ts - self._last_net_write_ts) < self._min_interval:
                return False

            ping = result.get("ping") or {}
            dns = result.get("dns") or {}
            gw_raw = result.get("gatewayReachable")
            gw_val = None if gw_raw is None else (1 if gw_raw else 0)
            recorded_at = datetime.now(timezone.utc).isoformat()

            with self._connect() as conn:
                self._ensure_schema(conn)
                conn.execute(
                    """
                    INSERT INTO network_samples
                        (recorded_at, target, gateway_reachable, internet_status, dns_status,
                         avg_latency_ms, min_latency_ms, max_latency_ms, loss_percent, stability)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        recorded_at,
                        str(result.get("target") or "unknown"),
                        gw_val,
                        str(result.get("internet") or "unknown"),
                        str(dns.get("status") or "unknown"),
                        ping.get("avgMs"),
                        ping.get("minMs"),
                        ping.get("maxMs"),
                        float(ping.get("lossPercent") or 0.0),
                        str(ping.get("stability") or "offline"),
                    ),
                )
                cutoff = (
                    datetime.now(timezone.utc) - timedelta(hours=MAX_RETENTION_HOURS)
                ).isoformat()
                conn.execute("DELETE FROM network_samples WHERE recorded_at < ?", (cutoff,))
                conn.execute(
                    """
                    DELETE FROM network_samples WHERE id NOT IN (
                        SELECT id FROM network_samples ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (MAX_ROWS,),
                )
                self._last_net_write_ts = ts
                return True

    def get_network_history(self, limit: int = 60) -> list[dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                rows = conn.execute(
                    """
                    SELECT recorded_at, target, gateway_reachable, internet_status, dns_status,
                           avg_latency_ms, min_latency_ms, max_latency_ms, loss_percent, stability
                    FROM network_samples
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        return [
            {
                "recordedAt": r["recorded_at"],
                "target": r["target"],
                "gatewayReachable": None if r["gateway_reachable"] is None else bool(r["gateway_reachable"]),
                "internetStatus": r["internet_status"],
                "dnsStatus": r["dns_status"],
                "avgMs": r["avg_latency_ms"],
                "minMs": r["min_latency_ms"],
                "maxMs": r["max_latency_ms"],
                "lossPercent": round(float(r["loss_percent"]), 1),
                "stability": r["stability"],
            }
            for r in reversed(rows)
        ]

    def clear_network_history(self) -> int:
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                cur = conn.execute("DELETE FROM network_samples")
                self._last_net_write_ts = 0.0
                return int(cur.rowcount or 0)

    def record_performance_sample(self, snap: dict[str, Any], now: float | None = None) -> bool:
        """Record a lightweight CPU/RAM/disk performance sample (rate-limited)."""
        ts = time.monotonic() if now is None else now
        with self._lock:
            if self._last_perf_write_ts and (ts - self._last_perf_write_ts) < self._min_interval:
                return False

            cpu = snap.get("cpu") or {}
            mem = snap.get("memory") or {}
            disk = snap.get("disk") or {}
            recorded_at = datetime.now(timezone.utc).isoformat()

            with self._connect() as conn:
                self._ensure_schema(conn)
                conn.execute(
                    """
                    INSERT INTO performance_samples
                        (recorded_at, cpu_percent, cpu_freq_mhz, memory_percent,
                         memory_used_mb, disk_read_mb_s, disk_write_mb_s)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        recorded_at,
                        float(cpu.get("percent") or 0.0),
                        cpu.get("frequencyMhz"),
                        float(mem.get("percent") or 0.0),
                        float(mem.get("usedMb") or 0.0),
                        disk.get("readMbPerSec"),
                        disk.get("writeMbPerSec"),
                    ),
                )
                cutoff = (
                    datetime.now(timezone.utc) - timedelta(hours=MAX_RETENTION_HOURS)
                ).isoformat()
                conn.execute("DELETE FROM performance_samples WHERE recorded_at < ?", (cutoff,))
                conn.execute(
                    """
                    DELETE FROM performance_samples WHERE id NOT IN (
                        SELECT id FROM performance_samples ORDER BY id DESC LIMIT ?
                    )
                    """,
                    (MAX_ROWS,),
                )
                self._last_perf_write_ts = ts
                return True

    def get_performance_history(self, limit: int = 120) -> list[dict[str, Any]]:
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                rows = conn.execute(
                    """
                    SELECT recorded_at, cpu_percent, cpu_freq_mhz, memory_percent,
                           memory_used_mb, disk_read_mb_s, disk_write_mb_s
                    FROM performance_samples
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (limit,),
                ).fetchall()

        return [
            {
                "recordedAt": r["recorded_at"],
                "cpuPercent": round(float(r["cpu_percent"]), 1),
                "frequencyMhz": r["cpu_freq_mhz"],
                "memoryPercent": round(float(r["memory_percent"]), 1),
                "memoryUsedMb": round(float(r["memory_used_mb"]), 1),
                "diskReadMbPerSec": r["disk_read_mb_s"],
                "diskWriteMbPerSec": r["disk_write_mb_s"],
            }
            for r in reversed(rows)
        ]

    def clear_performance_history(self) -> int:
        with self._lock:
            with self._connect() as conn:
                self._ensure_schema(conn)
                cur = conn.execute("DELETE FROM performance_samples")
                self._last_perf_write_ts = 0.0
                return int(cur.rowcount or 0)
