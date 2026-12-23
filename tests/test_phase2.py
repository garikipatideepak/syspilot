"""Phase 2 tests for storage diagnostics, process intelligence, and SQLite history."""

import os
import sys
import threading
import time
from pathlib import Path
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import history, monitor, storage  # noqa: E402
from backend.main import app  # noqa: E402

client = TestClient(app)


# --- Storage categorization & sizing ---


def test_categorize_extension_maps_known_and_unknown_types():
    assert storage.categorize_extension(".PDF") == "documents"
    assert storage.categorize_extension(".mp4") == "videos"
    assert storage.categorize_extension(".png") == "images"
    assert storage.categorize_extension(".zip") == "archives"
    assert storage.categorize_extension(".exe") == "applications"
    assert storage.categorize_extension(".xyz") == "others"
    assert storage.categorize_extension("") == "others"


def test_scan_directory_calculates_file_folder_sizes_categories_and_temp(tmp_path: Path):
    docs = tmp_path / "docs"
    media = tmp_path / "media"
    cache = tmp_path / "cache"
    docs.mkdir()
    media.mkdir()
    cache.mkdir()

    (docs / "report.pdf").write_bytes(b"a" * 100)
    (docs / "notes.tmp").write_bytes(b"b" * 40)
    (media / "clip.mp4").write_bytes(b"c" * 300)
    (media / "pic.png").write_bytes(b"d" * 60)
    (cache / "blob.bin").write_bytes(b"e" * 200)

    cancel = threading.Event()
    result = storage.scan_directory(tmp_path, cancel)

    assert result["cancelled"] is False
    assert result["filesScanned"] == 5
    assert result["totalBytes"] == 700
    assert result["skippedErrors"] == 0

    cats = {c["category"]: c for c in result["categories"]}
    assert cats["videos"]["sizeBytes"] == 300
    assert cats["documents"]["sizeBytes"] == 100
    assert cats["images"]["sizeBytes"] == 60
    assert cats["others"]["sizeBytes"] == 240  # notes.tmp + blob.bin

    folders = {f["relativePath"]: f["sizeBytes"] for f in result["largestFolders"]}
    assert folders["media"] == 360
    assert folders["cache"] == 200
    assert folders["docs"] == 140

    largest = result["largestFiles"]
    assert largest[0]["name"] == "clip.mp4"
    assert largest[0]["sizeBytes"] == 300
    assert len(largest) <= 20

    assert result["tempFilesCount"] == 2
    assert result["tempFilesBytes"] == 240
    # Ensure no full user path leaks inside relative paths.
    for f in largest:
        assert str(tmp_path) not in f["relativePath"]


def test_scan_directory_limits_largest_files_to_20(tmp_path: Path):
    for i in range(25):
        (tmp_path / f"f{i:02d}.bin").write_bytes(b"x" * (i + 1))

    result = storage.scan_directory(tmp_path, threading.Event())
    assert result["filesScanned"] == 25
    assert len(result["largestFiles"]) == 20
    sizes = [f["sizeBytes"] for f in result["largestFiles"]]
    assert sizes == sorted(sizes, reverse=True)
    assert sizes[0] == 25
    assert sizes[-1] == 6


def test_scan_directory_handles_permission_errors_gracefully(tmp_path: Path):
    (tmp_path / "ok.txt").write_bytes(b"hello")
    blocked = tmp_path / "blocked"
    blocked.mkdir()

    real_scandir = os.scandir

    def fake_scandir(path):
        if Path(path) == blocked:
            raise PermissionError("access denied")
        return real_scandir(path)

    with patch("backend.storage.os.scandir", side_effect=fake_scandir):
        result = storage.scan_directory(tmp_path, threading.Event())

    assert result["filesScanned"] == 1
    assert result["totalBytes"] == 5
    assert result["skippedErrors"] >= 1


