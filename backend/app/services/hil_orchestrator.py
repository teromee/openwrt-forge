from __future__ import annotations

import asyncio
import hashlib
import json
import re
import secrets
import time
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import FirmwareBuild, HilBench, HilRun
from app.schemas.enums import BuildEngine, HilBootMode, HilRunStatus
from app.schemas.hil import HilRunCreate
from app.security import extract_enrollment_token_from_uci, sanitize_uci_for_shadow_build
from app.services.asu_client import _is_public_openwrt_url

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_DANGEROUS_UART_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "mtd flash write/erase",
        re.compile(
            r"(?:^|[;&|(`]\s*)(?:/[\w/.-]*/)?mtd(?:\s|$)|\bmtd\s+(?:-[a-zA-Z]|write|erase|unlock|fixtrx|fixseama|jffs2write|refresh|verify)\b",
            re.IGNORECASE,
        ),
    ),
    ("ubiformat/ubi flash write", re.compile(r"\b(ubiformat|ubiupdatevol|ubirmvol|ubimkvol)\b", re.IGNORECASE)),
    ("sysupgrade/reset flash write", re.compile(r"\b(sysupgrade|firstboot|jffs2reset)\b", re.IGNORECASE)),
    ("flashcp/nandwrite", re.compile(r"\b(flashcp|nandwrite|flash_erase|flash_eraseall)\b", re.IGNORECASE)),
    ("U-Boot/CFE/RedBoot flash write", re.compile(r"(\b(nand|sf|mmc)\s+(write|erase|scrub)\b|\bflash\s+-|\bfis\s+(write|create|init|erase|delete)\b)", re.IGNORECASE)),
    ("U-Boot environment save", re.compile(r"\b(saveenv|fw_setenv|env\s+save)\b", re.IGNORECASE)),
    ("raw block/mtd device write", re.compile(r"(\bdd\b.*\bof\s*=\s*/dev/|>\s*/dev/)", re.IGNORECASE)),
    ("destructive filesystem wipe", re.compile(r"\b(mkfs|rm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(\s|$))", re.IGNORECASE)),
)

_INITRAMFS_EXTS: tuple[str, ...] = (".bin", ".itb", ".elf", ".uimage", ".img", ".trx", ".chk")

