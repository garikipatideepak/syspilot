"""Read-only storage diagnostics and cancellable scan manager for SysPilot Phase 2."""

from __future__ import annotations

import heapq
import os
import stat
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

CATEGORIES: dict[str, set[str]] = {
    "documents": {
        ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx",
        ".txt", ".md", ".csv", ".rtf", ".odt", ".json", ".xml",
    },
    "videos": {".mp4", ".mkv", ".avi", ".mov", ".wmv", ".flv", ".webm", ".m4v"},
    "images": {
        ".jpg", ".jpeg", ".png", ".gif", ".bmp", ".webp",
        ".svg", ".ico", ".tiff", ".tif", ".heic",
    },
    "archives": {".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".iso"},
    "applications": {
        ".exe", ".msi", ".msix", ".dll", ".bat", ".cmd", ".ps1",
        ".apk", ".dmg", ".appx",
    },
}

_TEMP_EXTENSIONS = {".tmp", ".temp", ".bak", ".old", ".cache", ".dmp", ".log"}
_TEMP_DIR_NAMES = {"temp", "tmp", "cache", "__pycache__"}
_MAX_TOP_FILES = 20
_MAX_TOP_FOLDERS = 15
_MAX_TOP_TEMP = 20
_MAX_SAVED_JOBS = 5


def _protected_windows_roots() -> list[Path]:
    if os.name != "nt":
        return []
    sys_drive = os.environ.get("SystemDrive", "C:")
    raw = [
        os.environ.get("SystemRoot", f"{sys_drive}\\Windows"),
        os.environ.get("ProgramFiles", f"{sys_drive}\\Program Files"),
        os.environ.get("ProgramFiles(x86)", f"{sys_drive}\\Program Files (x86)"),
        os.environ.get("ProgramData", f"{sys_drive}\\ProgramData"),
        f"{sys_drive}\\System Volume Information",
        f"{sys_drive}\\$Recycle.Bin",
        f"{sys_drive}\\Recovery",
    ]
    roots: list[Path] = []
    for item in raw:
        try:
            roots.append(Path(item).resolve())
        except OSError:
            continue
    return roots


_PROTECTED_ROOTS = _protected_windows_roots()


def _is_protected_path(resolved: Path) -> bool:
    for protected in _PROTECTED_ROOTS:
        try:
            resolved.relative_to(protected)
            return True
        except ValueError:
            continue
    return False


def _is_link_or_reparse(entry: os.DirEntry[str]) -> bool:
    try:
        if entry.is_symlink():
            return True
        st = entry.stat(follow_symlinks=False)
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        return bool(getattr(st, "st_file_attributes", 0) & reparse_flag)
    except OSError:
        return True


def categorize_extension(ext: str) -> str:
    lower = ext.lower()
    for category, extensions in CATEGORIES.items():
        if lower in extensions:
            return category
    return "others"


def _preset_map() -> dict[str, tuple[str, Path]]:
    home = Path.home()
    candidates = [
        ("downloads", "Downloads", home / "Downloads"),
        ("documents", "Documents", home / "Documents"),
        ("desktop", "Desktop", home / "Desktop"),
        ("pictures", "Pictures", home / "Pictures"),
        ("videos", "Videos", home / "Videos"),
        ("temp", "User Temp", Path(tempfile.gettempdir())),
    ]
    result: dict[str, tuple[str, Path]] = {}
    for preset_id, label, path in candidates:
        try:
            if path.is_dir() and not _is_protected_path(path.resolve()):
                result[preset_id] = (label, path.resolve())
        except OSError:
            continue
    return result


def list_presets() -> list[dict[str, str]]:
    """Return safe preset directories without exposing usernames or full user paths."""
    return [{"id": pid, "label": label} for pid, (label, _path) in _preset_map().items()]


def resolve_preset(preset_id: str) -> tuple[str, Path]:
    presets = _preset_map()
    if preset_id not in presets:
        raise ValueError("Unknown or unavailable preset folder.")
    return presets[preset_id]


def validate_scan_path(raw_path: str) -> Path:
    """Validate a user-supplied directory path before starting a read-only scan."""
    if not isinstance(raw_path, str):
        raise ValueError("Directory path must be text.")
    cleaned = raw_path.strip()
    if not cleaned:
        raise ValueError("Directory path is required.")
    if "\x00" in cleaned:
        raise ValueError("Directory path contains invalid characters.")

    # Reject explicit parent traversal segments before resolution.
    if ".." in Path(cleaned).parts:
        raise ValueError("Path traversal segments ('..') are not allowed.")

    try:
        resolved = Path(cleaned).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("Directory does not exist or is inaccessible.") from exc

    if not resolved.is_dir():
        raise ValueError("Selected path is not a directory.")

    if _is_protected_path(resolved):
        raise ValueError("Protected Windows system directories are excluded by default.")

    return resolved


def sanitize_target_label(path: Path) -> str:
    """Return a display label without exposing full home/username paths."""
    name = path.name.strip()
    return name if name else str(path.anchor or path)


def _temp_reason(name: str, rel_parts: tuple[str, ...]) -> str | None:
    ext = Path(name).suffix.lower()
    if ext in _TEMP_EXTENSIONS:
        return f"Temporary/log extension ({ext})"
    for part in rel_parts[:-1]:
        if part.lower() in _TEMP_DIR_NAMES:
            return f"Inside '{part}' folder"
    return None


def _finalize_result(
    total_bytes: int,
    files_scanned: int,
    folders_scanned: int,
    skipped_errors: int,
    skipped_links: int,
    cat_stats: dict[str, list[int]],
    folder_totals: dict[str, list[int]],
    largest_heap: list[tuple[int, int, str, str, str]],
    temp_heap: list[tuple[int, int, str, str]],
    temp_count: int,
    temp_bytes: int,
    cancelled: bool,
    elapsed_ms: int,
) -> dict[str, Any]:
    def pct(size: int) -> float:
        return round((size / total_bytes) * 100.0, 1) if total_bytes > 0 else 0.0

    categories = [
        {
            "category": cat,
            "count": counts[0],
            "sizeBytes": counts[1],
            "percent": pct(counts[1]),
        }
        for cat, counts in sorted(cat_stats.items(), key=lambda kv: kv[1][1], reverse=True)
    ]

    largest_files = [
        {
            "sizeBytes": size,
            "relativePath": rel_path,
            "name": name,
            "category": category,
            "percent": pct(size),
        }
        for size, _seq, rel_path, name, category in sorted(largest_heap, reverse=True)
    ]

    largest_folders = [
        {
            "relativePath": rel_path,
            "sizeBytes": totals[0],
            "fileCount": totals[1],
            "percent": pct(totals[0]),
        }
        for rel_path, totals in sorted(
            folder_totals.items(), key=lambda kv: kv[1][0], reverse=True
        )[:_MAX_TOP_FOLDERS]
    ]

    temp_files = [
        {
            "sizeBytes": size,
            "relativePath": rel_path,
            "reason": reason,
        }
        for size, _seq, rel_path, reason in sorted(temp_heap, reverse=True)
    ]

    return {
        "cancelled": cancelled,
        "elapsedMs": elapsed_ms,
        "filesScanned": files_scanned,
        "foldersScanned": folders_scanned,
        "totalBytes": total_bytes,
        "skippedErrors": skipped_errors,
        "skippedLinks": skipped_links,
        "categories": categories,
        "largestFolders": largest_folders,
        "largestFiles": largest_files,
        "tempFilesCount": temp_count,
        "tempFilesBytes": temp_bytes,
        "tempFiles": temp_files,
    }


def _push_bounded(heap: list[tuple], item: tuple, max_size: int) -> None:
    if len(heap) < max_size:
        heapq.heappush(heap, item)
    elif item[0] > heap[0][0]:
        heapq.heapreplace(heap, item)


def scan_directory(
    root: Path,
    cancel_event: threading.Event,
    progress_cb: Any = None,
) -> dict[str, Any]:
    """Iteratively scan a directory read-only without following symlinks or junctions."""
    started = time.perf_counter()
    cat_stats: dict[str, list[int]] = {
        name: [0, 0] for name in (*CATEGORIES.keys(), "others")
    }
    folder_totals: dict[str, list[int]] = {}
    largest_heap: list[tuple[int, int, str, str, str]] = []
    temp_heap: list[tuple[int, int, str, str]] = []

    files_scanned = 0
    folders_scanned = 0
    total_bytes = 0
    skipped_errors = 0
    skipped_links = 0
    temp_count = 0
    temp_bytes = 0
    seq = 0
    cancelled = False

    stack: list[tuple[Path, tuple[str, ...]]] = [(root, ())]

    while stack:
        if cancel_event.is_set():
            cancelled = True
            break

        current_dir, rel_parts = stack.pop()
        try:
            with os.scandir(current_dir) as it:
                for entry in it:
                    if cancel_event.is_set():
                        cancelled = True
                        break

                    if _is_link_or_reparse(entry):
                        skipped_links += 1
                        continue

                    try:
                        if entry.is_dir(follow_symlinks=False):
                            child_path = Path(entry.path)
                            if _is_protected_path(child_path):
                                skipped_errors += 1
                                continue
                            folders_scanned += 1
                            stack.append((child_path, (*rel_parts, entry.name)))
                            continue

                        if not entry.is_file(follow_symlinks=False):
                            continue

                        st = entry.stat(follow_symlinks=False)
                        size = int(st.st_size)
                    except OSError:
                        skipped_errors += 1
                        continue

                    files_scanned += 1
                    total_bytes += size
                    seq += 1

                    file_parts = (*rel_parts, entry.name)
                    rel_path = "/".join(file_parts)
                    category = categorize_extension(Path(entry.name).suffix)
                    cat_stats[category][0] += 1
                    cat_stats[category][1] += size

                    # Attribute file size to every ancestor folder under scan root.
                    for depth in range(1, len(rel_parts) + 1):
                        key = "/".join(rel_parts[:depth])
                        entry_tot = folder_totals.setdefault(key, [0, 0])
                        entry_tot[0] += size
                        entry_tot[1] += 1

                    _push_bounded(
                        largest_heap,
                        (size, seq, rel_path, entry.name, category),
                        _MAX_TOP_FILES,
                    )

                    reason = _temp_reason(entry.name, file_parts)
                    if reason:
                        temp_count += 1
                        temp_bytes += size
                        _push_bounded(temp_heap, (size, seq, rel_path, reason), _MAX_TOP_TEMP)

                    if progress_cb and files_scanned % 250 == 0:
                        progress_cb(
                            files_scanned,
                            folders_scanned,
                            total_bytes,
                            skipped_errors,
                            skipped_links,
                        )
        except OSError:
            skipped_errors += 1

    elapsed_ms = int((time.perf_counter() - started) * 1000)
    return _finalize_result(
        total_bytes=total_bytes,
        files_scanned=files_scanned,
        folders_scanned=folders_scanned,
        skipped_errors=skipped_errors,
        skipped_links=skipped_links,
        cat_stats=cat_stats,
        folder_totals=folder_totals,
        largest_heap=largest_heap,
        temp_heap=temp_heap,
        temp_count=temp_count,
        temp_bytes=temp_bytes,
        cancelled=cancelled,
        elapsed_ms=elapsed_ms,
    )


@dataclass
class ScanJob:
    job_id: str
    target_label: str
    status: str = "running"
    files_scanned: int = 0
    folders_scanned: int = 0
    total_bytes: int = 0
    skipped_errors: int = 0
    skipped_links: int = 0
    started_at: float = field(default_factory=time.perf_counter)
    elapsed_ms: int = 0
    error: str | None = None
    result: dict[str, Any] | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)

    def to_dict(self) -> dict[str, Any]:
        elapsed = self.elapsed_ms if self.status != "running" else int((time.perf_counter() - self.started_at) * 1000)
        return {
            "jobId": self.job_id,
            "targetLabel": self.target_label,
            "status": self.status,
            "filesScanned": self.files_scanned,
            "foldersScanned": self.folders_scanned,
            "totalBytes": self.total_bytes,
            "skippedErrors": self.skipped_errors,
            "skippedLinks": self.skipped_links,
            "elapsedMs": elapsed,
            "error": self.error,
            "result": self.result,
        }


