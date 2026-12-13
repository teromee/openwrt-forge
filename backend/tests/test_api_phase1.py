from __future__ import annotations

import json
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.db.session import create_db_engine, get_db, init_db
from app.main import app
from tests.conftest import SAMPLE_TOH_JSON


def test_phase1_api_endpoints(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    settings.ensure_dirs()
    settings.toh_cache_path.write_text(json.dumps(SAMPLE_TOH_JSON), encoding="utf-8")

    test_engine = create_db_engine(f"sqlite:///{(tmp_path / 'api_test.db').as_posix()}")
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
            health = client.get("/api/v1/health")
            assert health.status_code == 200
            health_body = health.json()
            assert health_body["status"] == "ok"
            assert health_body["toh_cached_devices"] == 4
            assert set(health_body["supported_package_managers"]) == {"apk", "opkg"}

            roles = client.get("/api/v1/builder/roles")
            assert roles.status_code == 200
            role_ids = {r["id"] for r in roles.json()}
            assert role_ids == {"router", "dumb_ap", "smart_ap", "mesh_node", "mesh_router"}

            resolved = client.post(
                "/api/v1/builder/resolve",
                json={
                    "openwrt_version": "25.12.0",
                    "role": "mesh_node",
                    "profile_default_packages": ["base-files", "dnsmasq", "wpad-basic-mbedtls"],
                    "device_flash_mb": 128,
                },
            )
            assert resolved.status_code == 200
            body = resolved.json()
            assert body["can_build"] is True
            assert body["package_manager"] == "apk"
            assert "-wpad-basic-mbedtls" in body["final_asu_packages"]

            toh = client.get("/api/v1/toh/search", params={"q": "Cudy RE3000"})
            assert toh.status_code == 200
            toh_body = toh.json()
            assert toh_body["total_cached"] == 4
            assert toh_body["matches"][0]["model"] == "RE3000"
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()
