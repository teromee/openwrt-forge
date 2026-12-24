from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Any

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    HTTPException,
    Query,
    WebSocket,
    WebSocketDisconnect,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.models import FirmwareBuild, HilBench, HilRun
from app.db.session import SessionLocal, get_db
from app.schemas.enums import BuildEngine, HilBootMode, HilRunStatus
from app.schemas.hil import (
    HilBenchCreate,
    HilBenchRead,
    HilBenchUpdate,
    HilBridgeStatus,
    HilRunCreate,
    HilRunRead,
    HilSocPreset,
    HilUartCommandRequest,
    HilUartCommandResponse,
)
from app.security import require_operator_auth, verify_ws_operator_auth
from app.services.app_settings import AppSettingsService
from app.services.hil_orchestrator import (
    SOC_HIL_PRESETS,
    HilOrchestrator,
    hil_event_hub,
    resolve_run_image_token,
)

router = APIRouter(prefix="/api/v1", tags=["hil"])

_TERMINAL_STATES = {
    HilRunStatus.PASSED.value,
    HilRunStatus.FAILED.value,
    HilRunStatus.TIMED_OUT.value,
    HilRunStatus.STOPPED.value,
}


def get_hil_orchestrator() -> HilOrchestrator:
    runtime, _ = AppSettingsService(settings).load()
    return HilOrchestrator(
        builds_dir=settings.builds_dir,
        hil_logs_dir=settings.hil_logs_dir,
        asu_base_url=runtime.asu_urls[0],
        hil_bridge_url=settings.hil_bridge_url,
        hil_bridge_token=settings.hil_bridge_token,
        image_callback_url=settings.hil_image_callback_url,
        event_hub=hil_event_hub,
        asu_fallback_urls=runtime.asu_urls[1:],
        downloads_base_url=runtime.package_download_urls[0],
        downloads_fallback_urls=runtime.package_download_urls[1:],
        source_priority=runtime.source_priority,
        http_timeout_sec=max(runtime.http_timeout_seconds, 60.0),
    )


@router.get(
    "/hil/presets",
    response_model=list[HilSocPreset],
    dependencies=[Depends(require_operator_auth)],
)
def list_hil_presets() -> list[dict[str, Any]]:
    """Return SoC-agnostic UART/TFTP bootloader presets for common OpenWrt hardware families."""
    return [dict(p) for p in SOC_HIL_PRESETS]


@router.get(
    "/hil/bridge/status",
    response_model=HilBridgeStatus,
    dependencies=[Depends(require_operator_auth)],
)
async def get_hil_bridge_status() -> dict[str, Any]:
    return await get_hil_orchestrator().get_bridge_status()


@router.get(
    "/hil/benches",
    response_model=list[HilBenchRead],
    dependencies=[Depends(require_operator_auth)],
)
def list_hil_benches(db: Annotated[Session, Depends(get_db)]) -> list[HilBench]:
    stmt = select(HilBench).order_by(HilBench.name.asc())
    return list(db.scalars(stmt).all())


@router.post(
    "/hil/benches",
    response_model=HilBenchRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_operator_auth)],
)
def create_hil_bench(
    payload: HilBenchCreate,
    db: Annotated[Session, Depends(get_db)],
) -> HilBench:
    bench = HilBench(
        name=payload.name.strip(),
        hardware_target=payload.hardware_target.strip(),
        hardware_profile=payload.hardware_profile.strip(),
        board_model=payload.board_model.strip(),
        serial_port=payload.serial_port,
        baud_rate=payload.baud_rate,
        tftp_bind_ip=payload.tftp_bind_ip,
        uboot_load_addr=payload.uboot_load_addr,
        power_control_type=payload.power_control_type.value,
        power_control_config_json=dict(payload.power_control_config_json),
        status="idle",
    )
    db.add(bench)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"A HIL bench named '{payload.name.strip()}' already exists.",
        ) from exc
    db.refresh(bench)
    return bench


