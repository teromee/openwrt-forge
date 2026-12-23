from __future__ import annotations

import json
import os
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.schemas.app_settings import (
    AppSettingsData,
    AppSettingsUpdate,
    LocalMirrorStatus,
    SourceProbeItem,
    SourceProbeResponse,
)
from app.services.toh_sync import TohService


def is_public_openwrt_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "openwrt.org" or host.endswith(".openwrt.org")


def _allowed_local_roots(app_config: Settings) -> list[Path]:
    roots = [
        app_config.data_dir.expanduser().resolve(),
        Path("/data").resolve(),
        Path("/mirror").resolve(),
    ]
    env_mirror = os.environ.get("FORGE_LOCAL_MIRROR_DIR", "").strip()
    if env_mirror:
        roots.append(Path(env_mirror).expanduser().resolve())
    env_toh = os.environ.get("FORGE_LOCAL_TOH_DB_PATH", "").strip()
    if env_toh:
        roots.append(Path(env_toh).expanduser().resolve().parent)
    return roots


def validate_local_container_path(raw_path: str, app_config: Settings) -> Path:
    cleaned = str(raw_path).strip()
    if not cleaned or any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        raise ValueError(f"Invalid local container path: {raw_path!r}")
    candidate = Path(cleaned).expanduser().resolve()
    roots = _allowed_local_roots(app_config)
    if not any(candidate == root or candidate.is_relative_to(root) for root in roots):
        allowed_desc = ", ".join(str(r) for r in roots[:3])
        raise ValueError(
            f"Local path '{raw_path}' must reside inside container data/mirror directories ({allowed_desc})."
        )
    return candidate


def _count_files(directory: Path, pattern: str) -> int:
    if not directory.is_dir():
        return 0
    return sum(1 for p in directory.rglob(pattern) if p.is_file())


