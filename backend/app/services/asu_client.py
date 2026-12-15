from __future__ import annotations

import gzip
import io
import json
import re
import tarfile
import time
from pathlib import Path
from typing import Any

import httpx

from app.schemas.builder import PackageMeta, ProfileCandidate, ProfileLookupResponse
from app.schemas.enums import PackageManagerType
from app.services.pkg_index import detect_package_manager, parse_apk_index, parse_opkg_packages

_SEMVER_RE = re.compile(r"(\d+)\.(\d+)(?:\.(\d+))?")
_SAFE_SEGMENT_RE = re.compile(r"^[A-Za-z0-9._-]+$")
_ALNUM_RE = re.compile(r"[^a-z0-9]+")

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
    ) -> None:
        self.cache_dir = cache_dir
        self.base_url = base_url.rstrip("/")
        self.ttl_seconds = ttl_seconds
        self.downloads_url = downloads_url.rstrip("/")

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
            return cached

        url = f"{self.base_url}/json/v1/overview.json"
        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=30.0, follow_redirects=True)
        try:
            response = await client.get(url)
            response.raise_for_status()
            data = response.json()
        finally:
            if owns_client:
                await client.aclose()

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
        cached_overview = self._read_cache(self.cache_dir / "overview.json", False)
        upstream_url = (
            str(cached_overview.get("upstream_url", "")).rstrip("/")
            if isinstance(cached_overview, dict)
            else ""
        )

        candidate_urls: list[str] = []
        if self.downloads_url and (
            self.downloads_url != "https://downloads.openwrt.org"
            or "sysupgrade.openwrt.org" in self.base_url
        ):
            candidate_urls.append(f"{self.downloads_url}/{rel_path}")
        if upstream_url:
            candidate_urls.append(f"{upstream_url}/{rel_path}")
        candidate_urls.append(f"{self.base_url}/json/v1/{rel_path}")

        data: dict[str, Any] | None = None
        last_resp: httpx.Response | None = None
        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=30.0, follow_redirects=True)
        try:
            for url in dict.fromkeys(candidate_urls):
                response = await client.get(url)
                last_resp = response
                if response.status_code == 404 and url != candidate_urls[-1]:
                    continue
                response.raise_for_status()
                data = response.json()
                break
        finally:
            if owns_client:
                await client.aclose()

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

        if (
            http_client is None
            and self.downloads_url == "https://downloads.openwrt.org"
            and "sysupgrade.openwrt.org" not in self.base_url
        ):
            return None

        prefix = "snapshots" if safe_ver.upper() == "SNAPSHOT" else f"releases/{safe_ver}"
        feed_base = f"{self.downloads_url}/{prefix}/packages/{safe_arch}/base"
        pm = detect_package_manager(safe_ver)

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=30.0, follow_redirects=True)
        parsed: dict[str, PackageMeta] = {}
        try:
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
                            with tarfile.open(fileobj=io.BytesIO(resp.content), mode="r:gz") as tf:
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
                            raw_text = resp.text
                        parsed = parse_apk_index(raw_text)
                        if parsed:
                            break
                    except (httpx.HTTPError, OSError, EOFError, tarfile.TarError, ValueError):
                        continue
        finally:
            if owns_client:
                await client.aclose()

        if not parsed:
            return None

        self._write_cache(
            cache_file,
            {k: v.model_dump(mode="json") for k, v in parsed.items()},
        )
        return parsed