def test_scan_directory_skips_symlinks_and_reparse_points(tmp_path: Path):
    outside = tmp_path.parent / f"{tmp_path.name}_outside"
    outside.mkdir(exist_ok=True)
    try:
        (outside / "secret.txt").write_bytes(b"s" * 500)
        (tmp_path / "real.txt").write_bytes(b"r" * 10)
        link = tmp_path / "link_out"
        try:
            os.symlink(outside, link, target_is_directory=True)
        except (OSError, NotImplementedError):
            pytest.skip("OS does not allow creating symlinks without privilege")

        result = storage.scan_directory(tmp_path, threading.Event())
        assert result["filesScanned"] == 1
        assert result["totalBytes"] == 10
        assert result["skippedLinks"] >= 1
    finally:
        for child in outside.iterdir():
            child.unlink(missing_ok=True)
        outside.rmdir()


def test_is_link_or_reparse_detects_windows_reparse_point_attribute(tmp_path: Path):
    import stat as stat_mod

    folder = tmp_path / "junction_like"
    folder.mkdir()

    class FakeStat:
        st_file_attributes = getattr(stat_mod, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)

    class FakeEntry:
        def is_symlink(self):
            return False

        def stat(self, follow_symlinks=False):
            assert follow_symlinks is False
            return FakeStat()

    assert storage._is_link_or_reparse(FakeEntry()) is True


def test_scan_directory_honors_cancellation_event(tmp_path: Path):
    for i in range(10):
        (tmp_path / f"item{i}.txt").write_bytes(b"123")

    cancel = threading.Event()
    cancel.set()
    result = storage.scan_directory(tmp_path, cancel)
    assert result["cancelled"] is True
    assert result["filesScanned"] == 0


# --- Path validation & security ---


def test_validate_scan_path_rejects_traversal_null_missing_and_system_dirs(tmp_path: Path):
    with pytest.raises(ValueError):
        storage.validate_scan_path("")
    with pytest.raises(ValueError):
        storage.validate_scan_path("C:\\temp\\..\\Windows")
    with pytest.raises(ValueError):
        storage.validate_scan_path(str(tmp_path) + "\x00bad")
    with pytest.raises(ValueError):
        storage.validate_scan_path(str(tmp_path / "missing"))
    file_path = tmp_path / "not_a_dir.txt"
    file_path.write_text("hi")
    with pytest.raises(ValueError):
        storage.validate_scan_path(str(file_path))

    if os.name == "nt":
        for sys_dir in ("C:\\Windows", "C:\\Program Files", "C:\\ProgramData"):
            if Path(sys_dir).exists():
                with pytest.raises(ValueError):
                    storage.validate_scan_path(sys_dir)
                with pytest.raises(ValueError):
                    storage.validate_scan_path(str(Path(sys_dir) / "System32"))


def test_storage_api_scan_lifecycle_and_validation(tmp_path: Path):
    presets = client.get("/api/storage/presets")
    assert presets.status_code == 200
    for item in presets.json()["presets"]:
        assert set(item.keys()) == {"id", "label"}

    bad = client.post("/api/storage/scans", json={"path": "C:\\Windows"})
    assert bad.status_code == 400
    assert bad.json()["error"]["code"] == "INVALID_PATH"

    (tmp_path / "sample.pdf").write_bytes(b"x" * 128)
    start = client.post("/api/storage/scans", json={"path": str(tmp_path)})
    assert start.status_code == 202
    job_id = start.json()["jobId"]

    final = None
    for _ in range(40):
        poll = client.get(f"/api/storage/scans/{job_id}")
        assert poll.status_code == 200
        body = poll.json()
        if body["status"] in ("completed", "failed", "cancelled"):
            final = body
            break
        time.sleep(0.05)

    assert final is not None
    assert final["status"] == "completed"
    assert final["result"]["totalBytes"] == 128

    missing = client.get("/api/storage/scans/nonexistent-job-id")
    assert missing.status_code == 404
    cancel_missing = client.post("/api/storage/scans/nonexistent-job-id/cancel")
    assert cancel_missing.status_code == 404


# --- Process intelligence ---


