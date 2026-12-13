from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.config import settings
from app.db.session import get_db
from app.schemas.enums import PackageManagerType
from app.services.toh_sync import TohService

router = APIRouter(prefix="/api/v1", tags=["health"])


@router.get("/health")
def health_check(db: Annotated[Session, Depends(get_db)]) -> dict:
    db_ok = True
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError:
        db_ok = False

    toh_service = TohService(
        cache_path=settings.toh_cache_path,
        toh_url=settings.toh_json_url,
        ttl_seconds=settings.cache_ttl_seconds,
    )
    cached_devices = len(toh_service.load_cached())

    return {
        "status": "ok" if db_ok else "degraded",
        "database": "connected" if db_ok else "error",
        "toh_cached_devices": cached_devices,
        "supported_package_managers": [pm.value for pm in PackageManagerType],
    }
