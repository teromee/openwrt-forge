from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.db.base import Base
from app.db.models import FirmwareBuild
from app.main import app
from app.schemas.builds import FirmwareBuildCreate
from app.schemas.enums import BuildEngine, DeviceRole
from app.services.app_settings import AppSettingsService
from app.services.asu_client import AsuMetadataService
from app.services.build_orchestrator import BuildOrchestrator
from app.services.qemu_orchestrator import QemuOrchestrator
from app.services.toh_sync import TohService
from app.services.uci_generator import UciGeneratorService


def _isolated_data_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(settings, "data_dir", data_dir)
    monkeypatch.setattr(settings, "require_operator_auth", False)
    monkeypatch.setattr(settings, "operator_api_key", "")
    monkeypatch.delenv("FORGE_LOCAL_MIRROR_DIR", raising=False)
    monkeypatch.delenv("FORGE_LOCAL_TOH_DB_PATH", raising=False)
    return data_dir


def test_settings_api_crud_validation_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = _isolated_data_dir(tmp_path, monkeypatch)
    client = TestClient(app)

    resp = client.get("/api/v1/settings")
    assert resp.status_code == 200
    body = resp.json()
    assert body["using_defaults"] is True
    assert body["source_priority"] == "remote_first"
    assert body["asu_urls"] == [settings.asu_base_url.rstrip("/")]

    # Reject disallowed container escape path
    bad_path = client.put(
        "/api/v1/settings",
        json={"local_mirror_dir": "/etc/passwd"},
    )
    assert bad_path.status_code == 422

    # Reject invalid URL scheme
    bad_url = client.put(
        "/api/v1/settings",
        json={"asu_urls": ["ftp://invalid.local"]},
    )
    assert bad_url.status_code == 422

    # Save valid custom mirrors and local_first priority
    custom_mirror = (data_dir / "local-mirror").as_posix()
    custom_toh = (data_dir / "local-mirror" / "toh.json").as_posix()
    saved = client.put(
        "/api/v1/settings",
        json={
            "source_priority": "local_first",
            "asu_urls": ["http://asu-local:8000", "https://sysupgrade.openwrt.org"],
            "package_download_urls": ["http://mirror-local:8080", "https://downloads.openwrt.org"],
            "toh_urls": ["http://mirror-local:8080/toh.json", "https://openwrt.org/toh.json"],
            "local_mirror_dir": custom_mirror,
            "local_toh_db_path": custom_toh,
            "cache_ttl_seconds": 3600,
            "http_timeout_seconds": 15.0,
        },
    )
    assert saved.status_code == 200
    saved_body = saved.json()
    assert saved_body["using_defaults"] is False
    assert saved_body["source_priority"] == "local_first"
    assert saved_body["asu_urls"] == ["http://asu-local:8000", "https://sysupgrade.openwrt.org"]

    # Health exposes live source_priority
    health = client.get("/api/v1/health")
    assert health.status_code == 200
    assert health.json()["source_priority"] == "local_first"

    # Operator auth protects settings endpoints when enabled
    monkeypatch.setattr(settings, "require_operator_auth", True)
    monkeypatch.setattr(settings, "operator_api_key", "secret-key-123")
    unauth = client.get("/api/v1/settings")
    assert unauth.status_code == 401
    authed = client.get("/api/v1/settings", headers={"X-Forge-API-Key": "secret-key-123"})
    assert authed.status_code == 200
    assert authed.json()["source_priority"] == "local_first"

    # Reset restores defaults
    reset_resp = client.post(
        "/api/v1/settings/reset", headers={"X-Forge-API-Key": "secret-key-123"}
    )
    assert reset_resp.status_code == 200
    assert reset_resp.json()["using_defaults"] is True
    assert reset_resp.json()["source_priority"] == "remote_first"


