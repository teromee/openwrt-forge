from __future__ import annotations

import asyncio
import hashlib
import re
from collections import defaultdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy.orm import Session, sessionmaker

from app.db.models import FirmwareBuild
from app.schemas.builder import PackageResolveRequest
from app.schemas.builds import BuildArtifact, FirmwareBuildCreate
from app.schemas.enums import BuildEngine, BuildStatus
from app.services.asu_client import (
    AsuMetadataService,
    _is_public_openwrt_url,
    _validate_path_segment,
    parse_full_target,
)
from app.services.conflict_resolver import ConflictResolver
from app.services.uci_generator import UciGeneratorService

ROLE_FILENAME_PREFIX: dict[str, str] = {
    "router": "Router",
    "dumb_ap": "DumbAP",
    "smart_ap": "SmartAP",
    "mesh_node": "MeshNode",
    "mesh_router": "MeshRouter",
}

_MULTI_EXTS = (".img.gz", ".tar.gz", ".tar.zst", ".squashfs.bin")
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")


def _extract_extension(filename: str) -> str:
    lower = filename.lower()
    for ext in _MULTI_EXTS:
        if lower.endswith(ext):
            return filename[-len(ext) :]
    suffix = Path(filename).suffix
    return suffix or ".bin"


def _clean_router_model(profile: str) -> str:
    # Strip vendor prefix before '_' (e.g. 'cudy_wr3000s-v1' -> 'wr3000s-v1')
    raw = profile.split("_", 1)[1] if "_" in profile else profile
    raw = re.sub(r"-v\d+$", "", raw, flags=re.IGNORECASE)
    tokens = [t for t in re.split(r"[^a-zA-Z0-9]+", raw) if t]
    if not tokens:
        return "Router"
    formatted = []
    for tok in tokens:
        # Preserve acronyms / alphanumeric model numbers in uppercase (e.g. WR3000S, RE3000, C7)
        if any(ch.isdigit() for ch in tok) or len(tok) <= 3:
            formatted.append(tok.upper())
        else:
            formatted.append(tok.capitalize())
    return "".join(formatted)


def format_friendly_artifact_name(
    role: str,
    profile: str,
    openwrt_version: str,
    original_filename: str,
    image_type: str = "",
) -> str:
    """Format completed artifacts as e.g. SmartAP_WR3000S_OpenWrt-25.12.6-sysupgrade.bin."""
    role_prefix = ROLE_FILENAME_PREFIX.get(role, "Custom")
    model_slug = _clean_router_model(profile)
    ver_clean = re.sub(r"[^a-zA-Z0-9._-]+", "", openwrt_version) or "custom"
    type_clean = re.sub(r"[^a-zA-Z0-9_-]+", "", image_type)
    lower_orig = original_filename.lower()
    lower_type = type_clean.lower()
    if type_clean:
        if "squashfs" in lower_orig and "squashfs" not in lower_type:
            type_clean = f"squashfs-{type_clean}"
        elif "ext4" in lower_orig and "ext4" not in lower_type:
            type_clean = f"ext4-{type_clean}"
    ext = _extract_extension(original_filename)
    if type_clean:
        return f"{role_prefix}_{model_slug}_OpenWrt-{ver_clean}-{type_clean}{ext}"
    return f"{role_prefix}_{model_slug}_OpenWrt-{ver_clean}{ext}"


def artifact_matches_selected_types(
    original_filename: str,
    image_type: str,
    selected_types: list[str],
) -> bool:
    """Return True if an ASU artifact matches any user-selected image format checkbox."""
    if not selected_types:
        return True
    haystack = f"{image_type} {original_filename}".lower()
    return any(tok.strip().lower() in haystack for tok in selected_types if tok.strip())


class HardConflictError(ValueError):
    """Raised when a firmware build request has unresolved mutually exclusive packages."""

    def __init__(self, message: str, conflict_report: dict[str, Any]) -> None:
        super().__init__(message)
        self.conflict_report = conflict_report


class UnsupportedEngineError(NotImplementedError):
    """Raised when an unsupported build engine such as local_imagebuilder is requested."""