SOC_HIL_PRESETS: tuple[dict[str, Any], ...] = (
    {
        "id": "cudy_wr3000s_v1",
        "label": "MediaTek Filogic (Cudy WR3000S v1)",
        "soc_family": "MediaTek MT7981 / Filogic",
        "hardware_target": "mediatek/filogic",
        "hardware_profile": "cudy_wr3000s-v1",
        "board_model": "Cudy WR3000S v1",
        "bootloader_type": "uboot",
        "baud_rate": 115200,
        "uboot_load_addr": "0x46000000",
        "boot_command": "bootm",
        "uboot_interrupt_key": "\\x03",
        "uboot_prompt_regex": "",
        "default_wifi_check": True,
        "notes": "Auto-selects MediaTek U-Boot console menu and detects late-2025 F50L1G41LC SPI-NAND.",
    },
    {
        "id": "mediatek_mt7621",
        "label": "MediaTek MT7621 / Ramips",
        "soc_family": "MediaTek MT7621 (MIPS)",
        "hardware_target": "ramips/mt7621",
        "hardware_profile": "xiaomi_mi-router-4a-gigabit",
        "board_model": "MT7621 Router",
        "bootloader_type": "uboot",
        "baud_rate": 115200,
        "uboot_load_addr": "0x80a00000",
        "boot_command": "bootm",
        "uboot_interrupt_key": "\\x03",
        "uboot_prompt_regex": "",
        "default_wifi_check": True,
        "notes": "MIPS MT7621 U-Boot (some boards use 57600 baud or menu option 4 for CLI).",
    },
    {
        "id": "qualcomm_ipq",
        "label": "Qualcomm IPQ60xx / IPQ807x / IPQ50xx",
        "soc_family": "Qualcomm Qualcommax (ARM64)",
        "hardware_target": "qualcommax/ipq807x",
        "hardware_profile": "xiaomi_ax3600",
        "board_model": "Qualcomm IPQ Router",
        "bootloader_type": "uboot",
        "baud_rate": 115200,
        "uboot_load_addr": "0x44000000",
        "boot_command": "bootm",
        "uboot_interrupt_key": "\\n",
        "uboot_prompt_regex": "",
        "default_wifi_check": True,
        "notes": "Qualcomm IPQ U-Boot prompt (e.g. IPQ807x# / (IPQ6018) #). For IPQ40xx try 0x84000000.",
    },
    {
        "id": "qualcomm_ath79",
        "label": "Qualcomm Atheros ATH79 (MIPS)",
        "soc_family": "Qualcomm Atheros ATH79",
        "hardware_target": "ath79/generic",
        "hardware_profile": "tplink_archer-c7-v5",
        "board_model": "ATH79 Router",
        "bootloader_type": "uboot",
        "baud_rate": 115200,
        "uboot_load_addr": "0x80060000",
        "boot_command": "bootm",
        "uboot_interrupt_key": "tpl\\n",
        "uboot_prompt_regex": "",
        "default_wifi_check": True,
        "notes": "Supports ath>/ar7240>/hornet>/ap147> U-Boot prompts; TP-Link boards often interrupt on 'tpl'.",
    },
    {
        "id": "rockchip_armv8",
        "label": "Rockchip ARMv8 (RK3568 / RK3588)",
        "soc_family": "Rockchip ARMv8 (eMMC/SD)",
        "hardware_target": "rockchip/armv8",
        "hardware_profile": "friendlyarm_nanopi-r4s",
        "board_model": "Rockchip SBC / Router",
        "bootloader_type": "uboot",
        "baud_rate": 1500000,
        "uboot_load_addr": "0x02080000",
        "boot_command": "bootm",
        "uboot_interrupt_key": "\\x03",
        "uboot_prompt_regex": "",
        "default_wifi_check": False,
        "notes": "Uses 1,500,000 baud UART and inspects /proc/partitions for eMMC/SD storage.",
    },
    {
        "id": "realtek_switch",
        "label": "Realtek Managed Switch (RTL838x / RTL93xx)",
        "soc_family": "Realtek MIPS Switch",
        "hardware_target": "realtek/rtl838x",
        "hardware_profile": "zyxel_gs1900-8",
        "board_model": "Realtek Managed Switch",
        "bootloader_type": "uboot",
        "baud_rate": 115200,
        "uboot_load_addr": "0x81000000",
        "boot_command": "bootm",
        "uboot_interrupt_key": "\\x03",
        "uboot_prompt_regex": "",
        "default_wifi_check": False,
        "notes": "Wired-only managed switch preset (skips Wi-Fi radio check by default).",
    },
    {
        "id": "broadcom_cfe",
        "label": "Broadcom BCM4908 / BMIPS (CFE)",
        "soc_family": "Broadcom CFE Bootloader",
        "hardware_target": "bcm4908/generic",
        "hardware_profile": "asus_gt-ac5300",
        "board_model": "Broadcom CFE Router",
        "bootloader_type": "cfe",
        "baud_rate": 115200,
        "uboot_load_addr": "0x01000000",
        "boot_command": "boot -elf",
        "uboot_interrupt_key": "\\x03",
        "uboot_prompt_regex": "",
        "default_wifi_check": True,
        "notes": "Interrupts CFE with Ctrl-C and boots RAM-only ELF image via 'ifconfig eth0' + 'boot -elf'.",
    },
    {
        "id": "generic_uboot",
        "label": "Generic OpenWrt U-Boot (Any SoC)",
        "soc_family": "Any U-Boot / Custom SoC",
        "hardware_target": "mediatek/filogic",
        "hardware_profile": "generic",
        "board_model": "Custom OpenWrt Board",
        "bootloader_type": "uboot",
        "baud_rate": 115200,
        "uboot_load_addr": "0x46000000",
        "boot_command": "bootm",
        "uboot_interrupt_key": "\\x03",
        "uboot_prompt_regex": "",
        "default_wifi_check": True,
        "notes": "Customize target, profile, baud rate, load address, prompt regex, or boot command for any board.",
    },
)


def is_dangerous_uart_command(command: str) -> str | None:
    """Block any flash/bootloader write or destructive command over UART."""
    cleaned = command.strip()
    if not cleaned:
        return "Empty UART command."
    if any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        return "Multi-line or control-character UART commands are not permitted."
    for label, pattern in _DANGEROUS_UART_PATTERNS:
        if pattern.search(cleaned):
            return f"Safety guardrail blocked potentially destructive command ({label})."
    return None


