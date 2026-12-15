from __future__ import annotations

import hashlib
import importlib.util
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import sessionmaker
from starlette.websockets import WebSocketDisconnect

from app.config import settings
from app.db.models import AdoptionEvent, ConfigTemplate, FirmwareBuild, QemuRun, Site
from app.db.session import create_db_engine, get_db, init_db
from app.main import app
from app.schemas.builds import UciGenerateRequest
from app.schemas.enums import BuildEngine, DeviceRole
from app.security import sanitize_uci_for_shadow_build
from app.services.asu_client import AsuMetadataService
from app.services.build_orchestrator import BuildOrchestrator
from app.services.conflict_resolver import ConflictResolver
from app.services.pkg_index import parse_opkg_packages
from app.services.qemu_orchestrator import QemuEventHub, QemuOrchestrator
from app.services.uci_generator import UciGeneratorService

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_temp_db(tmp_path: Path, name: str = "wave2.db"):
    engine = create_db_engine(f"sqlite:///{(tmp_path / name).as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    return engine, SessionFactory, _override_get_db


def test_operator_auth_http_ws_and_agent_endpoints(tmp_path: Path, monkeypatch) -> None:
    import app.routers.builds as builds_router
    import app.routers.qemu as qemu_router

    engine, SessionFactory, override_db = _make_temp_db(tmp_path, "auth.db")
    monkeypatch.setattr(settings, "operator_api_key", "test-secret-key")
    monkeypatch.setattr(settings, "require_operator_auth", True)
    monkeypatch.setattr(settings, "asu_base_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "openwrt_downloads_url", "http://127.0.0.1:9")
    monkeypatch.setattr(builds_router, "SessionLocal", SessionFactory)
    monkeypatch.setattr(qemu_router, "SessionLocal", SessionFactory)
    app.dependency_overrides[get_db] = override_db

    try:
        with SessionFactory() as db:
            b = FirmwareBuild(
                target="x86/64",
                profile="generic",
                openwrt_version="25.12.6",
                role="router",
                status="succeeded",
            )
            db.add(b)
            db.flush()
            qr = QemuRun(
                build_id=b.id,
                qemu_arch="x86_64",
                qemu_target="x86/64",
                status="passed",
            )
            db.add(qr)
            db.commit()
            build_id = b.id
            run_id = qr.id

        with TestClient(app) as client:
            # Public device health endpoint stays accessible
            health_resp = client.get("/api/v1/health")
            assert health_resp.status_code == 200

            # Management endpoints reject unauthenticated callers
            for path in (
                "/api/v1/sites",
                "/api/v1/builds",
                "/api/v1/devices",
                "/api/v1/templates",
                "/api/v1/builder/roles",
                "/api/v1/qemu/preview/status",
            ):
                resp = client.get(path)
                assert resp.status_code == 401, f"Expected 401 on {path}, got {resp.status_code}"

            # Accept X-Forge-API-Key and Authorization: Bearer
            assert client.get(
                "/api/v1/sites", headers={"X-Forge-API-Key": "test-secret-key"}
            ).status_code == 200
            assert client.get(
                "/api/v1/builds", headers={"Authorization": "Bearer test-secret-key"}
            ).status_code == 200

            # WebSocket auth check (build + qemu)
            with (
                pytest.raises(WebSocketDisconnect) as exc1,
                client.websocket_connect(f"/api/v1/ws/builds/{build_id}"),
            ):
                pass
            assert exc1.value.code == 1008

            with (
                pytest.raises(WebSocketDisconnect) as exc2,
                client.websocket_connect(f"/api/v1/ws/qemu/{run_id}"),
            ):
                pass
            assert exc2.value.code == 1008

            with client.websocket_connect(
                f"/api/v1/ws/builds/{build_id}?api_key=test-secret-key"
            ) as ws:
                msg = ws.receive_json()
                assert msg["type"] == "snapshot"

            with client.websocket_connect(
                f"/api/v1/ws/qemu/{run_id}?api_key=test-secret-key"
            ) as ws:
                msg = ws.receive_json()
                assert msg["type"] == "snapshot"

            # Create site with operator key -> verify device inform remains open without operator key
            site_resp = client.post(
                "/api/v1/sites",
                headers={"X-Forge-API-Key": "test-secret-key"},
                json={
                    "name": "Auth Site",
                    "controller_url": "http://127.0.0.1:8000",
                    "auto_adopt": True,
                },
            )
            assert site_resp.status_code == 201
            site_data = site_resp.json()

            inform_resp = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:11:22:33",
                    "hostname": "agent-node",
                    "site_id": site_data["id"],
                    "enrollment_token": site_data["enrollment_token"],
                    "role": "router",
                },
            )
            assert inform_resp.status_code == 200
            assert inform_resp.json()["adoption_state"] == "adopted"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_secret_redaction_and_template_key_preservation(tmp_path: Path, monkeypatch) -> None:
    engine, SessionFactory, override_db = _make_temp_db(tmp_path, "redact.db")
    monkeypatch.setattr(settings, "operator_api_key", "")
    monkeypatch.setattr(settings, "require_operator_auth", False)
    monkeypatch.setattr(settings, "asu_base_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "openwrt_downloads_url", "http://127.0.0.1:9")
    app.dependency_overrides[get_db] = override_db

    try:
        with TestClient(app) as client:
            # 1. Site token omitted from DB & SiteRead
            created_site = client.post(
                "/api/v1/sites",
                json={
                    "name": "Redacted Site",
                    "controller_url": "http://127.0.0.1:8000",
                },
            )
            assert created_site.status_code == 201
            site_json = created_site.json()
            assert site_json["enrollment_token"]

            listed_sites = client.get("/api/v1/sites")
            assert listed_sites.status_code == 200
            assert "enrollment_token" not in listed_sites.json()[0]

            with SessionFactory() as db:
                row = db.get(Site, site_json["id"])
                assert row is not None
                assert row.enrollment_token is None

            # 2. Build UCI script omitted from FirmwareBuildRead
            build_resp = client.post(
                "/api/v1/builds",
                json={
                    "openwrt_version": "25.12.6",
                    "target": "mediatek/filogic",
                    "profile": "cudy_wr3000s-v1",
                    "role": "router",
                    "engine": "asu",
                    "uci_config": {
                        "role": "router",
                        "hostname": "secret-router",
                        "admin_password": "SuperSecretAdminPassword!",
                        "wireless": [
                            {
                                "radio": "radio0",
                                "ssid": "SecretNet",
                                "encryption": "psk2+ccmp",
                                "key": "SecretWifiPass123!",
                            }
                        ],
                        "adoption": {
                            "enabled": True,
                            "site_id": site_json["id"],
                            "controller_url": "http://10.0.2.2:8000",
                            "enrollment_token": site_json["enrollment_token"],
                            "auto_adopt": True,
                        },
                    },
                },
            )
            assert build_resp.status_code == 201
            b_data = build_resp.json()
            assert "uci_defaults_script" not in b_data
            assert b_data["has_uci_defaults"] is True
            assert (b_data["uci_defaults_size_bytes"] or 0) > 1000

            listed_builds = client.get("/api/v1/builds")
            assert listed_builds.status_code == 200
            assert "uci_defaults_script" not in listed_builds.json()[0]

            # 3. Template keys redacted + preserved on omitted PATCH
            tpl_resp = client.post(
                "/api/v1/templates",
                json={
                    "site_id": site_json["id"],
                    "name": "Office Mesh",
                    "role": "mesh_router",
                    "network_schema_json": {"lan_proto": "static", "lan_ip": "192.168.10.1"},
                    "wireless_schema_json": {
                        "radio": "radio0",
                        "ssid": "CorpNet",
                        "encryption": "psk2+ccmp",
                        "key": "OriginalWifiPSK!99",
                    },
                    "mesh_schema_json": {
                        "radio": "radio1",
                        "mesh_id": "corp-mesh",
                        "mesh_key": "OriginalMeshPSK!88",
                        "use_batman_adv": True,
                    },
                },
            )
            assert tpl_resp.status_code == 201
            tpl = tpl_resp.json()
            assert "key" not in tpl["wireless_schema_json"]
            assert tpl["wireless_schema_json"]["has_key"] is True
            assert "mesh_key" not in tpl["mesh_schema_json"]
            assert tpl["mesh_schema_json"]["has_mesh_key"] is True

            patch_resp = client.patch(
                f"/api/v1/templates/{tpl['id']}",
                json={
                    "wireless_schema_json": {
                        "radio": "radio0",
                        "ssid": "CorpNet-v2",
                        "encryption": "psk2+ccmp",
                        "has_key": True,
                    }
                },
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["wireless_schema_json"]["has_key"] is True

            with SessionFactory() as db:
                db_tpl = db.get(ConfigTemplate, tpl["id"])
                assert db_tpl is not None
                assert db_tpl.wireless_schema_json["ssid"] == "CorpNet-v2"
                assert db_tpl.wireless_schema_json["key"] == "OriginalWifiPSK!99"
                assert "has_key" not in db_tpl.wireless_schema_json
                assert db_tpl.mesh_schema_json["mesh_key"] == "OriginalMeshPSK!88"
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_local_imagebuilder_blocked_without_remote_fallback(tmp_path: Path, monkeypatch) -> None:
    engine, SessionFactory, override_db = _make_temp_db(tmp_path, "local_block.db")
    monkeypatch.setattr(settings, "operator_api_key", "")
    monkeypatch.setattr(settings, "require_operator_auth", False)
    monkeypatch.setattr(settings, "asu_base_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "openwrt_downloads_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    app.dependency_overrides[get_db] = override_db

    outbound_calls: list[str] = []
    orig_get = httpx.AsyncClient.get
    orig_post = httpx.AsyncClient.post

    async def spy_get(self, url, *args, **kwargs):
        outbound_calls.append(f"GET {url}")
        return await orig_get(self, url, *args, **kwargs)

    async def spy_post(self, url, *args, **kwargs):
        outbound_calls.append(f"POST {url}")
        return await orig_post(self, url, *args, **kwargs)

    monkeypatch.setattr(httpx.AsyncClient, "get", spy_get)
    monkeypatch.setattr(httpx.AsyncClient, "post", spy_post)

    try:
        with SessionFactory() as db:
            local_build = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.6",
                role="router",
                engine=BuildEngine.LOCAL_IMAGEBUILDER.value,
                status="succeeded",
            )
            db.add(local_build)
            db.commit()
            local_build_id = local_build.id

        with TestClient(app) as client:
            r1 = client.post(
                "/api/v1/builds",
                json={
                    "openwrt_version": "25.12.6",
                    "target": "mediatek/filogic",
                    "profile": "cudy_wr3000s-v1",
                    "engine": "local_imagebuilder",
                },
            )
            assert r1.status_code == 501

            r2 = client.post(f"/api/v1/builds/{local_build_id}/qemu-verify")
            assert r2.status_code == 501

            r3 = client.post(f"/api/v1/builds/{local_build_id}/qemu-preview/start")
            assert r3.status_code == 501

        assert outbound_calls == []
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


@pytest.mark.asyncio
async def test_shadow_build_sanitizes_secrets_and_passes_local_adoption_token(
    tmp_path: Path,
) -> None:
    uci_svc = UciGeneratorService(AGENT_DIR)
    uci_res = uci_svc.generate(
        UciGenerateRequest.model_validate(
            {
                "role": "mesh_router",
                "hostname": "shadow-test",
                "admin_username": "netops",
                "admin_password": "AdminSecretValue!1",
                "root_password": "RootSecretValue!2",
                "ssh_authorized_key": "ssh-ed25519 AAAAC3NzaRealSecretSshKey test@forge",
                "wireless": [
                    {
                        "radio": "radio0",
                        "ssid": "FleetWiFi",
                        "encryption": "psk2+ccmp",
                        "key": "WifiSecretValue!3",
                    }
                ],
                "mesh": {
                    "radio": "radio1",
                    "mesh_id": "fleet-mesh",
                    "mesh_key": "MeshSecretValue!4",
                    "use_batman_adv": True,
                },
                "adoption": {
                    "enabled": True,
                    "site_id": "site-123",
                    "controller_url": "http://10.0.2.2:8000",
                    "enrollment_token": "SiteTokenSecretValue!5",
                    "auto_adopt": True,
                },
            }
        )
    )

    sanitized = sanitize_uci_for_shadow_build(uci_res.script) or ""
    for secret in (
        "AdminSecretValue!1",
        "RootSecretValue!2",
        "AAAAC3NzaRealSecretSshKey",
        "WifiSecretValue!3",
        "MeshSecretValue!4",
        "SiteTokenSecretValue!5",
    ):
        assert secret not in sanitized

    assert "qemu-disposable-pass" in sanitized
    assert "qemu-disposable-key" in sanitized
    assert "qemu-disposable-token" in sanitized

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'shadow_san.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    orch = QemuOrchestrator(
        builds_dir=tmp_path / "builds",
        qemu_logs_dir=tmp_path / "qemu-logs",
        asu_base_url="https://asu.mock.local",
        qemu_runner_url="http://qemu-runner.mock.local:8001",
        event_hub=QemuEventHub(),
        poll_interval_sec=0.01,
    )

    img_bytes = b"SANITIZED-SHADOW-IMG"
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    captured_runner_payload: dict = {}

    def asu_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            body = json.loads(request.content.decode("utf-8"))
            defaults_sent = body.get("defaults", "")
            for secret in (
                "AdminSecretValue!1",
                "RootSecretValue!2",
                "AAAAC3NzaRealSecretSshKey",
                "WifiSecretValue!3",
                "MeshSecretValue!4",
                "SiteTokenSecretValue!5",
            ):
                assert secret not in defaults_sent
            return httpx.Response(
                200,
                json={
                    "bin_dir": "s1",
                    "images": [
                        {
                            "name": "openwrt-25.12.6-x86-64-generic-ext4-combined.img.gz",
                            "type": "combined-ext4",
                            "sha256": img_sha,
                        }
                    ],
                },
            )
        return httpx.Response(200, content=img_bytes)

    def runner_handler(request: httpx.Request) -> httpx.Response:
        captured_runner_payload.update(json.loads(request.content.decode("utf-8")))
        return httpx.Response(
            200,
            content=(
                json.dumps({"type": "completed", "status": "passed", "checks": {}}) + "\n"
            ).encode(),
        )

    try:
        with SessionFactory() as db:
            b = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.6",
                role="mesh_router",
                resolved_packages_json=["luci"],
                conflict_report_json={"adoption_enabled": True},
                uci_defaults_script=uci_res.script,
                status="succeeded",
            )
            db.add(b)
            db.commit()
            from app.schemas.qemu import QemuRunCreate

            run = orch.create_run_record(db, b.id, QemuRunCreate(run_adoption_check=True))

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(asu_handler)) as asu_client,
            httpx.AsyncClient(transport=httpx.MockTransport(runner_handler)) as runner_client,
        ):
            await orch.execute_qemu_run(
                run.id,
                SessionFactory,
                asu_http_client=asu_client,
                runner_http_client=runner_client,
            )

        assert captured_runner_payload["adoption_test_token"] == "SiteTokenSecretValue!5"
    finally:
        engine.dispose()


