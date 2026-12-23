from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from app.schemas.builder import ProfileCandidate, TohDevice, TohSearchResponse


def _is_public_openwrt_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "openwrt.org" or host.endswith(".openwrt.org")

_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_CUDY_3000_RE = re.compile(r"\b(WR3000|TR3000|RE3000)", re.IGNORECASE)
_KEY_NORM_RE = re.compile(r"[^a-z0-9]")

SEED_FILE = Path(__file__).resolve().parents[1] / "data" / "toh_seed.json"
PROFILE_MAPPINGS_FILE = Path(__file__).resolve().parents[1] / "data" / "profile_mappings.json"


def _load_profile_mappings(
    mapping_path: Path = PROFILE_MAPPINGS_FILE,
) -> dict[tuple[str, str, str, str, str], dict[str, Any]]:
    if not mapping_path.exists():
        return {}
    try:
        raw = json.loads(mapping_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, list):
        return {}
    mappings: dict[tuple[str, str, str, str, str], dict[str, Any]] = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = (
            _to_str(item.get("brand")).lower(),
            _to_str(item.get("model")).lower(),
            _to_str(item.get("version")).lower(),
            _to_str(item.get("target")).lower(),
            _to_str(item.get("subtarget")).lower(),
        )
        mappings[key] = item
    return mappings


def _norm_key(key: str) -> str:
    return _KEY_NORM_RE.sub("", str(key).lower())


def _to_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        return ", ".join(str(v) for v in val if v is not None)
    return str(val).strip()


def _to_float_mb(val: Any) -> float | None:
    text = _to_str(val)
    if not text:
        return None
    match = _NUM_RE.search(text)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None


def _parse_candidates(raw: Any) -> list[ProfileCandidate]:
    if not isinstance(raw, list):
        return []
    candidates: list[ProfileCandidate] = []
    for item in raw:
        if isinstance(item, ProfileCandidate):
            candidates.append(item)
        elif isinstance(item, dict) and item.get("id"):
            candidates.append(
                ProfileCandidate(
                    id=_to_str(item.get("id")),
                    label=_to_str(item.get("label")) or _to_str(item.get("id")),
                    layout=_to_str(item.get("layout")),
                )
            )
    return candidates


def _build_device_warnings(device: TohDevice) -> list[str]:
    warnings: list[str] = []
    if device.flash_mb is not None and device.flash_mb <= 8:
        warnings.append(
            f"Low flash ({device.flash_mb:g} MB): constrained storage, avoid heavy packages."
        )
    if device.ram_mb is not None and device.ram_mb <= 64:
        warnings.append(
            f"Low RAM ({device.ram_mb:g} MB): limited headroom for LuCI or mesh daemons."
        )
    if device.brand.lower() == "cudy" and _CUDY_3000_RE.search(device.model):
        warnings.append(
            "Hardware revision notice: late-2025 Cudy 3000-series units with F50L1G41LC SPI-NAND flash require OpenWrt >= 24.10.5."
        )
    if device.profile_status == "ambiguous":
        warnings.append(
            "Multiple installation layouts exist for this hardware; select the matching layout variant before building."
        )
    return warnings


def _device_key(dev: TohDevice) -> tuple[str, str, str, str, str]:
    return (
        dev.brand.lower().strip(),
        dev.model.lower().strip(),
        dev.version.lower().strip(),
        dev.target.lower().strip(),
        dev.subtarget.lower().strip(),
    )


def _device_to_canonical_dict(dev: TohDevice) -> dict[str, Any]:
    return {
        "brand": dev.brand,
        "model": dev.model,
        "version": dev.version,
        "target": dev.target,
        "subtarget": dev.subtarget,
        "packagearchitecture": dev.package_architecture,
        "flashmb": dev.flash_mb,
        "rammb": dev.ram_mb,
        "wlanhardware": dev.wlan_hardware,
        "fccid": dev.fcc_id,
        "supportedcurrentrel": dev.supported_current_rel,
        "devicepage": dev.device_page,
        "comments": dev.comments,
        "installationmethod": dev.installation_method,
        "recoverymethod": dev.recovery_method,
        "asu_profile": dev.asu_profile,
        "install_layout": dev.install_layout,
        "reviewed_release": dev.reviewed_release,
        "profile_status": dev.profile_status,
        "candidate_profiles": [c.model_dump() for c in dev.candidate_profiles],
    }


_REVIEWED_MAPPINGS = _load_profile_mappings()


