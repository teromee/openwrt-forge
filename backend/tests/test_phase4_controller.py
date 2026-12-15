from __future__ import annotations

import hashlib
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.db.session import create_db_engine, get_db, init_db
from app.main import app


def test_phase4_fleet_controller_templates_config_rollback_and_topology(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'phase4.db').as_posix()}")
    init_db(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as client:
            # 1. Create a site with manual adoption (auto_adopt=False)
            site_resp = client.post(
                "/api/v1/sites",
                json={
                    "name": "Lab HQ",
                    "timezone": "America/Los_Angeles",
                    "country_code": "US",
                    "controller_url": "http://10.0.2.2:8000",
                    "auto_adopt": False,
                },
            )
            assert site_resp.status_code == 201
            site = site_resp.json()
            site_id = site["id"]
            token = site["enrollment_token"]

            # 2. Create a Config Template for Smart APs
            tpl_resp = client.post(
                "/api/v1/templates",
                json={
                    "site_id": site_id,
                    "name": "Office Smart AP",
                    "role": "smart_ap",
                    "network_schema_json": {"lan_proto": "dhcp"},
                    "wireless_schema_json": {
                        "radio": "radio0",
                        "ssid": "LabCorp-WiFi",
                        "encryption": "sae-mixed",
                        "key": "SuperSecret123",
                        "fast_roaming": True,
                    },
                    "mesh_schema_json": {},
                },
            )
            assert tpl_resp.status_code == 201
            tpl = tpl_resp.json()
            assert tpl["version"] == 1
            tpl_id = tpl["id"]

            # 3. Gateway router informs (pending_adoption)
            gw_inform = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:00:00:01",
                    "hostname": "lab-gw-01",
                    "site_id": site_id,
                    "role": "router",
                    "board_name": "x86/64",
                    "model": "generic",
                    "openwrt_version": "25.12.6",
                    "ip_address": "192.168.1.1",
                    "enrollment_token": token,
                    "telemetry": {"uptime_sec": 120, "mem_available_kb": 420000},
                },
            )
            assert gw_inform.status_code == 200
            assert gw_inform.json()["adoption_state"] == "pending_adoption"
            gw_id = gw_inform.json()["device_id"]

            # 4. Smart AP informs (auto-infers uplink to lab-gw-01!)
            ap_inform = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:00:00:02",
                    "hostname": "lab-ap-01",
                    "site_id": site_id,
                    "role": "smart_ap",
                    "board_name": "mediatek/filogic",
                    "model": "cudy_wr3000s-v1",
                    "openwrt_version": "25.12.6",
                    "ip_address": "192.168.1.10",
                    "enrollment_token": token,
                    "telemetry": {"uptime_sec": 95, "mem_available_kb": 180000},
                },
            )
            assert ap_inform.status_code == 200
            ap_id = ap_inform.json()["device_id"]

            # 5. Operator adopts AP and assigns Config Template
            adopt_resp = client.post(
                f"/api/v1/devices/{ap_id}/adopt",
                json={"template_id": tpl_id, "role": "smart_ap"},
            )
            assert adopt_resp.status_code == 200
            assert adopt_resp.json()["adoption_state"] == "adopting"
            assert adopt_resp.json()["template_id"] == tpl_id

            # 6. AP's next inform receives device_secret & desired config version
            ap_inform2 = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:00:00:02",
                    "hostname": "lab-ap-01",
                    "site_id": site_id,
                    "role": "smart_ap",
                    "ip_address": "192.168.1.10",
                    "enrollment_token": token,
                },
            )
            assert ap_inform2.status_code == 200
            secret = ap_inform2.json()["device_secret"]
            assert secret
            desired_v1 = ap_inform2.json()["config_version_desired"]
            assert desired_v1 == 1

            # 7. AP pulls compiled UCI batch & verifies SHA-256
            cfg_resp = client.get(
                f"/api/v1/agent/config/{ap_id}",
                headers={"Authorization": f"Bearer {secret}"},
            )
            assert cfg_resp.status_code == 200
            cfg = cfg_resp.json()
            assert cfg["config_version"] == desired_v1
            assert "LabCorp-WiFi" in cfg["uci_batch"]
            assert hashlib.sha256(cfg["uci_batch"].encode("utf-8")).hexdigest() == cfg["sha256"]

            # 8. AP acks successful apply -> state becomes online, applied == desired
            ack_ok = client.post(
                "/api/v1/agent/ack",
                headers={"Authorization": f"Bearer {secret}"},
                json={
                    "device_id": ap_id,
                    "config_version_applied": desired_v1,
                    "status": "ok",
                },
            )
            assert ack_ok.status_code == 200
            assert ack_ok.json()["adoption_state"] == "online"
            assert ack_ok.json()["config_version_applied"] == desired_v1

            # 9. Updating template increments template version AND bumps assigned device desired version
            tpl_upd = client.patch(
                f"/api/v1/templates/{tpl_id}",
                json={
                    "wireless_schema_json": {
                        "radio": "radio0",
                        "ssid": "LabCorp-WiFi-v2",
                        "encryption": "sae-mixed",
                        "key": "SuperSecret123",
                    }
                },
            )
            assert tpl_upd.status_code == 200
            assert tpl_upd.json()["version"] == 2
            assert tpl_upd.json()["assigned_device_count"] == 1

            ap_after_tpl = client.get(f"/api/v1/devices/{ap_id}").json()
            assert ap_after_tpl["config_version_desired"] == 2

            # 10. Simulate a 45s connectivity rollback ack -> state becomes degraded + warning event
            ack_rb = client.post(
                "/api/v1/agent/ack",
                headers={"Authorization": f"Bearer {secret}"},
                json={
                    "device_id": ap_id,
                    "config_version_applied": 2,
                    "status": "rolled_back",
                    "error_detail": "Controller unreachable after apply; rolled back /etc/config",
                },
            )
            assert ack_rb.status_code == 200
            assert ack_rb.json()["adoption_state"] == "degraded"
            assert ack_rb.json()["config_version_applied"] == 1

            # 11. Topology graph includes gateway, AP, and gateway->AP edge
            topo = client.get("/api/v1/fleet/topology", params={"site_id": site_id}).json()
            assert topo["summary"]["total_devices"] == 2
            assert topo["summary"]["degraded"] == 1
            assert len(topo["edges"]) == 1
            assert topo["edges"][0]["source"] == gw_id
            assert topo["edges"][0]["target"] == ap_id

            # 12. Audit events capture discovery, adoption, pull, apply, template update, rollback
            events = client.get("/api/v1/fleet/events", params={"site_id": site_id}).json()
            event_types = {e["event_type"] for e in events}
            assert {"device_discovered", "adoption_approved", "config_pulled", "config_applied", "template_updated", "config_rollback"}.issubset(event_types)

            # 13. Uplink validation rejects self-uplink (422) and missing uplink (404)
            self_uplink = client.patch(
                f"/api/v1/devices/{ap_id}",
                json={"uplink_device_id": ap_id},
            )
            assert self_uplink.status_code == 422

            missing_uplink = client.patch(
                f"/api/v1/devices/{ap_id}",
                json={"uplink_device_id": "nonexistent-device-id"},
            )
            assert missing_uplink.status_code == 404

            # 14. ASU profile segment validation blocks path traversal / invalid characters
            bad_profile = client.get("/api/v1/asu/profiles/25.12..6/x86/64")
            assert bad_profile.status_code == 422
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_phase4_controller_security_boundaries_cycles_and_suspension(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'phase4_sec.db').as_posix()}")
    init_db(engine)
    TestSession = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    try:
        with TestClient(app) as client:
            site_a = client.post(
                "/api/v1/sites",
                json={"name": "Site Alpha", "country_code": "US", "auto_adopt": False},
            ).json()
            site_b = client.post(
                "/api/v1/sites",
                json={"name": "Site Beta", "country_code": "US", "auto_adopt": True},
            ).json()

            tpl_a = client.post(
                "/api/v1/templates",
                json={
                    "site_id": site_a["id"],
                    "name": "Alpha AP",
                    "role": "smart_ap",
                    "wireless_schema_json": {"ssid": "AlphaWiFi", "encryption": "none"},
                },
            ).json()
            tpl_b = client.post(
                "/api/v1/templates",
                json={
                    "site_id": site_b["id"],
                    "name": "Beta AP",
                    "role": "smart_ap",
                    "wireless_schema_json": {"ssid": "BetaWiFi", "encryption": "none"},
                },
            ).json()

            gw_b = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:bb:00:01",
                    "hostname": "beta-gw",
                    "site_id": site_b["id"],
                    "role": "router",
                    "enrollment_token": site_b["enrollment_token"],
                },
            ).json()

            # Discover device in Site A (pending_adoption)
            dev_a_inf = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:aa:00:01",
                    "hostname": "alpha-ap-01",
                    "site_id": site_a["id"],
                    "role": "smart_ap",
                    "enrollment_token": site_a["enrollment_token"],
                },
            )
            assert dev_a_inf.status_code == 200
            dev_a_id = dev_a_inf.json()["device_id"]

            # Cross-site inform during pending_adoption -> 403, no state change
            wrong_site_inf = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:aa:00:01",
                    "site_id": site_b["id"],
                    "enrollment_token": site_b["enrollment_token"],
                },
            )
            assert wrong_site_inf.status_code == 403
            dev_a_check = client.get(f"/api/v1/devices/{dev_a_id}").json()
            assert dev_a_check["site_id"] == site_a["id"]
            assert dev_a_check["adoption_state"] == "pending_adoption"

            # Cross-site template / uplink on adopt and patch -> 422, state unchanged
            assert (
                client.post(
                    f"/api/v1/devices/{dev_a_id}/adopt",
                    json={"template_id": tpl_b["id"]},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    f"/api/v1/devices/{dev_a_id}/adopt",
                    json={"uplink_device_id": gw_b["device_id"]},
                ).status_code
                == 422
            )
            assert client.get(f"/api/v1/devices/{dev_a_id}").json()["adoption_state"] == "pending_adoption"

            # Adopt properly with tpl_a -> adopting; wrong-site inform during adopting still -> 403
            adopt_ok = client.post(
                f"/api/v1/devices/{dev_a_id}/adopt",
                json={"template_id": tpl_a["id"], "role": "smart_ap"},
            )
            assert adopt_ok.status_code == 200
            assert adopt_ok.json()["adoption_state"] == "adopting"

            wrong_adopting = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:aa:00:01",
                    "site_id": site_b["id"],
                    "enrollment_token": site_b["enrollment_token"],
                },
            )
            assert wrong_adopting.status_code == 403

            # Legitimate Site A inform issues device_secret
            inf_secret = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:aa:00:01",
                    "site_id": site_a["id"],
                    "enrollment_token": site_a["enrollment_token"],
                },
            )
            assert inf_secret.status_code == 200
            secret_a = inf_secret.json()["device_secret"]
            assert secret_a

            # Subsequent inform without Bearer secret -> 401; wrong Bearer -> 401
            no_secret = client.post(
                "/api/v1/agent/inform",
                json={
                    "mac_address": "aa:bb:cc:aa:00:01",
                    "site_id": site_a["id"],
                    "enrollment_token": site_a["enrollment_token"],
                },
            )
            assert no_secret.status_code == 401
            wrong_secret = client.post(
                "/api/v1/agent/inform",
                headers={"Authorization": "Bearer wrong-secret"},
                json={
                    "mac_address": "aa:bb:cc:aa:00:01",
                    "site_id": site_a["id"],
                    "enrollment_token": site_a["enrollment_token"],
                },
            )
            assert wrong_secret.status_code == 401

            # Cross-site template / uplink via PATCH & push-config -> 422 without partial mutation
            assert (
                client.patch(
                    f"/api/v1/devices/{dev_a_id}",
                    json={"hostname": "should-not-stick", "template_id": tpl_b["id"]},
                ).status_code
                == 422
            )
            assert client.get(f"/api/v1/devices/{dev_a_id}").json()["hostname"] == "alpha-ap-01"
            assert (
                client.patch(
                    f"/api/v1/devices/{dev_a_id}",
                    json={"uplink_device_id": gw_b["device_id"]},
                ).status_code
                == 422
            )
            assert (
                client.post(
                    f"/api/v1/devices/{dev_a_id}/push-config",
                    json={"template_id": tpl_b["id"]},
                ).status_code
                == 422
            )

            # Auto-adopt two more devices in Site A for 2-node and 3-node uplink cycle checks
            site_a_auto = client.post(
                "/api/v1/sites",
                json={"name": "Site Cycles", "country_code": "US", "auto_adopt": True},
            ).json()
            ids = []
            for idx in range(1, 4):
                r = client.post(
                    "/api/v1/agent/inform",
                    json={
                        "mac_address": f"aa:bb:cc:cc:00:0{idx}",
                        "hostname": f"cycle-node-{idx}",
                        "site_id": site_a_auto["id"],
                        "role": "mesh_node",
                        "enrollment_token": site_a_auto["enrollment_token"],
                    },
                ).json()
                ids.append(r["device_id"])
            n1, n2, n3 = ids
            assert client.patch(f"/api/v1/devices/{n2}", json={"uplink_device_id": n1}).status_code == 200
            assert client.patch(f"/api/v1/devices/{n3}", json={"uplink_device_id": n2}).status_code == 200

            # 2-node cycle: n1 -> n2 while n2 -> n1
            assert client.patch(f"/api/v1/devices/{n1}", json={"uplink_device_id": n2}).status_code == 422
            # 3-node cycle: n1 -> n3 while n3 -> n2 -> n1
            assert client.patch(f"/api/v1/devices/{n1}", json={"uplink_device_id": n3}).status_code == 422
            # Valid reparenting succeeds: n3 -> n1
            assert client.patch(f"/api/v1/devices/{n3}", json={"uplink_device_id": n1}).status_code == 200

            # Failed revision suspension lifecycle on dev_a
            assert client.get(
                f"/api/v1/agent/config/{dev_a_id}",
                headers={"Authorization": f"Bearer {secret_a}"},
            ).status_code == 200
            assert (
                client.post(
                    "/api/v1/agent/ack",
                    headers={"Authorization": f"Bearer {secret_a}"},
                    json={"device_id": dev_a_id, "config_version_applied": 1, "status": "ok"},
                ).status_code
                == 200
            )
            pushed = client.post(f"/api/v1/devices/{dev_a_id}/push-config", json={}).json()
            assert pushed["config_version_desired"] == 2

            assert (
                client.post(
                    "/api/v1/agent/ack",
                    headers={"Authorization": f"Bearer {secret_a}"},
                    json={
                        "device_id": dev_a_id,
                        "config_version_applied": 2,
                        "status": "rolled_back",
                        "error_detail": "Unreachable",
                    },
                ).status_code
                == 200
            )
            # Suspended v2 -> GET config returns 409 and inform reports desired == applied (1)
            assert (
                client.get(
                    f"/api/v1/agent/config/{dev_a_id}",
                    headers={"Authorization": f"Bearer {secret_a}"},
                ).status_code
                == 409
            )
            inf_suspended = client.post(
                "/api/v1/agent/inform",
                headers={"Authorization": f"Bearer {secret_a}"},
                json={
                    "mac_address": "aa:bb:cc:aa:00:01",
                    "site_id": site_a["id"],
                    "config_version_applied": 1,
                },
            ).json()
            assert inf_suspended["config_version_desired"] == 1

            # Explicit operator push clears suspension and increments desired to 3
            re_pushed = client.post(f"/api/v1/devices/{dev_a_id}/push-config", json={}).json()
            assert re_pushed["config_version_desired"] == 3
            assert (
                client.get(
                    f"/api/v1/agent/config/{dev_a_id}",
                    headers={"Authorization": f"Bearer {secret_a}"},
                ).status_code
                == 200
            )
    finally:
        app.dependency_overrides.clear()
        engine.dispose()

