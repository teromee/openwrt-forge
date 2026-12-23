from __future__ import annotations

import gzip
import io
import json
import re
import tarfile
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.schemas.builder import PackageMeta, ProfileCandidate, ProfileLookupResponse
from app.schemas.enums import PackageManagerType
from app.services.pkg_index import detect_package_manager, parse_apk_index, parse_opkg_packages

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ALNUM_RE = re.compile(r"[^a-z0-9]+")


def _is_public_openwrt_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "openwrt.org" or host.endswith(".openwrt.org")

_VENDOR_ALIASES: dict[str, tuple[str, ...]] = {
    "tp-link": ("tp-link", "tplink"),
    "gl.inet": ("gl.inet", "glinet"),
    "ubiquiti": ("ubiquiti", "ubnt"),
    "friendlyelec": ("friendlyelec", "friendlyarm"),
    "raspberry pi": ("raspberry pi", "raspberrypi", "rpi"),
}


def _validate_path_segment(label: str, value: str) -> str:
    cleaned = value.strip()
    if not cleaned or ".." in cleaned or not _SAFE_SEGMENT_RE.match(cleaned):
        raise ValueError(f"Invalid ASU {label} segment: {value!r}")
    return cleaned


def parse_full_target(full_target: str) -> tuple[str, str]:
    cleaned = full_target.strip()
    if not cleaned or cleaned.startswith("/") or cleaned.endswith("/"):
        raise ValueError(f"Invalid target {full_target!r}; expected 'target/subtarget'.")
    parts = cleaned.split("/")
    if len(parts) != 2:
        raise ValueError(f"Invalid target {full_target!r}; expected 'target/subtarget'.")
    return _validate_path_segment("target", parts[0]), _validate_path_segment("subtarget", parts[1])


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


def _norm_tokens(text: str) -> list[str]:
    return [tok for tok in _ALNUM_RE.split(text.lower()) if tok]


def _format_profile_title(profile_id: str, profile_data: dict[str, Any]) -> str:
    titles = profile_data.get("titles", [])
    if isinstance(titles, list):
        for title in titles:
            if isinstance(title, dict):
                if title.get("title"):
                    return str(title["title"])
                parts = [
                    str(title.get("vendor", "")).strip(),
                    str(title.get("model", "")).strip(),
                    str(title.get("variant", "")).strip(),
                ]
                joined = " ".join(p for p in parts if p)
                if joined:
                    return joined
    return profile_id


def _find_candidate_profiles(
    profiles_json: dict[str, Any],
    *,
    brand: str = "",
    model: str = "",
    revision: str = "",
    profile_hint: str = "",
) -> list[ProfileCandidate]:
    profiles = profiles_json.get("profiles", {})
    if not isinstance(profiles, dict) or not profiles:
        return []

    model_tokens = _norm_tokens(model)
    brand_lower = brand.strip().lower()
    brand_variants = _VENDOR_ALIASES.get(brand_lower, (brand_lower,) if brand_lower else ())
    brand_token_sets = [_norm_tokens(v) for v in brand_variants if v]
    rev_tokens = _norm_tokens(revision)

    if not model_tokens and profile_hint:
        hint_tokens = _norm_tokens(profile_hint)
        if len(hint_tokens) >= 2:
            brand_token_sets = [[hint_tokens[0]]]
            model_tokens = hint_tokens[1:]
        elif hint_tokens:
            model_tokens = hint_tokens

    if not model_tokens:
        return []

    broad_matches: list[tuple[str, dict[str, Any], str]] = []
    rev_matches: list[tuple[str, dict[str, Any], str]] = []

    for pid, pdata in profiles.items():
        if not isinstance(pdata, dict):
            continue
        title_str = _format_profile_title(pid, pdata)
        supported = " ".join(str(x) for x in pdata.get("supported_devices", []) if x)
        haystack = " ".join(_norm_tokens(f"{pid} {title_str} {supported}"))

        if not all(tok in haystack for tok in model_tokens):
            continue
        if brand_token_sets and not any(
            all(btok in haystack for btok in bset) for bset in brand_token_sets
        ):
            continue

        broad_matches.append((pid, pdata, title_str))
        if rev_tokens and all(rtok in haystack for rtok in rev_tokens):
            rev_matches.append((pid, pdata, title_str))

    chosen = rev_matches if rev_matches else broad_matches
    return [
        ProfileCandidate(
            id=pid,
            label=f"{title_str} ({pid})" if title_str != pid else pid,
            layout="ubootmod" if "ubootmod" in pid else "",
        )
        for pid, _pdata, title_str in chosen
    ]


