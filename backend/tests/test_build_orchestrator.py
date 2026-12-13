from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app.db.models import FirmwareBuild
from app.db.session import create_db_engine, init_db
from app.schemas.builds import (
    AdoptionBindingConfig,
    FirmwareBuildCreate,
    UciGenerateRequest,
)
from app.schemas.enums import BuildEngine, BuildMode, BuildStatus, DeviceRole
from app.services.build_orchestrator import BuildEventHub, BuildOrchestrator, HardConflictError
from app.services.uci_generator import UciGeneratorService

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"


def _make_orchestrator(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'orch.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    uci_gen = UciGeneratorService(agent_dir=AGENT_DIR)
    orch = BuildOrchestrator(
        builds_dir=tmp_path / "builds",
        asu_base_url="https://asu.mock.local",
        uci_generator=uci_gen,
        event_hub=BuildEventHub(),
        poll_interval_sec=0.01,
        max_polls=5,
    )
    return engine, SessionFactory, orch


@pytest.mark.asyncio
async def test_execute_asu_build_downloads_and_verifies_sha256(tmp_path: Path) -> None:
    engine, SessionFactory, orch = _make_orchestrator(tmp_path)
    fake_firmware = b"OPENWRT-FAKE-FILOGIC-SYSUPGRADE-IMAGE"
    expected_sha = hashlib.sha256(fake_firmware).hexdigest()
    poll_calls = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/build":
            body = json.loads(request.content.decode("utf-8"))
            assert body["diff_packages"] is False
            packages = body["packages"]
            # ImageBuilder delta: additions and -pkg exclusions, not the full kept set.
            assert "-wpad-basic-mbedtls" in packages
            assert "wpad-mesh-mbedtls" in packages
            assert "base-files" not in packages
            positive = {pkg for pkg in packages if not str(pkg).startswith("-")}
            negative = {str(pkg)[1:] for pkg in packages if str(pkg).startswith("-")}
            assert positive.isdisjoint(negative)
            return httpx.Response(202, json={"request_hash": "hash123", "detail": "queued"})
        if request.method == "GET" and request.url.path == "/api/v1/build/hash123":
            poll_calls["count"] += 1
            if poll_calls["count"] == 1:
                return httpx.Response(202, json={"request_hash": "hash123", "detail": "building"})
            return httpx.Response(
                200,
                json={
                    "bin_dir": "abc123",
                    "images": [
                        {
                            "name": "openwrt-25.12.0-mediatek-filogic-cudy_wr3000s-v1-sysupgrade.bin",
                            "type": "sysupgrade",
                            "sha256": expected_sha,
                        }
                    ],
                },
            )
        if request.method == "GET" and request.url.path.startswith("/store/abc123/"):
            return httpx.Response(200, content=fake_firmware)
        return httpx.Response(404)

    try:
        with SessionFactory() as db:
            build = orch.create_build_record(
                db,
                FirmwareBuildCreate(
                    openwrt_version="25.12.0",
                    target="mediatek/filogic",
                    profile="cudy_wr3000s-v1",
                    role=DeviceRole.MESH_NODE,
                    builder_mode=BuildMode.SIMPLE,
                    engine=BuildEngine.ASU,
                    profile_default_packages=["base-files", "wpad-basic-mbedtls", "dnsmasq"],
                    uci_config=UciGenerateRequest(
                        role=DeviceRole.MESH_NODE,
                        hostname="cudy-mesh-01",
                        adoption=AdoptionBindingConfig(controller_url="http://192.168.1.10:8000"),
                    ),
                ),
            )
            assert build.status == BuildStatus.QUEUED.value
            assert "-wpad-basic-mbedtls" in build.resolved_packages_json

        transport = httpx.MockTransport(handler)
        async with httpx.AsyncClient(transport=transport) as client:
            await orch.execute_asu_build(build.id, SessionFactory, http_client=client)

        with SessionFactory() as db:
            refreshed = db.get(FirmwareBuild, build.id)
            assert refreshed is not None
            assert refreshed.status == BuildStatus.SUCCEEDED.value
            assert refreshed.asu_request_hash == "hash123"
            assert len(refreshed.artifacts_json) == 1
            art = refreshed.artifacts_json[0]
            assert art["filename"] == "MeshNode_WR3000S_OpenWrt-25.12.0-sysupgrade.bin"
            assert art["original_filename"] == "openwrt-25.12.0-mediatek-filogic-cudy_wr3000s-v1-sysupgrade.bin"
            assert art["sha256"] == expected_sha
            assert art["size_bytes"] == len(fake_firmware)

        saved_bin = tmp_path / "builds" / build.id / art["filename"]
        assert saved_bin.read_bytes() == fake_firmware
        sha_file = tmp_path / "builds" / build.id / "sha256sums.txt"
        assert expected_sha in sha_file.read_text(encoding="utf-8")
    finally:
        engine.dispose()


def test_create_build_rejects_hard_conflicts(tmp_path: Path) -> None:
    engine, SessionFactory, orch = _make_orchestrator(tmp_path)
    try:
        with SessionFactory() as db, pytest.raises(HardConflictError) as exc_info:
            orch.create_build_record(
                db,
                FirmwareBuildCreate(
                    openwrt_version="25.12.0",
                    target="mediatek/filogic",
                    profile="cudy_wr3000s-v1",
                    role=None,
                    builder_mode=BuildMode.ADVANCED,
                    add_packages=["wpad-mbedtls", "wpad-mesh-mbedtls"],
                ),
            )
        assert len(exc_info.value.conflict_report["hard_conflicts"]) == 1
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_execute_asu_build_records_failure_on_asu_error(tmp_path: Path) -> None:
    engine, SessionFactory, orch = _make_orchestrator(tmp_path)

    def error_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(500, text="Internal ImageBuilder failure")

    try:
        with SessionFactory() as db:
            build = orch.create_build_record(
                db,
                FirmwareBuildCreate(
                    openwrt_version="25.12.0",
                    target="mediatek/filogic",
                    profile="cudy_wr3000s-v1",
                    role=DeviceRole.ROUTER,
                ),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(error_handler)) as client:
            await orch.execute_asu_build(build.id, SessionFactory, http_client=client)

        with SessionFactory() as db:
            refreshed = db.get(FirmwareBuild, build.id)
            assert refreshed is not None
            assert refreshed.status == BuildStatus.FAILED.value
            assert "500" in refreshed.conflict_report_json["build_error"]
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_execute_asu_build_fails_when_zero_images_returned(tmp_path: Path) -> None:
    engine, SessionFactory, orch = _make_orchestrator(tmp_path)

    def empty_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"bin_dir": "abc", "images": []})

    try:
        with SessionFactory() as db:
            build = orch.create_build_record(
                db,
                FirmwareBuildCreate(
                    openwrt_version="25.12.6",
                    target="x86/64",
                    profile="generic",
                    role=DeviceRole.ROUTER,
                ),
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(empty_handler)) as client:
            await orch.execute_asu_build(build.id, SessionFactory, http_client=client)

        with SessionFactory() as db:
            refreshed = db.get(FirmwareBuild, build.id)
            assert refreshed is not None
            assert refreshed.status == BuildStatus.FAILED.value
            assert "without returning any downloadable" in refreshed.conflict_report_json["build_error"]
    finally:
        engine.dispose()