def test_bootstrap_stock_open_ssid_removal_and_frontend_role_draft_state(tmp_path: Path) -> None:
    svc = UciGeneratorService(AGENT_DIR)
    res = svc.generate(
        UciGenerateRequest.model_validate(
            {
                "role": "router",
                "hostname": "clean-router",
                "country_code": "US",
                "network": {"lan_proto": "static", "lan_ip": "192.168.10.1", "wan_proto": "dhcp"},
                "wireless": [
                    {
                        "radio": "radio0",
                        "ssid": "ForgeSecure",
                        "encryption": "psk2+ccmp",
                        "key": "strongpass123",
                    }
                ],
                "disabled_services": [],
            }
        )
    )

    assert (
        subprocess.run(
            ["sh", "-n"],
            check=False,
            input=res.script,
            text=True,
            capture_output=True,
        ).returncode
        == 0
    )

    # Execute sections #1-#4 (before embedded /usr/bin/forge-agent creation) with stateful uci stub
    uci_section = res.script.split("# 5. Install OpenWrt Forge Adoption Agent", 1)[0]
    assert "# 3. Wireless & Mesh Configuration" in uci_section
    assert "EOF_FORGE_AGENT" not in uci_section
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    state_file = tmp_path / "uci_state.txt"
    state_file.write_text(
        "wireless.default_radio0=wifi-iface\n"
        "wireless.default_radio0.ssid=OpenWrt\n"
        "wireless.default_radio0.encryption=none\n"
        "wireless.default_radio1=wifi-iface\n"
        "wireless.default_radio1.ssid=OpenWrt\n"
        "wireless.radio0=wifi-device\n"
        "wireless.radio0.disabled=1\n"
        "wireless.radio1=wifi-device\n"
        "wireless.radio1.disabled=0\n"
        "wireless.radio2=wifi-device\n"
        "wireless.radio2.disabled=0\n"
        "dhcp.lan.ignore=1\n"
        "network.lan=interface\n"
        "network.wan=interface\n",
        encoding="utf-8",
    )

    uci_stub = bin_dir / "uci"
    uci_stub.write_text(
        f"""#!/usr/bin/env python3
import sys
from pathlib import Path

STATE = Path({str(state_file)!r})

def load():
    items = []
    for line in STATE.read_text().splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            items.append([k, v])
    return items

def save(items):
    STATE.write_text("\\n".join(f"{{k}}={{v}}" for k, v in items) + "\\n")

args = [a for a in sys.argv[1:] if a != "-q"]
if not args:
    sys.exit(0)
cmd = args[0]
items = load()
if cmd == "get":
    key = args[1]
    for k, v in items:
        if k == key:
            print(v)
            sys.exit(0)
    sys.exit(1)
elif cmd in ("set", "add_list"):
    key, val = args[1].split("=", 1)
    updated = [row for row in items if row[0] != key]
    updated.append([key, val])
    save(updated)
elif cmd == "delete":
    target = args[1]
    if target.startswith("wireless.@wifi-iface[0]"):
        iface = next((k for k, v in items if k.startswith("wireless.") and "." not in k[len("wireless."):] and v == "wifi-iface"), None)
        if not iface:
            sys.exit(1)
        sec_prefix = iface + "."
        save([row for row in items if row[0] != iface and not row[0].startswith(sec_prefix)])
        sys.exit(0)
    existed = any(k == target or k.startswith(target + ".") for k, _ in items)
    save([row for row in items if row[0] != target and not row[0].startswith(target + ".")])
    sys.exit(0 if existed else 1)
""",
        encoding="utf-8",
    )
    uci_stub.chmod(0o755)

    env = {"PATH": f"{bin_dir}:{os.environ['PATH']}"}
    proc = subprocess.run(
        ["/bin/sh", "-c", uci_section], check=False, env=env, capture_output=True, text=True
    )
    assert proc.returncode == 0, proc.stderr

    final_state = dict(
        line.split("=", 1)
        for line in state_file.read_text(encoding="utf-8").splitlines()
        if "=" in line
    )
    assert "wireless.default_radio0" not in final_state
    assert "wireless.default_radio0.ssid" not in final_state
    assert "wireless.default_radio1" not in final_state
    assert "dhcp.lan.ignore" not in final_state
    assert final_state["wireless.radio0.disabled"] == "0"
    assert final_state["wireless.radio1.disabled"] == "1"
    assert final_state["wireless.radio2.disabled"] == "1"
    assert final_state["wireless.forge_ap_0.ssid"] == "ForgeSecure"

    # Also verify frontend/src/utils/draftState.ts directly via Node strip-types
    node_script = """
import assert from 'node:assert/strict';
import {
  applyRoleSelection,
  computeSettingsFingerprint,
  getEffectiveDisabledServices,
  sanitizeDraftForStorage,
} from './src/utils/draftState.ts';

const roles = [
  { id: 'router', display_name: 'Router', summary: '', add_packages: [], remove_packages: [], disabled_services: [], routing_enabled: true, vlan_aware: false, mesh_enabled: false },
  { id: 'dumb_ap', display_name: 'Dumb AP', summary: '', add_packages: [], remove_packages: [], disabled_services: ['dnsmasq', 'odhcpd', 'firewall'], routing_enabled: false, vlan_aware: false, mesh_enabled: false },
];

const apDraft = {
  role: 'dumb_ap',
  disabledServicesOverride: ['dnsmasq', 'odhcpd', 'firewall'],
  target: 'mediatek/filogic',
  profile: 'cudy_wr3000s-v1',
  profileStatus: 'verified',
  candidateProfiles: [],
  openwrtBranch: '25.12',
  openwrtVersion: '25.12.6',
  builderMode: 'simple',
  engine: 'asu',
  deviceLabel: 'Cudy WR3000S',
  deviceFlashMb: 128,
  hardwareWarnings: [],
  hostname: 'forge-dumb-ap-01',
  timezone: 'UTC',
  countryCode: 'US',
  lanProto: 'dhcp',
  lanIp: '192.168.1.1',
  lanNetmask: '255.255.255.0',
  gateway: '192.168.1.1',
  lanDns: '192.168.1.1',
  wanProto: 'dhcp',
  vlans: [],
  ssid: 'ForgeNet',
  wifiEncryption: 'psk2+ccmp',
  wifiKey: 'secret-wifi',
  guestIsolate: false,
  fastRoaming: true,
  meshId: 'forge-mesh',
  meshKey: 'secret-mesh',
  useBatmanAdv: false,
  adoptionEnabled: true,
  siteId: 's1',
  controllerUrl: 'http://10.0.2.2:8000',
  enrollmentToken: 'secret-token',
  autoAdopt: true,
  adminUsername: 'root',
  adminPassword: 'secret-admin',
  rootPassword: 'secret-root',
  sshAuthorizedKey: 'ssh-ed25519 AAAA...',
  profileDefaultPackages: [],
  defaultsCompleteness: 'unknown',
  addPackages: [],
  removePackages: [],
  customUciDefaults: '# custom script',
  useCustomUciOverride: true,
  customUciSnapshotKey: 'old',
  runQemuPreflight: false,
};

const routerDraft = applyRoleSelection(apDraft, 'router', roles);
assert.equal(routerDraft.role, 'router');
assert.equal(routerDraft.disabledServicesOverride, null);
assert.equal(routerDraft.lanProto, 'static');
assert.deepEqual(getEffectiveDisabledServices('router', roles, routerDraft.disabledServicesOverride), []);

const fpBefore = computeSettingsFingerprint(routerDraft);
const fpAfterCreds = computeSettingsFingerprint({ ...routerDraft, wifiKey: 'changed-secret' });
assert.notEqual(fpBefore, fpAfterCreds);

const sanitized = sanitizeDraftForStorage(apDraft);
assert.equal(sanitized.wifiKey, '');
assert.equal(sanitized.meshKey, '');
assert.equal(sanitized.adminPassword, '');
assert.equal(sanitized.rootPassword, '');
assert.equal(sanitized.sshAuthorizedKey, '');
assert.equal(sanitized.enrollmentToken, '');
assert.equal(sanitized.customUciDefaults, null);
assert.equal(sanitized.useCustomUciOverride, false);
assert.equal(sanitized.customUciSnapshotKey, null);
"""
    node_proc = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", node_script],
        check=False,
        cwd=str(REPO_ROOT / "frontend"),
        capture_output=True,
        text=True,
    )
    assert node_proc.returncode == 0, node_proc.stderr or node_proc.stdout


