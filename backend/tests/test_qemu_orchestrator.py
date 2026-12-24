from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.db.models import FirmwareBuild, QemuRun
from app.db.session import create_db_engine, get_db, init_db
from app.main import app
from app.schemas.enums import QemuRunStatus
from app.schemas.qemu import QemuRunCreate
from app.services.qemu_orchestrator import (
    QemuEventHub,
    QemuOrchestrator,
    filter_packages_for_qemu,
)

RUNNER_PATH = Path(__file__).resolve().parents[2] / "docker" / "qemu-runner" / "runner.py"


def _load_runner_module():
    import sys

    spec = importlib.util.spec_from_file_location("qemu_runner_mod", RUNNER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def test_filter_packages_for_qemu_separates_hw_kmods_and_firmware() -> None:
    resolved = [
        "luci",
        "curl",
        "ca-bundle",
        "wpad-mesh-mbedtls",
        "-wpad-basic-mbedtls",
        "kmod-mt7915e",
        "ath10k-firmware-qca988x",
        "uboot-envtools",
        "kmod-dsa-mt7530",
    ]
    shadow, filtered = filter_packages_for_qemu(resolved)
    assert shadow == ["luci", "curl", "ca-bundle", "wpad-mesh-mbedtls", "-wpad-basic-mbedtls"]
    assert set(filtered) == {
        "kmod-mt7915e",
        "ath10k-firmware-qca988x",
        "uboot-envtools",
        "kmod-dsa-mt7530",
    }


def test_qemu_runner_command_builder_and_evaluators(tmp_path: Path) -> None:
    runner = _load_runner_module()
    img = tmp_path / "disk.img"

    cmd_tcg = runner.build_qemu_command(img, "x86_64", use_kvm=False)
    assert cmd_tcg[0] == "qemu-system-x86_64"
    assert "-nographic" not in cmd_tcg
    assert "-display" in cmd_tcg and "-monitor" in cmd_tcg and "-serial" in cmd_tcg
    assert "-enable-kvm" not in cmd_tcg
    assert "-cpu" in cmd_tcg and "qemu64" in cmd_tcg

    cmd_kvm = runner.build_qemu_command(img, "x86_64", use_kvm=True)
    assert "-enable-kvm" in cmd_kvm and "host" in cmd_kvm

    cmd_preview = runner.build_qemu_command(img, "x86_64", use_kvm=False, preview_port=8085)
    assert "user,id=wan0,hostfwd=tcp:0.0.0.0:8085-:80" in cmd_preview

    cmd_arm = runner.build_qemu_command(img, "aarch64", use_kvm=False)
    assert cmd_arm[0] == "qemu-system-aarch64"
    assert "-nographic" not in cmd_arm
    assert "cortex-a53" in cmd_arm

    # Package audit (bare apk info + apk list -I + opkg formats)
    apk_info_out = "luci\ncurl\nca-bundle\nwpad-mbedtls\nusteer\n"
    info_ok, _ = runner.evaluate_package_audit(
        apk_info_out,
        expected_packages=["luci", "curl", "ca-bundle", "wpad-mbedtls", "usteer"],
        removed_packages=["wpad-basic-mbedtls"],
    )
    assert info_ok is True

    apk_out = "luci-25.12.0-r1 x86_64 {luci}\nwpad-mesh-mbedtls-2025.12-r1 x86_64\ncurl-8.11.0-r1 x86_64\n"
    ok, detail = runner.evaluate_package_audit(
        apk_out,
        expected_packages=["luci", "wpad-mesh-mbedtls", "curl"],
        removed_packages=["wpad-basic-mbedtls"],
    )
    assert ok is True
    assert "3 expected" in detail

    bad_ok, bad_detail = runner.evaluate_package_audit(
        "wpad-basic-mbedtls - 2024.09-r1\n",
        expected_packages=["wpad-mesh-mbedtls"],
        removed_packages=["wpad-basic-mbedtls"],
    )
    assert bad_ok is False
    assert "Missing: wpad-mesh-mbedtls" in bad_detail
    assert "Unexpectedly present: wpad-basic-mbedtls" in bad_detail

    # Service state evaluation
    svc_json = json.dumps(
        {
            "forge-agent": {"instances": {"instance1": {"running": True}}},
            "dnsmasq": {"instances": {"cfg01411c": {"running": False}}},
        }
    )
    svc_ok, _ = runner.evaluate_service_state(svc_json, agent_present=True, disabled_services=["dnsmasq"])
    assert svc_ok is True

    svc_fail, fail_msg = runner.evaluate_service_state(
        json.dumps({"dnsmasq": {"instances": {"i1": {"running": True}}}}),
        agent_present=True,
        disabled_services=["dnsmasq"],
    )
    assert svc_fail is False
    assert "dnsmasq" in fail_msg


@pytest.mark.asyncio
async def test_qemu_orchestrator_shadow_build_and_ndjson_stream(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'qemu.db').as_posix()}")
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

    def asu_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/build":
            body = json.loads(request.content.decode("utf-8"))
            assert body["target"] == "x86/64"
            assert body["profile"] == "generic"
            assert body["diff_packages"] is False
            assert "kmod-mt7915e" not in body["packages"]
            return httpx.Response(
                200,
                json={
                    "bin_dir": "shadow123",
                    "images": [
                        {
                            "name": "openwrt-25.12.6-x86-64-generic-ext4-combined.img.gz",
                            "type": "combined-ext4",
                            "sha256": hashlib.sha256(b"FAKE-GZIP-DISK-IMAGE").hexdigest(),
                        }
                    ],
                },
            )
        if request.method == "GET" and request.url.path.startswith("/store/shadow123/"):
            return httpx.Response(200, content=b"FAKE-GZIP-DISK-IMAGE")
        return httpx.Response(404)

    def runner_handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST" and request.url.path == "/runs"
        ndjson_lines = [
            json.dumps({"type": "console", "line": "[    0.000000] Linux version 6.6 OpenWrt"}),
            json.dumps({"type": "check", "key": "kernel_boot", "label": "Kernel & Rootfs Boot", "passed": True, "detail": "OK"}),
            json.dumps({"type": "console", "line": "procd: - init complete -"}),
            json.dumps(
                {
                    "type": "completed",
                    "status": "passed",
                    "boot_duration_sec": 11.4,
                    "checks": {
                        "kernel_boot": {"label": "Kernel & Rootfs Boot", "passed": True, "detail": "OK"},
                        "procd_ready": {"label": "procd Init Complete", "passed": True, "detail": "11.4s"},
                        "uci_defaults": {"label": "UCI Defaults Execution", "passed": True, "detail": "OK"},
                        "package_audit": {"label": "Package Manifest Audit", "passed": True, "detail": "OK"},
                        "service_state": {"label": "Role Service State", "passed": True, "detail": "OK"},
                        "loopback_adoption": {"label": "Loopback Adoption Test", "passed": True, "detail": "OK"},
                    },
                }
            ),
        ]
        return httpx.Response(200, content=("\n".join(ndjson_lines) + "\n").encode("utf-8"))

    try:
        with SessionFactory() as db:
            build = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.6",
                role="mesh_node",
                builder_mode="simple",
                engine="asu",
                requested_packages_json=["wpad-mesh-mbedtls", "kmod-mt7915e"],
                resolved_packages_json=["wpad-mesh-mbedtls", "kmod-mt7915e", "-wpad-basic-mbedtls"],
                conflict_report_json={"disabled_services": ["dnsmasq", "firewall"]},
                uci_defaults_script="#!/bin/sh\nexit 0\n",
                status="succeeded",
                artifacts_json=[],
            )
            db.add(build)
            db.commit()
            run = orch.create_run_record(db, build.id, QemuRunCreate())
            assert "kmod-mt7915e" in run.filtered_hw_packages_json
            assert "wpad-mesh-mbedtls" in run.shadow_packages_json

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

        with SessionFactory() as db:
            refreshed = db.get(QemuRun, run.id)
            assert refreshed is not None
            assert refreshed.status == QemuRunStatus.PASSED.value
            assert refreshed.boot_duration_sec == 11.4
            assert refreshed.checks_json["loopback_adoption"]["passed"] is True
            assert refreshed.console_log_path is not None
            assert "procd: - init complete -" in Path(refreshed.console_log_path).read_text(encoding="utf-8")
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_qemu_reuses_existing_x86_64_artifact_without_asu_call(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'reuse.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    orch = QemuOrchestrator(
        builds_dir=tmp_path / "builds",
        qemu_logs_dir=tmp_path / "qemu-logs",
        asu_base_url="https://asu.mock.local",
        qemu_runner_url="http://qemu-runner.mock.local:8001",
    )

    def fail_if_asu_called(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("ASU should not be called when reusable x86/64 artifact exists")

    def runner_handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            content=(json.dumps({"type": "completed", "status": "passed", "boot_duration_sec": 8.0, "checks": {}}) + "\n").encode(),
        )

    try:
        with SessionFactory() as db:
            build = FirmwareBuild(
                target="x86/64",
                profile="generic",
                openwrt_version="25.12.6",
                role="router",
                builder_mode="simple",
                engine="asu",
                requested_packages_json=["luci"],
                resolved_packages_json=["luci"],
                conflict_report_json={},
                status="succeeded",
                artifacts_json=[{"filename": "Router_Generic_OpenWrt-25.12.6-combined-ext4.img.gz"}],
            )
            db.add(build)
            db.commit()

            art_dir = tmp_path / "builds" / build.id
            art_dir.mkdir(parents=True, exist_ok=True)
            (art_dir / "Router_Generic_OpenWrt-25.12.6-combined-ext4.img.gz").write_bytes(b"IMG")

            run = orch.create_run_record(db, build.id, QemuRunCreate())

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(fail_if_asu_called)) as asu_client,
            httpx.AsyncClient(transport=httpx.MockTransport(runner_handler)) as runner_client,
        ):
            await orch.execute_qemu_run(
                run.id,
                SessionFactory,
                asu_http_client=asu_client,
                runner_http_client=runner_client,
            )

        with SessionFactory() as db:
            refreshed = db.get(QemuRun, run.id)
            assert refreshed is not None
            assert refreshed.status == QemuRunStatus.PASSED.value
    finally:
        engine.dispose()