@router.get(
    "/hil/benches/{bench_id}",
    response_model=HilBenchRead,
    dependencies=[Depends(require_operator_auth)],
)
def get_hil_bench(bench_id: str, db: Annotated[Session, Depends(get_db)]) -> HilBench:
    bench = db.get(HilBench, bench_id)
    if bench is None:
        raise HTTPException(status_code=404, detail=f"HIL bench '{bench_id}' not found.")
    return bench


@router.patch(
    "/hil/benches/{bench_id}",
    response_model=HilBenchRead,
    dependencies=[Depends(require_operator_auth)],
)
def update_hil_bench(
    bench_id: str,
    payload: HilBenchUpdate,
    db: Annotated[Session, Depends(get_db)],
) -> HilBench:
    bench = db.get(HilBench, bench_id)
    if bench is None:
        raise HTTPException(status_code=404, detail=f"HIL bench '{bench_id}' not found.")
    for field_name, value in payload.model_dump(exclude_unset=True).items():
        if value is not None:
            if field_name == "power_control_type":
                setattr(bench, field_name, value.value if hasattr(value, "value") else str(value))
            elif isinstance(value, str):
                setattr(bench, field_name, value.strip())
            else:
                setattr(bench, field_name, value)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Another HIL bench with that name already exists.",
        ) from exc
    db.refresh(bench)
    return bench


@router.delete(
    "/hil/benches/{bench_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[Depends(require_operator_auth)],
)
def delete_hil_bench(bench_id: str, db: Annotated[Session, Depends(get_db)]) -> None:
    bench = db.get(HilBench, bench_id)
    if bench is None:
        raise HTTPException(status_code=404, detail=f"HIL bench '{bench_id}' not found.")
    db.delete(bench)
    db.commit()


@router.post(
    "/builds/{build_id}/hil-verify",
    response_model=HilRunRead,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_operator_auth)],
)
def start_hil_verification(
    build_id: str,
    payload: HilRunCreate,
    background_tasks: BackgroundTasks,
    db: Annotated[Session, Depends(get_db)],
) -> HilRun:
    if payload.boot_mode != HilBootMode.INITRAMFS_RAM_ONLY:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Flash writes are blocked in automated HIL runs; use boot_mode='initramfs_ram_only'.",
        )

    orchestrator = get_hil_orchestrator()
    build = db.get(FirmwareBuild, build_id)
    if build is None:
        raise HTTPException(status_code=404, detail=f"Firmware build '{build_id}' not found.")
    bench = db.get(HilBench, payload.bench_id)
    if bench is None:
        raise HTTPException(status_code=404, detail=f"HIL bench '{payload.bench_id}' not found.")

    if (
        build.engine == BuildEngine.LOCAL_IMAGEBUILDER.value
        and orchestrator.find_cached_initramfs_image(build, bench) is None
    ):
        raise HTTPException(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            detail="Local ImageBuilder build has no cached initramfs image; remote ASU fallback is blocked.",
        )

    try:
        run = orchestrator.create_run_record(db, build_id, payload)
    except LookupError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    background_tasks.add_task(orchestrator.execute_hil_run, run.id, SessionLocal)
    return run


@router.get(
    "/hil/runs",
    response_model=list[HilRunRead],
    dependencies=[Depends(require_operator_auth)],
)
def list_hil_runs(
    db: Annotated[Session, Depends(get_db)],
    build_id: str | None = None,
    bench_id: str | None = None,
    limit: int = Query(default=30, ge=1, le=200),
) -> list[HilRun]:
    stmt = select(HilRun).order_by(HilRun.started_at.desc()).limit(limit)
    if build_id:
        stmt = stmt.where(HilRun.build_id == build_id)
    if bench_id:
        stmt = stmt.where(HilRun.bench_id == bench_id)
    return list(db.scalars(stmt).all())