class AsuMetadataService:
    """Caches and queries OpenWrt Attended Sysupgrade (ASU) v1 metadata endpoints."""

    def __init__(
        self,
        cache_dir: Path,
        base_url: str,
        ttl_seconds: int = 86400,
        downloads_url: str = "https://downloads.openwrt.org",
        extra_base_urls: list[str] | None = None,
        extra_downloads_urls: list[str] | None = None,
        local_mirror_dir: Path | None = None,
        source_priority: str = "remote_first",
        http_timeout_sec: float = 20.0,
    ) -> None:
        self.cache_dir = cache_dir
        self.base_url = base_url.rstrip("/")
        self.extra_base_urls = [u.strip().rstrip("/") for u in (extra_base_urls or []) if u and u.strip()]
        self.ttl_seconds = ttl_seconds
        self.downloads_url = downloads_url.rstrip("/")
        self.extra_downloads_urls = [
            u.strip().rstrip("/") for u in (extra_downloads_urls or []) if u and u.strip()
        ]
        self.local_mirror_dir = local_mirror_dir
        self.source_priority = (
            source_priority
            if source_priority in ("remote_first", "local_first", "local_only")
            else "remote_first"
        )
        self.http_timeout_sec = max(2.0, float(http_timeout_sec))
        self._last_overview_source = "asu_live"

    def _effective_urls(self, urls: list[str]) -> list[str]:
        cleaned: list[str] = []
        seen: set[str] = set()
        for raw in urls:
            u = raw.strip().rstrip("/")
            if not u or u in seen:
                continue
            if self.source_priority == "local_only" and _is_public_openwrt_url(u):
                continue
            seen.add(u)
            cleaned.append(u)
        return cleaned

    def _read_cache(self, path: Path, force_refresh: bool) -> dict[str, Any] | None:
        if force_refresh or not path.exists():
            return None
        if (time.time() - path.stat().st_mtime) > self.ttl_seconds:
            return None
        return json.loads(path.read_text(encoding="utf-8"))

    def _read_stale_cache(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return data if isinstance(data, dict) else None

    def _write_cache(self, path: Path, data: dict[str, Any]) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data), encoding="utf-8")
        tmp.replace(path)

    def _set_overview_source(self, source: str) -> None:
        self._last_overview_source = source
        try:
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            (self.cache_dir / ".overview_source").write_text(source, encoding="utf-8")
        except OSError:
            pass

    def _get_overview_source(self) -> str:
        sidecar = self.cache_dir / ".overview_source"
        if sidecar.is_file():
            try:
                val = sidecar.read_text(encoding="utf-8").strip()
                if val in ("asu_live", "local_mirror"):
                    return val
            except OSError:
                pass
        return self._last_overview_source

    def _read_json_dict(self, path: Path) -> dict[str, Any] | None:
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        return raw if isinstance(raw, dict) else None

    def _read_local_overview(self) -> dict[str, Any] | None:
        if not self.local_mirror_dir or not self.local_mirror_dir.is_dir():
            return None
        for candidate in (
            self.local_mirror_dir / "overview.json",
            self.local_mirror_dir / "json" / "v1" / "overview.json",
        ):
            data = self._read_json_dict(candidate)
            if data is not None:
                return data
        return None

    def _read_local_target_profiles(
        self,
        rel_path: str,
        version: str,
        target: str,
        subtarget: str,
    ) -> dict[str, Any] | None:
        if not self.local_mirror_dir or not self.local_mirror_dir.is_dir():
            return None
        candidates = (
            self.local_mirror_dir / rel_path,
            self.local_mirror_dir / "json" / "v1" / rel_path,
            self.local_mirror_dir / "profiles" / version / f"{target}_{subtarget}.json",
            self.local_mirror_dir / "asu" / "profiles" / version / f"{target}_{subtarget}.json",
        )
        for candidate in candidates:
            data = self._read_json_dict(candidate)
            if data is not None:
                return data
        return None

    def _read_local_package_index(
        self,
        safe_ver: str,
        safe_arch: str,
    ) -> dict[str, PackageMeta] | None:
        if not self.local_mirror_dir or not self.local_mirror_dir.is_dir():
            return None

        pre_parsed = self._read_json_dict(
            self.local_mirror_dir / "pkg_index" / safe_ver / f"{safe_arch}.json"
        )
        if pre_parsed:
            try:
                return {str(k): PackageMeta.model_validate(v) for k, v in pre_parsed.items()}
            except ValueError:
                pass

        prefix = "snapshots" if safe_ver.upper() == "SNAPSHOT" else f"releases/{safe_ver}"
        pm = detect_package_manager(safe_ver)
        feed_dirs = (
            self.local_mirror_dir / prefix / "packages" / safe_arch / "base",
            self.local_mirror_dir / "packages" / safe_ver / safe_arch / "base",
            self.local_mirror_dir / "packages" / safe_arch,
        )
        for feed_dir in feed_dirs:
            if not feed_dir.is_dir():
                continue
            if pm == PackageManagerType.OPKG:
                for name in ("Packages.gz", "Packages"):
                    fpath = feed_dir / name
                    if not fpath.is_file():
                        continue
                    try:
                        raw_bytes = fpath.read_bytes()
                        raw_text = (
                            gzip.decompress(raw_bytes).decode("utf-8", errors="replace")
                            if name.endswith(".gz")
                            else raw_bytes.decode("utf-8", errors="replace")
                        )
                        parsed = parse_opkg_packages(raw_text)
                        if parsed:
                            return parsed
                    except (OSError, EOFError, gzip.BadGzipFile, ValueError):
                        continue
            else:
                for name in ("APKINDEX.tar.gz", "APKINDEX"):
                    fpath = feed_dir / name
                    if not fpath.is_file():
                        continue
                    try:
                        if name.endswith(".tar.gz"):
                            with tarfile.open(fpath, mode="r:gz") as tf:
                                member = next(
                                    (
                                        m
                                        for m in tf.getmembers()
                                        if m.isfile() and m.name.endswith("APKINDEX")
                                    ),
                                    None,
                                )
                                if member is None:
                                    continue
                                fobj = tf.extractfile(member)
                                raw_text = fobj.read().decode("utf-8", errors="replace") if fobj else ""
                        else:
                            raw_text = fpath.read_text(encoding="utf-8", errors="replace")
                        parsed = parse_apk_index(raw_text)
                        if parsed:
                            return parsed
                    except (OSError, EOFError, tarfile.TarError, ValueError):
                        continue
        return None

    def get_cached_target_profiles(
        self,
        version: str,
        target: str,
        subtarget: str,
    ) -> dict[str, Any] | None:
        safe_ver = _validate_path_segment("version", version)
        safe_target = _validate_path_segment("target", target)
        safe_subtarget = _validate_path_segment("subtarget", subtarget)
        cache_file = self.cache_dir / "profiles" / safe_ver / f"{safe_target}_{safe_subtarget}.json"
        return self._read_cache(cache_file, force_refresh=False)

    async def get_overview(
        self,
        force_refresh: bool = False,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        cache_file = self.cache_dir / "overview.json"
        cached = self._read_cache(cache_file, force_refresh)
        if cached is not None:
            self._last_overview_source = self._get_overview_source()
            return cached

        if self.source_priority in ("local_first", "local_only"):
            local_data = self._read_local_overview()
            if local_data is not None:
                self._write_cache(cache_file, local_data)
                self._set_overview_source("local_mirror")
                return local_data

        urls = self._effective_urls([self.base_url, *self.extra_base_urls])
        data: dict[str, Any] | None = None
        last_exc: Exception | None = None
        if urls:
            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(
                timeout=self.http_timeout_sec, follow_redirects=True
            )
            try:
                for base in urls:
                    try:
                        response = await client.get(f"{base}/json/v1/overview.json")
                        response.raise_for_status()
                        parsed = response.json()
                        if isinstance(parsed, dict):
                            data = parsed
                            self._set_overview_source("asu_live")
                            break
                    except (httpx.HTTPError, ValueError) as exc:
                        last_exc = exc
                        continue
            finally:
                if owns_client:
                    await client.aclose()

        if data is not None:
            self._write_cache(cache_file, data)
            return data

        if self.source_priority == "remote_first":
            local_data = self._read_local_overview()
            if local_data is not None:
                self._write_cache(cache_file, local_data)
                self._set_overview_source("local_mirror")
                return local_data

        if not force_refresh:
            stale = self._read_stale_cache(cache_file)
            if isinstance(stale, dict):
                return stale

        if isinstance(last_exc, httpx.HTTPError):
            raise last_exc
        if last_exc is not None:
            raise httpx.ConnectError(str(last_exc)) from last_exc
        raise httpx.ConnectError("No ASU overview sources reachable under current source_priority.")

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
                source = (
                    "local_mirror"
                    if self._get_overview_source() == "local_mirror"
                    else "asu_live"
                )
                return {"source": source, "branches": branches}
        except (httpx.HTTPError, ValueError, OSError):
            pass
        return {"source": "fallback", "branches": FALLBACK_RELEASE_BRANCHES}

    async def get_target_profiles(
        self,
        version: str,
        target: str,
        subtarget: str,
        force_refresh: bool = False,
        http_client: httpx.AsyncClient | None = None,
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

        if self.source_priority in ("local_first", "local_only"):
            local_data = self._read_local_target_profiles(
                rel_path, safe_ver, safe_target, safe_subtarget
            )
            if local_data is not None:
                self._write_cache(cache_file, local_data)
                return local_data

        cached_overview = self._read_cache(self.cache_dir / "overview.json", False)
        upstream_url = (
            str(cached_overview.get("upstream_url", "")).rstrip("/")
            if isinstance(cached_overview, dict)
            else ""
        )

        raw_candidates: list[str] = []
        for dl_base in self._effective_urls([self.downloads_url, *self.extra_downloads_urls]):
            if (
                dl_base != "https://downloads.openwrt.org"
                or "sysupgrade.openwrt.org" in self.base_url
                or bool(self.extra_downloads_urls)
            ):
                raw_candidates.append(f"{dl_base}/{rel_path}")
        if upstream_url and (
            self.source_priority != "local_only" or not _is_public_openwrt_url(upstream_url)
        ):
            raw_candidates.append(f"{upstream_url}/{rel_path}")
        for asu_base in self._effective_urls([self.base_url, *self.extra_base_urls]):
            raw_candidates.append(f"{asu_base}/json/v1/{rel_path}")

        candidate_urls = list(dict.fromkeys(raw_candidates))
        data: dict[str, Any] | None = None
        last_resp: httpx.Response | None = None
        last_exc: Exception | None = None
        if candidate_urls:
            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(
                timeout=self.http_timeout_sec, follow_redirects=True
            )
            try:
                for idx, url in enumerate(candidate_urls):
                    try:
                        response = await client.get(url)
                        last_resp = response
                        if (
                            response.status_code in (404, 429) or response.status_code >= 500
                        ) and idx < len(candidate_urls) - 1:
                            continue
                        response.raise_for_status()
                        parsed = response.json()
                        if isinstance(parsed, dict):
                            data = parsed
                            break
                    except (httpx.HTTPError, ValueError) as exc:
                        last_exc = exc
                        continue
            finally:
                if owns_client:
                    await client.aclose()

        if data is None and self.source_priority == "remote_first":
            local_data = self._read_local_target_profiles(
                rel_path, safe_ver, safe_target, safe_subtarget
            )
            if local_data is not None:
                data = local_data

        if data is None and not force_refresh:
            stale = self._read_stale_cache(cache_file)
            if isinstance(stale, dict):
                return stale

        if data is None:
            if last_resp is not None and not last_resp.is_success:
                last_resp.raise_for_status()
            if isinstance(last_exc, httpx.HTTPError):
                raise last_exc
            if last_exc is not None:
                raise httpx.ConnectError(str(last_exc)) from last_exc
            raise httpx.ConnectError(
                "No target profile sources reachable under current source_priority."
            )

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

    async def resolve_or_validate_profile(
        self,
        version: str,
        target: str,
        subtarget: str,
        *,
        profile: str = "",
        brand: str = "",
        model: str = "",
        revision: str = "",
        force_refresh: bool = False,
        http_client: httpx.AsyncClient | None = None,
    ) -> ProfileLookupResponse:
        safe_ver = _validate_path_segment("version", version)
        safe_target = _validate_path_segment("target", target)
        safe_subtarget = _validate_path_segment("subtarget", subtarget)
        full_target = f"{safe_target}/{safe_subtarget}"
        cleaned_profile = profile.strip()
        if cleaned_profile:
            cleaned_profile = _validate_path_segment("profile", cleaned_profile)

        try:
            profiles_json = await self.get_target_profiles(
                safe_ver,
                safe_target,
                safe_subtarget,
                force_refresh=force_refresh,
                http_client=http_client,
            )
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code == 404:
                return ProfileLookupResponse(
                    status="unsupported_in_release",
                    profile="",
                    target=full_target,
                    detail=f"Target {full_target} is not published for OpenWrt {safe_ver}.",
                )
            return ProfileLookupResponse(
                status="offline_unverified",
                profile=cleaned_profile,
                target=full_target,
                detail=f"Unable to reach OpenWrt profile metadata for {safe_ver} ({full_target}); selection is unverified offline.",
            )
        except (httpx.HTTPError, OSError, ValueError):
            return ProfileLookupResponse(
                status="offline_unverified",
                profile=cleaned_profile,
                target=full_target,
                detail=f"Unable to reach OpenWrt profile metadata for {safe_ver} ({full_target}); selection is unverified offline.",
            )

        if cleaned_profile:
            summary = self.extract_profile_summary(profiles_json, cleaned_profile)
            if summary is not None:
                return ProfileLookupResponse(
                    status="verified",
                    profile=cleaned_profile,
                    target=full_target,
                    arch_packages=str(summary.get("arch_packages", "")),
                    default_packages=list(summary.get("default_packages", [])),
                    detail=f"Verified profile '{cleaned_profile}' in OpenWrt {safe_ver} ({full_target}).",
                )
            candidates = _find_candidate_profiles(
                profiles_json,
                brand=brand,
                model=model,
                revision=revision,
                profile_hint=cleaned_profile,
            )
            return ProfileLookupResponse(
                status="unsupported_in_release",
                profile="",
                target=full_target,
                candidates=candidates,
                detail=f"Profile '{cleaned_profile}' is not in OpenWrt {safe_ver} ({full_target}).",
            )

        candidates = _find_candidate_profiles(
            profiles_json,
            brand=brand,
            model=model,
            revision=revision,
        )
        if len(candidates) == 1:
            chosen = candidates[0]
            summary = self.extract_profile_summary(profiles_json, chosen.id) or {}
            return ProfileLookupResponse(
                status="verified",
                profile=chosen.id,
                target=full_target,
                arch_packages=str(summary.get("arch_packages", "")),
                default_packages=list(summary.get("default_packages", [])),
                detail=f"Matched canonical profile '{chosen.id}' in OpenWrt {safe_ver}.",
            )
        if len(candidates) > 1:
            return ProfileLookupResponse(
                status="ambiguous",
                profile="",
                target=full_target,
                candidates=candidates,
                detail=f"Multiple installation layouts match {brand} {model} in OpenWrt {safe_ver}; choose one.",
            )
        return ProfileLookupResponse(
            status="unsupported_in_release",
            profile="",
            target=full_target,
            detail=f"No matching profile found for {brand} {model} in OpenWrt {safe_ver} ({full_target}).",
        )

    def get_cached_package_index(
        self,
        version: str,
        arch_packages: str,
    ) -> dict[str, PackageMeta] | None:
        if not version.strip() or not arch_packages.strip():
            return None
        try:
            safe_ver = _validate_path_segment("version", version)
            safe_arch = _validate_path_segment("arch", arch_packages)
        except ValueError:
            return None
        cache_file = self.cache_dir / "pkg_index" / safe_ver / f"{safe_arch}.json"
        cached = self._read_cache(cache_file, force_refresh=False)
        if not isinstance(cached, dict) or not cached:
            return None
        return {str(k): PackageMeta.model_validate(v) for k, v in cached.items()}

    async def get_package_index(
        self,
        version: str,
        arch_packages: str,
        force_refresh: bool = False,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, PackageMeta] | None:
        if not version.strip() or not arch_packages.strip():
            return None
        try:
            safe_ver = _validate_path_segment("version", version)
            safe_arch = _validate_path_segment("arch", arch_packages)
        except ValueError:
            return None

        cache_file = self.cache_dir / "pkg_index" / safe_ver / f"{safe_arch}.json"
        if not force_refresh:
            cached = self.get_cached_package_index(safe_ver, safe_arch)
            if cached is not None:
                return cached

        if self.source_priority in ("local_first", "local_only"):
            local_parsed = self._read_local_package_index(safe_ver, safe_arch)
            if local_parsed:
                self._write_cache(
                    cache_file,
                    {k: v.model_dump(mode="json") for k, v in local_parsed.items()},
                )
                return local_parsed

        download_bases = self._effective_urls([self.downloads_url, *self.extra_downloads_urls])
        if (
            http_client is None
            and self.downloads_url == "https://downloads.openwrt.org"
            and not self.extra_downloads_urls
            and "sysupgrade.openwrt.org" not in self.base_url
        ):
            download_bases = [u for u in download_bases if u != "https://downloads.openwrt.org"]

        prefix = "snapshots" if safe_ver.upper() == "SNAPSHOT" else f"releases/{safe_ver}"
        pm = detect_package_manager(safe_ver)
        parsed: dict[str, PackageMeta] = {}

        if download_bases:
            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(
                timeout=self.http_timeout_sec, follow_redirects=True
            )
            try:
                for dl_base in download_bases:
                    feed_base = f"{dl_base}/{prefix}/packages/{safe_arch}/base"
                    if pm == PackageManagerType.OPKG:
                        for rel in ("Packages.gz", "Packages"):
                            try:
                                resp = await client.get(f"{feed_base}/{rel}")
                                if resp.status_code == 404:
                                    continue
                                resp.raise_for_status()
                                raw_text = (
                                    gzip.decompress(resp.content).decode("utf-8", errors="replace")
                                    if rel.endswith(".gz")
                                    else resp.text
                                )
                                parsed = parse_opkg_packages(raw_text)
                                if parsed:
                                    break
                            except (httpx.HTTPError, OSError, EOFError, gzip.BadGzipFile, ValueError):
                                continue
                    else:
                        for rel in ("APKINDEX.tar.gz", "APKINDEX"):
                            try:
                                resp = await client.get(f"{feed_base}/{rel}")
                                if resp.status_code == 404:
                                    continue
                                resp.raise_for_status()
                                if rel.endswith(".tar.gz"):
                                    with tarfile.open(
                                        fileobj=io.BytesIO(resp.content), mode="r:gz"
                                    ) as tf:
                                        member = next(
                                            (
                                                m
                                                for m in tf.getmembers()
                                                if m.isfile() and m.name.endswith("APKINDEX")
                                            ),
                                            None,
                                        )
                                        if member is None:
                                            continue
                                        fobj = tf.extractfile(member)
                                        raw_text = (
                                            fobj.read().decode("utf-8", errors="replace")
                                            if fobj
                                            else ""
                                        )
                                else:
                                    raw_text = resp.text
                                parsed = parse_apk_index(raw_text)
                                if parsed:
                                    break
                            except (httpx.HTTPError, OSError, EOFError, tarfile.TarError, ValueError):
                                continue
                    if parsed:
                        break
            finally:
                if owns_client:
                    await client.aclose()

        if not parsed and self.source_priority == "remote_first":
            local_parsed = self._read_local_package_index(safe_ver, safe_arch)
            if local_parsed:
                parsed = local_parsed

        if not parsed:
            if not force_refresh:
                stale = self._read_stale_cache(cache_file)
                if isinstance(stale, dict) and stale:
                    try:
                        return {str(k): PackageMeta.model_validate(v) for k, v in stale.items()}
                    except ValueError:
                        pass
            return None

        self._write_cache(
            cache_file,
            {k: v.model_dump(mode="json") for k, v in parsed.items()},
        )
        return parsed
