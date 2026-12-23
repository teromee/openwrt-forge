from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field, field_validator

SourcePriority = Literal["remote_first", "local_first", "local_only"]


def _validate_url_list(values: list[str], *, min_items: int = 0) -> list[str]:
    if len(values) > 10:
        raise ValueError("At most 10 URLs may be configured per source list.")
    cleaned: list[str] = []
    seen: set[str] = set()
    for raw in values:
        url = str(raw).strip()
        if not url:
            continue
        if any(ord(ch) < 32 or ch.isspace() for ch in url):
            raise ValueError(f"Invalid URL (whitespace or control characters not allowed): {url!r}")
        parsed = urlparse(url)
        if parsed.scheme.lower() not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"URL must use http:// or https:// with a valid host: {url!r}")
        normalized = url.rstrip("/")
        if normalized not in seen:
            seen.add(normalized)
            cleaned.append(normalized)
    if len(cleaned) < min_items:
        raise ValueError(f"At least {min_items} valid URL is required.")
    return cleaned


def _validate_path_string(value: str, label: str) -> str:
    cleaned = str(value).strip()
    if not cleaned:
        raise ValueError(f"{label} cannot be empty.")
    if any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        raise ValueError(f"{label} contains invalid control characters.")
    return cleaned


class AppSettingsData(BaseModel):
    source_priority: SourcePriority = "remote_first"
    asu_urls: list[str] = Field(default_factory=lambda: ["https://sysupgrade.openwrt.org"])
    package_download_urls: list[str] = Field(default_factory=lambda: ["https://downloads.openwrt.org"])
    toh_urls: list[str] = Field(default_factory=lambda: ["https://openwrt.org/toh.json"])
    local_mirror_dir: str = "./data/local-mirror"
    local_toh_db_path: str = "./data/local-mirror/toh.json"
    cache_ttl_seconds: int = Field(default=86400, ge=60, le=31536000)
    http_timeout_seconds: float = Field(default=20.0, ge=2.0, le=120.0)

    @field_validator("asu_urls")
    @classmethod
    def check_asu_urls(cls, v: list[str]) -> list[str]:
        return _validate_url_list(v, min_items=1)

    @field_validator("package_download_urls", "toh_urls")
    @classmethod
    def check_optional_urls(cls, v: list[str]) -> list[str]:
        return _validate_url_list(v, min_items=0)

    @field_validator("local_mirror_dir")
    @classmethod
    def check_mirror_dir(cls, v: str) -> str:
        return _validate_path_string(v, "local_mirror_dir")

    @field_validator("local_toh_db_path")
    @classmethod
    def check_local_toh_path(cls, v: str) -> str:
        return _validate_path_string(v, "local_toh_db_path")


class AppSettingsUpdate(BaseModel):
    source_priority: SourcePriority | None = None
    asu_urls: list[str] | None = None
    package_download_urls: list[str] | None = None
    toh_urls: list[str] | None = None
    local_mirror_dir: str | None = None
    local_toh_db_path: str | None = None
    cache_ttl_seconds: int | None = Field(default=None, ge=60, le=31536000)
    http_timeout_seconds: float | None = Field(default=None, ge=2.0, le=120.0)

    @field_validator("asu_urls")
    @classmethod
    def check_asu_urls(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return _validate_url_list(v, min_items=1)

    @field_validator("package_download_urls", "toh_urls")
    @classmethod
    def check_optional_urls(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        return _validate_url_list(v, min_items=0)

    @field_validator("local_mirror_dir")
    @classmethod
    def check_mirror_dir(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return _validate_path_string(v, "local_mirror_dir")

    @field_validator("local_toh_db_path")
    @classmethod
    def check_local_toh_path(cls, v: str | None) -> str | None:
        if v is None:
            return None
        return _validate_path_string(v, "local_toh_db_path")


class LocalMirrorStatus(BaseModel):
    local_mirror_dir: str
    local_mirror_exists: bool
    has_local_overview: bool
    local_profile_files: int
    local_package_index_files: int
    local_toh_db_path: str
    local_toh_db_exists: bool
    local_toh_db_size_bytes: int | None = None
    local_toh_db_device_count: int | None = None
    local_toh_db_updated_at: str | None = None
    cached_toh_devices: int
    cached_toh_source: str
    cached_asu_profiles: int
    cached_package_indices: int


class AppSettingsRead(AppSettingsData):
    using_defaults: bool = True
    status: LocalMirrorStatus


class SourceProbeItem(BaseModel):
    category: Literal["asu", "packages", "toh", "local_mirror", "local_toh_db"]
    target: str
    ok: bool
    skipped_by_mode: bool = False
    status_code: int | None = None
    latency_ms: int | None = None
    detail: str = ""


class SourceProbeResponse(BaseModel):
    source_priority: SourcePriority
    results: list[SourceProbeItem]


class LocalTohImportRequest(BaseModel):
    payload: Any | None = None
