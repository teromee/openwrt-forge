from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any

import httpx

from app.services.pkg_index import detect_package_manager

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_path_segment(label: str, value: str) -> str:
    cleaned = value.strip()
    if not cleaned or ".." in cleaned or not _SAFE_SEGMENT_RE.match(cleaned):
        raise ValueError(f"Invalid ASU {label} segment: {value!r}")
    return cleaned

FALLBACK_RELEASE_BRANCHES: list[dict[str, Any]] = [
    {
        "branch": "25.12",
        "label": "25.12 Stable (apk)",
        "package_manager": "apk",
        "latest": "25.12.6",
        "versions": ["25.12.6", "25.12.5", "25.12.4", "25.12.3", "25.12.2", "25.12.1", "25.12.0"],
    },
    {
        "branch": "24.10",
        "label": "24.10 Old Stable (opkg)",
        "package_manager": "opkg",
        "latest": "24.10.5",
        "versions": ["24.10.5", "24.10.4", "24.10.3", "24.10.2", "24.10.1", "24.10.0"],
    },
    {
        "branch": "SNAPSHOT",
        "label": "SNAPSHOT (Development — apk)",
        "package_manager": "apk",
        "latest": "SNAPSHOT",
        "versions": ["SNAPSHOT"],
    },
]


def _version_sort_key(ver: str) -> tuple[int, int, int, str]:
    upper = ver.upper()
    if "SNAPSHOT" in upper:
        return (0, 0, 0, upper)
    m = _SEMVER_RE.search(ver)
    if m:
        return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0), ver)
    return (0, 0, 0, ver)


class AsuMetadataService:
    """Caches and queries OpenWrt Attended Sysupgrade (ASU) v1 metadata endpoints."""

    def __init__(self, cache_dir: Path, base_url: str, ttl_seconds: int = 86400) -> None:
        self.cache_dir = cache_dir
        self.base_url = base_url.rstrip("/")
        self.ttl_seconds = ttl_seconds

    def _read_cache(self, path: Path, force_refresh: bool) -> dict[str, Any] | None:
        if force_refresh or not path.exists():
            return None
        if (time.time() - path.stat().st_mtime) > self.ttl_seconds:
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _write_cache(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)

    async def get_overview(self, force_refresh: bool = False) -> dict[str, Any]:
        cache_file = self.cache_dir / "overview.json"
        cached = self._read_cache(cache_file, force_refresh)
        if cached is not None:
            return cached

        url = f"{self.base_url}/json/v1/overview.json"
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()

        self._write_cache(cache_file, data)
        return data

    @staticmethod
    def parse_release_branches(overview_json: dict[str, Any]) -> list[dict[str, Any]]:
        """Extract sorted release branches and point versions from ASU overview.json."""
        raw_branches = overview_json.get("branches", {})
        if not isinstance(raw_branches, dict):
            return []

        parsed: list[dict[str, Any]] = []
        for branch_key, info in raw_branches.items():
            if not isinstance(info, dict):
                continue
            if info.get("enabled") is False:
                continue
            raw_versions = info.get("versions") or []
            if not isinstance(raw_versions, list) or not raw_versions:
                continue

            versions = sorted(
                {str(v).strip() for v in raw_versions if str(v).strip()},
                key=_version_sort_key,
                reverse=True,
            )
            if not versions:
                continue

            pm = detect_package_manager(versions[0]).value
            branch_name = str(branch_key).strip()
            latest = versions[0]
            if branch_name.upper() == "SNAPSHOT":
                label = f"SNAPSHOT (Development — {pm})"
            else:
                label = f"{branch_name} Stable ({pm})"

            parsed.append(
                {
                    "branch": branch_name,
                    "label": label,
                    "package_manager": pm,
                    "latest": latest,
                    "versions": versions,
                }
            )

        # Sort stable branches newest-first, with SNAPSHOT at the end
        parsed.sort(
            key=lambda b: (
                1 if b["branch"].upper() == "SNAPSHOT" else 0,
                tuple(-x for x in _version_sort_key(b["latest"])[:3]),
            )
        )
        return parsed

    async def get_release_branches(self, force_refresh: bool = False) -> dict[str, Any]:
        try:
            overview = await self.get_overview(force_refresh=force_refresh)
            branches = self.parse_release_branches(overview)
            if branches:
                return {"source": "asu_live", "branches": branches}
        except (httpx.HTTPError, ValueError, OSError):
            pass
        return {"source": "fallback", "branches": FALLBACK_RELEASE_BRANCHES}

    async def get_target_profiles(
        self,
        version: str,
        target: str,
        subtarget: str,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        safe_ver = _validate_path_segment("version", version)
        safe_target = _validate_path_segment("target", target)
        safe_subtarget = _validate_path_segment("subtarget", subtarget)
        cache_file = self.cache_dir / "profiles" / safe_ver / f"{safe_target}_{safe_subtarget}.json"
        cached = self._read_cache(cache_file, force_refresh)
        if cached is not None:
            return cached

        rel_path = (
            f"snapshots/targets/{safe_target}/{safe_subtarget}/profiles.json"
            if safe_ver.upper() == "SNAPSHOT"
            else f"releases/{safe_ver}/targets/{safe_target}/{safe_subtarget}/profiles.json"
        )
        cached_overview = self._read_cache(self.cache_dir / "overview.json", False)
        upstream_url = (
            str(cached_overview.get("upstream_url", "")).rstrip("/")
            if isinstance(cached_overview, dict)
            else ""
        )

        candidate_urls: list[str] = []
        if upstream_url:
            candidate_urls.append(f"{upstream_url}/{rel_path}")
        elif "sysupgrade.openwrt.org" in self.base_url:
            candidate_urls.append(f"https://downloads.openwrt.org/{rel_path}")
        candidate_urls.append(f"{self.base_url}/json/v1/{rel_path}")

        data: dict[str, Any] | None = None
        last_resp: httpx.Response | None = None
        async with httpx.AsyncClient(timeout=30.0, follow_redirects=True) as client:
            for url in dict.fromkeys(candidate_urls):
                response = await client.get(url)
                last_resp = response
                if response.status_code == 404 and url != candidate_urls[-1]:
                    continue
                response.raise_for_status()
                data = response.json()
                break

        if data is None:
            assert last_resp is not None
            last_resp.raise_for_status()
            raise RuntimeError("Failed to fetch target profiles.")

        self._write_cache(cache_file, data)
        return data

    @staticmethod
    def extract_profile_summary(profiles_json: dict[str, Any], profile_id: str) -> dict[str, Any] | None:
        profiles = profiles_json.get("profiles", {})
        if profile_id not in profiles:
            return None
        profile = profiles[profile_id]
        base_defaults = list(profiles_json.get("default_packages", []))
        device_defaults = list(profile.get("device_packages", []))
        return {
            "profile": profile_id,
            "target": profiles_json.get("target", ""),
            "arch_packages": profiles_json.get("arch_packages", ""),
            "titles": profile.get("titles", []),
            "supported_devices": profile.get("supported_devices", []),
            "default_packages": list(dict.fromkeys(base_defaults + device_defaults)),
            "images": profile.get("images", []),
        }