class HilEventHub:
    """In-memory pub/sub hub streaming live UART lines and 9-point HIL checks over WebSockets."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any]]]] = defaultdict(list)

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=400)
        self._subscribers[run_id].append(queue)
        return queue

    def unsubscribe(self, run_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        if run_id in self._subscribers and queue in self._subscribers[run_id]:
            self._subscribers[run_id].remove(queue)
            if not self._subscribers[run_id]:
                del self._subscribers[run_id]

    async def publish(self, run_id: str, event: dict[str, Any]) -> None:
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "run_id": run_id,
            **event,
        }
        for queue in list(self._subscribers.get(run_id, [])):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            await queue.put(payload)


hil_event_hub = HilEventHub()

# Short-lived tokens allowing host-native hil-bridge to fetch a run's staged initramfs image
# run_id -> (token, file_path, sha256_hex, expires_at_monotonic)
_run_image_tokens: dict[str, tuple[str, Path, str, float]] = {}


def register_run_image_token(run_id: str, image_path: Path, sha256_hex: str, ttl_sec: float = 900.0) -> str:
    token = secrets.token_urlsafe(24)
    _run_image_tokens[run_id] = (token, image_path, sha256_hex, time.monotonic() + ttl_sec)
    return token


def resolve_run_image_token(run_id: str, token: str | None) -> tuple[Path, str] | None:
    entry = _run_image_tokens.get(run_id)
    if entry is None:
        return None
    expected_tok, path, sha_hex, expires_at = entry
    if time.monotonic() > expires_at:
        _run_image_tokens.pop(run_id, None)
        return None
    if token is not None and not secrets.compare_digest(expected_tok, token):
        return None
    if not path.is_file():
        return None
    return path, sha_hex


class HilOrchestrator:
    """Stages RAM-only initramfs images and drives physical UART/TFTP HIL verification via hil-bridge."""

    def __init__(
        self,
        builds_dir: Path,
        hil_logs_dir: Path,
        asu_base_url: str,
        hil_bridge_url: str,
        hil_bridge_token: str = "",
        image_callback_url: str = "http://127.0.0.1:8000",
        event_hub: HilEventHub | None = None,
        poll_interval_sec: float = 2.0,
        max_polls: int = 180,
        asu_fallback_urls: list[str] | None = None,
        downloads_base_url: str = "https://downloads.openwrt.org",
        downloads_fallback_urls: list[str] | None = None,
        source_priority: str = "remote_first",
        http_timeout_sec: float = 60.0,
    ) -> None:
        self.builds_dir = builds_dir
        self.hil_logs_dir = hil_logs_dir
        self.asu_base_url = asu_base_url.rstrip("/")
        self.asu_fallback_urls = [
            u.strip().rstrip("/") for u in (asu_fallback_urls or []) if u and u.strip()
        ]
        self.downloads_base_url = downloads_base_url.rstrip("/")
        self.downloads_fallback_urls = [
            u.strip().rstrip("/") for u in (downloads_fallback_urls or []) if u and u.strip()
        ]
        self.source_priority = (
            source_priority
            if source_priority in ("remote_first", "local_first", "local_only")
            else "remote_first"
        )
        self.http_timeout_sec = max(2.0, float(http_timeout_sec))
        self.hil_bridge_url = hil_bridge_url.rstrip("/")
        self.hil_bridge_token = hil_bridge_token.strip()
        self.image_callback_url = image_callback_url.rstrip("/")
        self.event_hub = event_hub or hil_event_hub
        self.poll_interval_sec = poll_interval_sec
        self.max_polls = max_polls

    def _bridge_headers(self) -> dict[str, str]:
        if not self.hil_bridge_token:
            return {}
        return {"X-Hil-Bridge-Token": self.hil_bridge_token}

    def _effective_asu_urls(self) -> list[str]:
        urls: list[str] = []
        seen: set[str] = set()
        for raw in [self.asu_base_url, *self.asu_fallback_urls]:
            u = raw.strip().rstrip("/")
            if not u or u in seen:
                continue
            if self.source_priority == "local_only" and _is_public_openwrt_url(u):
                continue
            seen.add(u)
            urls.append(u)
        return urls

    def _effective_download_urls(self) -> list[str]:
        urls: list[str] = []
        seen: set[str] = set()
        for raw in [self.downloads_base_url, *self.downloads_fallback_urls]:
            u = raw.strip().rstrip("/")
            if not u or u in seen:
                continue
            if self.source_priority == "local_only" and _is_public_openwrt_url(u):
                continue
            seen.add(u)
            urls.append(u)
        return urls

    def find_cached_initramfs_image(
        self,
        build: FirmwareBuild,
        bench: HilBench,
    ) -> tuple[Path, str] | None:
        build_dir = self.builds_dir / build.id
        if not build_dir.is_dir():
            return None

        # 1. Exact cached HIL initramfs image for this bench profile (custom first, then stock)
        safe_profile = re.sub(r"[^A-Za-z0-9._-]+", "_", bench.hardware_profile)
        for prefix in ("hil-initramfs-", "hil-initramfs-stock-"):
            for ext in _INITRAMFS_EXTS:
                candidate = build_dir / f"{prefix}{safe_profile}{ext}"
                if candidate.is_file():
                    sha = hashlib.sha256(candidate.read_bytes()).hexdigest().lower()
                    return candidate, sha

        # 2. Reuse matching initramfs artifact already downloaded with the build
        if build.target == bench.hardware_target and build.profile == bench.hardware_profile:
            for art in list(build.artifacts_json or []):
                fname = str(art.get("filename", ""))
                itype = str(art.get("image_type", "")).lower()
                if "initramfs" in itype or "initramfs" in fname.lower():
                    cand = build_dir / Path(fname).name
                    if cand.is_file():
                        sha = str(art.get("sha256", "")).lower().strip()
                        if not _SHA256_HEX_RE.match(sha):
                            sha = hashlib.sha256(cand.read_bytes()).hexdigest().lower()
                        return cand, sha
        return None

    def create_run_record(
        self,
        db: Session,
        build_id: str,
        payload: HilRunCreate,
    ) -> HilRun:
        if payload.boot_mode != HilBootMode.INITRAMFS_RAM_ONLY:
            raise ValueError(
                "Flash writes are disabled in automated HIL verification; use boot_mode='initramfs_ram_only'."
            )

        build = db.get(FirmwareBuild, build_id)
        if build is None:
            raise LookupError(f"Firmware build '{build_id}' not found.")

        bench = db.get(HilBench, payload.bench_id)
        if bench is None:
            raise LookupError(f"HIL bench '{payload.bench_id}' not found.")

        if bench.status == "busy":
            raise RuntimeError(f"HIL bench '{bench.name}' is currently busy with another run.")

        build_report = dict(build.conflict_report_json or {})
        build_adoption_enabled = bool(build_report.get("adoption_enabled", False))
        effective_adoption = (
            build_adoption_enabled
            if payload.run_adoption_check is None
            else payload.run_adoption_check
        )

        run = HilRun(
            build_id=build.id,
            bench_id=bench.id,
            boot_mode=payload.boot_mode.value,
            shadow_profile_used=bench.hardware_profile,
            status=HilRunStatus.QUEUED.value,
            checks_json={
                "_options": {
                    "run_wifi_checks": payload.run_wifi_checks,
                    "run_adoption_check": effective_adoption,
                    "power_cycle_timeout_sec": payload.power_cycle_timeout_sec,
                    "boot_timeout_sec": payload.boot_timeout_sec,
                }
            },
        )
        bench.status = "busy"
        db.add(run)
        db.commit()
        db.refresh(run)
        return run

    async def _build_initramfs_image(
        self,
        *,
        run_id: str,
        build_id: str,
        openwrt_version: str,
        hardware_target: str,
        hardware_profile: str,
        packages: list[str],
        uci_defaults_script: str | None,
        http_client: httpx.AsyncClient,
    ) -> tuple[Path, str]:
        asu_payload: dict[str, Any] = {
            "version": openwrt_version,
            "target": hardware_target,
            "profile": hardware_profile,
            "packages": packages,
            "diff_packages": False,
        }
        safe_defaults = sanitize_uci_for_shadow_build(uci_defaults_script)
        if safe_defaults:
            asu_payload["defaults"] = safe_defaults

        candidates = self._effective_asu_urls()
        if not candidates:
            raise RuntimeError(
                "No ASU servers enabled in 'local_only' mode to build RAM-only initramfs image."
            )

        active_asu_url = candidates[0]
        resp: httpx.Response | None = None
        last_exc: Exception | None = None
        for idx, candidate in enumerate(candidates):
            try:
                resp = await http_client.post(f"{candidate}/api/v1/build", json=asu_payload)
                if resp.status_code in (200, 202):
                    active_asu_url = candidate
                    break
                if (
                    resp.status_code in (404, 429) or resp.status_code >= 500
                ) and idx < len(candidates) - 1:
                    await self.event_hub.publish(
                        run_id,
                        {
                            "type": "uart",
                            "line": f"[hil-asu] {candidate} returned HTTP {resp.status_code}; failing over...",
                        },
                    )
                    continue
                raise RuntimeError(
                    f"ASU initramfs build submit failed ({resp.status_code}): {resp.text[:250]}"
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if idx < len(candidates) - 1:
                    await self.event_hub.publish(
                        run_id,
                        {
                            "type": "uart",
                            "line": f"[hil-asu] {candidate} unreachable ({exc}); failing over...",
                        },
                    )
                    continue
                raise

        if resp is None:
            if last_exc is not None:
                raise last_exc
            raise RuntimeError("Failed to submit ASU initramfs build.")

        data = resp.json()
        req_hash = data.get("request_hash")
        polls = 0
        while resp.status_code == 202:
            polls += 1
            if polls > self.max_polls:
                raise TimeoutError("Timed out waiting for ASU initramfs image.")
            detail = data.get("detail") or data.get("imagebuilder_status") or "Building initramfs..."
            await self.event_hub.publish(
                run_id,
                {"type": "uart", "line": f"[hil-asu] {detail}"},
            )
            await asyncio.sleep(self.poll_interval_sec)
            resp = await http_client.get(f"{active_asu_url}/api/v1/build/{req_hash}")
            if resp.status_code not in (200, 202):
                raise RuntimeError(f"ASU initramfs poll failed ({resp.status_code}): {resp.text[:250]}")
            data = resp.json()

        bin_dir = str(data.get("bin_dir", "")).strip("/")
        images = data.get("images", [])
        chosen: dict[str, Any] | None = None
        for img in images:
            name = str(img.get("name", "")).lower()
            itype = str(img.get("type", "")).lower()
            fs_type = str(img.get("filesystem", "")).lower()
            if (
                "initramfs" in name or "initramfs" in itype or fs_type == "initramfs"
            ) and name.endswith(_INITRAMFS_EXTS):
                chosen = img
                break
        if chosen is None:
            await self.event_hub.publish(
                run_id,
                {
                    "type": "uart",
                    "line": (
                        f"[hil-asu] ASU build for {hardware_profile} ({openwrt_version}) only returned "
                        "sysupgrade/factory images (standard for public OpenWrt ASU). Falling back to "
                        "official SHA-256 verified OpenWrt initramfs image for RAM-only hardware verification..."
                    ),
                },
            )
            return await self._download_official_initramfs_image(
                run_id=run_id,
                build_id=build_id,
                openwrt_version=openwrt_version,
                hardware_target=hardware_target,
                hardware_profile=hardware_profile,
                http_client=http_client,
            )

        orig_name = Path(str(chosen["name"])).name
        expected_sha = str(chosen.get("sha256", "")).lower().strip()
        if not _SHA256_HEX_RE.match(expected_sha):
            raise ValueError(
                f"ASU initramfs metadata missing valid 64-hex SHA-256 digest for {orig_name}; "
                "refusing to boot unverified RAM image."
            )

        dl_url = (
            f"{active_asu_url}/store/{bin_dir}/{orig_name}"
            if bin_dir
            else f"{active_asu_url}/store/{orig_name}"
        )
        art_resp = await http_client.get(dl_url)
        art_resp.raise_for_status()

        actual_sha = hashlib.sha256(art_resp.content).hexdigest().lower()
        if actual_sha != expected_sha:
            raise ValueError(
                f"SHA-256 mismatch for initramfs image {orig_name}: expected {expected_sha}, got {actual_sha}"
            )

        out_dir = self.builds_dir / build_id
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_profile = re.sub(r"[^A-Za-z0-9._-]+", "_", hardware_profile)
        lower_name = orig_name.lower()
        ext = next((e for e in _INITRAMFS_EXTS if lower_name.endswith(e)), ".bin")
        dest = out_dir / f"hil-initramfs-{safe_profile}{ext}"
        dest.write_bytes(art_resp.content)
        return dest, actual_sha

    async def _download_official_initramfs_image(
        self,
        *,
        run_id: str,
        build_id: str,
        openwrt_version: str,
        hardware_target: str,
        hardware_profile: str,
        http_client: httpx.AsyncClient,
    ) -> tuple[Path, str]:
        """Download and SHA-256 verify the official OpenWrt prebuilt initramfs image from downloads mirrors."""
        mirrors = self._effective_download_urls()
        if not mirrors:
            raise RuntimeError(
                f"ASU build for {hardware_profile} ({openwrt_version}) did not produce an initramfs image, "
                "and no download mirrors are enabled in 'local_only' mode."
            )

        target_path = hardware_target.strip("/")
        is_snapshot = openwrt_version.upper() == "SNAPSHOT"
        rel_prefix = "snapshots/targets" if is_snapshot else f"releases/{openwrt_version}/targets"

        profiles_data: dict[str, Any] | None = None
        active_base_dir = ""
        last_err = ""
        for mirror in mirrors:
            base_dir = f"{mirror}/{rel_prefix}/{target_path}"
            prof_url = f"{base_dir}/profiles.json"
            try:
                resp = await http_client.get(prof_url)
                if resp.status_code == 200:
                    profiles_data = resp.json()
                    active_base_dir = base_dir
                    break
                last_err = f"{prof_url} returned HTTP {resp.status_code}"
            except httpx.HTTPError as exc:
                last_err = f"{prof_url} unreachable: {exc}"

        if profiles_data is None:
            raise RuntimeError(
                f"ASU build for {hardware_profile} ({openwrt_version}) did not produce an initramfs image, "
                f"and official profiles.json fallback failed ({last_err})."
            )

        profiles_map = profiles_data.get("profiles") or {}
        profile_entry = profiles_map.get(hardware_profile) if isinstance(profiles_map, dict) else None
        if not profile_entry or not hasattr(profile_entry, "get"):
            raise RuntimeError(
                f"Profile '{hardware_profile}' not found in official {openwrt_version} {hardware_target} profiles.json."
            )

        chosen: dict[str, Any] | None = None
        for img in profile_entry.get("images", []):
            name = str(img.get("name", "")).lower()
            itype = str(img.get("type", "")).lower()
            fs_type = str(img.get("filesystem", "")).lower()
            if (
                fs_type == "initramfs" or "initramfs" in name or "initramfs" in itype
            ) and name.endswith(_INITRAMFS_EXTS):
                chosen = img
                break

        if chosen is None:
            raise RuntimeError(
                f"Neither ASU nor official OpenWrt {openwrt_version} downloads provide a RAM-bootable "
                f"initramfs image for {hardware_profile}."
            )

        orig_name = Path(str(chosen["name"])).name
        expected_sha = str(chosen.get("sha256", "")).lower().strip()
        if not _SHA256_HEX_RE.match(expected_sha):
            raise ValueError(
                f"Official profiles.json missing valid 64-hex SHA-256 digest for {orig_name}; "
                "refusing to boot unverified RAM image."
            )

        dl_url = f"{active_base_dir}/{orig_name}"
        await self.event_hub.publish(
            run_id,
            {"type": "uart", "line": f"[hil-dl] Downloading official initramfs: {orig_name}"},
        )
        art_resp = await http_client.get(dl_url)
        art_resp.raise_for_status()

        actual_sha = hashlib.sha256(art_resp.content).hexdigest().lower()
        if actual_sha != expected_sha:
            raise ValueError(
                f"SHA-256 mismatch for official initramfs {orig_name}: expected {expected_sha}, got {actual_sha}"
            )

        out_dir = self.builds_dir / build_id
        out_dir.mkdir(parents=True, exist_ok=True)
        safe_profile = re.sub(r"[^A-Za-z0-9._-]+", "_", hardware_profile)
        lower_name = orig_name.lower()
        ext = next((e for e in _INITRAMFS_EXTS if lower_name.endswith(e)), ".bin")
        dest = out_dir / f"hil-initramfs-stock-{safe_profile}{ext}"
        dest.write_bytes(art_resp.content)
        return dest, actual_sha

    async def execute_hil_run(
        self,
        run_id: str,
        session_factory: sessionmaker[Session],
        *,
        asu_http_client: httpx.AsyncClient | None = None,
        bridge_http_client: httpx.AsyncClient | None = None,
    ) -> None:
        self.hil_logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.hil_logs_dir / f"{run_id}.log"
        log_lines: list[str] = []

        def _append_log(line: str) -> None:
            log_lines.append(line)
            with log_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")

        def _update_run(
            *,
            status_val: str | None = None,
            checks: dict[str, Any] | None = None,
            boot_duration: float | None = None,
            finished: bool = False,
            detected_flash_chip: str | None = None,
            bench_status: str | None = None,
        ) -> None:
            with session_factory() as db:
                run = db.get(HilRun, run_id)
                if run is None:
                    return
                if status_val is not None:
                    run.status = status_val
                if checks is not None:
                    merged = dict(run.checks_json or {})
                    merged.update(checks)
                    run.checks_json = merged
                if boot_duration is not None:
                    run.boot_duration_sec = boot_duration
                run.uart_log_path = str(log_path)
                if finished:
                    run.finished_at = datetime.now(UTC)
                bench = db.get(HilBench, run.bench_id)
                if bench is not None:
                    if detected_flash_chip:
                        bench.detected_flash_chip = detected_flash_chip
                    if bench_status is not None:
                        bench.status = bench_status
                    bench.last_seen_at = datetime.now(UTC)
                db.commit()

        owns_asu = asu_http_client is None
        owns_bridge = bridge_http_client is None
        asu_client = asu_http_client or httpx.AsyncClient(
            timeout=self.http_timeout_sec, follow_redirects=True
        )
        bridge_client = bridge_http_client or httpx.AsyncClient(timeout=None)
        try:
            with session_factory() as db:
                run = db.get(HilRun, run_id)
                if run is None:
                    return
                build = db.get(FirmwareBuild, run.build_id)
                bench = db.get(HilBench, run.bench_id)
                if build is None or bench is None:
                    raise LookupError("Build or HIL bench record missing.")
                build_id = build.id
                build_engine = build.engine
                openwrt_version = build.openwrt_version
                uci_script = build.uci_defaults_script
                resolved_pkgs = list(build.resolved_packages_json or [])
                report = dict(build.conflict_report_json or {})
                disabled_services = list(report.get("disabled_services", []))
                expected_pkgs = [
                    p for p in (list(report.get("adding", [])) + list(report.get("keeping", []))) if p
                ]
                removed_pkgs = [
                    p.lstrip("-")
                    for p in list(report.get("explicitly_removed", []))
                    if p
                ] + [
                    str(c.get("removed_package", ""))
                    for c in list(report.get("removing_due_to_conflict", []))
                    if isinstance(c, dict) and c.get("removed_package")
                ]
                opts = dict((run.checks_json or {}).get("_options", {}))
                run_wifi_checks = bool(opts.get("run_wifi_checks", True))
                run_adoption_check = bool(opts.get("run_adoption_check", False))
                power_cycle_timeout_sec = int(opts.get("power_cycle_timeout_sec", 90))
                boot_timeout_sec = int(opts.get("boot_timeout_sec", 180))

                bench_target = bench.hardware_target
                bench_profile = bench.hardware_profile
                bench_serial = bench.serial_port
                bench_baud = bench.baud_rate
                bench_tftp_ip = bench.tftp_bind_ip
                bench_load_addr = bench.uboot_load_addr
                bench_power_type = bench.power_control_type
                bench_power_cfg = dict(bench.power_control_config_json or {})
                cached = self.find_cached_initramfs_image(build, bench)

            if cached is not None:
                image_path, image_sha = cached
                _append_log(f"[hil] Reusing verified cached initramfs: {image_path.name} ({image_sha[:12]})")
            elif build_engine == BuildEngine.LOCAL_IMAGEBUILDER.value:
                raise RuntimeError(
                    "Local ImageBuilder build has no cached initramfs artifact; remote ASU fallback is blocked."
                )
            else:
                _update_run(status_val=HilRunStatus.BUILDING_INITRAMFS.value)
                await self.event_hub.publish(
                    run_id,
                    {
                        "type": "status",
                        "status": HilRunStatus.BUILDING_INITRAMFS.value,
                        "message": f"Building RAM-only initramfs for {bench_profile} via ASU...",
                    },
                )
                image_path, image_sha = await self._build_initramfs_image(
                    run_id=run_id,
                    build_id=build_id,
                    openwrt_version=openwrt_version,
                    hardware_target=bench_target,
                    hardware_profile=bench_profile,
                    packages=resolved_pkgs,
                    uci_defaults_script=uci_script,
                    http_client=asu_client,
                )
                _append_log(f"[hil] Built & verified initramfs: {image_path.name} ({image_sha[:12]})")

            img_token = register_run_image_token(run_id, image_path, image_sha)
            image_download_url = (
                f"{self.image_callback_url}/api/v1/hil/runs/{run_id}/image?token={img_token}"
            )
            adoption_token = (
                extract_enrollment_token_from_uci(uci_script) if run_adoption_check else ""
            )
            dut_ip = str(bench_power_cfg.get("dut_ip", "192.168.1.1") or "192.168.1.1")
            bootloader_type = str(bench_power_cfg.get("bootloader_type", "uboot") or "uboot").strip().lower()
            if bootloader_type not in ("uboot", "cfe", "redboot", "custom"):
                bootloader_type = "uboot"
            boot_command = str(bench_power_cfg.get("boot_command", "bootm") or "bootm").strip()
            uboot_prompt_regex = str(bench_power_cfg.get("uboot_prompt_regex", "") or "").strip() or None
            uboot_interrupt_key = str(bench_power_cfg.get("uboot_interrupt_key", "") or "").strip() or None
            raw_custom_cmds = bench_power_cfg.get("custom_boot_commands")
            custom_boot_commands = (
                [str(c) for c in raw_custom_cmds if str(c).strip()]
                if isinstance(raw_custom_cmds, list)
                else []
            )
            tftp_port = int(bench_power_cfg.get("tftp_port", 69) or 69)

            is_stock_initramfs = image_path.name.startswith("hil-initramfs-stock-")
            bridge_payload = {
                "run_id": run_id,
                "boot_mode": HilBootMode.INITRAMFS_RAM_ONLY.value,
                "serial_port": bench_serial,
                "baud_rate": bench_baud,
                "tftp_bind_ip": bench_tftp_ip,
                "tftp_port": tftp_port,
                "dut_ip": dut_ip,
                "uboot_load_addr": bench_load_addr,
                "bootloader_type": bootloader_type,
                "boot_command": boot_command,
                "uboot_prompt_regex": uboot_prompt_regex,
                "uboot_interrupt_key": uboot_interrupt_key,
                "custom_boot_commands": custom_boot_commands,
                "stock_initramfs_mode": is_stock_initramfs,
                "image_filename": image_path.name,
                "image_path": str(image_path),
                "image_download_url": image_download_url,
                "image_sha256": image_sha,
                "openwrt_version": openwrt_version,
                "expected_packages": expected_pkgs,
                "removed_packages": removed_pkgs,
                "disabled_services": disabled_services,
                "run_wifi_checks": run_wifi_checks,
                "run_adoption_check": run_adoption_check,
                "controller_url": self.image_callback_url,
                "adoption_test_token": adoption_token,
                "power_control_type": bench_power_type,
                "power_control_config_json": bench_power_cfg,
                "power_cycle_timeout_sec": power_cycle_timeout_sec,
                "boot_timeout_sec": boot_timeout_sec,
            }

            final_status = HilRunStatus.FAILED.value
            final_checks: dict[str, Any] = {}
            final_boot_duration: float | None = None
            final_chip: str | None = None

            async with bridge_client.stream(
                "POST",
                f"{self.hil_bridge_url}/runs",
                json=bridge_payload,
                headers=self._bridge_headers(),
            ) as stream_resp:
                if stream_resp.status_code >= 400:
                    err_body = (await stream_resp.aread()).decode("utf-8", errors="replace")
                    raise RuntimeError(
                        f"hil-bridge rejected run ({stream_resp.status_code}): {err_body[:300]}"
                    )
                async for raw_line in stream_resp.aiter_lines():
                    if not raw_line.strip():
                        continue
                    try:
                        event = json.loads(raw_line)
                    except json.JSONDecodeError:
                        _append_log(raw_line)
                        continue
                    etype = event.get("type")
                    if etype == "uart":
                        line_text = str(event.get("line", ""))
                        _append_log(line_text)
                        await self.event_hub.publish(run_id, {"type": "uart", "line": line_text})
                    elif etype == "status":
                        st = str(event.get("status", ""))
                        if st:
                            _update_run(status_val=st)
                        await self.event_hub.publish(run_id, event)
                    elif etype == "flash_chip":
                        chip = str(event.get("detected_flash_chip", "")).strip()
                        if chip:
                            final_chip = chip
                            _update_run(detected_flash_chip=chip)
                            await self.event_hub.publish(run_id, event)
                    elif etype == "check":
                        key = str(event.get("key", ""))
                        chk = event.get("check")
                        if key and isinstance(chk, dict):
                            final_checks[key] = chk
                            _update_run(checks={key: chk})
                            await self.event_hub.publish(run_id, event)
                    elif etype in ("completed", "failed"):
                        final_status = str(event.get("status", final_status))
                        if isinstance(event.get("checks"), dict):
                            final_checks.update(event["checks"])
                        if isinstance(event.get("boot_duration_sec"), (int, float)):
                            final_boot_duration = float(event["boot_duration_sec"])
                        if event.get("detected_flash_chip"):
                            final_chip = str(event["detected_flash_chip"])
                        if event.get("error"):
                            final_checks["_error"] = str(event["error"])
                            _append_log(f"[hil-error] {event['error']}")

            _update_run(
                status_val=final_status,
                checks=final_checks,
                boot_duration=final_boot_duration,
                finished=True,
                detected_flash_chip=final_chip,
                bench_status="idle",
            )
            await self.event_hub.publish(
                run_id,
                {
                    "type": "completed",
                    "status": final_status,
                    "boot_duration_sec": final_boot_duration,
                    "checks": final_checks,
                    "detected_flash_chip": final_chip,
                },
            )
        except (httpx.HTTPError, RuntimeError, TimeoutError, ValueError, LookupError, OSError) as exc:
            err_msg = str(exc)
            _append_log(f"[hil-orchestrator] Failed: {err_msg}")
            _update_run(
                status_val=HilRunStatus.FAILED.value,
                checks={"_error": err_msg},
                finished=True,
                bench_status="idle",
            )
            await self.event_hub.publish(
                run_id,
                {
                    "type": "failed",
                    "status": HilRunStatus.FAILED.value,
                    "error": err_msg,
                },
            )
        finally:
            _run_image_tokens.pop(run_id, None)
            if owns_asu:
                await asu_client.aclose()
            if owns_bridge:
                await bridge_client.aclose()

    async def get_bridge_status(
        self,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=4.0)
        try:
            resp = await client.get(
                f"{self.hil_bridge_url}/health",
                headers=self._bridge_headers(),
            )
            resp.raise_for_status()
            data = resp.json()
            return {
                "online": True,
                "bridge_url": self.hil_bridge_url,
                "active_runs": list(data.get("active_runs", [])),
                "serial_ports": list(data.get("serial_ports", [])),
                "error": None,
            }
        except (httpx.HTTPError, OSError, ValueError) as exc:
            return {
                "online": False,
                "bridge_url": self.hil_bridge_url,
                "active_runs": [],
                "serial_ports": [],
                "error": f"hil-bridge unreachable at {self.hil_bridge_url}: {exc}",
            }
        finally:
            if owns:
                await client.aclose()

    async def stop_run(
        self,
        run_id: str,
        http_client: httpx.AsyncClient | None = None,
    ) -> bool:
        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=5.0)
        try:
            resp = await client.post(
                f"{self.hil_bridge_url}/runs/{run_id}/stop",
                headers=self._bridge_headers(),
            )
            return resp.status_code < 400
        except httpx.HTTPError:
            return False
        finally:
            if owns:
                await client.aclose()

    async def send_uart_command(
        self,
        bench: HilBench,
        command: str,
        timeout_sec: int = 15,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> dict[str, Any]:
        refusal = is_dangerous_uart_command(command)
        if refusal is not None:
            return {
                "ok": False,
                "bench_id": bench.id,
                "serial_port": bench.serial_port,
                "command": command,
                "output": "",
                "blocked": True,
                "reason": refusal,
            }

        owns = http_client is None
        client = http_client or httpx.AsyncClient(timeout=float(timeout_sec) + 10.0)
        try:
            resp = await client.post(
                f"{self.hil_bridge_url}/uart/command",
                json={
                    "serial_port": bench.serial_port,
                    "baud_rate": bench.baud_rate,
                    "command": command.strip(),
                    "timeout_sec": timeout_sec,
                },
                headers=self._bridge_headers(),
            )
            if resp.status_code >= 400:
                detail = resp.text[:300]
                try:
                    detail = str(resp.json().get("detail", detail))
                except ValueError:
                    pass
                return {
                    "ok": False,
                    "bench_id": bench.id,
                    "serial_port": bench.serial_port,
                    "command": command.strip(),
                    "output": "",
                    "blocked": resp.status_code == 400,
                    "reason": detail,
                }
            data = resp.json()
            return {
                "ok": bool(data.get("ok", False)),
                "bench_id": bench.id,
                "serial_port": bench.serial_port,
                "command": str(data.get("command", command.strip())),
                "output": str(data.get("output", "")),
                "blocked": False,
                "reason": None,
            }
        except httpx.HTTPError as exc:
            return {
                "ok": False,
                "bench_id": bench.id,
                "serial_port": bench.serial_port,
                "command": command.strip(),
                "output": "",
                "blocked": False,
                "reason": f"hil-bridge unreachable at {self.hil_bridge_url}: {exc}",
            }
        finally:
            if owns:
                await client.aclose()
