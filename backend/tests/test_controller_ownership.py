from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import AdoptionEvent, Device
from app.db.session import create_db_engine, get_db, init_db
from app.main import app


def _client(tmp_path: Path):
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'fleet.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = SessionFactory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    return engine, SessionFactory, TestClient(app)


def _site(client: TestClient, name: str) -> dict:
    resp = client.post(
        "/api/v1/sites",
        json={
            "name": name,
            "timezone": "UTC",
            "country_code": "US",
            "controller_url": "http://10.0.2.2:8000",
            "auto_adopt": False,
        },
    )
    assert resp.status_code == 201
    return resp.json()


def _inform(client: TestClient, site: dict, mac: str, hostname: str, role: str = "router") -> dict:
    resp = client.post(
        "/api/v1/agent/inform",
        json={
            "mac_address": mac,
            "hostname": hostname,
            "site_id": site["id"],
            "role": role,
            "enrollment_token": site["enrollment_token"],
            "ip_address": "192.168.1.20",
        },
    )
    assert resp.status_code == 200, resp.text
    return resp.json()


def test_cross_site_inform_does_not_issue_secrets_or_change_state(tmp_path: Path) -> None:
    engine, SessionFactory, client = _client(tmp_path)
    try:
        site_a = _site(client, "Site A")
        site_b = _site(client, "Site B")
        discovered = _inform(client, site_a, "aa:bb:cc:00:00:11", "node-a")
        device_id = discovered["device_id"]

        with SessionFactory() as db:
            before = db.get(Device, device_id)
            assert before is not None
            assert before.adoption_state == "pending_adoption"
            assert before.device_secret_hash is None
            seen = before.last_seen_at

        cross = client.post(
            "/api/v1/agent/inform",
            json={
                "mac_address": "aa:bb:cc:00:00:11",
                "hostname": "stolen",
                "site_id": site_b["id"],
                "role": "router",
                "enrollment_token": site_b["enrollment_token"],
            },
        )
        assert cross.status_code in (401, 403)

        with SessionFactory() as db:
            after = db.get(Device, device_id)
            assert after is not None
            assert after.site_id == site_a["id"]
            assert after.hostname == "node-a"
            assert after.adoption_state == "pending_adoption"
            assert after.device_secret_hash is None
            assert after.last_seen_at == seen

        adopt = client.post(f"/api/v1/devices/{device_id}/adopt", json={"role": "router"})
        assert adopt.status_code == 200
        assert adopt.json()["adoption_state"] == "adopting"

        cross_adopt = client.post(
            "/api/v1/agent/inform",
            json={
                "mac_address": "aa:bb:cc:00:00:11",
                "hostname": "node-a",
                "site_id": site_b["id"],
                "enrollment_token": site_b["enrollment_token"],
            },
        )
        assert cross_adopt.status_code in (401, 403)
        with SessionFactory() as db:
            adopting = db.get(Device, device_id)
            assert adopting is not None
            assert adopting.adoption_state == "adopting"
            assert adopting.device_secret_hash is None

        own = _inform(client, site_a, "aa:bb:cc:00:00:11", "node-a")
        assert own["device_secret"]
        with SessionFactory() as db:
            enrolled = db.get(Device, device_id)
            assert enrolled is not None
            secret_hash = enrolled.device_secret_hash
            state = enrolled.adoption_state
        assert secret_hash

        token_only = client.post(
            "/api/v1/agent/inform",
            json={
                "mac_address": "aa:bb:cc:00:00:11",
                "hostname": "renamed",
                "site_id": site_a["id"],
                "enrollment_token": site_a["enrollment_token"],
            },
        )
        assert token_only.status_code == 401
        with SessionFactory() as db:
            unchanged = db.get(Device, device_id)
            assert unchanged is not None
            assert unchanged.device_secret_hash == secret_hash
            assert unchanged.adoption_state == state
            assert unchanged.hostname == "node-a"

        authed = client.post(
            "/api/v1/agent/inform",
            headers={"Authorization": f"Bearer {own['device_secret']}"},
            json={
                "mac_address": "aa:bb:cc:00:00:11",
                "hostname": "node-a",
                "site_id": site_a["id"],
                "ip_address": "192.168.1.30",
            },
        )
        assert authed.status_code == 200
        with SessionFactory() as db:
            refreshed = db.get(Device, device_id)
            assert refreshed is not None
            assert refreshed.ip_address == "192.168.1.30"
            assert refreshed.device_secret_hash == secret_hash
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_templates_must_be_same_site_and_uplink_cycles_are_rejected(tmp_path: Path) -> None:
    engine, SessionFactory, client = _client(tmp_path)
    try:
        site_a = _site(client, "Alpha")
        site_b = _site(client, "Beta")
        dev_a = _inform(client, site_a, "aa:bb:cc:00:00:21", "gw-a")["device_id"]
        dev_b = _inform(client, site_a, "aa:bb:cc:00:00:22", "ap-b", role="dumb_ap")["device_id"]
        dev_c = _inform(client, site_a, "aa:bb:cc:00:00:23", "ap-c", role="dumb_ap")["device_id"]
        outsider = _inform(client, site_b, "aa:bb:cc:00:00:24", "other")["device_id"]

        foreign_tpl = client.post(
            "/api/v1/templates",
            json={
                "site_id": site_b["id"],
                "name": "Other site",
                "role": "dumb_ap",
                "network_schema_json": {},
                "wireless_schema_json": {},
                "mesh_schema_json": {},
            },
        )
        assert foreign_tpl.status_code == 201
        foreign_id = foreign_tpl.json()["id"]

        for path, body in (
            (f"/api/v1/devices/{dev_b}/adopt", {"template_id": foreign_id}),
            (f"/api/v1/devices/{dev_b}", {"template_id": foreign_id, "hostname": "should-not-stick"}),
            (f"/api/v1/devices/{dev_b}/push-config", {"template_id": foreign_id}),
        ):
            method = client.post if path.endswith(("adopt", "push-config")) else client.patch
            resp = method(path, json=body)
            assert resp.status_code == 422, resp.text

        with SessionFactory() as db:
            row = db.get(Device, dev_b)
            assert row is not None
            assert row.template_id is None
            assert row.hostname == "ap-b"
            assert row.adoption_state == "pending_adoption"
            desired = row.config_version_desired

        same_site = client.post(
            "/api/v1/templates",
            json={
                "site_id": site_a["id"],
                "name": "Alpha AP",
                "role": "dumb_ap",
                "network_schema_json": {},
                "wireless_schema_json": {"ssid": "Alpha"},
                "mesh_schema_json": {},
            },
        )
        assert same_site.status_code == 201
        adopted = client.post(
            f"/api/v1/devices/{dev_b}/adopt",
            json={"template_id": same_site.json()["id"]},
        )
        assert adopted.status_code == 200
        assert adopted.json()["template_id"] == same_site.json()["id"]

        other_site_uplink = client.patch(
            f"/api/v1/devices/{dev_b}",
            json={"uplink_device_id": outsider},
        )
        assert other_site_uplink.status_code == 422

        parent = client.patch(f"/api/v1/devices/{dev_b}", json={"uplink_device_id": dev_a})
        assert parent.status_code == 200
        child = client.patch(f"/api/v1/devices/{dev_c}", json={"uplink_device_id": dev_b})
        assert child.status_code == 200
        cycle = client.patch(f"/api/v1/devices/{dev_a}", json={"uplink_device_id": dev_c})
        assert cycle.status_code == 422
        with SessionFactory() as db:
            gateway = db.get(Device, dev_a)
            middle = db.get(Device, dev_b)
            leaf = db.get(Device, dev_c)
            assert gateway is not None and middle is not None and leaf is not None
            assert gateway.uplink_device_id is None
            assert middle.uplink_device_id == dev_a
            assert leaf.uplink_device_id == dev_b
            assert middle.config_version_desired == desired

        reparent = client.patch(f"/api/v1/devices/{dev_b}", json={"uplink_device_id": dev_c})
        assert reparent.status_code == 422
        # C still points at B, so B -> C would cycle. Point C at the gateway, then reparent B.
        clear_leaf = client.patch(f"/api/v1/devices/{dev_c}", json={"uplink_device_id": dev_a})
        assert clear_leaf.status_code == 200
        reparent_ok = client.patch(f"/api/v1/devices/{dev_b}", json={"uplink_device_id": dev_c})
        assert reparent_ok.status_code == 200
        assert reparent_ok.json()["uplink_device_id"] == dev_c
    finally:
        app.dependency_overrides.clear()
        engine.dispose()


def test_deleting_a_device_keeps_adoption_events(tmp_path: Path) -> None:
    engine, SessionFactory, client = _client(tmp_path)
    try:
        site = _site(client, "Audit")
        device_id = _inform(client, site, "aa:bb:cc:00:00:31", "audit-node")["device_id"]
        with SessionFactory() as db:
            before = list(db.scalars(select(AdoptionEvent).where(AdoptionEvent.device_id == device_id)))
            assert before
            event_ids = [event.id for event in before]

        deleted = client.delete(f"/api/v1/devices/{device_id}")
        assert deleted.status_code == 204

        with SessionFactory() as db:
            assert db.get(Device, device_id) is None
            kept = list(db.scalars(select(AdoptionEvent).where(AdoptionEvent.id.in_(event_ids))))
            assert len(kept) == len(event_ids)
            assert all(event.device_id is None for event in kept)
    finally:
        app.dependency_overrides.clear()
        engine.dispose()
