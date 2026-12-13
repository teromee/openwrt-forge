from __future__ import annotations

import json
import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx

from app.schemas.builder import TohDevice, TohSearchResponse
from app.services.profile_catalog import reviewed_profile_ids

_NUM_RE = re.compile(r"(\d+(?:\.\d+)?)")
_CUDY_3000_RE = re.compile(r"\b(WR3000|TR3000|RE3000)", re.IGNORECASE)
_KEY_NORM_RE = re.compile(r"[^a-z0-9]")

SEED_FILE = Path(__file__).resolve().parents[1] / "data" / "toh_seed.json"


def _norm_key(key: str) -> str:
    return _KEY_NORM_RE.sub("", str(key).lower())


def _to_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, list):
        return ", ".join(str(v) for v in val if v is not None)
    return str(val).strip()


def _to_str_list(val: Any) -> list[str]:
    if val is None:
        return []
    if isinstance(val, list):
        return [str(item).strip() for item in val if str(item).strip()]
    text = str(val).strip()
    if not text:
        return []
    return [part.strip() for part in text.split(",") if part.strip()]


def _assign_profile_ids(dev: TohDevice, row: dict[str, Any]) -> None:
    """Keep an explicit profile id from the row, otherwise apply the reviewed catalog.

    Live rows that carry neither an explicit id nor a reviewed match stay unverified.
    They are not slugified into a profile id.
    """
    explicit_id = _to_str(row.get("profileid"))
    explicit_candidates = _to_str_list(row.get("profilecandidates"))
    if explicit_id or explicit_candidates:
        candidates = list(explicit_candidates)
        if explicit_id and explicit_id not in candidates:
            candidates.insert(0, explicit_id)
    else:
        candidates = list(reviewed_profile_ids(dev.brand, dev.model, dev.version))

    dev.profile_candidates = candidates
    if len(candidates) == 1:
        dev.profile_id = candidates[0]
        dev.profile_verified = True
    else:
        dev.profile_id = None
        dev.profile_verified = False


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
        "profileid": dev.profile_id,
        "profilecandidates": list(dev.profile_candidates),
    }


class TohService:
    """Caches, incrementally diffs, and searches OpenWrt's Table of Hardware (toh.json)."""

    def __init__(
        self,
        cache_path: Path,
        toh_url: str,
        ttl_seconds: int = 86400,
        seed_path: Path | None = None,
    ) -> None:
        self.cache_path = cache_path
        self.meta_path = cache_path.with_name("toh_meta.json")
        self.toh_url = toh_url
        self.ttl_seconds = ttl_seconds
        self.seed_path = seed_path if seed_path is not None else SEED_FILE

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
            _assign_profile_ids(dev, row)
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

    async def sync_incremental(
        self,
        force_full: bool = False,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        """Check cloud OpenWrt ToH using ETag/If-Modified-Since and merge only new/updated rows."""
        now_iso = datetime.now(UTC).isoformat()
        meta = self._read_meta()
        existing_devices = self.load_cached()
        existing_map = {_device_key(d): _device_to_canonical_dict(d) for d in existing_devices}

        headers: dict[str, str] = {}
        if not force_full:
            if meta.get("etag"):
                headers["If-None-Match"] = str(meta["etag"])
            if meta.get("last_modified"):
                headers["If-Modified-Since"] = str(meta["last_modified"])

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(timeout=60.0, follow_redirects=True)
        try:
            response = await client.get(self.toh_url, headers=headers)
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

            added = 0
            updated = 0
            for dev in cloud_devices:
                key = _device_key(dev)
                canonical = _device_to_canonical_dict(dev)
                if key not in existing_map:
                    existing_map[key] = canonical
                    added += 1
                elif existing_map[key] != canonical:
                    existing_map[key] = canonical
                    updated += 1

            merged_devices = self.parse_toh_json(list(existing_map.values()))
            self._write_devices_cache(merged_devices)

            new_meta = {
                "etag": response.headers.get("etag") or meta.get("etag"),
                "last_modified": response.headers.get("last-modified") or meta.get("last_modified"),
                "last_synced_at": now_iso,
                "last_checked_at": now_iso,
                "total_devices": len(merged_devices),
                "source": "cloud_incremental",
                "last_added_count": added,
                "last_updated_count": updated,
            }
            self._write_meta(new_meta)

            return {
                "status": "updated" if (added > 0 or updated > 0) else "up_to_date",
                "added": added,
                "updated": updated,
                "total": len(merged_devices),
                "last_synced_at": now_iso,
                "last_checked_at": now_iso,
            }
        finally:
            if owns_client:
                await client.aclose()

    async def sync(self, force: bool = False) -> int:
        result = await self.sync_incremental(force_full=force)
        return int(result["total"])

    def load_cached(self) -> list[TohDevice]:
        if self.cache_path.exists():
            raw = json.loads(self.cache_path.read_text(encoding="utf-8"))
            return self.parse_toh_json(raw)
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