@pytest.mark.asyncio
async def test_mandatory_sha256_and_image_filter_fallback(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'sha.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    uci_svc = UciGeneratorService(AGENT_DIR)

    async def _run_asu_case(images_meta: list[dict], content_bytes: bytes = b"FW-BIN"):
        orch = BuildOrchestrator(
            builds_dir=tmp_path / "builds",
            asu_base_url="https://asu.mock.local",
            uci_generator=uci_svc,
        )
        with SessionFactory() as db:
            b = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.6",
                role="router",
                resolved_packages_json=["luci"],
                conflict_report_json={"selected_image_types": ["sysupgrade"]},
                status="queued",
            )
            db.add(b)
            db.commit()
            bid = b.id

        def handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                return httpx.Response(200, json={"bin_dir": "b1", "images": images_meta})
            return httpx.Response(200, content=content_bytes)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            await orch.execute_asu_build(bid, SessionFactory, http_client=client)

        with SessionFactory() as db:
            return db.get(FirmwareBuild, bid)

    try:
        # 1. Missing sha256 fails cleanly with 0 artifacts
        missing = await _run_asu_case(
            [{"name": "openwrt-cudy_wr3000s-v1-squashfs-sysupgrade.bin", "type": "sysupgrade"}]
        )
        assert missing is not None
        assert missing.status == "failed"
        assert missing.artifacts_json == []

        # 2. Mismatched sha256 fails cleanly
        wrong = await _run_asu_case(
            [
                {
                    "name": "openwrt-cudy_wr3000s-v1-squashfs-sysupgrade.bin",
                    "type": "sysupgrade",
                    "sha256": "0" * 64,
                }
            ]
        )
        assert wrong is not None
        assert wrong.status == "failed"
        assert wrong.artifacts_json == []

        # 3. Unmatched keyword triggers image_filter_fallback + records image_type + sha256_verified
        good_bytes = b"VERIFIED-FIRMWARE-BYTES"
        good_sha = hashlib.sha256(good_bytes).hexdigest()
        fallback = await _run_asu_case(
            [{"name": "weird-board-image.bin", "type": "factory", "sha256": good_sha}],
            content_bytes=good_bytes,
        )
        assert fallback is not None
        assert fallback.status == "succeeded"
        assert fallback.conflict_report_json.get("image_filter_fallback") is True
        assert fallback.artifacts_json[0]["image_type"] == "factory"
        assert fallback.artifacts_json[0]["sha256_verified"] is True

        # 4. Shadow download rejects missing/mismatched sha256
        qorch = QemuOrchestrator(
            builds_dir=tmp_path / "qbuilds",
            qemu_logs_dir=tmp_path / "qlogs",
            asu_base_url="https://asu.mock.local",
            qemu_runner_url="http://qemu-runner.mock.local:8001",
            poll_interval_sec=0.01,
        )
        for bad_img in (
            {"name": "openwrt-x86-64-generic-ext4-combined.img.gz", "type": "combined-ext4"},
            {
                "name": "openwrt-x86-64-generic-ext4-combined.img.gz",
                "type": "combined-ext4",
                "sha256": "f" * 64,
            },
        ):
            def shadow_handler(request: httpx.Request, img=bad_img) -> httpx.Response:
                if request.method == "POST":
                    return httpx.Response(200, json={"bin_dir": "sb", "images": [img]})
                return httpx.Response(200, content=b"ACTUAL-IMG")

            async with httpx.AsyncClient(transport=httpx.MockTransport(shadow_handler)) as c:
                with pytest.raises(ValueError, match="SHA-256"):
                    await qorch._build_shadow_image(
                        run_id="r1",
                        build_id="b1",
                        openwrt_version="25.12.6",
                        qemu_target="x86/64",
                        qemu_arch="x86_64",
                        shadow_packages=["luci"],
                        uci_defaults_script=None,
                        http_client=c,
                    )
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_versioned_package_index_and_resolution_source(tmp_path: Path) -> None:
    import gzip

    from app.schemas.builder import PackageResolveRequest

    opkg_text = """Package: custom-pkg
Version: 1.0-1
Depends: libc, libubox
Installed-Size: 65536
Description: Custom test package
"""
    parsed = parse_opkg_packages(opkg_text)
    resolver = ConflictResolver()
    req = PackageResolveRequest(
        openwrt_version="24.10.5",
        target="mediatek/filogic",
        profile="cudy_wr3000s-v1",
        role=DeviceRole.ROUTER,
        add_packages=["custom-pkg"],
    )

    est = resolver.resolve(req, pkg_index=None)
    assert est.resolution_source == "builtin_rules_estimate"

    indexed = resolver.resolve(req, pkg_index=parsed)
    assert indexed.resolution_source == "versioned_index"
    assert "libubox" in indexed.auto_dependencies

    asu_svc = AsuMetadataService(
        cache_dir=tmp_path / "asu-cache",
        base_url="https://asu.mock.local",
        downloads_url="https://dl.mock.local",
    )
    gz_payload = gzip.compress(opkg_text.encode("utf-8"))

    def dl_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/releases/24.10.5/packages/aarch64_cortex-a53/base/Packages.gz":
            return httpx.Response(200, content=gz_payload)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(dl_handler)) as client:
        fetched = await asu_svc.get_package_index(
            "24.10.5", "aarch64_cortex-a53", http_client=client
        )
    assert fetched is not None and "custom-pkg" in fetched
    cached = asu_svc.get_cached_package_index("24.10.5", "aarch64_cortex-a53")
    assert cached is not None and cached["custom-pkg"].installed_size_bytes == 65536