def test_qemu_rest_endpoints(tmp_path: Path, monkeypatch) -> None:
    test_engine = create_db_engine(f"sqlite:///{(tmp_path / 'qapi.db').as_posix()}")
    init_db(test_engine)
    TestSession = sessionmaker(bind=test_engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = TestSession()
        try:
            yield db
        finally:
            db.close()

    async def _noop_exec(*_args, **_kwargs):
        return None

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(QemuOrchestrator, "execute_qemu_run", _noop_exec)
    try:
        with TestSession() as db:
            b = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.6",
                role="router",
                resolved_packages_json=["luci", "kmod-mt7915e"],
                status="succeeded",
            )
            db.add(b)
            db.commit()
            build_id = b.id

        with TestClient(app) as client:
            created = client.post(f"/api/v1/builds/{build_id}/qemu-verify", json={"qemu_arch": "x86_64"})
            assert created.status_code == 201
            run_id = created.json()["id"]
            assert created.json()["qemu_target"] == "x86/64"

            listed = client.get("/api/v1/qemu/runs", params={"build_id": build_id})
            assert listed.status_code == 200
            assert len(listed.json()) == 1

            console = client.get(f"/api/v1/qemu/runs/{run_id}/console")
            assert console.status_code == 200
            assert console.json()["run_id"] == run_id

            stopped = client.post(f"/api/v1/qemu/runs/{run_id}/stop")
            assert stopped.status_code == 200
            assert stopped.json()["status"] == "stopped"

            # Verify DELETE /api/v1/builds/{id} removes DB row, cascaded QEMU run, and disk artifacts
            from app.config import settings

            monkeypatch.setattr(settings, "data_dir", tmp_path)
            b_dir = settings.builds_dir / build_id
            b_dir.mkdir(parents=True, exist_ok=True)
            (b_dir / "dummy.bin").write_bytes(b"BIN")

            deleted = client.delete(f"/api/v1/builds/{build_id}")
            assert deleted.status_code == 204
            assert not b_dir.exists()
            assert client.get(f"/api/v1/builds/{build_id}").status_code == 404
            assert client.delete(f"/api/v1/builds/{build_id}").status_code == 404
    finally:
        app.dependency_overrides.clear()
        test_engine.dispose()