@router.get(
    "/hil/runs/{run_id}",
    response_model=HilRunRead,
    dependencies=[Depends(require_operator_auth)],
)
def get_hil_run(run_id: str, db: Annotated[Session, Depends(get_db)]) -> HilRun:
    run = db.get(HilRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"HIL run '{run_id}' not found.")
    return run


@router.get(
    "/hil/runs/{run_id}/uart",
    dependencies=[Depends(require_operator_auth)],
)
def get_hil_uart_log(run_id: str, db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    run = db.get(HilRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"HIL run '{run_id}' not found.")
    uart_text = ""
    if run.uart_log_path and Path(run.uart_log_path).is_file():
        uart_text = Path(run.uart_log_path).read_text(encoding="utf-8", errors="replace")
    return {"run_id": run.id, "status": run.status, "uart": uart_text}


@router.get("/hil/runs/{run_id}/image")
def download_hil_run_image(run_id: str, token: str | None = Query(default=None)) -> FileResponse:
    """Serve a run's verified RAM-only initramfs image to host-native hil-bridge via scoped token."""
    if not token:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing image token.")
    resolved = resolve_run_image_token(run_id, token)
    if resolved is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Run image token invalid or expired.")
    image_path, sha_hex = resolved
    return FileResponse(
        path=image_path,
        filename=image_path.name,
        media_type="application/octet-stream",
        headers={"X-Image-SHA256": sha_hex},
    )


@router.post(
    "/hil/runs/{run_id}/stop",
    response_model=HilRunRead,
    dependencies=[Depends(require_operator_auth)],
)
async def stop_hil_run(run_id: str, db: Annotated[Session, Depends(get_db)]) -> HilRun:
    run = db.get(HilRun, run_id)
    if run is None:
        raise HTTPException(status_code=404, detail=f"HIL run '{run_id}' not found.")
    await get_hil_orchestrator().stop_run(run_id)
    if run.status not in _TERMINAL_STATES:
        run.status = HilRunStatus.STOPPED.value
        run.finished_at = datetime.now(UTC)
        bench = db.get(HilBench, run.bench_id)
        if bench is not None and bench.status == "busy":
            bench.status = "idle"
        db.commit()
        db.refresh(run)
        await hil_event_hub.publish(
            run_id,
            {"type": "completed", "status": HilRunStatus.STOPPED.value, "checks": run.checks_json},
        )
    return run


@router.post(
    "/hil/benches/{bench_id}/uart-command",
    response_model=HilUartCommandResponse,
    dependencies=[Depends(require_operator_auth)],
)
async def send_hil_uart_command(
    bench_id: str,
    payload: HilUartCommandRequest,
    db: Annotated[Session, Depends(get_db)],
) -> dict[str, Any]:
    bench = db.get(HilBench, bench_id)
    if bench is None:
        raise HTTPException(status_code=404, detail=f"HIL bench '{bench_id}' not found.")
    return await get_hil_orchestrator().send_uart_command(
        bench, payload.command, timeout_sec=payload.timeout_sec
    )


@router.websocket("/ws/hil/{run_id}")
async def ws_hil_uart(websocket: WebSocket, run_id: str) -> None:
    if not await verify_ws_operator_auth(websocket):
        return
    await websocket.accept()
    queue = hil_event_hub.subscribe(run_id)
    try:
        with SessionLocal() as db:
            run = db.get(HilRun, run_id)
            if run is None:
                await websocket.send_json({"type": "error", "message": "HIL run not found"})
                return
            bench = db.get(HilBench, run.bench_id)
            existing_log = ""
            if run.uart_log_path and Path(run.uart_log_path).is_file():
                existing_log = Path(run.uart_log_path).read_text(encoding="utf-8", errors="replace")
            await websocket.send_json(
                {
                    "type": "snapshot",
                    "run_id": run.id,
                    "status": run.status,
                    "boot_duration_sec": run.boot_duration_sec,
                    "checks": run.checks_json,
                    "detected_flash_chip": bench.detected_flash_chip if bench else None,
                    "uart": existing_log,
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
        hil_event_hub.unsubscribe(run_id, queue)