class TohService:
    """Caches, incrementally diffs, and searches OpenWrt's Table of Hardware (toh.json)."""

    def __init__(
        self,
        cache_path: Path,
        toh_url: str,
        ttl_seconds: int = 86400,
        seed_path: Path | None = None,
        extra_toh_urls: list[str] | None = None,
        local_toh_db_path: Path | None = None,
        source_priority: str = "remote_first",
        http_timeout_sec: float = 60.0,
    ) -> None:
        self.cache_path = cache_path
        self.meta_path = cache_path.with_name("toh_meta.json")
        self.toh_url = toh_url.strip()
        self.extra_toh_urls = [u.strip() for u in (extra_toh_urls or []) if u and u.strip()]
        self.ttl_seconds = ttl_seconds
        self.seed_path = seed_path if seed_path is not None else SEED_FILE
        self.local_toh_db_path = local_toh_db_path
        self.source_priority = (
            source_priority
            if source_priority in ("remote_first", "local_first", "local_only")
            else "remote_first"
        )
        self.http_timeout_sec = max(2.0, float(http_timeout_sec))

    def _effective_toh_urls(self) -> list[str]:
        urls: list[str] = []
        seen: set[str] = set()
        for raw in [self.toh_url, *self.extra_toh_urls]:
            u = raw.strip()
            if not u or u in seen:
                continue
            if self.source_priority == "local_only" and _is_public_openwrt_url(u):
                continue
            seen.add(u)
            urls.append(u)
        return urls

    @staticmethod
    def parse_toh_json(raw: Any) -> list[TohDevice]:
        """Parse all OpenWrt toh.json shapes:
        1. {'columns': {'brand': 0, ...}, 'entries': [[...], ...]}  (live OpenWrt toh.json)
        2. {'columns': ['brand', ...], 'entries': [[...], ...]}     (positional list)
        3. {'entries': [{'brand': ...}, ...]} or [{'brand': ...}]   (object list)
        """
        rows: list[dict[str, Any]] = []

        if isinstance(raw, dict) and "entries" in raw:
            entries = raw["entries"]
            cols = raw.get("columns")
            if isinstance(cols, dict):
                col_index = {_norm_key(k): int(v) for k, v in cols.items() if isinstance(v, int)}
                for entry in entries:
                    if isinstance(entry, list):
                        rows.append(
                            {
                                col_name: entry[idx]
                                for col_name, idx in col_index.items()
                                if 0 <= idx < len(entry)
                            }
                        )
                    elif isinstance(entry, dict):
                        rows.append({_norm_key(k): v for k, v in entry.items()})
            elif isinstance(cols, list):
                norm_cols = [
                    _norm_key(c["name"] if isinstance(c, dict) and "name" in c else c)
                    for c in cols
                ]
                for entry in entries:
                    if isinstance(entry, list):
                        rows.append(
                            {
                                norm_cols[i]: entry[i]
                                for i in range(min(len(norm_cols), len(entry)))
                            }
                        )
                    elif isinstance(entry, dict):
                        rows.append({_norm_key(k): v for k, v in entry.items()})
            else:
                for entry in entries:
                    if isinstance(entry, dict):
                        rows.append({_norm_key(k): v for k, v in entry.items()})
        elif isinstance(raw, list):
            for entry in raw:
                if isinstance(entry, dict):
                    rows.append({_norm_key(k): v for k, v in entry.items()})

        devices: list[TohDevice] = []
        for row in rows:
            dev = TohDevice(
                brand=_to_str(row.get("brand")),
                model=_to_str(row.get("model")),
                version=_to_str(row.get("version")),
                target=_to_str(row.get("target")),
                subtarget=_to_str(row.get("subtarget")),
                package_architecture=_to_str(row.get("packagearchitecture")),
                flash_mb=_to_float_mb(row.get("flashmb")),
                ram_mb=_to_float_mb(row.get("rammb")),
                wlan_hardware=_to_str(row.get("wlanhardware")),
                fcc_id=_to_str(row.get("fccid")),
                supported_current_rel=_to_str(row.get("supportedcurrentrel")),
                device_page=_to_str(row.get("devicepage")),
                comments=_to_str(row.get("comments")),
                installation_method=_to_str(row.get("installationmethod")),
                recovery_method=_to_str(row.get("recoverymethod")),
            )
            if not (dev.brand or dev.model):
                continue

            row_status = _to_str(row.get("profilestatus"))
            row_profile = _to_str(row.get("asuprofile"))
            row_layout = _to_str(row.get("installlayout"))
            row_rel = _to_str(row.get("reviewedrelease"))
            row_cands = _parse_candidates(row.get("candidateprofiles"))

            reviewed = _REVIEWED_MAPPINGS.get(_device_key(dev))
            if reviewed is not None:
                dev.asu_profile = row_profile or _to_str(reviewed.get("asu_profile"))
                dev.install_layout = row_layout or _to_str(reviewed.get("install_layout"))
                dev.reviewed_release = row_rel or _to_str(reviewed.get("reviewed_release"))
                status_val = row_status or _to_str(reviewed.get("profile_status")) or "verified"
                dev.profile_status = (
                    status_val
                    if status_val in ("verified", "ambiguous", "unverified")
                    else "unverified"
                )
                dev.candidate_profiles = row_cands or _parse_candidates(
                    reviewed.get("candidate_profiles")
                )
            else:
                dev.asu_profile = row_profile
                dev.install_layout = row_layout
                dev.reviewed_release = row_rel
                if row_status in ("verified", "ambiguous", "unverified"):
                    dev.profile_status = row_status  # type: ignore[assignment]
                elif row_profile:
                    dev.profile_status = "verified"
                else:
                    dev.profile_status = "unverified"
                dev.candidate_profiles = row_cands

            dev.warnings = _build_device_warnings(dev)
            devices.append(dev)
        return devices

    def _read_meta(self) -> dict[str, Any]:
        if not self.meta_path.exists():
            return {}
        try:
            return json.loads(self.meta_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_meta(self, meta: dict[str, Any]) -> None:
        self.meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, indent=2), encoding="utf-8")
        tmp.replace(self.meta_path)

    def _write_devices_cache(self, devices: list[TohDevice]) -> None:
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = [_device_to_canonical_dict(d) for d in devices]
        tmp = self.cache_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        tmp.replace(self.cache_path)

    def is_cache_fresh(self) -> bool:
        if not self.cache_path.exists():
            return False
        age = time.time() - self.cache_path.stat().st_mtime
        return age <= self.ttl_seconds

    def get_status(self) -> dict[str, Any]:
        devices = self.load_cached()
        meta = self._read_meta()
        return {
            "total_cached": len(devices),
            "source": meta.get("source", "seed" if not self.cache_path.exists() else "local_cache"),
            "last_synced_at": meta.get("last_synced_at"),
            "last_checked_at": meta.get("last_checked_at"),
            "last_added_count": meta.get("last_added_count", 0),
            "last_updated_count": meta.get("last_updated_count", 0),
            "cache_fresh": self.is_cache_fresh(),
        }

    def _merge_devices_into_cache(
        self,
        incoming_devices: list[TohDevice],
        *,
        source_label: str,
        etag: str | None = None,
        last_modified: str | None = None,
        sync_source_url: str | None = None,
    ) -> dict[str, Any]:
        now_iso = datetime.now(UTC).isoformat()
        meta = self._read_meta()
        existing_devices = self.load_cached()
        existing_map = {_device_key(d): _device_to_canonical_dict(d) for d in existing_devices}

        added = 0
        updated = 0
        for dev in incoming_devices:
            key = _device_key(dev)
            canonical = _device_to_canonical_dict(dev)
            if key not in existing_map:
                existing_map[key] = canonical
                added += 1
            else:
                prev_entry = existing_map[key]
                if prev_entry.get("profile_status") in ("verified", "ambiguous"):
                    if not canonical.get("asu_profile") and prev_entry.get("asu_profile"):
                        canonical["asu_profile"] = prev_entry["asu_profile"]
                    if not canonical.get("install_layout") and prev_entry.get("install_layout"):
                        canonical["install_layout"] = prev_entry["install_layout"]
                    if not canonical.get("reviewed_release") and prev_entry.get("reviewed_release"):
                        canonical["reviewed_release"] = prev_entry["reviewed_release"]
                    if canonical.get("profile_status") == "unverified":
                        canonical["profile_status"] = prev_entry["profile_status"]
                    if not canonical.get("candidate_profiles") and prev_entry.get("candidate_profiles"):
                        canonical["candidate_profiles"] = prev_entry["candidate_profiles"]
                if prev_entry != canonical:
                    existing_map[key] = canonical
                    updated += 1

        merged_devices = self.parse_toh_json(list(existing_map.values()))
        self._write_devices_cache(merged_devices)

        new_meta: dict[str, Any] = {
            "etag": etag if etag is not None else meta.get("etag"),
            "last_modified": last_modified if last_modified is not None else meta.get("last_modified"),
            "last_synced_at": now_iso,
            "last_checked_at": now_iso,
            "total_devices": len(merged_devices),
            "source": source_label,
            "last_added_count": added,
            "last_updated_count": updated,
        }
        if sync_source_url:
            new_meta["source_url"] = sync_source_url
        self._write_meta(new_meta)

        return {
            "status": "updated" if (added > 0 or updated > 0) else "up_to_date",
            "added": added,
            "updated": updated,
            "total": len(merged_devices),
            "source": source_label,
            "last_synced_at": now_iso,
            "last_checked_at": now_iso,
        }

    def export_to_local_db(self, target_path: Path | None = None) -> tuple[Path, int]:
        dest = target_path or self.local_toh_db_path
        if dest is None:
            raise ValueError("No local ToH DB path configured.")
        devices = self.load_cached()
        dest.parent.mkdir(parents=True, exist_ok=True)
        payload = [_device_to_canonical_dict(d) for d in devices]
        tmp = dest.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(dest)
        return dest, len(devices)

    def import_local_db(
        self,
        raw_payload: Any | None = None,
        source_path: Path | None = None,
    ) -> dict[str, Any]:
        src = source_path or self.local_toh_db_path
        if raw_payload is not None:
            devices = self.parse_toh_json(raw_payload)
            if not devices:
                raise ValueError(
                    "Uploaded JSON did not contain any recognizable OpenWrt ToH devices."
                )
            if src is not None:
                src.parent.mkdir(parents=True, exist_ok=True)
                to_write = (
                    raw_payload
                    if isinstance(raw_payload, (dict, list))
                    else [_device_to_canonical_dict(d) for d in devices]
                )
                tmp = src.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(to_write, indent=2), encoding="utf-8")
                tmp.replace(src)
        else:
            if src is None or not src.is_file():
                raise FileNotFoundError(f"Local ToH DB file not found: {src}")
            raw = json.loads(src.read_text(encoding="utf-8"))
            devices = self.parse_toh_json(raw)
            if not devices:
                raise ValueError(f"Local ToH DB file at '{src}' contains 0 recognizable devices.")

        return self._merge_devices_into_cache(
            devices,
            source_label="local_toh_db",
            sync_source_url=str(src) if src is not None else None,
        )

    def _try_local_db_sync(self) -> dict[str, Any] | None:
        if self.local_toh_db_path is None or not self.local_toh_db_path.is_file():
            return None
        try:
            return self.import_local_db(source_path=self.local_toh_db_path)
        except (OSError, json.JSONDecodeError, ValueError):
            return None

    async def sync_incremental(
        self,
        force_full: bool = False,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Check OpenWrt ToH mirrors (or local ToH DB) using ETag/If-Modified-Since and merge updates."""
        now_iso = datetime.now(UTC).isoformat()
        meta = self._read_meta()
        existing_devices = self.load_cached()

        if self.source_priority in ("local_first", "local_only"):
            local_res = self._try_local_db_sync()
            if local_res is not None:
                return local_res

        candidate_urls = self._effective_toh_urls()
        last_exc: Exception | None = None

        if candidate_urls:
            owns_client = http_client is None
            client = http_client or httpx.AsyncClient(
                timeout=self.http_timeout_sec, follow_redirects=True
            )
            try:
                for idx, url in enumerate(candidate_urls):
                    headers: dict[str, str] = {}
                    if not force_full and (idx == 0 or url == meta.get("source_url")):
                        if meta.get("etag"):
                            headers["If-None-Match"] = str(meta["etag"])
                        if meta.get("last_modified"):
                            headers["If-Modified-Since"] = str(meta["last_modified"])

                    try:
                        response = await client.get(url, headers=headers)
                        if response.status_code == 304:
                            meta["last_checked_at"] = now_iso
                            meta["last_added_count"] = 0
                            meta["last_updated_count"] = 0
                            self._write_meta(meta)
                            return {
                                "status": "up_to_date",
                                "added": 0,
                                "updated": 0,
                                "total": len(existing_devices),
                                "last_synced_at": meta.get("last_synced_at"),
                                "last_checked_at": now_iso,
                            }

                        response.raise_for_status()
                        cloud_payload = response.json()
                        cloud_devices = self.parse_toh_json(cloud_payload)
                        return self._merge_devices_into_cache(
                            cloud_devices,
                            source_label="cloud_incremental",
                            etag=response.headers.get("etag"),
                            last_modified=response.headers.get("last-modified"),
                            sync_source_url=url,
                        )
                    except (httpx.HTTPError, ValueError) as exc:
                        last_exc = exc
                        continue
            finally:
                if owns_client:
                    await client.aclose()

        if self.source_priority == "remote_first":
            local_res = self._try_local_db_sync()
            if local_res is not None:
                return local_res

        if isinstance(last_exc, httpx.HTTPError):
            raise last_exc
        if last_exc is not None:
            raise httpx.ConnectError(str(last_exc)) from last_exc
        raise httpx.ConnectError(
            "No OpenWrt ToH sources reachable under current source_priority."
        )

    async def sync(self, force: bool = False) -> int:
        result = await self.sync_incremental(force_full=force)
        return int(result["total"])

    def load_cached(self) -> list[TohDevice]:
        if self.cache_path.exists():
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return self.parse_toh_json(raw)
        if self.local_toh_db_path and self.local_toh_db_path.is_file():
            try:
                raw = json.loads(self.local_toh_db_path.read_text(encoding="utf-8"))
                devices = self.parse_toh_json(raw)
                if devices:
                    self._write_devices_cache(devices)
                    self._write_meta(
                        {
                            "source": "local_toh_db",
                            "total_devices": len(devices),
                            "last_synced_at": None,
                            "last_checked_at": None,
                            "last_added_count": 0,
                            "last_updated_count": 0,
                        }
                    )
                    return devices
            except (OSError, json.JSONDecodeError, ValueError):
                pass
        if self.seed_path and self.seed_path.exists():
            raw = json.loads(self.seed_path.read_text(encoding="utf-8"))
            devices = self.parse_toh_json(raw)
            try:
                self._write_devices_cache(devices)
                self._write_meta(
                    {
                        "source": "built_in_seed",
                        "total_devices": len(devices),
                        "last_synced_at": None,
                        "last_checked_at": None,
                        "last_added_count": 0,
                        "last_updated_count": 0,
                    }
                )
            except OSError:
                pass
            return devices
        return []

    def search(
        self,
        query: str | None = None,
        brand: str | None = None,
        model: str | None = None,
        version: str | None = None,
        fcc_id: str | None = None,
        chipset: str | None = None,
        min_flash_mb: float | None = None,
        min_ram_mb: float | None = None,
        limit: int = 20,
    ) -> TohSearchResponse:
        devices = self.load_cached()
        tokens = [t.lower() for t in re.split(r"[\s/_-]+", query or "") if t]

        scored: list[TohDevice] = []
        for dev in devices:
            if brand and brand.lower() not in dev.brand.lower():
                continue
            if model and model.lower() not in dev.model.lower():
                continue
            if version and version.lower() not in dev.version.lower():
                continue
            if fcc_id and fcc_id.lower() not in dev.fcc_id.lower():
                continue
            if chipset:
                chip_haystack = f"{dev.target} {dev.subtarget} {dev.wlan_hardware} {dev.comments}".lower()
                if chipset.lower() not in chip_haystack:
                    continue
            if min_flash_mb is not None and (dev.flash_mb is None or dev.flash_mb < min_flash_mb):
                continue
            if min_ram_mb is not None and (dev.ram_mb is None or dev.ram_mb < min_ram_mb):
                continue

            score = 1.0
            if tokens:
                primary = f"{dev.brand} {dev.model} {dev.version}".lower()
                secondary = (
                    f"{dev.target} {dev.subtarget} {dev.wlan_hardware} {dev.fcc_id} {dev.comments}"
                ).lower()
                matched_tokens = 0
                token_score = 0.0
                for tok in tokens:
                    if tok in primary:
                        matched_tokens += 1
                        token_score += 2.0
                    elif tok in secondary:
                        matched_tokens += 1
                        token_score += 1.0
                if matched_tokens == 0:
                    continue
                score = round(token_score / (len(tokens) * 2.0), 4)

            dev.score = score
            scored.append(dev)

        scored.sort(key=lambda d: (-d.score, d.brand.lower(), d.model.lower()))
        return TohSearchResponse(total_cached=len(devices), matches=scored[:limit])