def test_qemu_adoption_check_inherits_build_adoption_enabled(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'adopt_gate.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    orch = QemuOrchestrator(
        builds_dir=tmp_path / "builds",
        qemu_logs_dir=tmp_path / "qemu-logs",
        asu_base_url="https://asu.mock.local",
        qemu_runner_url="http://qemu-runner.mock.local:8001",
    )
    try:
        with SessionFactory() as db:
            standalone = FirmwareBuild(
                target="x86/64",
                profile="generic",
                openwrt_version="25.12.6",
                role="router",
                resolved_packages_json=["luci"],
                conflict_report_json={"adoption_enabled": False},
                status="succeeded",
            )
            adopted = FirmwareBuild(
                target="x86/64",
                profile="generic",
                openwrt_version="25.12.6",
                role="router",
                resolved_packages_json=["luci"],
                conflict_report_json={"adoption_enabled": True},
                status="succeeded",
            )
            db.add_all([standalone, adopted])
            db.commit()

            run_standalone = orch.create_run_record(db, standalone.id, QemuRunCreate())
            run_adopted = orch.create_run_record(db, adopted.id, QemuRunCreate())
            assert run_standalone.checks_json["run_adoption_check"] is False
            assert run_adopted.checks_json["run_adoption_check"] is True
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_qemu_reuses_cached_shadow_image_on_rerun_without_asu_call(tmp_path: Path) -> None:
    engine = create_db_engine(f"sqlite:///{(tmp_path / 'shadow_cache.db').as_posix()}")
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

    asu_calls = 0

    def asu_once_handler(request: httpx.Request) -> httpx.Response:
        nonlocal asu_calls
        if request.method == "POST" and request.url.path == "/api/v1/build":
            asu_calls += 1
            return httpx.Response(
                200,
                json={
                    "bin_dir": "shadowcache",
                    "images": [
                        {
                            "name": "openwrt-25.12.6-x86-64-generic-ext4-combined.img.gz",
                            "type": "combined-ext4",
                            "sha256": hashlib.sha256(b"CACHED-SHADOW-IMG").hexdigest(),
                        }
                    ],
                },
            )
        if request.method == "GET" and request.url.path.startswith("/store/shadowcache/"):
            return httpx.Response(200, content=b"CACHED-SHADOW-IMG")
        return httpx.Response(404)

    def fail_if_asu_called(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("ASU should not be called when cached shadow image already exists")

    def runner_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        assert body["image_path"].endswith("qemu-shadow-x86_64.img.gz")
        return httpx.Response(
            200,
            content=(
                json.dumps(
                    {"type": "completed", "status": "passed", "boot_duration_sec": 7.5, "checks": {}}
                )
                + "\n"
            ).encode(),
        )

    try:
        with SessionFactory() as db:
            build = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.6",
                role="router",
                resolved_packages_json=["luci"],
                conflict_report_json={"adoption_enabled": False},
                status="succeeded",
                artifacts_json=[],
            )
            db.add(build)
            db.commit()
            build_id = build.id
            run1 = orch.create_run_record(db, build_id, QemuRunCreate())

        # First QEMU run builds & caches qemu-shadow-x86_64.img.gz
        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(asu_once_handler)) as asu_client,
            httpx.AsyncClient(transport=httpx.MockTransport(runner_handler)) as runner_client,
        ):
            await orch.execute_qemu_run(
                run1.id,
                SessionFactory,
                asu_http_client=asu_client,
                runner_http_client=runner_client,
            )

        assert asu_calls == 1
        cached_path = tmp_path / "builds" / build_id / "qemu-shadow-x86_64.img.gz"
        assert cached_path.is_file()

        # Second QEMU run on same build reuses cached image without hitting ASU
        with SessionFactory() as db:
            run2 = orch.create_run_record(db, build_id, QemuRunCreate())

        queue = orch.event_hub.subscribe(run2.id)
        try:
            async with (
                httpx.AsyncClient(transport=httpx.MockTransport(fail_if_asu_called)) as asu_client,
                httpx.AsyncClient(transport=httpx.MockTransport(runner_handler)) as runner_client,
            ):
                await orch.execute_qemu_run(
                    run2.id,
                    SessionFactory,
                    asu_http_client=asu_client,
                    runner_http_client=runner_client,
                )

            events = []
            while not queue.empty():
                events.append(queue.get_nowait())
            assert any(
                "Reusing cached x86/64 image" in str(ev.get("line", "")) for ev in events
            )
        finally:
            orch.event_hub.unsubscribe(run2.id, queue)

        with SessionFactory() as db:
            refreshed2 = db.get(QemuRun, run2.id)
            assert refreshed2 is not None
            assert refreshed2.status == QemuRunStatus.PASSED.value
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_preview_manager_decompression_error_and_strict_probes(tmp_path: Path) -> None:
    import asyncio
    import gzip
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

    runner = _load_runner_module()
    corrupt_gz = tmp_path / "corrupt.img.gz"
    corrupt_gz.write_bytes(gzip.compress(b"openwrt-fake-disk-image-bytes")[:-8])

    pm = runner.PreviewManager()
    await pm.start(
        runner.PreviewStartRequest(
            build_id="build-bad",
            image_path=str(corrupt_gz),
            qemu_arch="x86_64",
            preview_port=18085,
            timeout_sec=30,
        )
    )
    assert pm.task is not None
    await asyncio.wait_for(pm.task, timeout=5.0)
    snap = pm.snapshot()
    assert snap["running"] is False
    assert snap["status"] == "error"
    assert snap["error"] is not None and "decompression" in snap["error"].lower()

    # Strict inconclusive checks on empty / garbage outputs
    ok_pkg, msg_pkg = runner.evaluate_package_audit("", ["luci"], [])
    assert ok_pkg is False and "inconclusive" in msg_pkg.lower()
    ok_svc, msg_svc = runner.evaluate_service_state("no json here", True, ["dnsmasq"])
    assert ok_svc is False and "inconclusive" in msg_svc.lower()

    # Local HTTP server testing _probe_http_ready status and content discrimination
    mode = {"code": 404, "body": "Not Found"}

    class _Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(mode["code"])
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(mode["body"].encode("utf-8"))

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        for code, body, expected in [
            (404, "Not Found", False),
            (500, "Server Error", False),
            (200, "<html>plain nginx page</html>", False),
            (302, "", True),
            (401, "Unauthorized", True),
            (200, "<html><title>OpenWrt - LuCI</title></html>", True),
        ]:
            mode["code"] = code
            mode["body"] = body
            ok, _detail = runner._probe_http_ready(port)
            assert ok is expected, f"Expected {expected} for status={code}, body={body!r}"
    finally:
        server.shutdown()
        server.server_close()