class AppSettingsService:
    """Manages runtime download mirror, failover mode, and local OpenWrt DB settings."""

    def __init__(self, app_config: Settings) -> None:
        self.config = app_config

    def default_data(self) -> AppSettingsData:
        return AppSettingsData(
            source_priority="remote_first",
            asu_urls=[self.config.asu_base_url.rstrip("/")],
            package_download_urls=[self.config.openwrt_downloads_url.rstrip("/")],
            toh_urls=[self.config.toh_json_url.rstrip("/")],
            local_mirror_dir=self.config.local_mirror_dir.as_posix(),
            local_toh_db_path=self.config.local_toh_db_path.as_posix(),
            cache_ttl_seconds=self.config.cache_ttl_seconds,
            http_timeout_seconds=20.0,
        )

    def load(self) -> tuple[AppSettingsData, bool]:
        defaults = self.default_data()
        path = self.config.app_settings_path
        if not path.is_file():
            return defaults, True
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return defaults, True
        if not isinstance(raw, dict):
            return defaults, True

        merged = defaults.model_dump()
        for key, value in raw.items():
            if key in merged and value is not None:
                merged[key] = value
        try:
            return AppSettingsData.model_validate(merged), False
        except ValueError:
            return defaults, True

    def save(self, update: AppSettingsUpdate) -> AppSettingsData:
        current, _ = self.load()
        merged = current.model_dump()
        for field_name, val in update.model_dump(exclude_unset=True).items():
            if val is not None:
                merged[field_name] = val

        validated = AppSettingsData.model_validate(merged)
        validate_local_container_path(validated.local_mirror_dir, self.config)
        validate_local_container_path(validated.local_toh_db_path, self.config)

        path = self.config.app_settings_path
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(validated.model_dump(mode="json"), indent=2), encoding="utf-8")
        tmp.replace(path)
        return validated

    def reset(self) -> AppSettingsData:
        path = self.config.app_settings_path
        if path.is_file():
            path.unlink(missing_ok=True)
        return self.default_data()

    def resolve_paths(self, data: AppSettingsData) -> tuple[Path, Path]:
        try:
            mirror_dir = validate_local_container_path(data.local_mirror_dir, self.config)
        except ValueError:
            mirror_dir = self.config.local_mirror_dir.resolve()
        try:
            toh_db_path = validate_local_container_path(data.local_toh_db_path, self.config)
        except ValueError:
            toh_db_path = self.config.local_toh_db_path.resolve()
        return mirror_dir, toh_db_path

    def get_local_status(self, data: AppSettingsData) -> LocalMirrorStatus:
        mirror_dir, toh_db_path = self.resolve_paths(data)

        mirror_exists = mirror_dir.is_dir()
        has_overview = (
            mirror_exists
            and (
                (mirror_dir / "overview.json").is_file()
                or (mirror_dir / "json" / "v1" / "overview.json").is_file()
            )
        )
        local_profiles = _count_files(mirror_dir, "profiles.json")
        local_pkg_idx = 0
        if mirror_exists:
            local_pkg_idx = sum(
                1
                for p in mirror_dir.rglob("*")
                if p.is_file() and p.name in ("Packages", "Packages.gz", "APKINDEX", "APKINDEX.tar.gz")
            )

        toh_exists = toh_db_path.is_file()
        toh_size: int | None = None
        toh_dev_count: int | None = None
        toh_updated: str | None = None
        if toh_exists:
            stat = toh_db_path.stat()
            toh_size = stat.st_size
            toh_updated = datetime.fromtimestamp(stat.st_mtime, tz=UTC).isoformat()
            try:
                raw_toh = json.loads(toh_db_path.read_text(encoding="utf-8"))
                toh_dev_count = len(TohService.parse_toh_json(raw_toh))
            except (OSError, json.JSONDecodeError, ValueError):
                toh_dev_count = None

        toh_status = TohService(
            cache_path=self.config.toh_cache_path,
            toh_url=data.toh_urls[0] if data.toh_urls else self.config.toh_json_url,
            ttl_seconds=data.cache_ttl_seconds,
            local_toh_db_path=toh_db_path,
        ).get_status()

        cached_profiles = _count_files(self.config.asu_cache_dir / "profiles", "*.json")
        cached_pkg_indices = _count_files(self.config.asu_cache_dir / "pkg_index", "*.json")

        return LocalMirrorStatus(
            local_mirror_dir=data.local_mirror_dir,
            local_mirror_exists=mirror_exists,
            has_local_overview=has_overview,
            local_profile_files=local_profiles,
            local_package_index_files=local_pkg_idx,
            local_toh_db_path=data.local_toh_db_path,
            local_toh_db_exists=toh_exists,
            local_toh_db_size_bytes=toh_size,
            local_toh_db_device_count=toh_dev_count,
            local_toh_db_updated_at=toh_updated,
            cached_toh_devices=int(toh_status.get("total_cached", 0)),
            cached_toh_source=str(toh_status.get("source", "seed")),
            cached_asu_profiles=cached_profiles,
            cached_package_indices=cached_pkg_indices,
        )

    async def probe_sources(
        self,
        data: AppSettingsData,
        http_client: httpx.AsyncClient | None = None,
    ) -> SourceProbeResponse:
        results: list[SourceProbeItem] = []
        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=min(data.http_timeout_seconds, 10.0), follow_redirects=True
        )

        async def _probe_http(
            category: str,
            display_target: str,
            probe_url: str,
            *,
            prefer_head: bool = False,
        ) -> SourceProbeItem:
            if data.source_priority == "local_only" and is_public_openwrt_url(display_target):
                return SourceProbeItem(
                    category=category,  # type: ignore[arg-type]
                    target=display_target,
                    ok=False,
                    skipped_by_mode=True,
                    detail="Skipped in local_only mode (public openwrt.org access blocked).",
                )
            start = time.monotonic()
            try:
                if prefer_head:
                    resp = await client.head(probe_url)
                    if resp.status_code in (405, 501):
                        async with client.stream("GET", probe_url) as get_resp:
                            latency = int((time.monotonic() - start) * 1000)
                            ok = get_resp.status_code < 400
                            return SourceProbeItem(
                                category=category,  # type: ignore[arg-type]
                                target=display_target,
                                ok=ok,
                                status_code=get_resp.status_code,
                                latency_ms=latency,
                                detail=f"HTTP {get_resp.status_code}" if ok else f"HTTP error {get_resp.status_code}",
                            )
                else:
                    resp = await client.get(probe_url)
                latency = int((time.monotonic() - start) * 1000)
                ok = resp.status_code < 400
                return SourceProbeItem(
                    category=category,  # type: ignore[arg-type]
                    target=display_target,
                    ok=ok,
                    status_code=resp.status_code,
                    latency_ms=latency,
                    detail=f"HTTP {resp.status_code}" if ok else f"HTTP error {resp.status_code}",
                )
            except (httpx.HTTPError, OSError, ValueError) as exc:
                latency = int((time.monotonic() - start) * 1000)
                return SourceProbeItem(
                    category=category,  # type: ignore[arg-type]
                    target=display_target,
                    ok=False,
                    latency_ms=latency,
                    detail=str(exc),
                )

        try:
            for base in data.asu_urls:
                results.append(await _probe_http("asu", base, f"{base.rstrip('/')}/json/v1/overview.json"))
            for pkg_base in data.package_download_urls:
                results.append(
                    await _probe_http("packages", pkg_base, f"{pkg_base.rstrip('/')}/", prefer_head=True)
                )
            for toh_url in data.toh_urls:
                results.append(await _probe_http("toh", toh_url, toh_url, prefer_head=True))
        finally:
            if owns_client:
                await client.aclose()

        status_info = self.get_local_status(data)
        results.append(
            SourceProbeItem(
                category="local_mirror",
                target=data.local_mirror_dir,
                ok=status_info.local_mirror_exists,
                detail=(
                    f"Directory present • overview: {'yes' if status_info.has_local_overview else 'no'} • "
                    f"{status_info.local_profile_files} profiles • "
                    f"{status_info.local_package_index_files} package indices"
                    if status_info.local_mirror_exists
                    else "Directory does not exist yet."
                ),
            )
        )
        results.append(
            SourceProbeItem(
                category="local_toh_db",
                target=data.local_toh_db_path,
                ok=status_info.local_toh_db_exists,
                detail=(
                    f"File present ({status_info.local_toh_db_device_count or 0} devices)"
                    if status_info.local_toh_db_exists
                    else "Local ToH DB file not found (use Save Snapshot or Upload)."
                ),
            )
        )

        return SourceProbeResponse(source_priority=data.source_priority, results=results)
