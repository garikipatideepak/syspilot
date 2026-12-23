"""FastAPI application for SysPilot Phase 1 (strictly read-only diagnostics)."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

import uvicorn
from fastapi import FastAPI, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

from backend import assistant, history, monitor, network, performance, storage, system_health

APP_VERSION = "0.6.0"
FRONTEND_DIR = Path(__file__).resolve().parent.parent / "frontend"

scan_manager = storage.ScanManager()
history_store = history.HistoryStore()
perf_collector = performance.PerformanceCollector()

logger = logging.getLogger("syspilot")

app = FastAPI(title="SysPilot", version=APP_VERSION)


class ScanRequest(BaseModel):
    presetId: str | None = Field(default=None, max_length=32)
    path: str | None = Field(default=None, max_length=512)


class TrackProcessRequest(BaseModel):
    name: str = Field(min_length=1, max_length=128)


class NetworkDiagnosticRequest(BaseModel):
    target: str = Field(default=network.DEFAULT_PING_TARGET, min_length=1, max_length=253)
    dnsDomain: str = Field(default=network.DEFAULT_DNS_DOMAIN, min_length=1, max_length=253)
    count: int = Field(default=4, ge=1, le=5)


class AssistantQuestionRequest(BaseModel):
    question: str = Field(min_length=1, max_length=400)
    refresh: bool = Field(default=False)

_STATUS_CODES = {
    400: "BAD_REQUEST",
    404: "NOT_FOUND",
    405: "METHOD_NOT_ALLOWED",
    422: "VALIDATION_ERROR",
}


def _error_response(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(
        status_code=status_code,
        content={"error": {"code": code, "message": message}},
    )


@app.middleware("http")
async def add_security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self'; script-src 'self'; "
        "img-src 'self' data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
    )
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "no-referrer"
    if request.url.path.startswith("/api/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(RequestValidationError)
async def validation_error_handler(_request: Request, _exc: RequestValidationError):
    return _error_response(422, "VALIDATION_ERROR", "Invalid request parameters.")


@app.exception_handler(StarletteHTTPException)
async def http_error_handler(_request: Request, exc: StarletteHTTPException):
    code = _STATUS_CODES.get(exc.status_code, "HTTP_ERROR")
    detail = exc.detail if isinstance(exc.detail, str) else "Request failed."
    return _error_response(exc.status_code, code, detail)


@app.exception_handler(Exception)
async def unhandled_error_handler(_request: Request, exc: Exception):
    logger.exception("Unhandled error: %s", exc)
    return _error_response(500, "INTERNAL_ERROR", "An internal error occurred.")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "version": APP_VERSION, "mode": "read-only"}


@app.get("/api/system/snapshot")
def system_snapshot() -> dict:
    return monitor.get_snapshot()


@app.get("/api/system/processes")
def system_processes(
    sortBy: Literal["memory", "cpu", "name"] = Query(default="memory"),
    limit: int = Query(default=25, ge=1, le=100),
    q: str | None = Query(default=None, max_length=64),
) -> dict:
    data = monitor.get_processes(sort_by=sortBy, limit=limit, query=q)
    # opportunistically record tracked process samples (rate-limited inside HistoryStore)
    if not q:
        try:
            history_store.record_samples(data["processes"])
        except Exception:
            logger.exception("Failed to record process history sample.")
    return data


@app.get("/api/processes/intelligence")
def process_intelligence(
    sortBy: Literal["memory", "cpu"] = Query(default="memory"),
) -> dict:
    data = monitor.get_process_intelligence(sort_by=sortBy)
    try:
        history_store.record_samples(data["topProcesses"])
    except Exception:
        logger.exception("Failed to record intelligence history sample.")
    return data


@app.get("/api/processes/history")
def get_process_history(
    name: str | None = Query(default=None, max_length=128),
    pid: int | None = Query(default=None, ge=0),
    limit: int = Query(default=120, ge=1, le=500),
) -> dict:
    return {
        "tracked": history_store.list_tracked(),
        "samples": history_store.get_history(name=name, pid=pid, limit=limit),
    }


@app.post("/api/processes/history/track")
def track_process(body: TrackProcessRequest) -> dict:
    try:
        tracked = history_store.track_process(body.name)
    except ValueError as exc:
        return _error_response(422, "VALIDATION_ERROR", str(exc))
    return {"tracked": tracked}


@app.delete("/api/processes/history/track/{name}")
def untrack_process(name: str) -> dict:
    try:
        tracked = history_store.untrack_process(name)
    except ValueError as exc:
        return _error_response(422, "VALIDATION_ERROR", str(exc))
    return {"tracked": tracked}


@app.post("/api/processes/history/sample")
def record_history_now() -> dict:
    snapshot = monitor.get_processes(sort_by="memory", limit=500)
    inserted = history_store.record_samples(snapshot["processes"])
    return {"inserted": inserted, "tracked": history_store.list_tracked()}


@app.delete("/api/processes/history")
def clear_process_history(confirm: bool = Query(default=False)) -> dict:
    if not confirm:
        return _error_response(
            400,
            "CONFIRMATION_REQUIRED",
            "Pass confirm=true to clear stored process history.",
        )
    deleted = history_store.clear_history()
    return {"cleared": True, "deletedSamples": deleted}


@app.get("/api/storage/presets")
def storage_presets() -> dict:
    return {"presets": storage.list_presets()}


@app.post("/api/storage/scans", status_code=202)
def start_storage_scan(body: ScanRequest):
    if bool(body.presetId) == bool(body.path):
        return _error_response(
            400,
            "INVALID_PATH",
            "Provide either a presetId or a custom directory path.",
        )

    try:
        if body.presetId:
            label, target = storage.resolve_preset(body.presetId)
        else:
            target = storage.validate_scan_path(body.path or "")
            label = storage.sanitize_target_label(target)
    except ValueError as exc:
        return _error_response(400, "INVALID_PATH", str(exc))

    try:
        return scan_manager.start(target, target_label=label)
    except RuntimeError as exc:
        return _error_response(409, "SCAN_IN_PROGRESS", str(exc))


@app.get("/api/storage/scans/{job_id}")
def get_storage_scan(job_id: str):
    job = scan_manager.get(job_id)
    if job is None:
        return _error_response(404, "NOT_FOUND", "Scan job not found.")
    return job


@app.post("/api/storage/scans/{job_id}/cancel")
def cancel_storage_scan(job_id: str):
    job = scan_manager.cancel(job_id)
    if job is None:
        return _error_response(404, "NOT_FOUND", "Scan job not found.")
    return job


@app.get("/api/network/overview")
def network_overview() -> dict:
    return network.get_network_overview()


@app.post("/api/network/diagnostics")
def network_diagnostics(body: NetworkDiagnosticRequest):
    try:
        clean_target = network.validate_host(body.target)
        clean_domain = network.validate_host(body.dnsDomain)
    except ValueError as exc:
        return _error_response(400, "INVALID_TARGET", str(exc))

    result = network.run_diagnostics(
        target=clean_target,
        dns_domain=clean_domain,
        count=body.count,
    )
    try:
        history_store.record_network_sample(result)
    except Exception:
        logger.exception("Failed to record network history sample.")
    return result


@app.get("/api/network/history")
def get_network_history(limit: int = Query(default=60, ge=1, le=500)) -> dict:
    return {"samples": history_store.get_network_history(limit=limit)}


@app.delete("/api/network/history")
def clear_network_history(confirm: bool = Query(default=False)):
    if not confirm:
        return _error_response(
            400,
            "CONFIRMATION_REQUIRED",
            "Pass confirm=true to clear stored network history.",
        )
    deleted = history_store.clear_network_history()
    return {"cleared": True, "deletedSamples": deleted}


@app.get("/api/startup/entries")
def startup_entries() -> dict:
    return system_health.get_startup_entries()


@app.get("/api/services")
def windows_services(
    status: Literal["all", "running", "stopped", "disabled", "attention"] = Query(default="all"),
    q: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=150, ge=1, le=500),
) -> dict:
    return system_health.get_services_overview(status_filter=status, query=q, limit=limit)


@app.get("/api/health/boot")
def boot_health() -> dict:
    return system_health.get_boot_health()


@app.get("/api/health/summary")
def health_summary() -> dict:
    return system_health.get_health_summary()


@app.get("/api/performance/snapshot")
def performance_snapshot() -> dict:
    data = perf_collector.collect()
    try:
        history_store.record_performance_sample(data)
    except Exception:
        logger.exception("Failed to record performance history sample.")
    return data


@app.get("/api/performance/history")
def get_performance_history(limit: int = Query(default=120, ge=1, le=500)) -> dict:
    return {"samples": history_store.get_performance_history(limit=limit)}


@app.delete("/api/performance/history")
def clear_performance_history(confirm: bool = Query(default=False)):
    if not confirm:
        return _error_response(
            400,
            "CONFIRMATION_REQUIRED",
            "Pass confirm=true to clear stored performance history.",
        )
    deleted = history_store.clear_performance_history()
    return {"cleared": True, "deletedSamples": deleted}


@app.get("/api/assistant/questions")
def assistant_questions() -> dict:
    return {
        "mode": "local-deterministic",
        "cloudCalls": False,
        "questions": assistant.SUGGESTED_QUESTIONS,
    }


@app.post("/api/assistant/diagnose")
def assistant_diagnose(body: AssistantQuestionRequest):
    cleaned = body.question.strip()
    if not cleaned or any(ord(ch) < 32 and ch not in ("\t",) for ch in cleaned):
        return _error_response(422, "VALIDATION_ERROR", "Please enter a valid diagnostic question.")
    ctx = assistant.gather_context(perf_collector, history_store, refresh=body.refresh)
    return assistant.diagnose(cleaned, ctx)


@app.get("/api/reports/health")
def download_health_report(format: Literal["json", "md"] = Query(default="md")):
    ctx = assistant.gather_context(perf_collector, history_store, refresh=True)
    report = assistant.build_health_report(ctx, fmt=format)
    if format == "json":
        return JSONResponse(
            content=report,
            headers={"Content-Disposition": 'attachment; filename="syspilot-health-report.json"'},
        )
    return PlainTextResponse(
        content=report,
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="syspilot-health-report.md"'},
    )


@app.get("/api/system/hardware")
def system_hardware() -> dict:
    return monitor.get_hardware()


@app.get("/api/system/battery")
def system_battery() -> dict:
    return monitor.get_battery()


if FRONTEND_DIR.is_dir():
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index():
    return FileResponse(str(FRONTEND_DIR / "index.html"))


if __name__ == "__main__":
    # Bind strictly to loopback so local system metrics stay on this machine.
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)