class BuildEventHub:
    """In-memory pub/sub hub streaming live firmware build events over WebSockets."""

    def __init__(self) -> None:
        self._subscribers: dict[str, list[asyncio.Queue[dict[str, Any]]]] = defaultdict(list)

    def subscribe(self, build_id: str) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=100)
        self._subscribers[build_id].append(queue)
        return queue

    def unsubscribe(self, build_id: str, queue: asyncio.Queue[dict[str, Any]]) -> None:
        if build_id in self._subscribers and queue in self._subscribers[build_id]:
            self._subscribers[build_id].remove(queue)
            if not self._subscribers[build_id]:
                del self._subscribers[build_id]

    async def publish(self, build_id: str, event: dict[str, Any]) -> None:
        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "build_id": build_id,
            **event,
        }
        for queue in list(self._subscribers.get(build_id, [])):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            await queue.put(payload)


build_event_hub = BuildEventHub()


class BuildOrchestrator:
    """Coordinates package conflict resolution, UCI script generation, and ASU image builds."""

    def __init__(
        self,
        builds_dir: Path,
        asu_base_url: str,
        uci_generator: UciGeneratorService,
        resolver: ConflictResolver | None = None,
        event_hub: BuildEventHub | None = None,
        poll_interval_sec: float = 2.0,
        max_polls: int = 180,
        asu_metadata: AsuMetadataService | None = None,
        asu_fallback_urls: list[str] | None = None,
        source_priority: str = "remote_first",
        http_timeout_sec: float = 60.0,
    ) -> None:
        self.builds_dir = builds_dir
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
        self.uci_generator = uci_generator
        self.resolver = resolver or ConflictResolver()
        self.event_hub = event_hub or build_event_hub
        self.poll_interval_sec = poll_interval_sec
        self.max_polls = max_polls
        self.asu_metadata = asu_metadata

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

    def create_build_record(self, db: Session, payload: FirmwareBuildCreate) -> FirmwareBuild:
        if payload.engine == BuildEngine.LOCAL_IMAGEBUILDER:
            raise UnsupportedEngineError(
                "Local Docker ImageBuilder execution is not yet implemented; "
                "remote ASU fallback is disabled for local builds."
            )

        target_name, subtarget_name = parse_full_target(payload.target)
        safe_profile = _validate_path_segment("profile", payload.profile)
        safe_ver = _validate_path_segment("version", payload.openwrt_version)

        defaults = list(payload.profile_default_packages)
        defaults_completeness = payload.defaults_completeness
        cached_arch_packages = ""
        if self.asu_metadata is not None:
            cached_profiles = self.asu_metadata.get_cached_target_profiles(
                safe_ver, target_name, subtarget_name
            )
            if cached_profiles is not None:
                cached_arch_packages = str(cached_profiles.get("arch_packages", "") or "")
                summary = self.asu_metadata.extract_profile_summary(cached_profiles, safe_profile)
                if summary is None:
                    raise ValueError(
                        f"Profile '{safe_profile}' is not published for OpenWrt {safe_ver} "
                        f"({target_name}/{subtarget_name})."
                    )
                if defaults_completeness != "complete" and summary.get("default_packages"):
                    defaults = list(summary["default_packages"])
                    defaults_completeness = "complete"

        pkg_index = (
            self.asu_metadata.get_cached_package_index(safe_ver, cached_arch_packages)
            if self.asu_metadata is not None and cached_arch_packages
            else None
        )

        use_batman_adv = bool(
            payload.use_batman_adv
            or (
                payload.uci_config is not None
                and payload.uci_config.mesh is not None
                and payload.uci_config.mesh.use_batman_adv
            )
        )

        resolution = self.resolver.resolve(
            PackageResolveRequest(
                openwrt_version=safe_ver,
                target=f"{target_name}/{subtarget_name}",
                profile=safe_profile,
                role=payload.role,
                profile_default_packages=defaults,
                defaults_completeness=defaults_completeness,
                use_batman_adv=use_batman_adv,
                add_packages=payload.add_packages,
                remove_packages=payload.remove_packages,
                device_flash_mb=payload.device_flash_mb,
                diff_packages=True,
            ),
            pkg_index=pkg_index,
        )

        report = resolution.model_dump(mode="json")
        if not resolution.can_build:
            raise HardConflictError(
                "Unresolved hard package conflicts prevent building firmware.",
                conflict_report=report,
            )

        uci_script: str | None = None
        if payload.custom_uci_defaults is not None:
            uci_script = payload.custom_uci_defaults.replace("\r\n", "\n")
            adoption_enabled = bool(
                re.search(r"option\s+enrollment_token\s+['\"]?[^\s'\"]+", uci_script)
            )
        elif payload.uci_config is not None:
            generated = self.uci_generator.generate(payload.uci_config)
            uci_script = generated.script
            adoption_enabled = bool(payload.uci_config.adoption.is_enabled)
            if generated.warnings:
                report["uci_warnings"] = generated.warnings
        else:
            adoption_enabled = False

        uci_size_bytes = len(uci_script.encode("utf-8")) if uci_script is not None else 0
        uci_fits_asu = uci_size_bytes <= self.uci_generator.max_asu_bytes
        if uci_script is not None:
            report["uci_size_bytes"] = uci_size_bytes
            report["uci_fits_asu_limit"] = uci_fits_asu
        if (
            payload.engine == BuildEngine.ASU
            and uci_script is not None
            and not uci_fits_asu
        ):
            raise ValueError(
                f"First-boot UCI defaults script is {uci_size_bytes} UTF-8 bytes, "
                f"exceeding the OpenWrt ASU {self.uci_generator.max_asu_bytes}-byte limit."
            )

        initial_status = BuildStatus.QUEUED.value
        report["adoption_enabled"] = adoption_enabled
        report["selected_image_types"] = list(payload.selected_image_types)

        build = FirmwareBuild(
            target=f"{target_name}/{subtarget_name}",
            profile=safe_profile,
            openwrt_version=safe_ver,
            role=payload.role.value if payload.role else "custom",
            builder_mode=payload.builder_mode.value,
            engine=payload.engine.value,
            requested_packages_json=list(payload.add_packages),
            resolved_packages_json=list(resolution.final_asu_packages),
            conflict_report_json=report,
            uci_defaults_script=uci_script,
            status=initial_status,
            artifacts_json=[],
        )
        db.add(build)
        db.commit()
        db.refresh(build)
        return build

    @staticmethod
    def _record_progress(
        session_factory: sessionmaker[Session],
        build_id: str,
        *,
        status: str | None = None,
        stage: str,
        progress_pct: int,
        message: str,
        request_hash: str | None = None,
        artifacts: list[dict[str, Any]] | None = None,
        build_error: str | None = None,
        extra_report: dict[str, Any] | None = None,
    ) -> None:
        with session_factory() as db:
            build = db.get(FirmwareBuild, build_id)
            if build is None:
                return
            if status is not None:
                build.status = status
            if request_hash is not None:
                build.asu_request_hash = request_hash
            if artifacts is not None:
                build.artifacts_json = artifacts
            report = dict(build.conflict_report_json or {})
            report["current_stage"] = stage
            report["progress_pct"] = progress_pct
            logs = list(report.get("build_logs", []))
            pct_prefix = (
                f"[{progress_pct}%] "
                if status != BuildStatus.FAILED.value and not message.startswith("[")
                else ""
            )
            logs.append(f"[{datetime.now(UTC).strftime('%H:%M:%S')}] {pct_prefix}{message}")
            report["build_logs"] = logs[-50:]
            if build_error is not None:
                report["build_error"] = build_error
            if extra_report:
                report.update(extra_report)
            build.conflict_report_json = report
            db.commit()

    @staticmethod
    def _format_asu_progress(
        data: dict[str, Any],
        poll_count: int,
        elapsed_sec: float,
        last_pct: int,
    ) -> tuple[int, str]:
        """Convert ASU poll payload into a monotonic estimated percentage and readable log line."""
        raw_status = str(data.get("imagebuilder_status") or "").strip().lower()
        raw_detail = str(data.get("detail") or "").strip()
        queue_pos = data.get("queue_position")

        stage_map: list[tuple[tuple[str, ...], int, int, str]] = [
            (("container_setup", "setup"), 26, 32, "Preparing ASU build container"),
            (("download_imagebuilder", "download"), 30, 38, "Downloading OpenWrt ImageBuilder"),
            (("unpack_imagebuilder", "unpack"), 36, 42, "Unpacking OpenWrt ImageBuilder"),
            (("validate_revision", "validate_manifest"), 40, 46, "Validating target & package manifest"),
            (("collect_packages", "calculate_packages_hash", "packages"), 44, 52, "Resolving & hashing packages"),
            (("building_image", "build_image", "building"), 50, 68, "Building OpenWrt image on ASU"),
            (("sign", "checksum", "finalize"), 64, 69, "Finalizing & checksumming images"),
        ]

        elapsed_int = max(1, int(round(elapsed_sec)))
        elapsed_label = f"{elapsed_int}s elapsed"

        if isinstance(queue_pos, int) and queue_pos > 0:
            pct = max(last_pct, min(26, 20 + poll_count))
            return pct, f"Waiting in ASU build queue (position #{queue_pos}, est.) — {elapsed_label}"

        status_text = raw_status or raw_detail.lower()
        for tokens, floor_pct, ceil_pct, label in stage_map:
            if any(tok in status_text for tok in tokens):
                span = max(1, ceil_pct - floor_pct)
                est_pct = min(ceil_pct, floor_pct + min(span, poll_count * 2))
                pct = max(last_pct, est_pct)
                suffix = f" ({raw_status})" if raw_status else ""
                return pct, f"{label}{suffix} (est.) — {elapsed_label}"

        smooth_pct = min(68, 22 + int(poll_count * 5))
        pct = max(last_pct, smooth_pct)
        phase_hint = "Building OpenWrt image on ASU"
        if raw_detail and raw_detail.lower() not in ("started", "init", "building"):
            phase_hint = raw_detail
        elif raw_detail.lower() == "started":
            phase_hint = "Building OpenWrt image on ASU (started)"
        return pct, f"{phase_hint} (est.) — {elapsed_label}"

    async def execute_asu_build(
        self,
        build_id: str,
        session_factory: sessionmaker[Session],
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        with session_factory() as db:
            build = db.get(FirmwareBuild, build_id)
            if build is None:
                return
            asu_payload: dict[str, Any] = {
                "version": build.openwrt_version,
                "target": build.target,
                "profile": build.profile,
                "packages": list(build.resolved_packages_json),
                "diff_packages": False,
            }
            if build.uci_defaults_script:
                asu_payload["defaults"] = build.uci_defaults_script

        self._record_progress(
            session_factory,
            build_id,
            status=BuildStatus.BUILDING.value,
            stage="submitting",
            progress_pct=10,
            message="Submitting build request to OpenWrt ASU API...",
        )
        await self.event_hub.publish(
            build_id,
            {
                "type": "status",
                "status": BuildStatus.BUILDING.value,
                "stage": "submitting",
                "progress_pct": 10,
                "message": "Submitting build request to OpenWrt ASU API...",
            },
        )

        owns_client = http_client is None
        client = http_client or httpx.AsyncClient(
            timeout=self.http_timeout_sec, follow_redirects=True
        )
        try:
            candidates = self._effective_asu_urls()
            if not candidates:
                raise RuntimeError(
                    "No ASU build servers are enabled in 'local_only' mode. Configure a local/LAN ASU server URL in Settings or switch Source Priority."
                )

            active_asu_url = candidates[0]
            response: httpx.Response | None = None
            last_exc: Exception | None = None
            for idx, candidate in enumerate(candidates):
                submit_url = f"{candidate}/api/v1/build"
                try:
                    response = await client.post(submit_url, json=asu_payload)
                    if response.status_code in (200, 202):
                        active_asu_url = candidate
                        break
                    if (
                        response.status_code in (404, 429) or response.status_code >= 500
                    ) and idx < len(candidates) - 1:
                        self._record_progress(
                            session_factory,
                            build_id,
                            stage="submitting",
                            progress_pct=12,
                            message=f"ASU server {candidate} returned HTTP {response.status_code}; failing over...",
                        )
                        continue
                    raise RuntimeError(
                        f"ASU submit failed ({response.status_code}): {response.text[:300]}"
                    )
                except httpx.HTTPError as exc:
                    last_exc = exc
                    if idx < len(candidates) - 1:
                        self._record_progress(
                            session_factory,
                            build_id,
                            stage="submitting",
                            progress_pct=12,
                            message=f"ASU server {candidate} unreachable ({exc}); failing over...",
                        )
                        continue
                    raise

            if response is None:
                if last_exc is not None:
                    raise last_exc
                raise RuntimeError("Failed to submit build to any configured ASU server.")

            data = response.json()
            request_hash = data.get("request_hash")
            self._record_progress(
                session_factory,
                build_id,
                stage="building",
                progress_pct=20,
                message=(
                    f"ASU accepted build on {active_asu_url} (hash: {str(request_hash)[:12]})."
                    if request_hash
                    else f"ASU returned build response from {active_asu_url}."
                ),
                request_hash=str(request_hash) if request_hash else None,
                extra_report={"asu_server_used": active_asu_url},
            )

            poll_count = 0
            last_pct = 20
            build_started_at = asyncio.get_running_loop().time()
            while response.status_code == 202:
                poll_count += 1
                if poll_count > self.max_polls:
                    raise TimeoutError("Timed out waiting for OpenWrt ASU build to finish.")
                elapsed_sec = asyncio.get_running_loop().time() - build_started_at
                pct, msg = self._format_asu_progress(data, poll_count, elapsed_sec, last_pct)
                last_pct = pct
                self._record_progress(
                    session_factory,
                    build_id,
                    stage="building",
                    progress_pct=pct,
                    message=msg,
                )
                await self.event_hub.publish(
                    build_id,
                    {
                        "type": "progress",
                        "status": BuildStatus.BUILDING.value,
                        "stage": "building",
                        "progress_pct": pct,
                        "message": msg,
                    },
                )
                await asyncio.sleep(self.poll_interval_sec)
                poll_url = f"{active_asu_url}/api/v1/build/{request_hash}"
                response = await client.get(poll_url)
                if response.status_code not in (200, 202):
                    raise RuntimeError(f"ASU poll failed ({response.status_code}): {response.text[:300]}")
                data = response.json()

            # HTTP 200 — download & verify artifacts
            bin_dir = str(data.get("bin_dir", "")).strip("/")
            images = data.get("images", [])
            build_out_dir = self.builds_dir / build_id
            build_out_dir.mkdir(parents=True, exist_ok=True)

            artifacts: list[BuildArtifact] = []
            sha_lines: list[str] = []
            used_names: set[str] = set()
            total_imgs = max(1, len(images))

            with session_factory() as db:
                meta_build = db.get(FirmwareBuild, build_id)
                build_role = meta_build.role if meta_build else "custom"
                build_profile = meta_build.profile if meta_build else "router"
                build_version = meta_build.openwrt_version if meta_build else "custom"
                selected_types = list(
                    (meta_build.conflict_report_json or {}).get("selected_image_types", [])
                    if meta_build
                    else []
                )

            filtered_images = [
                img
                for img in images
                if artifact_matches_selected_types(
                    str(img.get("name", "")),
                    str(img.get("type", "")),
                    selected_types,
                )
            ]
            # Safety fallback if a board doesn't label images with selected keywords
            if not filtered_images and images:
                filtered_images = list(images)
                fallback_note = (
                    f"No image names matched {selected_types}; fell back to all "
                    f"{len(images)} returned ASU image(s). Verify exact image type before flashing."
                )
                self._record_progress(
                    session_factory,
                    build_id,
                    stage="downloading",
                    progress_pct=70,
                    message=fallback_note,
                    extra_report={
                        "image_filter_fallback": True,
                        "image_filter_fallback_note": fallback_note,
                    },
                )
            total_imgs = max(1, len(filtered_images))

            for idx, img in enumerate(filtered_images, start=1):
                orig_filename = Path(str(img.get("name", ""))).name
                if not orig_filename:
                    continue
                expected_sha = str(img.get("sha256", "")).lower().strip()
                if not _SHA256_HEX_RE.match(expected_sha):
                    raise ValueError(
                        f"ASU metadata missing valid 64-hex SHA-256 digest for {orig_filename}; "
                        "refusing to mark artifact verified."
                    )
                img_type = str(img.get("type", "sysupgrade"))
                download_url = (
                    f"{active_asu_url}/store/{bin_dir}/{orig_filename}"
                    if bin_dir
                    else f"{active_asu_url}/store/{orig_filename}"
                )

                friendly_name = format_friendly_artifact_name(
                    role=build_role,
                    profile=build_profile,
                    openwrt_version=build_version,
                    original_filename=orig_filename,
                    image_type=img_type,
                )
                if friendly_name in used_names:
                    stem, ext = friendly_name[: -len(_extract_extension(friendly_name))], _extract_extension(friendly_name)
                    friendly_name = f"{stem}-{idx}{ext}"
                used_names.add(friendly_name)

                dl_pct = min(95, 70 + int((idx / total_imgs) * 24))
                self._record_progress(
                    session_factory,
                    build_id,
                    stage="downloading",
                    progress_pct=dl_pct,
                    message=f"Downloading & verifying SHA-256 -> {friendly_name}...",
                )
                await self.event_hub.publish(
                    build_id,
                    {
                        "type": "log",
                        "status": BuildStatus.BUILDING.value,
                        "stage": "downloading",
                        "progress_pct": dl_pct,
                        "message": f"Downloading & verifying SHA-256 -> {friendly_name}...",
                    },
                )
                art_resp = await client.get(download_url)
                art_resp.raise_for_status()
                content = art_resp.content

                actual_sha = hashlib.sha256(content).hexdigest().lower()
                if actual_sha != expected_sha:
                    raise ValueError(
                        f"SHA-256 mismatch for {orig_filename}: expected {expected_sha}, got {actual_sha}"
                    )

                dest_path = build_out_dir / friendly_name
                dest_path.write_bytes(content)
                sha_lines.append(f"{actual_sha}  {friendly_name}")
                artifacts.append(
                    BuildArtifact(
                        filename=friendly_name,
                        original_filename=orig_filename,
                        image_type=img_type,
                        size_bytes=len(content),
                        sha256=actual_sha,
                        sha256_verified=True,
                    )
                )

            if not artifacts:
                raise RuntimeError(
                    "ASU completed without returning any downloadable firmware images."
                )

            if sha_lines:
                (build_out_dir / "sha256sums.txt").write_text(
                    "\n".join(sha_lines) + "\n", encoding="utf-8"
                )

            artifact_dicts = [a.model_dump() for a in artifacts]
            self._record_progress(
                session_factory,
                build_id,
                status=BuildStatus.SUCCEEDED.value,
                stage="succeeded",
                progress_pct=100,
                message=f"Build succeeded with {len(artifacts)} verified artifact(s).",
                artifacts=artifact_dicts,
            )

            await self.event_hub.publish(
                build_id,
                {
                    "type": "completed",
                    "status": BuildStatus.SUCCEEDED.value,
                    "stage": "succeeded",
                    "progress_pct": 100,
                    "message": f"Build succeeded with {len(artifacts)} verified artifact(s).",
                    "artifacts": artifact_dicts,
                },
            )
        except (httpx.HTTPError, RuntimeError, TimeoutError, ValueError, OSError) as exc:
            self._record_progress(
                session_factory,
                build_id,
                status=BuildStatus.FAILED.value,
                stage="failed",
                progress_pct=100,
                message=f"Build failed: {exc}",
                build_error=str(exc),
            )

            await self.event_hub.publish(
                build_id,
                {
                    "type": "failed",
                    "status": BuildStatus.FAILED.value,
                    "stage": "failed",
                    "progress_pct": 100,
                    "message": f"Build failed: {exc}",
                },
            )
        finally:
            if owns_client:
                await client.aclose()
