from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import FirmwareBuild, QemuRun
from app.schemas.enums import BuildEngine, QemuRunStatus
from app.schemas.qemu import QemuRunCreate
from app.security import extract_enrollment_token_from_uci, sanitize_uci_for_shadow_build

_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _is_public_openwrt_url(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "openwrt.org" or host.endswith(".openwrt.org")

_HW_PACKAGE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"^-?kmod-(ath|mt76|mt79|brcm|iwl|rt2|qca|mwifiex|rtl|b43|carl9170)"),
    re.compile(r"^-?kmod-(dsa|switch|phy-|gpio-|leds-|spi-|nand|mtd|mmc)"),
    re.compile(r"^-?.*-firmware(-|$)"),
    re.compile(r"^-?(ath10k|ath11k|mt79|brcmfmac|iwlwifi)-"),
    re.compile(r"^-?(uboot-envtools|swconfig|nand-utils|mtd|rbcfg)$"),
)


def filter_packages_for_qemu(resolved_packages: list[str]) -> tuple[list[str], list[str]]:
    """Separate generic packages (kept for QEMU shadow image) from SoC/hardware-only packages."""
    shadow: list[str] = []
    filtered_hw: list[str] = []
    for raw in resolved_packages:
        pkg = raw.strip()
        if not pkg:
            continue
        if any(pat.search(pkg) for pat in _HW_PACKAGE_PATTERNS):
            filtered_hw.append(pkg)
        else:
            shadow.append(pkg)
    return shadow, filtered_hw


