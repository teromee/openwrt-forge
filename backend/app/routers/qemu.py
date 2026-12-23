from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any
from uuid import uuid4

import httpx
from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import FirmwareBuild, QemuRun
from app.db.session import SessionLocal, get_db
from app.schemas.enums import BuildEngine, QemuRunStatus
from app.schemas.qemu import QemuRunCreate, QemuRunRead
from app.security import require_operator_auth, verify_ws_operator_auth
from app.services.app_settings import AppSettingsService
from app.services.qemu_orchestrator import QemuOrchestrator, qemu_event_hub

router = APIRouter(prefix="/api/v1", tags=["qemu"])

_preview_prep_state: dict[str, Any] = {
    "active": False,
    "status": "stopped",
    "build_id": None,
    "qemu_arch": "x86_64",
    "request_id": None,
    "error": None,
}

_TERMINAL_STATES = {
    QemuRunStatus.PASSED.value,
    QemuRunStatus.FAILED.value,
    QemuRunStatus.TIMED_OUT.value,
    QemuRunStatus.STOPPED.value,
}


def get_qemu_orchestrator() -> QemuOrchestrator:
    runtime, _ = AppSettingsService(settings).load()
    return QemuOrchestrator(
        builds_dir=settings.builds_dir,
        qemu_logs_dir=settings.qemu_logs_dir,
        asu_base_url=runtime.asu_urls[0],
        qemu_runner_url=settings.qemu_runner_url,
        event_hub=qemu_event_hub,
        asu_fallback_urls=runtime.asu_urls[1:],
        source_priority=runtime.source_priority,
        http_timeout_sec=max(runtime.http_timeout_seconds, 60.0),
    )


@router.post(
    "/builds/{build_id}/qemu-verify",
    response_model=QemuRunRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_operator_auth)],
)
def start_qemu_verification(
    build_id: str,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    payload: QemuRunCreate | None = None,
) -> QemuRun:
    orchestrator = get_qemu_orchestrator()
    req = payload or QemuRunCreate()
    build = db.get(FirmwareBuild, build_id)
    if build is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"Firmware build '{build_id}' not found.")
    qemu_target = "armsr/armv8" if req.qemu_arch == "aarch64" else "x86/64"
    if (
        build.engine == BuildEngine.LOCAL_IMAGEBUILDER.value
        and orchestrator.find_cached_shadow_image(build, qemu_target, req.qemu_arch) is None
    ):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Local ImageBuilder build has no cached local image; remote ASU fallback is blocked.",
        )

    try:
        run = orchestrator.create_run_record(db, build_id, req)
    except LookupError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    background_tasks.add_task(orchestrator.execute_qemu_run, run.id, SessionLocal)
    return run


@router.get(
    "/qemu/runs",
    response_model=list[QemuRunRead],
    dependencies=[Depends(require_operator_auth)],
)
def list_qemu_runs(
    db: Annotated[Session, Depends(get_db)],
    build_id: str | None = None,
    limit: int = 50,
) -> list[QemuRun]:
    stmt = select(QemuRun).order_by(QemuRun.started_at.desc()).limit(limit)
    if build_id:
        stmt = stmt.where(QemuRun.build_id == build_id)
    return list(db.scalars(stmt).all())


@router.get(
    "/qemu/runs/{run_id}",
    response_model=QemuRunRead,
    dependencies=[Depends(require_operator_auth)],
)
def get_qemu_run(
    run_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> QemuRun:
    run = db.get(QemuRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="QEMU run not found")
    return run


@router.get(
    "/qemu/runs/{run_id}/console",
    dependencies=[Depends(require_operator_auth)],
)
def get_qemu_console(
    run_id: str,
    db: Annotated[Session, Depends(get_db)],
) -> dict:
    run = db.get(QemuRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="QEMU run not found")

    console_text = ""
    if run.console_log_path:
        path = Path(run.console_log_path)
        if path.is_file():
            console_text = path.read_text(encoding="utf-8", errors="replace")

    return {"run_id": run.id, "status": run.status, "console": console_text}


@router.post(
    "/qemu/runs/{run_id}/stop",
    response_model=QemuRunRead,
    dependencies=[Depends(require_operator_auth)],
)
async def stop_qemu_run(
    run_id: str,
    db: Annotated[Session, Depends(get_db)],
    stop_preview: bool = True,
) -> QemuRun:
    run = db.get(QemuRun, run_id)
    if run is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="QEMU run not found")

    if stop_preview:
        _preview_prep_state.update(
            {
                "active": False,
                "status": "stopped",
                "build_id": None,
                "request_id": None,
                "error": None,
            }
        )

    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.post(f"{settings.qemu_runner_url.rstrip('/')}/runs/{run_id}/stop")
            if stop_preview:
                await client.post(f"{settings.qemu_runner_url.rstrip('/')}/preview/stop")
    except httpx.HTTPError:
        pass

    if run.status not in _TERMINAL_STATES:
        run.status = QemuRunStatus.STOPPED.value
        run.finished_at = datetime.now(UTC)
        db.commit()
        db.refresh(run)
        await qemu_event_hub.publish(
            run.id,
            {
                "type": "completed",
                "status": QemuRunStatus.STOPPED.value,
                "message": "QEMU verification stopped by user.",
            },
        )
    return run