def test_qemu_runner_stream_emits_failed_on_corrupt_gzip(tmp_path: Path) -> None:
    import gzip

    runner = _load_runner_module()
    corrupt_gz = tmp_path / "corrupt-run.img.gz"
    corrupt_gz.write_bytes(gzip.compress(b"openwrt-fake-disk-image-bytes")[:-8])

    with TestClient(runner.app) as client:
        resp = client.post(
            "/runs",
            json={
                "run_id": "corrupt-run-1",
                "image_path": str(corrupt_gz),
                "qemu_arch": "x86_64",
                "openwrt_version": "25.12.6",
            },
        )
        assert resp.status_code == 200
        events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
        assert events[-1]["type"] == "completed"
        assert events[-1]["status"] == "failed"
        assert "decompression" in str(events[-1]["checks"].get("error", "")).lower()


@pytest.mark.asyncio
async def test_preview_request_id_stop_and_supersede_races(tmp_path: Path) -> None:
    import asyncio

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'preview_race.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    orch = QemuOrchestrator(
        builds_dir=tmp_path / "builds",
        qemu_logs_dir=tmp_path / "qemu-logs",
        asu_base_url="https://asu.mock.local",
        qemu_runner_url="http://qemu-runner.mock.local:8001",
        poll_interval_sec=0.01,
    )

    try:
        with SessionFactory() as db:
            b1 = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.6",
                role="router",
                resolved_packages_json=["luci"],
                status="succeeded",
            )
            db.add(b1)
            db.commit()
            b1_id = b1.id

        # 1. Stop during shadow download prevents calling /preview/start
        preview_state = {
            "active": True,
            "status": "preparing",
            "build_id": b1_id,
            "qemu_arch": "x86_64",
            "request_id": "req-1",
            "error": None,
        }
        download_started = asyncio.Event()
        allow_download = asyncio.Event()

        async def slow_asu_handler(request: httpx.Request) -> httpx.Response:
            if request.method == "POST":
                download_started.set()
                await allow_download.wait()
                return httpx.Response(
                    200,
                    json={
                        "bin_dir": "b",
                        "images": [
                            {
                                "name": "openwrt-25.12.6-x86-64-generic-ext4-combined.img.gz",
                                "sha256": hashlib.sha256(b"IMG").hexdigest(),
                            }
                        ],
                    },
                )
            return httpx.Response(200, content=b"IMG")

        runner_starts = 0
        runner_stops = 0

        def runner_handler(request: httpx.Request) -> httpx.Response:
            nonlocal runner_starts, runner_stops
            if request.url.path == "/preview/start":
                runner_starts += 1
            elif request.url.path == "/preview/stop":
                runner_stops += 1
            return httpx.Response(200, json={"running": True})

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(slow_asu_handler)) as asu_client,
            httpx.AsyncClient(transport=httpx.MockTransport(runner_handler)) as runner_client,
        ):
            task = asyncio.create_task(
                orch.prepare_and_start_preview(
                    b1_id,
                    "x86_64",
                    SessionFactory,
                    preview_state,
                    asu_http_client=asu_client,
                    runner_http_client=runner_client,
                    request_id="req-1",
                )
            )
            await download_started.wait()
            # Stop clears request_id while download is running
            preview_state.update({"active": False, "status": "stopped", "request_id": None})
            allow_download.set()
            await task
        assert runner_starts == 0
        assert preview_state["status"] == "stopped"

        # 2. Stop arriving right while /preview/start is in flight triggers /preview/stop
        cached_dir = tmp_path / "builds" / b1_id
        cached_dir.mkdir(parents=True, exist_ok=True)
        (cached_dir / "qemu-shadow-x86_64.img.gz").write_bytes(b"IMG")
        preview_state.update({"active": True, "status": "preparing", "request_id": "req-2"})

        def supersede_during_start(request: httpx.Request) -> httpx.Response:
            nonlocal runner_starts, runner_stops
            if request.url.path == "/preview/start":
                runner_starts += 1
                preview_state.update({"active": True, "status": "preparing", "request_id": "req-3"})
            elif request.url.path == "/preview/stop":
                runner_stops += 1
            return httpx.Response(200, json={"running": True})

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(slow_asu_handler)) as asu_client,
            httpx.AsyncClient(transport=httpx.MockTransport(supersede_during_start)) as runner_client,
        ):
            await orch.prepare_and_start_preview(
                b1_id,
                "x86_64",
                SessionFactory,
                preview_state,
                asu_http_client=asu_client,
                runner_http_client=runner_client,
                request_id="req-2",
            )
        assert runner_stops == 1
        assert preview_state["request_id"] == "req-3"
        assert preview_state["status"] == "preparing"
    finally:
        engine.dispose()


