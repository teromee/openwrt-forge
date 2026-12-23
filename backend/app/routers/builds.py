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
from app.security import (
    require_operator_auth,
    require_operator_auth_or_query,
    verify_ws_operator_auth,
)
from app.services.app_settings import AppSettingsService
from app.services.asu_client import AsuMetadataService, _validate_path_segment, parse_full_target
from app.services.build_orchestrator import (
    BuildOrchestrator,
    HardConflictError,
    UnsupportedEngineError,
    build_event_hub,
)
from app.services.qemu_orchestrator import QemuOrchestrator, qemu_event_hub
from app.services.uci_generator import UciGeneratorService

router = APIRouter(prefix="/api/v1", tags=["builds"])


def _serialize_build(build: FirmwareBuild) -> FirmwareBuildRead:
    raw_uci = build.uci_defaults_script
    return FirmwareBuildRead(
        id=build.id,
        target=build.target,
        profile=build.profile,
        openwrt_version=build.openwrt_version,
        role=build.role,
        builder_mode=build.builder_mode,
        engine=build.engine,
        requested_packages_json=list(build.requested_packages_json or []),
        resolved_packages_json=list(build.resolved_packages_json or []),
        conflict_report_json=dict(build.conflict_report_json or {}),
        has_uci_defaults=bool(raw_uci),
        uci_defaults_size_bytes=len(raw_uci.encode("utf-8")) if raw_uci else None,
        asu_request_hash=build.asu_request_hash,
        status=build.status,
        artifacts_json=list(build.artifacts_json or []),
        qemu_run_id=build.qemu_run_id,
        created_at=build.created_at,
    )


def _get_uci_generator() -> UciGeneratorService:
    return UciGeneratorService(
        agent_dir=settings.resolved_agent_dir,
        max_asu_bytes=settings.max_asu_defaults_bytes,
    )


def _get_asu_service() -> AsuMetadataService:
    app_svc = AppSettingsService(settings)
    runtime, _ = app_svc.load()
    mirror_dir, _toh_db_path = app_svc.resolve_paths(runtime)
    return AsuMetadataService(
        cache_dir=settings.asu_cache_dir,
        base_url=runtime.asu_urls[0],
        ttl_seconds=runtime.cache_ttl_seconds,
        downloads_url=runtime.package_download_urls[0] if runtime.package_download_urls else "",
        extra_base_urls=runtime.asu_urls[1:],
        extra_downloads_urls=runtime.package_download_urls[1:],
        local_mirror_dir=mirror_dir,
        source_priority=runtime.source_priority,
        http_timeout_sec=runtime.http_timeout_seconds,
    )


def _get_orchestrator() -> BuildOrchestrator:
    app_svc = AppSettingsService(settings)
    runtime, _ = app_svc.load()
    return BuildOrchestrator(
        builds_dir=settings.builds_dir,
        asu_base_url=runtime.asu_urls[0],
        uci_generator=_get_uci_generator(),
        event_hub=build_event_hub,
        asu_metadata=_get_asu_service(),
        asu_fallback_urls=runtime.asu_urls[1:],
        source_priority=runtime.source_priority,
        http_timeout_sec=max(runtime.http_timeout_seconds, 60.0),
    )


@router.post(
    "/builder/generate-uci",
    response_model=UciGenerateResponse,
    dependencies=[Depends(require_operator_auth)],
)
def generate_uci(payload: UciGenerateRequest) -> UciGenerateResponse:
    generator = _get_uci_generator()
    try:
        return generator.generate(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.post(
    "/builds",
    response_model=FirmwareBuildRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_operator_auth)],
)
async def create_build(
    payload: FirmwareBuildCreate,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
) -> FirmwareBuildRead:
    if payload.engine == BuildEngine.LOCAL_IMAGEBUILDER:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Local Docker ImageBuilder execution is not yet implemented; remote ASU fallback is disabled for local builds.",
        )

    try:
        target_name, subtarget_name = parse_full_target(payload.target)
        safe_profile = _validate_path_segment("profile", payload.profile)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    asu_service = _get_asu_service()
    lookup = await asu_service.resolve_or_validate_profile(
        version=payload.openwrt_version,
        target=target_name,
        subtarget=subtarget_name,
        profile=safe_profile,
    )
    if lookup.status in ("unsupported_in_release", "ambiguous"):
        raise HTTPException(status_code=422, detail=lookup.detail)

    effective_payload = payload
    if (
        lookup.status == "verified"
        and lookup.default_packages
        and payload.defaults_completeness != "complete"
    ):
        effective_payload = payload.model_copy(
            update={
                "profile_default_packages": lookup.default_packages,
                "defaults_completeness": "complete",
            }
        )

    arch_packages = lookup.arch_packages or ""
    if not arch_packages:
        cached_profiles = asu_service.get_cached_target_profiles(
            payload.openwrt_version, target_name, subtarget_name
        )
        if isinstance(cached_profiles, dict):
            arch_packages = str(cached_profiles.get("arch_packages", "") or "")
    if arch_packages:
        try:
            await asu_service.get_package_index(payload.openwrt_version, arch_packages)
        except ValueError:
            pass

    orchestrator = _get_orchestrator()
    try:
        build = orchestrator.create_build_record(db, effective_payload)
    except UnsupportedEngineError as exc:
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail=str(exc),
        ) from exc
    except HardConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail={"message": str(exc), "conflict_report": exc.conflict_report},
        ) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc

    if payload.engine == BuildEngine.ASU:
        if payload.run_qemu_preflight:
            runtime, _ = AppSettingsService(settings).load()
            qemu_orch = QemuOrchestrator(
                builds_dir=settings.builds_dir,
                qemu_logs_dir=settings.qemu_logs_dir,
                asu_base_url=runtime.asu_urls[0],
                qemu_runner_url=settings.qemu_runner_url,
                event_hub=qemu_event_hub,
                asu_fallback_urls=runtime.asu_urls[1:],
                source_priority=runtime.source_priority,
                http_timeout_sec=max(runtime.http_timeout_seconds, 60.0),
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

    return _serialize_build(build)


@router.get(
    "/builds",
    response_model=list[FirmwareBuildRead],
    dependencies=[Depends(require_operator_auth)],
)
def list_builds(
    db: Annotated[Session, Depends(get_db)], limit: int = 50
) -> list[FirmwareBuildRead]:
    stmt = select(FirmwareBuild).order_by(FirmwareBuild.created_at.desc()).limit(limit)
    return [_serialize_build(b) for b in db.scalars(stmt).all()]


@router.get(
    "/builds/{build_id}",
    response_model=FirmwareBuildRead,
    dependencies=[Depends(require_operator_auth)],
)
def get_build(build_id: str, db: Annotated[Session, Depends(get_db)]) -> FirmwareBuildRead:
    build = db.get(FirmwareBuild, build_id)
    if build is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Firmware build not found")
    return _serialize_build(build)


@router.delete(
    "/builds/{build_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_operator_auth)],
)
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


@router.get(
    "/builds/{build_id}/artifacts/{filename}",
    dependencies=[Depends(require_operator_auth_or_query)],
)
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
    if not await verify_ws_operator_auth(websocket):
        return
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