@router.post(
    "/builds/{build_id}/qemu-preview/start",
    dependencies=[Depends(require_operator_auth)],
)
def start_qemu_preview(
    build_id: str,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
    qemu_arch: str = "x86_64",
) -> dict[str, Any]:
    build = db.get(FirmwareBuild, build_id)
    if build is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Firmware build not found")

    arch = "aarch64" if qemu_arch == "aarch64" else "x86_64"
    qemu_target = "armsr/armv8" if arch == "aarch64" else "x86/64"
    orchestrator = get_qemu_orchestrator()
    if (
        build.engine == BuildEngine.LOCAL_IMAGEBUILDER.value
        and orchestrator.find_cached_shadow_image(build, qemu_target, arch) is None
    ):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Local ImageBuilder build has no cached local image; remote ASU fallback is blocked.",
        )

    req_id = uuid4().hex
    _preview_prep_state.update(
        {
            "active": True,
            "status": "preparing",
            "build_id": build.id,
            "qemu_arch": arch,
            "request_id": req_id,
            "error": None,
        }
    )
    background_tasks.add_task(
        orchestrator.prepare_and_start_preview,
        build.id,
        arch,
        SessionLocal,
        _preview_prep_state,
        request_id=req_id,
    )
    return {
        "running": True,
        "status": "preparing",
        "stage": "preparing",
        "progress_pct": 8,
        "build_id": build.id,
        "qemu_arch": arch,
        "webui_url": settings.qemu_webui_url,
        "boot_duration_sec": None,
        "error": None,
        "log_tail": "Preparing shadow image and starting emulated OpenWrt Web UI...",
    }


@router.get(
    "/qemu/preview/status",
    dependencies=[Depends(require_operator_auth)],
)
async def get_qemu_preview_status() -> dict[str, Any]:
    if _preview_prep_state.get("active"):
        st = str(_preview_prep_state.get("status", "preparing"))
        return {
            "running": st != "error",
            "status": st,
            "stage": st,
            "progress_pct": 20 if st == "building_test_image" else 10,
            "build_id": _preview_prep_state.get("build_id"),
            "qemu_arch": _preview_prep_state.get("qemu_arch", "x86_64"),
            "webui_url": settings.qemu_webui_url,
            "boot_duration_sec": None,
            "error": _preview_prep_state.get("error"),
            "log_tail": "Building or staging shadow OpenWrt disk image...",
        }
    try:
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(f"{settings.qemu_runner_url.rstrip('/')}/preview/status")
            resp.raise_for_status()
            data = resp.json()
            data["webui_url"] = settings.qemu_webui_url
            return data
    except httpx.HTTPError as exc:
        return {
            "running": False,
            "status": "offline",
            "build_id": None,
            "qemu_arch": "x86_64",
            "webui_url": settings.qemu_webui_url,
            "boot_duration_sec": None,
            "error": f"qemu-runner unreachable: {exc}",
            "log_tail": "",
        }


@router.post(
    "/qemu/preview/stop",
    dependencies=[Depends(require_operator_auth)],
)
async def stop_qemu_preview() -> dict[str, Any]:
    _preview_prep_state.update(
        {
            "active": False,
            "status": "stopped",
            "build_id": None,
            "request_id": None,
            "error": None,
        }
    )
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(f"{settings.qemu_runner_url.rstrip('/')}/preview/stop")
            resp.raise_for_status()
            data = resp.json()
            data["webui_url"] = settings.qemu_webui_url
            return data
    except httpx.HTTPError as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Failed to stop QEMU preview: {exc}",
        ) from exc


@router.websocket("/ws/qemu/{run_id}")
async def ws_qemu_console(websocket: WebSocket, run_id: str) -> None:
    if not await verify_ws_operator_auth(websocket):
        return
    await websocket.accept()
    queue = qemu_event_hub.subscribe(run_id)
    try:
        with SessionLocal() as db:
            run = db.get(QemuRun, run_id)
            if run is None:
                await websocket.send_json({"type": "error", "message": "QEMU run not found"})
                return
            existing_log = ""
            if run.console_log_path and Path(run.console_log_path).is_file():
                existing_log = Path(run.console_log_path).read_text(encoding="utf-8", errors="replace")

            await websocket.send_json(
                {
                    "type": "snapshot",
                    "run_id": run.id,
                    "status": run.status,
                    "boot_duration_sec": run.boot_duration_sec,
                    "checks": run.checks_json,
                    "console": existing_log,
                }
            )
            if run.status in _TERMINAL_STATES:
                return

        while True:
            event = await queue.get()
            await websocket.send_json(event)
            if event.get("type") == "completed" or event.get("status") in _TERMINAL_STATES:
                break
    except WebSocketDisconnect:
        pass
    finally:
        qemu_event_hub.unsubscribe(run_id, queue)