class QemuEventHub:
    """In-memory pub/sub hub streaming live QEMU serial console lines and check updates."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any]]]] = defaultdict(list)

    def subscribe(self, run_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=300)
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


qemu_event_hub = QemuEventHub()


class QemuOrchestrator:
    """Builds or reuses a generic QEMU test image and runs the 6-point verification suite."""

    def __init__(
        self,
        builds_dir: Path,
        qemu_logs_dir: Path,
        asu_base_url: str,
        qemu_runner_url: str,
        event_hub: QemuEventHub | None = None,
        poll_interval_sec: float = 2.0,
        max_polls: int = 180,
        asu_fallback_urls: list[str] | None = None,
        source_priority: str = "remote_first",
        http_timeout_sec: float = 60.0,
        shadow_cache_dir: Path | None = None,
    ) -> None:
        self.builds_dir = builds_dir
        self.qemu_logs_dir = qemu_logs_dir
        self.shadow_cache_dir = shadow_cache_dir or (builds_dir.parent / "cache" / "qemu-shadow")
        self.asu_base_url = asu_base_url.rstrip("/")
        self.asu_fallback_urls = [
            u.strip().rstrip("/") for u in (asu_fallback_urls or []) if u and u.strip()
        ]
        self.source_priority = (
            source_priority
            if source_priority in ("remote_first", "local_first", "local_only")
            else "remote_first"
        )
        self.http_timeout_sec = max(2.0, float(http_timeout_sec))
        self.qemu_runner_url = qemu_runner_url.rstrip("/")
        self.event_hub = event_hub or qemu_event_hub
        self.poll_interval_sec = poll_interval_sec
        self.max_polls = max_polls

    @staticmethod
    def compute_shadow_cache_key(
        openwrt_version: str,
        qemu_target: str,
        qemu_arch: str,
        shadow_packages: list[str],
        uci_defaults_script: str | None,
    ) -> str:
        safe_defaults = sanitize_uci_for_shadow_build(uci_defaults_script) or ""
        canonical = json.dumps(
            {
                "version": openwrt_version.strip(),
                "target": qemu_target.strip().lower(),
                "arch": qemu_arch.strip().lower(),
                "packages": sorted(p.strip() for p in shadow_packages if p.strip()),
                "defaults_sha256": hashlib.sha256(safe_defaults.encode("utf-8")).hexdigest(),
            },
            sort_keys=True,
            separators=(",", ":"),
        )
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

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

    def create_run_record(
        self,
        db: Session,
        build_id: str,
        payload: QemuRunCreate,
    ) -> QemuRun:
        build = db.get(FirmwareBuild, build_id)
        if build is None:
            raise LookupError(f"Firmware build '{build_id}' not found.")

        qemu_target = "x86/64" if payload.qemu_arch == "x86_64" else "armsr/armv8"
        shadow_pkgs, filtered_hw = filter_packages_for_qemu(list(build.resolved_packages_json or []))
        build_report = dict(build.conflict_report_json or {})
        build_adoption_enabled = bool(build_report.get("adoption_enabled", False))
        effective_run_adoption = (
            build_adoption_enabled
            if payload.run_adoption_check is None
            else payload.run_adoption_check
        )

        run = QemuRun(
            build_id=build.id,
            qemu_arch=payload.qemu_arch,
            qemu_target=qemu_target,
            shadow_packages_json=shadow_pkgs,
            filtered_hw_packages_json=filtered_hw,
            status=QemuRunStatus.QUEUED.value,
            checks_json={
                "run_adoption_check": effective_run_adoption,
                "timeout_sec": payload.timeout_sec,
            },
        )
        db.add(run)
        db.flush()
        build.qemu_run_id = run.id
        db.commit()
        db.refresh(run)
        return run

    def _find_reusable_local_image(self, build: FirmwareBuild, qemu_target: str) -> Path | None:
        if build.target.strip().lower() != qemu_target.lower():
            return None
        build_dir = self.builds_dir / build.id
        if not build_dir.is_dir():
            return None
        candidates: list[tuple[int, Path]] = []
        for art in build.artifacts_json or []:
            fname = str(art.get("filename", ""))
            lower = fname.lower()
            if not lower.endswith((".img.gz", ".img")):
                continue
            if "rootfs" in lower and "combined" not in lower:
                continue
            candidate = build_dir / fname
            if not candidate.is_file():
                continue
            if "combined" in lower and "ext4" in lower:
                priority = 0
            elif "combined" in lower:
                priority = 1
            else:
                priority = 2
            candidates.append((priority, candidate))
        if not candidates:
            for candidate in build_dir.iterdir():
                if not candidate.is_file():
                    continue
                lower = candidate.name.lower()
                if lower.startswith("qemu-shadow-") or not lower.endswith((".img.gz", ".img")):
                    continue
                if "rootfs" in lower and "combined" not in lower:
                    continue
                if "combined" in lower and "ext4" in lower:
                    priority = 0
                elif "combined" in lower:
                    priority = 1
                else:
                    priority = 2
                candidates.append((priority, candidate))
        if not candidates:
            return None
        candidates.sort(key=lambda item: item[0])
        return candidates[0][1]

    def find_cached_shadow_image(
        self,
        build: FirmwareBuild,
        qemu_target: str,
        qemu_arch: str = "x86_64",
        shadow_packages: list[str] | None = None,
    ) -> Path | None:
        reusable = self._find_reusable_local_image(build, qemu_target)
        if reusable is not None:
            return reusable
        build_dir = self.builds_dir / build.id
        if build_dir.is_dir():
            arch_candidates = sorted(
                build_dir.glob(f"qemu-shadow-{qemu_arch}*.img*"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            if arch_candidates:
                return arch_candidates[0]
            if qemu_arch == "x86_64":
                legacy_candidates = [
                    p
                    for p in sorted(
                        build_dir.glob("qemu-shadow-*.img*"),
                        key=lambda p: p.stat().st_mtime,
                        reverse=True,
                    )
                    if "aarch64" not in p.name
                ]
                if legacy_candidates:
                    return legacy_candidates[0]
        if (
            build.engine != BuildEngine.LOCAL_IMAGEBUILDER.value
            and self.shadow_cache_dir.is_dir()
        ):
            pkgs = (
                shadow_packages
                if shadow_packages is not None
                else filter_packages_for_qemu(list(build.resolved_packages_json or []))[0]
            )
            cache_key = self.compute_shadow_cache_key(
                openwrt_version=build.openwrt_version,
                qemu_target=qemu_target,
                qemu_arch=qemu_arch,
                shadow_packages=pkgs,
                uci_defaults_script=build.uci_defaults_script,
            )
            for suffix in (".img.gz", ".img"):
                shared = self.shadow_cache_dir / f"qemu-shadow-{qemu_arch}-{cache_key}{suffix}"
                if shared.is_file() and shared.stat().st_size > 0:
                    return shared
        return None

    async def prepare_and_start_preview(
        self,
        build_id: str,
        qemu_arch: str,
        session_factory: sessionmaker[Session],
        preview_state: dict[str, Any],
        asu_http_client: httpx.AsyncClient | None = None,
        runner_http_client: httpx.AsyncClient | None = None,
        request_id: str | None = None,
    ) -> None:
        def _owns() -> bool:
            return request_id is None or preview_state.get("request_id") == request_id

        if not _owns():
            return

        qemu_target = "x86/64" if qemu_arch == "x86_64" else "armsr/armv8"
        owns_asu = asu_http_client is None
        owns_runner = runner_http_client is None
        asu_client = asu_http_client or httpx.AsyncClient(timeout=60.0, follow_redirects=True)
        runner_client = runner_http_client or httpx.AsyncClient(timeout=30.0)
        try:
            with session_factory() as db:
                build = db.get(FirmwareBuild, build_id)
                if build is None:
                    raise LookupError(f"Firmware build '{build_id}' not found.")
                build_engine = build.engine
                cached = self.find_cached_shadow_image(build, qemu_target, qemu_arch)
                shadow_pkgs, _ = filter_packages_for_qemu(list(build.resolved_packages_json or []))
                openwrt_version = build.openwrt_version
                uci_script = build.uci_defaults_script

            if not _owns():
                return

            if cached is not None:
                image_path = cached
            elif build_engine == BuildEngine.LOCAL_IMAGEBUILDER.value:
                raise RuntimeError("Local ImageBuilder build cannot fall back to remote ASU.")
            else:
                preview_state.update(
                    {
                        "active": True,
                        "status": "building_test_image",
                        "build_id": build_id,
                        "qemu_arch": qemu_arch,
                        "error": None,
                    }
                )
                image_path = await self._build_shadow_image(
                    run_id=f"preview-{build_id[:8]}",
                    build_id=build_id,
                    openwrt_version=openwrt_version,
                    qemu_target=qemu_target,
                    qemu_arch=qemu_arch,
                    shadow_packages=shadow_pkgs,
                    uci_defaults_script=uci_script,
                    http_client=asu_client,
                )

            if not _owns():
                return

            resp = await runner_client.post(
                f"{self.qemu_runner_url}/preview/start",
                json={
                    "build_id": build_id,
                    "image_path": str(image_path),
                    "qemu_arch": qemu_arch,
                    "preview_port": 8085,
                    "timeout_sec": 180,
                },
            )
            resp.raise_for_status()
            if not _owns():
                try:
                    await runner_client.post(f"{self.qemu_runner_url}/preview/stop")
                except httpx.HTTPError:
                    pass
                return
            # Hand off status polling to qemu-runner ONLY after /preview/start succeeds and request still owns preview
            preview_state.update(
                {
                    "active": False,
                    "status": "booting",
                    "build_id": build_id,
                    "qemu_arch": qemu_arch,
                    "error": None,
                }
            )
        except (httpx.HTTPError, RuntimeError, TimeoutError, ValueError, LookupError, OSError) as exc:
            if _owns():
                preview_state.update(
                    {
                        "active": True,
                        "status": "error",
                        "build_id": build_id,
                        "qemu_arch": qemu_arch,
                        "error": str(exc),
                    }
                )
        finally:
            if owns_asu:
                await asu_client.aclose()
            if owns_runner:
                await runner_client.aclose()

    async def _build_shadow_image(
        self,
        run_id: str,
        build_id: str,
        openwrt_version: str,
        qemu_target: str,
        shadow_packages: list[str],
        uci_defaults_script: str | None,
        http_client: httpx.AsyncClient,
        qemu_arch: str = "x86_64",
    ) -> Path:
        await self.event_hub.publish(
            run_id,
            {
                "type": "status",
                "status": QemuRunStatus.BUILDING_TEST_IMAGE.value,
                "message": f"Building generic {qemu_target} shadow image via ASU...",
            },
        )

        asu_payload: dict[str, Any] = {
            "version": openwrt_version,
            "target": qemu_target,
            "profile": "generic",
            "packages": shadow_packages,
            "diff_packages": False,
        }
        safe_defaults = sanitize_uci_for_shadow_build(uci_defaults_script)
        if safe_defaults:
            asu_payload["defaults"] = safe_defaults

        candidates = self._effective_asu_urls()
        if not candidates:
            raise RuntimeError(
                "No ASU servers available in 'local_only' mode for shadow QEMU image build."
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
                            "type": "console",
                            "line": f"[asu-shadow] {candidate} returned HTTP {resp.status_code}; failing over...",
                        },
                    )
                    continue
                raise RuntimeError(
                    f"ASU shadow build submit failed ({resp.status_code}): {resp.text[:250]}"
                )
            except httpx.HTTPError as exc:
                last_exc = exc
                if idx < len(candidates) - 1:
                    await self.event_hub.publish(
                        run_id,
                        {
                            "type": "console",
                            "line": f"[asu-shadow] {candidate} unreachable ({exc}); failing over...",
                        },
                    )
                    continue
                raise

        if resp is None:
            if last_exc is not None:
                raise last_exc
            raise RuntimeError("Failed to submit ASU shadow build.")

        data = resp.json()
        req_hash = data.get("request_hash")
        polls = 0
        while resp.status_code == 202:
            polls += 1
            if polls > self.max_polls:
                raise TimeoutError("Timed out waiting for ASU shadow QEMU image.")
            detail = data.get("detail") or data.get("imagebuilder_status") or "Building shadow image..."
            await self.event_hub.publish(
                run_id,
                {"type": "console", "line": f"[asu-shadow] {detail}"},
            )
            await asyncio.sleep(self.poll_interval_sec)
            resp = await http_client.get(f"{active_asu_url}/api/v1/build/{req_hash}")
            if resp.status_code not in (200, 202):
                raise RuntimeError(f"ASU shadow poll failed ({resp.status_code}): {resp.text[:250]}")
            data = resp.json()

        bin_dir = str(data.get("bin_dir", "")).strip("/")
        images = data.get("images", [])
        chosen: dict[str, Any] | None = None
        for img in images:
            name = str(img.get("name", "")).lower()
            if "ext4" in name and "combined" in name and name.endswith((".img.gz", ".img")):
                chosen = img
                break
        if chosen is None:
            for img in images:
                name = str(img.get("name", "")).lower()
                if name.endswith((".img.gz", ".img")):
                    chosen = img
                    break
        if chosen is None:
            raise RuntimeError("ASU shadow build did not produce a bootable .img/.img.gz disk image.")

        orig_name = Path(str(chosen["name"])).name
        expected_sha = str(chosen.get("sha256", "")).lower().strip()
        if not _SHA256_HEX_RE.match(expected_sha):
            raise ValueError(
                f"ASU shadow image metadata missing valid 64-hex SHA-256 digest for {orig_name}; "
                "refusing to boot unverified shadow image."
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
                f"SHA-256 mismatch for QEMU shadow image {orig_name}: "
                f"expected {expected_sha}, got {actual_sha}"
            )

        out_dir = self.builds_dir / build_id
        out_dir.mkdir(parents=True, exist_ok=True)
        suffix = ".img.gz" if orig_name.endswith(".img.gz") else ".img"
        dest = out_dir / f"qemu-shadow-{qemu_arch}{suffix}"
        tmp_dest = out_dir / f".tmp-qemu-shadow-{qemu_arch}-{run_id[:8]}{suffix}"
        tmp_dest.write_bytes(art_resp.content)
        tmp_dest.replace(dest)

        try:
            cache_key = self.compute_shadow_cache_key(
                openwrt_version=openwrt_version,
                qemu_target=qemu_target,
                qemu_arch=qemu_arch,
                shadow_packages=shadow_packages,
                uci_defaults_script=uci_defaults_script,
            )
            self.shadow_cache_dir.mkdir(parents=True, exist_ok=True)
            shared_dest = self.shadow_cache_dir / f"qemu-shadow-{qemu_arch}-{cache_key}{suffix}"
            tmp_shared = self.shadow_cache_dir / f".tmp-qemu-shadow-{qemu_arch}-{run_id[:8]}{suffix}"
            tmp_shared.write_bytes(art_resp.content)
            tmp_shared.replace(shared_dest)
        except OSError:
            pass
        return dest

    async def execute_qemu_run(
        self,
        run_id: str,
        session_factory: sessionmaker[Session],
        asu_http_client: httpx.AsyncClient | None = None,
        runner_http_client: httpx.AsyncClient | None = None,
    ) -> None:
        with session_factory() as db:
            run = db.get(QemuRun, run_id)
            if run is None:
                return
            build = db.get(FirmwareBuild, run.build_id)
            if build is None:
                return

            qemu_arch = run.qemu_arch
            qemu_target = run.qemu_target
            shadow_pkgs = list(run.shadow_packages_json or [])
            openwrt_version = build.openwrt_version
            uci_script = build.uci_defaults_script
            build_id = build.id
            build_target = build.target
            build_engine = build.engine
            report = dict(build.conflict_report_json or {})
            disabled_services = list(report.get("disabled_services", []))
            run_opts = dict(run.checks_json or {})
            run_adoption_check = bool(run_opts.get("run_adoption_check", False))
            timeout_sec = int(run_opts.get("timeout_sec", 180))
            reusable_img = self.find_cached_shadow_image(
                build, qemu_target, qemu_arch, shadow_packages=shadow_pkgs
            )

        expected_packages = [p for p in shadow_pkgs if not p.startswith("-")]
        removed_packages = [p[1:] for p in shadow_pkgs if p.startswith("-")]

        self.qemu_logs_dir.mkdir(parents=True, exist_ok=True)
        log_path = self.qemu_logs_dir / f"{run_id}.log"

        owns_asu = asu_http_client is None
        owns_runner = runner_http_client is None
        asu_client = asu_http_client or httpx.AsyncClient(timeout=60.0, follow_redirects=True)
        runner_client = runner_http_client or httpx.AsyncClient(timeout=None)

        try:
            if reusable_img is not None:
                image_path = reusable_img
                cache_scope = (
                    "shared cache"
                    if reusable_img.parent.resolve() == self.shadow_cache_dir.resolve()
                    else f"build {build_id[:8]}"
                )
                await self.event_hub.publish(
                    run_id,
                    {
                        "type": "console",
                        "line": f"[qemu] Reusing cached {qemu_target} image from {cache_scope}: {image_path.name}",
                    },
                )
            elif build_engine == BuildEngine.LOCAL_IMAGEBUILDER.value:
                raise RuntimeError("Local ImageBuilder build cannot fall back to remote ASU.")
            else:
                if build_target.strip().lower() != qemu_target.lower():
                    await self.event_hub.publish(
                        run_id,
                        {
                            "type": "console",
                            "line": (
                                f"[qemu] Hardware target '{build_target}' produces a flashable firmware image "
                                f"that QEMU cannot boot directly; building a generic {qemu_target} shadow image "
                                "once and caching it for reuse."
                            ),
                        },
                    )
                with session_factory() as db:
                    r = db.get(QemuRun, run_id)
                    if r:
                        r.status = QemuRunStatus.BUILDING_TEST_IMAGE.value
                        db.commit()
                image_path = await self._build_shadow_image(
                    run_id=run_id,
                    build_id=build_id,
                    openwrt_version=openwrt_version,
                    qemu_target=qemu_target,
                    qemu_arch=qemu_arch,
                    shadow_packages=shadow_pkgs,
                    uci_defaults_script=uci_script,
                    http_client=asu_client,
                )

            with session_factory() as db:
                r = db.get(QemuRun, run_id)
                if r:
                    r.status = QemuRunStatus.BOOTING.value
                    r.console_log_path = str(log_path)
                    db.commit()

            adoption_test_token = (
                extract_enrollment_token_from_uci(uci_script) if run_adoption_check else None
            ) or ""

            runner_req = {
                "run_id": run_id,
                "image_path": str(image_path),
                "qemu_arch": qemu_arch,
                "openwrt_version": openwrt_version,
                "expected_packages": expected_packages,
                "removed_packages": removed_packages,
                "disabled_services": disabled_services,
                "run_adoption_check": run_adoption_check,
                "adoption_test_token": adoption_test_token,
                "timeout_sec": timeout_sec,
                "log_path": str(log_path),
            }

            final_status = QemuRunStatus.FAILED.value
            final_checks: dict[str, Any] = {}
            boot_duration: float | None = None
            captured_lines: list[str] = []

            async with runner_client.stream(
                "POST", f"{self.qemu_runner_url}/runs", json=runner_req
            ) as stream_resp:
                stream_resp.raise_for_status()
                async for raw_line in stream_resp.aiter_lines():
                    if not raw_line.strip():
                        continue
                    event = json.loads(raw_line)
                    ev_type = event.get("type")

                    if ev_type == "console":
                        line_txt = str(event.get("line", ""))
                        captured_lines.append(line_txt)
                    elif ev_type == "status":
                        st = str(event.get("status", QemuRunStatus.BOOTING.value))
                        with session_factory() as db:
                            r = db.get(QemuRun, run_id)
                            if r:
                                r.status = st
                                db.commit()
                    elif ev_type == "check":
                        key = str(event.get("key", ""))
                        if key:
                            final_checks[key] = {
                                "label": event.get("label", key),
                                "passed": bool(event.get("passed", False)),
                                "skipped": bool(event.get("skipped", False)),
                                "detail": str(event.get("detail", "")),
                            }
                    elif ev_type == "completed":
                        final_status = str(event.get("status", QemuRunStatus.FAILED.value))
                        boot_duration = event.get("boot_duration_sec")
                        if isinstance(event.get("checks"), dict):
                            final_checks = event["checks"]

                    await self.event_hub.publish(run_id, event)

            if captured_lines and not log_path.exists():
                log_path.write_text("\n".join(captured_lines) + "\n", encoding="utf-8")

            with session_factory() as db:
                r = db.get(QemuRun, run_id)
                if r:
                    if r.status != QemuRunStatus.STOPPED.value:
                        r.status = final_status
                    r.boot_duration_sec = boot_duration
                    r.checks_json = final_checks
                    r.console_log_path = str(log_path)
                    r.finished_at = datetime.now(UTC)
                    db.commit()
        except (httpx.HTTPError, RuntimeError, TimeoutError, ValueError, OSError) as exc:
            err_checks = {"error": str(exc)}
            was_stopped = False
            with session_factory() as db:
                r = db.get(QemuRun, run_id)
                if r:
                    if r.status == QemuRunStatus.STOPPED.value:
                        was_stopped = True
                    else:
                        r.status = QemuRunStatus.FAILED.value
                        r.checks_json = err_checks
                    r.finished_at = datetime.now(UTC)
                    db.commit()
            if not was_stopped:
                await self.event_hub.publish(
                    run_id,
                    {
                        "type": "completed",
                        "status": QemuRunStatus.FAILED.value,
                        "message": f"QEMU verification failed: {exc}",
                        "checks": err_checks,
                    },
                )
        finally:
            if owns_asu:
                await asu_client.aclose()
            if owns_runner:
                await runner_client.aclose()
