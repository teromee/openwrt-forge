from __future__ import annotations

import shutil
from pathlib import Path
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import FirmwareBuild
from app.db.session import SessionLocal, get_db
from app.schemas.builds import (
    FirmwareBuildCreate,
    FirmwareBuildRead,
    UciGenerateRequest,
    UciGenerateResponse,
)
from app.schemas.enums import BuildEngine, BuildStatus
from app.schemas.qemu import QemuRunCreate
from app.services.build_orchestrator import BuildOrchestrator, HardConflictError, build_event_hub
from app.services.qemu_orchestrator import QemuOrchestrator, qemu_event_hub
from app.services.uci_generator import UciGeneratorService

router = APIRouter(prefix="/api/v1", tags=["builds"])


def _get_uci_generator() -> UciGeneratorService:
    return UciGeneratorService(
        agent_dir=settings.resolved_agent_dir,
        max_asu_bytes=settings.max_asu_defaults_bytes,
    )


def _get_orchestrator() -> BuildOrchestrator:
    return BuildOrchestrator(
        builds_dir=settings.builds_dir,
        asu_base_url=settings.asu_base_url,
        uci_generator=_get_uci_generator(),
        event_hub=build_event_hub,
    )


@router.post("/builder/generate-uci", response_model=UciGenerateResponse)
def generate_uci(payload: UciGenerateRequest) -> UciGenerateResponse:
    generator = _get_uci_generator()
    try:
        return generator.generate(payload)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc


@router.post("/builds", response_model=FirmwareBuildRead, status_code=status.HTTP_201_CREATED)
def create_build(
    payload: FirmwareBuildCreate,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
) -> FirmwareBuild:
    orchestrator = _get_orchestrator()
    try:
        build = orchestrator.create_build_record(db, payload)
    except HardConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": str(exc), "conflict_report": exc.conflict_report},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_ENTITY, detail=str(exc)) from exc

    if payload.engine == BuildEngine.ASU:
        if payload.run_qemu_preflight:
            qemu_orch = QemuOrchestrator(
                builds_dir=settings.builds_dir,
                qemu_logs_dir=settings.qemu_logs_dir,
                asu_base_url=settings.asu_base_url,
                qemu_runner_url=settings.qemu_runner_url,
                event_hub=qemu_event_hub,
            )
            qemu_run = qemu_orch.create_run_record(db, build.id, QemuRunCreate())
            db.refresh(build)

            async def _build_then_verify(bid: str, qid: str) -> None:
                await orchestrator.execute_asu_build(bid, SessionLocal)
                with SessionLocal() as check_db:
                    refreshed = check_db.get(FirmwareBuild, bid)
                    if refreshed and refreshed.status == BuildStatus.SUCCEEDED.value:
                        await qemu_orch.execute_qemu_run(qid, SessionLocal)

            background_tasks.add_task(_build_then_verify, build.id, qemu_run.id)
        else:
            background_tasks.add_task(orchestrator.execute_asu_build, build.id, SessionLocal)

    return build


@router.get("/builds", response_model=list[FirmwareBuildRead])
def list_builds(db: Annotated[Session, Depends(get_db)], limit: int = 50) -> list[FirmwareBuild]:
    stmt = select(FirmwareBuild).order_by(FirmwareBuild.created_at.desc()).limit(limit)
    return list(db.scalars(stmt).all())


@router.get("/builds/{build_id}", response_model=FirmwareBuildRead)
def get_build(build_id: str, db: Annotated[Session, Depends(get_db)]) -> FirmwareBuild:
    build = db.get(FirmwareBuild, build_id)
    if build is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Firmware build not found")
    return build


@router.delete("/builds/{build_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_build(build_id: str, db: Annotated[Session, Depends(get_db)]) -> None:
    build = db.get(FirmwareBuild, build_id)
    if build is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Firmware build not found")

    # Clean up associated QEMU serial log files
    for qrun in list(build.qemu_runs):
        if qrun.console_log_path:
            log_path = Path(qrun.console_log_path)
            if log_path.is_file():
                log_path.unlink(missing_ok=True)

    # Clean up downloaded firmware artifacts and shadow images on disk
    build_dir = settings.builds_dir / build.id
    if build_dir.is_dir():
        shutil.rmtree(build_dir, ignore_errors=True)

    db.delete(build)
    db.commit()


@router.get("/builds/{build_id}/artifacts/{filename}")
def download_artifact(build_id: str, filename: str) -> FileResponse:
    safe_name = Path(filename).name
    if safe_name != filename or safe_name in ("", ".", ".."):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid artifact filename")

    artifact_path = (settings.builds_dir / build_id / safe_name).resolve()
    expected_parent = (settings.builds_dir / build_id).resolve()
    if artifact_path.parent != expected_parent or not artifact_path.is_file():
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Artifact not found")

    return FileResponse(path=artifact_path, filename=safe_name, media_type="application/octet-stream")


@router.websocket("/ws/builds/{build_id}")
async def ws_build_events(websocket: WebSocket, build_id: str) -> None:
    await websocket.accept()
    queue = build_event_hub.subscribe(build_id)
    try:
        with SessionLocal() as db:
            build = db.get(FirmwareBuild, build_id)
            if build is None:
                await websocket.send_json({"type": "error", "message": "Build not found"})
                return
            report = build.conflict_report_json or {}
            await websocket.send_json(
                {
                    "type": "snapshot",
                    "build_id": build.id,
                    "status": build.status,
                    "stage": report.get("current_stage", build.status),
                    "progress_pct": report.get("progress_pct", 100 if build.status in ("succeeded", "failed") else 5),
                    "logs": report.get("build_logs", []),
                    "artifacts": build.artifacts_json,
                }
            )
            if build.status in (BuildStatus.SUCCEEDED.value, BuildStatus.FAILED.value):
                return

        while True:
            event = await queue.get()
            await websocket.send_json(event)
            if event.get("status") in (BuildStatus.SUCCEEDED.value, BuildStatus.FAILED.value):
                break
    except WebSocketDisconnect:
        pass
    finally:
        build_event_hub.unsubscribe(build_id, queue)
