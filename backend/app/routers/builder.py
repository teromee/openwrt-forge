from __future__ import annotations

import httpx
from fastapi import APIRouter, HTTPException, Query

from app.config import settings
from app.schemas.builder import (
    PackageResolveRequest,
    PackageResolveResponse,
    TohSearchResponse,
)
from app.schemas.presets import ROLE_PRESETS, RolePreset
from app.services.asu_client import AsuMetadataService
from app.services.conflict_resolver import ConflictResolver
from app.services.toh_sync import TohService

router = APIRouter(prefix="/api/v1", tags=["builder"])

_resolver = ConflictResolver()


def _get_toh_service() -> TohService:
    return TohService(
        cache_path=settings.toh_cache_path,
        toh_url=settings.toh_json_url,
        ttl_seconds=settings.cache_ttl_seconds,
    )


def _get_asu_service() -> AsuMetadataService:
    return AsuMetadataService(
        cache_dir=settings.asu_cache_dir,
        base_url=settings.asu_base_url,
        ttl_seconds=settings.cache_ttl_seconds,
    )


@router.get("/builder/roles", response_model=list[RolePreset])
def list_roles() -> list[RolePreset]:
    return list(ROLE_PRESETS.values())


@router.post("/builder/resolve", response_model=PackageResolveResponse)
def resolve_packages(payload: PackageResolveRequest) -> PackageResolveResponse:
    return _resolver.resolve(payload)


@router.get("/toh/search", response_model=TohSearchResponse)
def search_toh(
    q: str | None = Query(default=None, description="Free-text hardware query"),
    brand: str | None = None,
    model: str | None = None,
    version: str | None = None,
    fcc_id: str | None = None,
    chipset: str | None = None,
    min_flash_mb: float | None = None,
    min_ram_mb: float | None = None,
    limit: int = Query(default=20, ge=1, le=100),
) -> TohSearchResponse:
    service = _get_toh_service()
    return service.search(
        query=q,
        brand=brand,
        model=model,
        version=version,
        fcc_id=fcc_id,
        chipset=chipset,
        min_flash_mb=min_flash_mb,
        min_ram_mb=min_ram_mb,
        limit=limit,
    )


@router.get("/toh/status")
def toh_status() -> dict:
    service = _get_toh_service()
    return service.get_status()


@router.post("/toh/sync")
async def sync_toh(force_full: bool = False) -> dict:
    service = _get_toh_service()
    try:
        result = await service.sync_incremental(force_full=force_full)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to sync OpenWrt ToH: {exc}") from exc
    return {**result, "synced_devices": result["total"], "cache_path": str(service.cache_path)}


@router.get("/asu/releases")
async def get_asu_releases(force_refresh: bool = False) -> dict:
    service = _get_asu_service()
    return await service.get_release_branches(force_refresh=force_refresh)


@router.get("/asu/overview")
async def get_asu_overview(force_refresh: bool = False) -> dict:
    service = _get_asu_service()
    try:
        return await service.get_overview(force_refresh=force_refresh)
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch ASU overview: {exc}") from exc


@router.get("/asu/profiles/{version}/{target}/{subtarget}")
async def get_asu_profiles(
    version: str,
    target: str,
    subtarget: str,
    force_refresh: bool = False,
) -> dict:
    service = _get_asu_service()
    try:
        return await service.get_target_profiles(
            version=version,
            target=target,
            subtarget=subtarget,
            force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
    except httpx.HTTPError as exc:
        raise HTTPException(status_code=502, detail=f"Failed to fetch ASU profiles: {exc}") from exc
