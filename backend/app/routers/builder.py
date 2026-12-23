from __future__ import annotations

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from app.config import settings
from app.schemas.builder import (
    PackageResolveRequest,
    PackageResolveResponse,
    ProfileLookupResponse,
    TohSearchResponse,
)
from app.schemas.presets import ROLE_PRESETS, RolePreset
from app.security import require_operator_auth
from app.services.app_settings import AppSettingsService
from app.services.asu_client import AsuMetadataService, parse_full_target
from app.services.conflict_resolver import ConflictResolver
from app.services.toh_sync import TohService

router = APIRouter(
    prefix="/api/v1",
    tags=["builder"],
    dependencies=[Depends(require_operator_auth)],
)

_resolver = ConflictResolver()


def _get_toh_service() -> TohService:
    app_svc = AppSettingsService(settings)
    runtime, _ = app_svc.load()
    _mirror_dir, toh_db_path = app_svc.resolve_paths(runtime)
    return TohService(
        cache_path=settings.toh_cache_path,
        toh_url=runtime.toh_urls[0] if runtime.toh_urls else settings.toh_json_url,
        ttl_seconds=runtime.cache_ttl_seconds,
        extra_toh_urls=runtime.toh_urls[1:],
        local_toh_db_path=toh_db_path,
        source_priority=runtime.source_priority,
        http_timeout_sec=runtime.http_timeout_seconds,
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


@router.get("/builder/roles", response_model=list[RolePreset])
def list_roles() -> list[RolePreset]:
    return list(ROLE_PRESETS.values())


@router.post("/builder/resolve", response_model=PackageResolveResponse)
async def resolve_packages(payload: PackageResolveRequest) -> PackageResolveResponse:
    effective_payload = payload
    asu_service = _get_asu_service()
    arch_packages = ""
    if payload.target.strip() and payload.profile.strip():
        try:
            target_name, subtarget_name = parse_full_target(payload.target)
            if payload.defaults_completeness != "complete":
                lookup = await asu_service.resolve_or_validate_profile(
                    version=payload.openwrt_version,
                    target=target_name,
                    subtarget=subtarget_name,
                    profile=payload.profile,
                )
                arch_packages = lookup.arch_packages or ""
                if lookup.status == "verified" and lookup.default_packages:
                    effective_payload = payload.model_copy(
                        update={
                            "profile_default_packages": lookup.default_packages,
                            "defaults_completeness": "complete",
                        }
                    )
            if not arch_packages:
                cached_profiles = asu_service.get_cached_target_profiles(
                    payload.openwrt_version, target_name, subtarget_name
                )
                if isinstance(cached_profiles, dict):
                    arch_packages = str(cached_profiles.get("arch_packages", "") or "")
        except ValueError:
            pass

    pkg_index = None
    if arch_packages:
        try:
            pkg_index = await asu_service.get_package_index(
                payload.openwrt_version, arch_packages
            )
        except ValueError:
            pkg_index = None

    return _resolver.resolve(effective_payload, pkg_index=pkg_index)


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


@router.get("/asu/resolve-profile", response_model=ProfileLookupResponse)
async def resolve_asu_profile(
    version: str,
    target: str,
    profile: str = "",
    brand: str = "",
    model: str = "",
    revision: str = "",
    force_refresh: bool = False,
) -> ProfileLookupResponse:
    service = _get_asu_service()
    try:
        target_name, subtarget_name = parse_full_target(target)
        return await service.resolve_or_validate_profile(
            version=version,
            target=target_name,
            subtarget=subtarget_name,
            profile=profile,
            brand=brand,
            model=model,
            revision=revision,
            force_refresh=force_refresh,
        )
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc
