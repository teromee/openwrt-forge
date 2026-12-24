from __future__ import annotations

from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.db.session import create_db_engine, get_db, init_db
from app.main import app
from app.schemas.builds import UciGenerateRequest, WirelessSsidConfig
from app.schemas.enums import DeviceRole
from app.services.asu_client import AsuMetadataService
from app.services.build_orchestrator import (
    artifact_matches_selected_types,
    format_friendly_artifact_name,
)
from app.services.toh_sync import TohService
from app.services.uci_generator import UciGeneratorService

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"


def test_toh_parses_live_dict_columns_and_loads_seed_fallback(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache" / "toh.json"
    svc = TohService(cache_path=cache_path, toh_url="https://toh.mock.local/toh.json")

    # Day-1 seed catalog auto-loads when no cache exists
    seed_res = svc.search(query="Cudy WR3000S")
    assert seed_res.total_cached >= 20
    assert seed_res.matches[0].brand == "Cudy"
    assert seed_res.matches[0].model == "WR3000S"

    # Live OpenWrt toh.json format: columns is a dict[str, int]
    live_shape = {
        "columns": {"brand": 0, "model": 1, "version": 2, "target": 3, "subtarget": 4, "flash_mb": 5, "ram_mb": 6},
        "entries": [
            ["GL.iNet", "GL-MT3000", "v1", "mediatek", "filogic", "256NAND", "512"],
        ],
    }
    parsed = TohService.parse_toh_json(live_shape)
    assert len(parsed) == 1
    assert parsed[0].brand == "GL.iNet"
    assert parsed[0].flash_mb == 256.0
    assert parsed[0].ram_mb == 512.0
    # Live rows without a reviewed profile field are not slugified into a fake id.
    assert parsed[0].asu_profile == ""
    assert parsed[0].profile_status == "unverified"
    assert parsed[0].candidate_profiles == []


@pytest.mark.asyncio
async def test_toh_incremental_diff_sync_merges_only_new_and_changed(tmp_path: Path) -> None:
    cache_path = tmp_path / "cache" / "toh.json"
    svc = TohService(cache_path=cache_path, toh_url="https://toh.mock.local/toh.json")
    initial_count = len(svc.load_cached())

    call_num = {"n": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        call_num["n"] += 1
        if call_num["n"] == 1:
            return httpx.Response(
                200,
                headers={"ETag": '"v1-toh"'},
                json={
                    "columns": {"brand": 0, "model": 1, "version": 2, "target": 3, "subtarget": 4, "flashmb": 5},
                    "entries": [
                        ["BrandNew", "ModelX", "v1", "mediatek", "filogic", "128"],
                    ],
                },
            )
        assert request.headers.get("if-none-match") == '"v1-toh"'
        return httpx.Response(304)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        first = await svc.sync_incremental(http_client=client)
        assert first["status"] == "updated"
        assert first["added"] == 1
        assert first["total"] == initial_count + 1

        second = await svc.sync_incremental(http_client=client)
        assert second["status"] == "up_to_date"
        assert second["added"] == 0
        assert second["updated"] == 0
        assert second["total"] == initial_count + 1


def test_uci_generator_supports_open_wpa_legacy_and_wep_legacy() -> None:
    svc = UciGeneratorService(agent_dir=AGENT_DIR)

    open_res = svc.generate(
        UciGenerateRequest(
            role=DeviceRole.DUMB_AP,
            wireless=[WirelessSsidConfig(ssid="GuestOpen", encryption="none", key="ignored")],
        )
    )
    assert "encryption=none" in open_res.script or "encryption='none'" in open_res.script
    assert "delete wireless.${sec}.key" in open_res.script

    wep_res = svc.generate(
        UciGenerateRequest(
            role=DeviceRole.DUMB_AP,
            wireless=[WirelessSsidConfig(ssid="LegacyWEP", encryption="wep+open", key="12345")],
        )
    )
    assert "encryption=wep+open" in wep_res.script or "encryption='wep+open'" in wep_res.script
    assert "wireless.${sec}.key='1'" in wep_res.script
    assert "wireless.${sec}.key1=12345" in wep_res.script or "wireless.${sec}.key1='12345'" in wep_res.script

    wpa_res = svc.generate(
        UciGenerateRequest(
            role=DeviceRole.DUMB_AP,
            wireless=[WirelessSsidConfig(ssid="LegacyWPA", encryption="psk", key="legacy1234")],
        )
    )
    assert "encryption=psk" in wpa_res.script or "encryption='psk'" in wpa_res.script


def test_sites_edit_rotate_and_controller_adoption_flow(tmp_path: Path) -> None:
    test_engine = create_db_engine(f"sqlite:///{(tmp_path / 'ctrl.db').as_posix()}")
    init_db(test_engine)
    TestSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/v1/sites",
                json={
                    "name": "Lab Site",
                    "timezone": "UTC",
                    "country_code": "US",
                    "controller_url": "http://192.168.1.10:8000",
                    "auto_adopt": False,
                },
            )
            assert created.status_code == 201
            site_id = created.json()["id"]
            token = created.json()["enrollment_token"]

            # Edit site
            edited = client.patch(
                f"/api/v1/sites/{site_id}",
                json={"name": "Lab Site Renamed", "controller_url": "http://10.0.0.5:8000"},
            )
            assert edited.status_code == 200
            assert edited.json()["name"] == "Lab Site Renamed"
            assert edited.json()["controller_url"] == "http://10.0.0.5:8000"

            # Rotate token & verify GET /api/v1/sites omits enrollment_token
            rotated = client.post(f"/api/v1/sites/{site_id}/rotate-token")
            assert rotated.status_code == 200
            new_token = rotated.json()["enrollment_token"]
            assert new_token != token

            listed = client.get("/api/v1/sites")
            assert listed.status_code == 200
            assert "enrollment_token" not in listed.json()[0]

            # Test-mode inform does not pollute devices
            test_inf = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:00:00:01",
                    "site_id": site_id,
                    "enrollment_token": new_token,
                    "test_mode": True,
                },
            )
            assert test_inf.status_code == 200
            assert test_inf.json()["adoption_state"] == "test_verified"
            assert client.get("/api/v1/devices").json() == []

            # Real inform -> pending_adoption -> adopt -> next inform gets device_secret
            inf1 = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:11:22:33",
                    "hostname": "cudy-wr3000s-01",
                    "site_id": site_id,
                    "role": "mesh_node",
                    "board_name": "cudy,wr3000s-v1",
                    "openwrt_version": "25.12.0",
                    "ip_address": "192.168.1.50",
                    "enrollment_token": new_token,
                },
            )
            assert inf1.status_code == 200
            assert inf1.json()["adoption_state"] == "pending_adoption"
            dev_id = inf1.json()["device_id"]

            adopt = client.post(f"/api/v1/devices/{dev_id}/adopt", json={"role": "mesh_node"})
            assert adopt.status_code == 200
            assert adopt.json()["adoption_state"] == "adopting"

            inf2 = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:11:22:33",
                    "site_id": site_id,
                    "enrollment_token": new_token,
                },
            )
            assert inf2.status_code == 200
            assert inf2.json()["adoption_state"] == "online"
            assert inf2.json()["device_secret"] is not None
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()


def test_parse_release_branches_and_friendly_artifact_names() -> None:
    overview = {
        "branches": {
            "24.10": {"enabled": True, "versions": ["24.10.0", "24.10.5", "24.10.4"]},
            "25.12": {"enabled": True, "versions": ["25.12.0", "25.12.6", "25.12.5"]},
            "SNAPSHOT": {"enabled": True, "versions": ["SNAPSHOT"]},
            "22.03": {"enabled": False, "versions": ["22.03.7"]},
        }
    }
    branches = AsuMetadataService.parse_release_branches(overview)
    assert [b["branch"] for b in branches] == ["25.12", "24.10", "SNAPSHOT"]
    assert branches[0]["latest"] == "25.12.6"
    assert branches[0]["package_manager"] == "apk"
    assert branches[1]["latest"] == "24.10.5"
    assert branches[1]["package_manager"] == "opkg"

    assert (
        format_friendly_artifact_name(
            "smart_ap",
            "cudy_wr3000s-v1",
            "25.12.6",
            "openwrt-25.12.6-mediatek-filogic-cudy_wr3000s-v1-sysupgrade.bin",
            "sysupgrade",
        )
        == "SmartAP_WR3000S_OpenWrt-25.12.6-sysupgrade.bin"
    )
    assert (
        format_friendly_artifact_name(
            "mesh_node",
            "cudy_re3000-v1",
            "25.12.6",
            "openwrt-25.12.6-mediatek-filogic-cudy_re3000-v1-factory.bin",
            "factory",
        )
        == "MeshNode_RE3000_OpenWrt-25.12.6-factory.bin"
    )
    assert (
        format_friendly_artifact_name(
            "router",
            "generic",
            "25.12.6",
            "openwrt-25.12.6-x86-64-generic-ext4-combined.img.gz",
            "combined-ext4",
        )
        == "Router_Generic_OpenWrt-25.12.6-combined-ext4.img.gz"
    )
    assert (
        format_friendly_artifact_name(
            "router",
            "cudy_wr3000s-v1",
            "25.12.7",
            "openwrt-25.12.7-mediatek-filogic-cudy_wr3000s-v1-squashfs-sysupgrade.bin",
            "sysupgrade",
        )
        == "Router_WR3000S_OpenWrt-25.12.7-squashfs-sysupgrade.bin"
    )


def test_uci_generator_sets_router_admin_username_and_password() -> None:
    svc = UciGeneratorService(agent_dir=AGENT_DIR)
    res = svc.generate(
        UciGenerateRequest(
            role=DeviceRole.SMART_AP,
            admin_username="netadmin",
            admin_password="StrongPassword123!",
        )
    )
    assert "passwd root" not in res.script
    assert "passwd netadmin" in res.script
    assert "netadmin:x:1000:1000:" in res.script or "printf '%s:x:1000:1000:" in res.script
    assert "rpcd.forge_admin.username=netadmin" in res.script or "rpcd.forge_admin.username='netadmin'" in res.script
    assert "rpcd.forge_admin.read='*'" not in res.script
    assert "rpcd.forge_admin.write='*'" not in res.script

    res_both = svc.generate(
        UciGenerateRequest(
            role=DeviceRole.SMART_AP,
            admin_username="netadmin",
            admin_password="AdminPassword123!",
            root_password="RootPassword456!",
        )
    )
    assert "passwd root" in res_both.script
    assert "passwd netadmin" in res_both.script
    assert "RootPassword456!" in res_both.script
    assert "AdminPassword123!" in res_both.script


def test_artifact_matches_selected_image_types() -> None:
    assert artifact_matches_selected_types("openwrt-cudy-squashfs-sysupgrade.bin", "sysupgrade", ["sysupgrade"]) is True
    assert artifact_matches_selected_types("openwrt-x86-64-generic-ext4-combined.img.gz", "combined", ["ext4"]) is True
    assert artifact_matches_selected_types("openwrt-x86-64-generic-squashfs-combined.img.gz", "combined", ["ext4"]) is False
    assert artifact_matches_selected_types("openwrt-x86-64-generic-squashfs-combined.img.gz", "combined", ["squashfs", "sysupgrade"]) is True
    assert artifact_matches_selected_types("any-image.bin", "factory", []) is True


def test_site_enrollment_token_encrypted_autofill_endpoint(tmp_path: Path) -> None:
    from app.db.models import Site

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'site-enc.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def override_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_db
    try:
        with TestClient(app) as client:
            created = client.post(
                "/api/v1/sites",
                json={
                    "name": "Home Lab",
                    "timezone": "UTC",
                    "country_code": "US",
                    "controller_url": "http://192.168.1.88:8000",
                    "auto_adopt": True,
                },
            )
            assert created.status_code == 201
            site_id = created.json()["id"]
            raw_token = created.json()["enrollment_token"]

            # List endpoint still redacts token; DB stores ciphertext only
            listed = client.get("/api/v1/sites")
            assert listed.status_code == 200
            assert "enrollment_token" not in listed.json()[0]
            with SessionFactory() as db:
                row = db.get(Site, site_id)
                assert row is not None
                assert row.enrollment_token is None
                assert row.enrollment_token_enc is not None
                assert row.enrollment_token_enc.startswith("v1:")
                assert raw_token not in row.enrollment_token_enc

            # Dedicated endpoint decrypts and returns the token for Step 4 auto-fill
            fetched = client.get(f"/api/v1/sites/{site_id}/enrollment-token")
            assert fetched.status_code == 200
            assert fetched.json()["enrollment_token"] == raw_token

            # Rotating updates both hash and encrypted value
            rotated = client.post(f"/api/v1/sites/{site_id}/rotate-token")
            assert rotated.status_code == 200
            new_token = rotated.json()["enrollment_token"]
            assert new_token != raw_token
            fetched2 = client.get(f"/api/v1/sites/{site_id}/enrollment-token")
            assert fetched2.status_code == 200
            assert fetched2.json()["enrollment_token"] == new_token

            # Legacy site without encrypted token returns actionable 409
            with SessionFactory() as db:
                row = db.get(Site, site_id)
                assert row is not None
                row.enrollment_token_enc = None
                db.commit()
            legacy = client.get(f"/api/v1/sites/{site_id}/enrollment-token")
            assert legacy.status_code == 409
            assert "Rotate Token" in legacy.json()["detail"]
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