def test_assess_process_flags_high_cpu_and_memory_with_explanations():
    normal = monitor.assess_process(
        {"pid": 10, "name": "notepad.exe", "cpuPercent": 1.0, "memoryMb": 25.0, "memoryPercent": 0.2},
        logical_cores=8,
    )
    assert normal["severity"] == "normal"
    assert normal["flags"] == []

    heavy_cpu = monitor.assess_process(
        {"pid": 20, "name": "encoder.exe", "cpuPercent": 120.0, "memoryMb": 200.0, "memoryPercent": 1.2},
        logical_cores=8,
    )
    assert heavy_cpu["severity"] == "high"
    assert "HIGH_CPU" in heavy_cpu["flags"]
    assert heavy_cpu["cpuNormalizedPercent"] == 15.0
    assert heavy_cpu["explanation"]

    heavy_mem = monitor.assess_process(
        {"pid": 30, "name": "browser.exe", "cpuPercent": 5.0, "memoryMb": 2500.0, "memoryPercent": 16.0},
        logical_cores=8,
    )
    assert heavy_mem["severity"] == "high"
    assert "HIGH_MEMORY" in heavy_mem["flags"]


def test_process_intelligence_endpoint_excludes_idle_from_flags():
    fake = {
        "timestamp": "2026-12-21T12:00:00+00:00",
        "sortBy": "cpu",
        "limit": 100,
        "query": None,
        "totalProcesses": 2,
        "matchedProcesses": 2,
        "skippedProcesses": 0,
        "processes": [
            {
                "pid": 0,
                "name": "System Idle Process",
                "status": "running",
                "cpuPercent": 600.0,
                "memoryMb": 0.0,
                "memoryPercent": 0.0,
            },
            {
                "pid": 444,
                "name": "worker.exe",
                "status": "running",
                "cpuPercent": 140.0,
                "memoryMb": 1200.0,
                "memoryPercent": 9.0,
            },
        ],
    }
    with patch("backend.monitor.get_processes", return_value=fake):
        res = client.get("/api/processes/intelligence?sortBy=cpu")

    assert res.status_code == 200
    body = res.json()
    assert len(body["topProcesses"]) <= 10
    assert "thresholds" in body
    flagged_pids = [p["pid"] for p in body["flaggedProcesses"]]
    assert 0 not in flagged_pids
    assert 444 in flagged_pids


# --- SQLite process history ---


def test_history_store_tracks_records_rate_limits_and_clears(tmp_path: Path):
    db_file = tmp_path / "test_syspilot.db"
    store = history.HistoryStore(db_path=db_file, min_write_interval_sec=10.0)

    store.track_process("python.exe")
    assert store.list_tracked() == ["python.exe"]

    sample_procs = [
        {"pid": 100, "name": "python.exe", "cpuPercent": 12.5, "memoryMb": 85.0, "memoryPercent": 0.5, "status": "running"},
        {"pid": 200, "name": "other.exe", "cpuPercent": 1.0, "memoryMb": 10.0, "memoryPercent": 0.1, "status": "running"},
    ]

    assert store.record_samples(sample_procs, now=1000.0) == 1
    # Rate-limited: second write within 10s is skipped.
    assert store.record_samples(sample_procs, now=1005.0) == 0
    # After interval passes, writes succeed again.
    assert store.record_samples(sample_procs, now=1012.0) == 1

    rows = store.get_history(name="python.exe", limit=50)
    assert len(rows) == 2
    assert rows[0]["name"] == "python.exe"
    assert rows[0]["memoryMb"] == 85.0

    deleted = store.clear_history()
    assert deleted == 2
    assert store.get_history(name="python.exe") == []

    store.untrack_process("python.exe")
    assert store.list_tracked() == []


def test_history_api_requires_confirmation_to_clear(tmp_path: Path, monkeypatch):
    store = history.HistoryStore(db_path=tmp_path / "api_hist.db", min_write_interval_sec=0.0)
    monkeypatch.setattr("backend.main.history_store", store)

    bad_track = client.post("/api/processes/history/track", json={"name": ""})
    assert bad_track.status_code == 422

    ok = client.post("/api/processes/history/track", json={"name": "chrome.exe"})
    assert ok.status_code == 200
    assert "chrome.exe" in ok.json()["tracked"]

    refused = client.delete("/api/processes/history")
    assert refused.status_code == 400
    assert refused.json()["error"]["code"] == "CONFIRMATION_REQUIRED"

    cleared = client.delete("/api/processes/history?confirm=true")
    assert cleared.status_code == 200
    assert cleared.json()["cleared"] is True

    removed = client.delete("/api/processes/history/track/chrome.exe")
    assert removed.status_code == 200
    assert "chrome.exe" not in removed.json()["tracked"]
