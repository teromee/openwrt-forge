from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.session import get_db
from app.schemas.enums import PackageManagerType
from app.services.app_settings import AppSettingsService
from app.services.toh_sync import TohService

router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get("/health")
def health_check(db: Annotated[Session, Depends(get_db)]) -> dict:
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        db_ok = False

    app_svc = AppSettingsService(settings)
    runtime, _ = app_svc.load()
    _mirror_dir, toh_db_path = app_svc.resolve_paths(runtime)
    toh_service = TohService(
        cache_path=settings.toh_cache_path,
        toh_url=runtime.toh_urls[0] if runtime.toh_urls else settings.toh_json_url,
        ttl_seconds=runtime.cache_ttl_seconds,
        extra_toh_urls=runtime.toh_urls[1:],
        local_toh_db_path=toh_db_path,
        source_priority=runtime.source_priority,
        http_timeout_sec=runtime.http_timeout_seconds,
    )
    cached_devices = len(toh_service.load_cached())

    return {
        "status": "ok" if db_ok else "degraded",
        "database": "connected" if db_ok else "error",
        "toh_cached_devices": cached_devices,
        "supported_package_managers": [pm.value for pm in PackageManagerType],
        "source_priority": runtime.source_priority,
    }