def test_append_only_events_on_device_and_site_deletion(tmp_path: Path, monkeypatch) -> None:
    engine, SessionFactory, override_db = _make_temp_db(tmp_path, "events_retain.db")
    monkeypatch.setattr(settings, "operator_api_key", "")
    monkeypatch.setattr(settings, "require_operator_auth", False)
    app.dependency_overrides[get_db] = override_db

    try:
        with TestClient(app) as client:
            site = client.post(
                "/api/v1/sites",
                json={
                    "name": "Audit Site",
                    "controller_url": "http://127.0.0.1:8000",
                    "auto_adopt": True,
                },
            ).json()

            d1 = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "11:22:33:44:55:01",
                    "hostname": "dev-one",
                    "site_id": site["id"],
                    "enrollment_token": site["enrollment_token"],
                    "role": "router",
                },
            ).json()
            assert client.post(f"/api/v1/devices/{d1['device_id']}/push-config").status_code == 200
            assert client.delete(f"/api/v1/devices/{d1['device_id']}").status_code == 204

            site_events = client.get(f"/api/v1/fleet/events?site_id={site['id']}").json()
            ev_types = [e["event_type"] for e in site_events]
            assert "device_deleted" in ev_types
            assert "config_pushed" in ev_types
            assert all(e["device_hostname"] == "dev-one" for e in site_events)

            # Enroll second device then delete entire site -> events still retained!
            d2 = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "11:22:33:44:55:02",
                    "hostname": "dev-two",
                    "site_id": site["id"],
                    "enrollment_token": site["enrollment_token"],
                    "role": "dumb_ap",
                },
            ).json()
            assert d2["adoption_state"] == "adopted"
            assert client.delete(f"/api/v1/sites/{site['id']}").status_code == 204

            after_site_delete = client.get(f"/api/v1/fleet/events?site_id={site['id']}").json()
            after_types = [e["event_type"] for e in after_site_delete]
            assert "site_deleted" in after_types
            assert "device_deleted" in after_types

            with SessionFactory() as db:
                remaining = list(db.scalars(select(AdoptionEvent)).all())
                assert len(remaining) >= 4
                assert all(ev.device_id is None for ev in remaining)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_sqlite_busy_timeout_15000_and_concurrent_informs(tmp_path: Path, monkeypatch) -> None:
    import sqlite3

    engine, _SessionFactory, override_db = _make_temp_db(tmp_path, "concurrent.db")
    monkeypatch.setattr(settings, "operator_api_key", "")
    monkeypatch.setattr(settings, "require_operator_auth", False)
    app.dependency_overrides[get_db] = override_db

    try:
        with engine.connect() as conn:
            busy_ms = conn.execute(text("PRAGMA busy_timeout;")).scalar_one()
        assert int(busy_ms) == 15000

        with TestClient(app) as client:
            site = client.post(
                "/api/v1/sites",
                json={
                    "name": "Concurrent Site",
                    "controller_url": "http://127.0.0.1:8000",
                    "auto_adopt": True,
                },
            ).json()

            results: list[int] = []
            errors: list[str] = []
            lock = threading.Lock()

            def worker(idx: int) -> None:
                try:
                    resp = client.post(
                        "/api/v1/agent/inform",
                        json={
                            "mac_address": f"aa:bb:cc:00:00:{idx:02x}",
                            "hostname": f"node-{idx:02d}",
                            "site_id": site["id"],
                            "enrollment_token": site["enrollment_token"],
                            "role": "dumb_ap",
                        },
                    )
                    with lock:
                        results.append(resp.status_code)
                except (sqlite3.Error, httpx.HTTPError, OSError, RuntimeError, ValueError) as exc:
                    with lock:
                        errors.append(str(exc))

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(10)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()

            assert errors == []
            assert results == [200] * 10
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_server_side_asu_20480_utf8_cap(tmp_path: Path, monkeypatch) -> None:
    engine, SessionFactory, override_db = _make_temp_db(tmp_path, "cap.db")
    monkeypatch.setattr(settings, "operator_api_key", "")
    monkeypatch.setattr(settings, "require_operator_auth", False)
    monkeypatch.setattr(settings, "asu_base_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "openwrt_downloads_url", "http://127.0.0.1:9")
    app.dependency_overrides[get_db] = override_db

    try:
        prefix = "#!/bin/sh\n# café—"  # contains multi-byte UTF-8 chars (é = 2 bytes, — = 3 bytes)
        prefix_bytes = len(prefix.encode("utf-8"))
        exact_20480 = prefix + ("a" * (20480 - prefix_bytes))
        over_20481 = prefix + ("a" * (20481 - prefix_bytes))
        assert len(exact_20480.encode("utf-8")) == 20480
        assert len(over_20481.encode("utf-8")) == 20481
        assert len(over_20481) < 20480  # char count alone would have slipped past naive len()

        with TestClient(app) as client:
            ok_resp = client.post(
                "/api/v1/builds",
                json={
                    "openwrt_version": "25.12.6",
                    "target": "mediatek/filogic",
                    "profile": "cudy_wr3000s-v1",
                    "engine": "asu",
                    "custom_uci_defaults": exact_20480,
                },
            )
            assert ok_resp.status_code == 201
            assert ok_resp.json()["uci_defaults_size_bytes"] == 20480

            too_big = client.post(
                "/api/v1/builds",
                json={
                    "openwrt_version": "25.12.6",
                    "target": "mediatek/filogic",
                    "profile": "cudy_wr3000s-v1",
                    "engine": "asu",
                    "custom_uci_defaults": over_20481,
                },
            )
            assert too_big.status_code == 422

        # Generated ASU script exceeding max_asu_bytes is also rejected by BuildOrchestrator
        small_limit_orch = BuildOrchestrator(
            builds_dir=tmp_path / "builds",
            asu_base_url="http://127.0.0.1:9",
            uci_generator=UciGeneratorService(AGENT_DIR, max_asu_bytes=1024),
        )
        with SessionFactory() as db:
            from app.schemas.builds import FirmwareBuildCreate

            with pytest.raises(ValueError, match="exceeding the OpenWrt ASU"):
                small_limit_orch.create_build_record(
                    db,
                    FirmwareBuildCreate(
                        openwrt_version="25.12.6",
                        target="mediatek/filogic",
                        profile="cudy_wr3000s-v1",
                        engine=BuildEngine.ASU,
                        uci_config=UciGenerateRequest(role=DeviceRole.ROUTER),
                    ),
                )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


@pytest.mark.asyncio
async def test_mcp_target_validation_and_subtarget_suggestions(monkeypatch) -> None:
    import types

    # Provide lightweight FastMCP stub if mcp SDK isn't installed in backend test venv
    if "mcp" not in sys.modules:
        mcp_mod = types.ModuleType("mcp")
        mcp_server_mod = types.ModuleType("mcp.server")
        fastmcp_mod = types.ModuleType("mcp.server.fastmcp")

        class _StubFastMCP:
            def __init__(self, *_a, **_k) -> None:
                pass

            def tool(self):
                return lambda fn: fn

            def resource(self, *_a, **_k):
                return lambda fn: fn

        fastmcp_mod.FastMCP = _StubFastMCP
        mcp_server_mod.fastmcp = fastmcp_mod
        mcp_mod.server = mcp_server_mod
        sys.modules["mcp"] = mcp_mod
        sys.modules["mcp.server"] = mcp_server_mod
        sys.modules["mcp.server.fastmcp"] = fastmcp_mod

    mcp_path = REPO_ROOT / "mcp-server" / "server.py"
    spec = importlib.util.spec_from_file_location("mcp_server_test_mod", mcp_path)
    assert spec is not None and spec.loader is not None
    mcp_server = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mcp_server
    spec.loader.exec_module(mcp_server)

    async def fake_api_request(method: str, path: str, **_kwargs):
        if path == "/api/v1/asu/releases":
            return {"source": "fallback", "branches": []}
        if path == "/api/v1/asu/overview":
            return {"branches": {"25.12": {"targets": ["x86/64", "x86/generic", "mediatek/filogic"]}}}
        return {}

    monkeypatch.setattr(mcp_server, "_api_request", fake_api_request)

    with pytest.raises(ValueError, match="x86/64, x86/generic"):
        await mcp_server.list_openwrt_versions_and_profiles("25.12.6", "x86")

    for bad in ("", "   ", "/", "x86/", "/64"):
        with pytest.raises(ValueError, match="Invalid target"):
            await mcp_server.list_openwrt_versions_and_profiles("25.12.6", bad)