@pytest.mark.asyncio
async def test_qemu_reuses_shared_shadow_cache_across_builds(tmp_path: Path) -> None:
    import hashlib

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'shared-cache.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    orch = QemuOrchestrator(
        builds_dir=tmp_path / "builds",
        qemu_logs_dir=tmp_path / "qemu-logs",
        asu_base_url="https://asu.mock.local",
        qemu_runner_url="http://qemu-runner.mock.local:8001",
    )

    img_bytes = b"SHADOW-DISK-BYTES"
    img_sha = hashlib.sha256(img_bytes).hexdigest()
    asu_calls = 0

    def asu_handler(request: httpx.Request) -> httpx.Response:
        nonlocal asu_calls
        if request.url.path == "/api/v1/build":
            asu_calls += 1
            return httpx.Response(
                200,
                json={
                    "request_hash": "hash1",
                    "bin_dir": "targets/x86/64",
                    "images": [
                        {
                            "name": "openwrt-25.12.7-x86-64-generic-ext4-combined.img.gz",
                            "sha256": img_sha,
                        }
                    ],
                },
            )
        if request.url.path.startswith("/store/"):
            return httpx.Response(200, content=img_bytes)
        raise AssertionError(f"Unexpected ASU call: {request.url}")

    runner_image_paths: list[str] = []

    def runner_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        runner_image_paths.append(body["image_path"])
        return httpx.Response(
            200,
            content=(json.dumps({"type": "completed", "status": "passed", "boot_duration_sec": 7.5, "checks": {}}) + "\n").encode(),
        )

    try:
        with SessionFactory() as db:
            b1 = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.7",
                role="router",
                builder_mode="simple",
                engine="asu",
                requested_packages_json=["luci"],
                resolved_packages_json=["luci"],
                conflict_report_json={},
                status="succeeded",
                artifacts_json=[{"filename": "router1-sysupgrade.bin"}],
            )
            b2 = FirmwareBuild(
                target="mediatek/filogic",
                profile="cudy_wr3000s-v1",
                openwrt_version="25.12.7",
                role="router",
                builder_mode="simple",
                engine="asu",
                requested_packages_json=["luci"],
                resolved_packages_json=["luci"],
                conflict_report_json={},
                status="succeeded",
                artifacts_json=[{"filename": "router2-sysupgrade.bin"}],
            )
            db.add_all([b1, b2])
            db.commit()
            r1_id = orch.create_run_record(db, b1.id, QemuRunCreate()).id
            r2_id = orch.create_run_record(db, b2.id, QemuRunCreate()).id

        async with (
            httpx.AsyncClient(transport=httpx.MockTransport(asu_handler)) as asu_client,
            httpx.AsyncClient(transport=httpx.MockTransport(runner_handler)) as runner_client,
        ):
            await orch.execute_qemu_run(
                r1_id, SessionFactory, asu_http_client=asu_client, runner_http_client=runner_client
            )
            await orch.execute_qemu_run(
                r2_id, SessionFactory, asu_http_client=asu_client, runner_http_client=runner_client
            )

        assert asu_calls == 1
        assert len(runner_image_paths) == 2
        assert "qemu-shadow" in runner_image_paths[1]
        assert str(orch.shadow_cache_dir) in runner_image_paths[1]
    finally:
        engine.dispose()