class ScanManager:
    """In-memory background scan coordinator (max one active scan at a time)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._jobs: dict[str, ScanJob] = {}
        self._order: list[str] = []

    def start(self, root: Path, target_label: str | None = None) -> dict[str, Any]:
        with self._lock:
            for existing in self._jobs.values():
                if existing.status == "running":
                    raise RuntimeError("A storage scan is already running. Cancel it first.")

            job_id = uuid.uuid4().hex[:16]
            label = target_label or sanitize_target_label(root)
            job = ScanJob(job_id=job_id, target_label=label)
            self._jobs[job_id] = job
            self._order.append(job_id)
            while len(self._order) > _MAX_SAVED_JOBS:
                old_id = self._order.pop(0)
                if old_id in self._jobs and self._jobs[old_id].status != "running":
                    del self._jobs[old_id]

        thread = threading.Thread(
            target=self._run_job,
            args=(job, root),
            daemon=True,
            name=f"syspilot-scan-{job_id}",
        )
        thread.start()
        return job.to_dict()

    def _run_job(self, job: ScanJob, root: Path) -> None:
        def on_progress(files: int, folders: int, total: int, errs: int, links: int) -> None:
            with self._lock:
                job.files_scanned = files
                job.folders_scanned = folders
                job.total_bytes = total
                job.skipped_errors = errs
                job.skipped_links = links

        try:
            result = scan_directory(root, job.cancel_event, progress_cb=on_progress)
            with self._lock:
                job.files_scanned = result["filesScanned"]
                job.folders_scanned = result["foldersScanned"]
                job.total_bytes = result["totalBytes"]
                job.skipped_errors = result["skippedErrors"]
                job.skipped_links = result["skippedLinks"]
                job.elapsed_ms = result["elapsedMs"]
                job.result = result
                job.status = "cancelled" if result["cancelled"] else "completed"
        except Exception:
            with self._lock:
                job.elapsed_ms = int((time.perf_counter() - job.started_at) * 1000)
                job.status = "failed"
                job.error = "Storage scan failed unexpectedly."

    def get(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return job.to_dict() if job else None

    def cancel(self, job_id: str) -> dict[str, Any] | None:
        with self._lock:
            job = self._jobs.get(job_id)
            if not job:
                return None
            if job.status == "running":
                job.cancel_event.set()
            return job.to_dict()
