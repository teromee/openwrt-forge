from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.config import settings
from app.schemas.app_settings import (
    AppSettingsData,
    AppSettingsRead,
    AppSettingsUpdate,
    LocalTohImportRequest,
    SourceProbeResponse,
)
from app.security import require_operator_auth
from app.services.app_settings import AppSettingsService, validate_local_container_path
from app.services.toh_sync import TohService

router = APIRouter(
    prefix="/api/v1/settings",
    tags=["settings"],
    dependencies=[Depends(require_operator_auth)],
)


def _get_settings_service() -> AppSettingsService:
    return AppSettingsService(settings)


def _build_toh_service(data: AppSettingsData, svc: AppSettingsService) -> TohService:
    _mirror_dir, toh_db_path = svc.resolve_paths(data)
    return TohService(
        cache_path=settings.toh_cache_path,
        toh_url=data.toh_urls[0] if data.toh_urls else settings.toh_json_url,
        ttl_seconds=data.cache_ttl_seconds,
        extra_toh_urls=data.toh_urls[1:],
        local_toh_db_path=toh_db_path,
        source_priority=data.source_priority,
        http_timeout_sec=data.http_timeout_seconds,
    )


def _to_read(
    data: AppSettingsData, using_defaults: bool, svc: AppSettingsService
) -> AppSettingsRead:
    return AppSettingsRead(
        **data.model_dump(),
        using_defaults=using_defaults,
        status=svc.get_local_status(data),
    )


@router.get("", response_model=AppSettingsRead)
def get_app_settings() -> AppSettingsRead:
    svc = _get_settings_service()
    data, using_defaults = svc.load()
    return _to_read(data, using_defaults, svc)


@router.put("", response_model=AppSettingsRead)
def update_app_settings(payload: AppSettingsUpdate) -> AppSettingsRead:
    svc = _get_settings_service()
    try:
        saved = svc.save(payload)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _to_read(saved, False, svc)


@router.post("/reset", response_model=AppSettingsRead)
def reset_app_settings() -> AppSettingsRead:
    svc = _get_settings_service()
    reset_data = svc.reset()
    return _to_read(reset_data, True, svc)


@router.post("/test-sources", response_model=SourceProbeResponse)
async def test_app_sources(payload: AppSettingsUpdate | None = None) -> SourceProbeResponse:
    svc = _get_settings_service()
    current, _ = svc.load()
    if payload is not None:
        merged = current.model_dump()
        for key, val in payload.model_dump(exclude_unset=True).items():
            if val is not None:
                merged[key] = val
        try:
            candidate = AppSettingsData.model_validate(merged)
            validate_local_container_path(candidate.local_mirror_dir, settings)
            validate_local_container_path(candidate.local_toh_db_path, settings)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
    else:
        candidate = current
    return await svc.probe_sources(candidate)


@router.post("/local-db/snapshot", response_model=AppSettingsRead)
def snapshot_local_toh_db() -> AppSettingsRead:
    svc = _get_settings_service()
    data, using_defaults = svc.load()
    try:
        validate_local_container_path(data.local_toh_db_path, settings)
        toh = _build_toh_service(data, svc)
        toh.export_to_local_db()
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _to_read(data, using_defaults, svc)


@router.post("/local-db/import", response_model=AppSettingsRead)
def import_local_toh_db(payload: LocalTohImportRequest | None = None) -> AppSettingsRead:
    svc = _get_settings_service()
    data, using_defaults = svc.load()
    try:
        toh_db_path = validate_local_container_path(data.local_toh_db_path, settings)
        toh = _build_toh_service(data, svc)
        raw = payload.payload if payload is not None else None
        toh.import_local_db(raw_payload=raw, source_path=toh_db_path)
    except FileNotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except (ValueError, OSError) as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    return _to_read(data, using_defaults, svc)