@pytest.mark.asyncio
async def test_asu_client_multi_mirror_failover_and_local_mirror_modes(tmp_path: Path) -> None:
    mirror_dir = tmp_path / "local-mirror"
    (mirror_dir / "json" / "v1").mkdir(parents=True)
    local_overview = {
        "branches": {
            "24.10": {"versions": ["24.10.5"]},
        },
        "upstream_url": "https://downloads.openwrt.org",
    }
    (mirror_dir / "json" / "v1" / "overview.json").write_text(
        json.dumps(local_overview), encoding="utf-8"
    )
    prof_dir = mirror_dir / "releases" / "24.10.5" / "targets" / "ath79" / "generic"
    prof_dir.mkdir(parents=True)
    local_profiles = {
        "target": "ath79/generic",
        "arch_packages": "mips_24kc",
        "default_packages": ["base-files", "busybox"],
        "profiles": {
            "tplink_archer-c7-v5": {
                "titles": [{"vendor": "TP-Link", "model": "Archer C7", "variant": "v5"}],
                "device_packages": ["ath10k-firmware-qca988x-ct"],
            }
        },
    }
    (prof_dir / "profiles.json").write_text(json.dumps(local_profiles), encoding="utf-8")

    pkg_dir = mirror_dir / "releases" / "24.10.5" / "packages" / "mips_24kc" / "base"
    pkg_dir.mkdir(parents=True)
    opkg_text = "Package: wpad-mbedtls\nVersion: 2024\nInstalled-Size: 512000\nDepends: libc\n\n"
    (pkg_dir / "Packages.gz").write_bytes(gzip.compress(opkg_text.encode("utf-8")))

    # 1. remote_first: primary ASU 503 fails over to secondary mirror
    seen_urls: list[str] = []

    def failover_handler(request: httpx.Request) -> httpx.Response:
        seen_urls.append(str(request.url))
        if request.url.host == "primary-down.local":
            return httpx.Response(503, text="Service Unavailable")
        if request.url.host == "mirror-ok.local":
            return httpx.Response(
                200,
                json={"branches": {"25.12": {"versions": ["25.12.6"]}}},
            )
        return httpx.Response(404)

    svc_failover = AsuMetadataService(
        cache_dir=tmp_path / "cache_failover",
        base_url="http://primary-down.local",
        extra_base_urls=["http://mirror-ok.local"],
        local_mirror_dir=mirror_dir,
        source_priority="remote_first",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(failover_handler)) as client:
        ov = await svc_failover.get_overview(force_refresh=True, http_client=client)
    assert "25.12" in ov["branches"]
    assert any("primary-down.local" in u for u in seen_urls)
    assert any("mirror-ok.local" in u for u in seen_urls)

    # 2. remote_first: all remote mirrors fail -> automatic fallback to local container mirror
    def all_down_handler(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("Network unreachable")

    svc_fallback = AsuMetadataService(
        cache_dir=tmp_path / "cache_fallback",
        base_url="http://down1.local",
        downloads_url="http://down-dl.local",
        local_mirror_dir=mirror_dir,
        source_priority="remote_first",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(all_down_handler)) as client:
        ov_fb = await svc_fallback.get_overview(force_refresh=True, http_client=client)
        prof_fb = await svc_fallback.get_target_profiles(
            "24.10.5", "ath79", "generic", force_refresh=True, http_client=client
        )
        idx_fb = await svc_fallback.get_package_index(
            "24.10.5", "mips_24kc", force_refresh=True, http_client=client
        )
    assert "24.10" in ov_fb["branches"]
    assert "tplink_archer-c7-v5" in prof_fb["profiles"]
    assert idx_fb is not None and "wpad-mbedtls" in idx_fb

    # 3. local_only: never contacts *.openwrt.org and serves from local mirror
    called_public: list[str] = []

    def forbid_public_handler(request: httpx.Request) -> httpx.Response:
        called_public.append(str(request.url))
        raise AssertionError(f"Unexpected remote request in local_only mode: {request.url}")

    svc_local_only = AsuMetadataService(
        cache_dir=tmp_path / "cache_local_only",
        base_url="https://sysupgrade.openwrt.org",
        downloads_url="https://downloads.openwrt.org",
        local_mirror_dir=mirror_dir,
        source_priority="local_only",
    )
    async with httpx.AsyncClient(transport=httpx.MockTransport(forbid_public_handler)) as client:
        ov_lo = await svc_local_only.get_overview(force_refresh=True, http_client=client)
        prof_lo = await svc_local_only.get_target_profiles(
            "24.10.5", "ath79", "generic", force_refresh=True, http_client=client
        )
        idx_lo = await svc_local_only.get_package_index(
            "24.10.5", "mips_24kc", force_refresh=True, http_client=client
        )
    assert called_public == []
    assert "24.10" in ov_lo["branches"]
    assert "tplink_archer-c7-v5" in prof_lo["profiles"]
    assert idx_lo is not None and "wpad-mbedtls" in idx_lo
    branches = await svc_local_only.get_release_branches(force_refresh=False)
    assert branches["source"] == "local_mirror"


@pytest.mark.asyncio
async def test_toh_local_db_snapshot_import_and_failover(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = _isolated_data_dir(tmp_path, monkeypatch)
    client = TestClient(app)

    # Snapshot current seed/cache ToH to local DB
    snap_resp = client.post("/api/v1/settings/local-db/snapshot")
    assert snap_resp.status_code == 200
    snap_status = snap_resp.json()["status"]
    assert snap_status["local_toh_db_exists"] is True
    assert (snap_status["local_toh_db_device_count"] or 0) >= 20

    # Import custom JSON payload via endpoint
    custom_payload = [
        {
            "brand": "OfflineLab",
            "model": "AirGap Router X1",
            "version": "v1",
            "target": "mediatek",
            "subtarget": "filogic",
            "flashmb": 128,
            "rammb": 512,
        }
    ]
    imp_resp = client.post("/api/v1/settings/local-db/import", json={"payload": custom_payload})
    assert imp_resp.status_code == 200
    assert imp_resp.json()["status"]["local_toh_db_device_count"] == 1

    # Verify new device is searchable in ToH cache
    search_resp = client.get("/api/v1/toh/search", params={"q": "AirGap Router X1"})
    assert search_resp.status_code == 200
    assert any(m["model"] == "AirGap Router X1" for m in search_resp.json()["matches"])

    # Verify sync_incremental falls back to local_toh_db_path when remote fails
    local_db = data_dir / "local-mirror" / "toh.json"
    toh_svc = TohService(
        cache_path=tmp_path / "fresh_cache" / "toh.json",
        toh_url="https://openwrt.org/toh.json",
        local_toh_db_path=local_db,
        source_priority="local_only",
    )

    def forbid_remote(_req: httpx.Request) -> httpx.Response:
        raise AssertionError("openwrt.org must not be contacted in local_only mode")

    async with httpx.AsyncClient(transport=httpx.MockTransport(forbid_remote)) as http_client:
        res = await toh_svc.sync_incremental(force_full=True, http_client=http_client)
    assert res["source"] == "local_toh_db"
    assert res["total"] >= 1
    assert any(d.model == "AirGap Router X1" for d in toh_svc.load_cached())


@pytest.mark.asyncio
async def test_build_and_qemu_orchestrator_asu_failover(tmp_path: Path) -> None:
    engine = create_engine(f"sqlite:///{(tmp_path / 'test.db').as_posix()}")
    Base.metadata.create_all(bind=engine)
    SessionFactory = sessionmaker(bind=engine)

    image_bytes = b"openwrt-sysupgrade-binary-payload"
    image_sha = hashlib.sha256(image_bytes).hexdigest()
    requests_seen: list[str] = []

    def asu_failover_transport(request: httpx.Request) -> httpx.Response:
        requests_seen.append(f"{request.method} {request.url}")
        if request.url.host == "primary-asu.local":
            return httpx.Response(503, text="Primary ASU down")
        if request.url.host == "backup-asu.local":
            if request.url.path == "/api/v1/build":
                return httpx.Response(202, json={"request_hash": "hash123", "detail": "queued"})
            if request.url.path == "/api/v1/build/hash123":
                return httpx.Response(
                    200,
                    json={
                        "bin_dir": "targets/ath79/generic",
                        "images": [
                            {
                                "name": "openwrt-25.12.6-sysupgrade.bin",
                                "type": "sysupgrade",
                                "sha256": image_sha,
                            }
                        ],
                    },
                )
            if request.url.path == "/store/targets/ath79/generic/openwrt-25.12.6-sysupgrade.bin":
                return httpx.Response(200, content=image_bytes)
        return httpx.Response(404)

    orch = BuildOrchestrator(
        builds_dir=tmp_path / "builds",
        asu_base_url="http://primary-asu.local",
        asu_fallback_urls=["http://backup-asu.local"],
        uci_generator=UciGeneratorService(agent_dir=settings.resolved_agent_dir),
        poll_interval_sec=0.01,
        max_polls=5,
    )
    payload = FirmwareBuildCreate(
        target="ath79/generic",
        profile="tplink_archer-c7-v5",
        openwrt_version="25.12.6",
        role=DeviceRole.ROUTER,
        engine=BuildEngine.ASU,
    )
    with SessionFactory() as db:
        build = orch.create_build_record(db, payload)
        build_id = build.id

    async with httpx.AsyncClient(transport=httpx.MockTransport(asu_failover_transport)) as client:
        await orch.execute_asu_build(build_id, SessionFactory, http_client=client)

    with SessionFactory() as db:
        finished = db.get(FirmwareBuild, build_id)
        assert finished is not None
        assert finished.status == "succeeded"
        assert finished.conflict_report_json.get("asu_server_used") == "http://backup-asu.local"
        assert len(finished.artifacts_json) == 1

    # Verify poll & store download stayed pinned to backup-asu.local
    assert any("POST http://primary-asu.local/api/v1/build" == r for r in requests_seen)
    assert any("GET http://backup-asu.local/api/v1/build/hash123" == r for r in requests_seen)
    assert any(
        "GET http://backup-asu.local/store/targets/ath79/generic/openwrt-25.12.6-sysupgrade.bin"
        == r
        for r in requests_seen
    )

    # Verify QemuOrchestrator blocks public ASU in local_only mode
    qemu_orch = QemuOrchestrator(
        builds_dir=tmp_path / "builds",
        qemu_logs_dir=tmp_path / "qemu-logs",
        asu_base_url="https://sysupgrade.openwrt.org",
        qemu_runner_url="http://qemu-runner:8001",
        source_priority="local_only",
    )
    assert qemu_orch._effective_asu_urls() == []


@pytest.mark.asyncio
async def test_probe_sources_skips_openwrt_in_local_only_mode(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    data_dir = _isolated_data_dir(tmp_path, monkeypatch)
    mirror_dir = data_dir / "local-mirror"
    mirror_dir.mkdir(parents=True, exist_ok=True)
    svc = AppSettingsService(settings)
    cfg = svc.save(
        update=__import__("app.schemas.app_settings", fromlist=["AppSettingsUpdate"]).AppSettingsUpdate(
            source_priority="local_only",
            asu_urls=["https://sysupgrade.openwrt.org", "http://asu-local:8000"],
            package_download_urls=["https://downloads.openwrt.org"],
            toh_urls=["https://openwrt.org/toh.json"],
        )
    )

    def probe_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "asu-local":
            return httpx.Response(200, json={"branches": {}})
        raise AssertionError(f"Should not probe public host in local_only: {request.url}")

    async with httpx.AsyncClient(transport=httpx.MockTransport(probe_handler)) as client:
        probe = await svc.probe_sources(cfg, http_client=client)

    by_target = {(r.category, r.target): r for r in probe.results}
    assert by_target[("asu", "https://sysupgrade.openwrt.org")].skipped_by_mode is True
    assert by_target[("packages", "https://downloads.openwrt.org")].skipped_by_mode is True
    assert by_target[("toh", "https://openwrt.org/toh.json")].skipped_by_mode is True
    assert by_target[("asu", "http://asu-local:8000")].ok is True
    assert by_target[("local_mirror", cfg.local_mirror_dir)].ok is True
