from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import re
import socket
import struct
import sys
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.config import settings
from app.db.models import FirmwareBuild, HilBench, HilRun
from app.db.session import create_db_engine, get_db, init_db
from app.main import app
from app.routers import hil as hil_router
from app.schemas.enums import BuildEngine, HilBootMode, HilRunStatus
from app.schemas.hil import HilRunCreate
from app.services.hil_orchestrator import (
    HilEventHub,
    HilOrchestrator,
    is_dangerous_uart_command,
    register_run_image_token,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
HIL_BRIDGE_DIR = REPO_ROOT / "hil-bridge"
MCP_SERVER_PATH = REPO_ROOT / "mcp-server" / "server.py"


def _load_hil_modules():
    if str(HIL_BRIDGE_DIR) not in sys.path:
        sys.path.insert(0, str(HIL_BRIDGE_DIR))
    tftp_spec = importlib.util.spec_from_file_location("tftp_server", HIL_BRIDGE_DIR / "tftp_server.py")
    assert tftp_spec is not None and tftp_spec.loader is not None
    tftp_mod = importlib.util.module_from_spec(tftp_spec)
    sys.modules["tftp_server"] = tftp_mod
    tftp_spec.loader.exec_module(tftp_mod)

    bridge_spec = importlib.util.spec_from_file_location("hil_bridge_mod", HIL_BRIDGE_DIR / "bridge.py")
    assert bridge_spec is not None and bridge_spec.loader is not None
    bridge_mod = importlib.util.module_from_spec(bridge_spec)
    sys.modules["hil_bridge_mod"] = bridge_mod
    bridge_spec.loader.exec_module(bridge_mod)
    return tftp_mod, bridge_mod


def _load_mcp_module():
    import types

    if "mcp.server.fastmcp" not in sys.modules:
        mcp_pkg = types.ModuleType("mcp")
        mcp_server_pkg = types.ModuleType("mcp.server")
        fastmcp_mod = types.ModuleType("mcp.server.fastmcp")

        class _StubFastMCP:
            def __init__(self, *args: Any, **kwargs: Any) -> None:
                pass

            def tool(self, *args: Any, **kwargs: Any):
                return lambda fn: fn

            def resource(self, *args: Any, **kwargs: Any):
                return lambda fn: fn

            def run(self, *args: Any, **kwargs: Any) -> None:
                pass

        fastmcp_mod.FastMCP = _StubFastMCP  # type: ignore[attr-defined]
        sys.modules["mcp"] = mcp_pkg
        sys.modules["mcp.server"] = mcp_server_pkg
        sys.modules["mcp.server.fastmcp"] = fastmcp_mod

    spec = importlib.util.spec_from_file_location("mcp_server_hil_test_mod", MCP_SERVER_PATH)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


class FakeCudySerialTransport:
    """In-memory serial simulator for an OEM Cudy WR3000S v1 (MT7981 + ESMT F50L1G41LC)."""

    def __init__(self) -> None:
        self._rx = bytearray(
            b"U-Boot 2022.07-rc3 (MediaTek MT7981)\r\n"
            b"SPI-NAND Flash: ESMT F50L1G41LC (128 MiB)\r\n"
            b"*** U-Boot Boot Menu ***\r\n"
            b"    1. Startup system (Default)\r\n"
            b"    2. Upgrade firmware\r\n"
            b"    0. U-Boot console\r\n"
            b"Please choose the operation:\r\n"
        )
        self.written: list[str] = []
        self.closed = False

    def read_available(self, max_bytes: int = 4096) -> bytes:
        if not self._rx:
            return b""
        chunk = bytes(self._rx[:max_bytes])
        del self._rx[:max_bytes]
        return chunk

    def write(self, data: bytes) -> int:
        text = data.decode("utf-8", errors="replace")
        self.written.append(text)

        if text.strip() == "0":
            self._rx.extend(b"\r\nMT7981> ")
        elif text.startswith(("setenv ", "tftpboot ")):
            self._rx.extend(b"Bytes transferred = 9437184 (900000 hex)\r\nMT7981> ")
        elif text.startswith("bootm "):
            self._rx.extend(
                b"## Booting kernel from Legacy Image at 46000000 ...\r\n"
                b"[    0.812345] spi-nand spi0.0: ESMT F50L1G41LC SPI NAND was found.\r\n"
                b"[    6.100000] procd: - init complete -\r\n"
                b"Please press Enter to activate this console.\r\n"
                b"root@OpenWrt:/# "
            )
        elif "__FORGE_HIL_" in text:
            m = re.search(r"START_([A-Z0-9_]+)__", text)
            tag = m.group(1) if m else "UNKNOWN"
            if tag == "MTD":
                body = (
                    "dev:    size   erasesize  name\n"
                    'mtd0: 00100000 00020000 "bl2"\n'
                    'mtd1: 00080000 00020000 "u-boot-env"\n'
                    'mtd2: 00200000 00020000 "factory"\n'
                    'mtd3: 00200000 00020000 "fip"\n'
                    'mtd4: 00400000 00020000 "bdinfo"\n'
                    'mtd5: 07600000 00020000 "ubi"\n'
                    "spi-nand spi0.0: ESMT F50L1G41LC SPI NAND was found."
                )
            elif tag == "UCI":
                body = "CONSUMED"
            elif tag == "PKG":
                body = (
                    "luci-25.12.6-r1 aarch64_cortex-a53\n"
                    "curl-8.12.0-r1 aarch64_cortex-a53\n"
                    "wpad-mesh-mbedtls-2025.12-r1 aarch64_cortex-a53\n"
                )
            elif tag == "SVC":
                body = "dnsmasq:disabled\nodhcpd:disabled\n"
            elif tag == "WIFI":
                body = "phy0\nphy1\nInterface phy0-ap0\nInterface phy1-ap0"
            elif tag == "NET":
                body = (
                    "eth0 UP\n"
                    "lan1@eth0 UP\n"
                    "br-lan UP 192.168.1.1/24\n"
                )
            elif tag == "LUCI":
                body = "HTTP/1.1 200 OK\n<html><title>OpenWrt - LuCI</title></html>"
            elif tag == "ADOPT":
                body = '{"status":"test_verified"}'
            else:
                body = 'mtd0: 00100000 00020000 "bl2"'
            self._rx.extend(
                f"__FORGE_HIL_START_{tag}__\r\n{body}\r\n__FORGE_HIL_END_{tag}__\r\nroot@OpenWrt:/# ".encode()
            )
        return len(data)

    def close(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_embedded_tftp_server_read_only_and_blksize(tmp_path: Path) -> None:
    tftp_mod, _ = _load_hil_modules()
    payload = (b"CUDY-WR3000S-INITRAMFS-" * 200) + b"TAIL"  # ~4604 bytes (>3 blocks @ 1468)
    img = tmp_path / "cudy-initramfs.bin"
    img.write_bytes(payload)

    events: list[str] = []
    srv = tftp_mod.EmbeddedTftpServer(
        "127.0.0.1",
        {"cudy-initramfs.bin": img},
        port=0,
        on_event=events.append,
    )
    await srv.start()
    port = srv.bound_port
    assert port > 0

    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.settimeout(2.0)
    try:
        # 1. WRQ must be rejected with ERR_ACCESS_VIOLATION (2)
        wrq = struct.pack("!H", tftp_mod.OP_WRQ) + b"evil.bin\x00octet\x00"
        sock.sendto(wrq, ("127.0.0.1", port))
        await asyncio.sleep(0.05)
        resp, _ = sock.recvfrom(2048)
        op, code = struct.unpack("!HH", resp[:4])
        assert op == tftp_mod.OP_ERROR
        assert code == tftp_mod.ERR_ACCESS_VIOLATION

        # 2. Unknown filename must be rejected with ERR_FILE_NOT_FOUND (1)
        bad_rrq = struct.pack("!H", tftp_mod.OP_RRQ) + b"missing.bin\x00octet\x00"
        sock.sendto(bad_rrq, ("127.0.0.1", port))
        await asyncio.sleep(0.05)
        resp, _ = sock.recvfrom(2048)
        op, code = struct.unpack("!HH", resp[:4])
        assert op == tftp_mod.OP_ERROR
        assert code == tftp_mod.ERR_FILE_NOT_FOUND

        # 3. Valid RRQ with RFC 2347/2348 blksize=1468 & tsize=0
        rrq = (
            struct.pack("!H", tftp_mod.OP_RRQ)
            + b"cudy-initramfs.bin\x00octet\x00blksize\x001468\x00tsize\x000\x00"
        )
        sock.sendto(rrq, ("127.0.0.1", port))
        await asyncio.sleep(0.05)
        oack, _ = sock.recvfrom(2048)
        assert struct.unpack("!H", oack[:2])[0] == tftp_mod.OP_OACK
        assert b"blksize\x001468\x00" in oack
        assert f"tsize\x00{len(payload)}\x00".encode() in oack

        # ACK 0 to begin DATA stream
        sock.sendto(struct.pack("!HH", tftp_mod.OP_ACK, 0), ("127.0.0.1", port))
        received = bytearray()
        expected_block = 1
        while True:
            await asyncio.sleep(0.02)
            pkt, _ = sock.recvfrom(2048)
            op, blk = struct.unpack("!HH", pkt[:4])
            assert op == tftp_mod.OP_DATA
            assert blk == expected_block
            chunk = pkt[4:]
            received.extend(chunk)
            sock.sendto(struct.pack("!HH", tftp_mod.OP_ACK, blk), ("127.0.0.1", port))
            expected_block += 1
            if len(chunk) < 1468:
                break

        await asyncio.sleep(0.05)
        assert bytes(received) == payload
        assert srv.protocol is not None
        assert "cudy-initramfs.bin" in srv.protocol.stats.completed_files
    finally:
        sock.close()
        srv.close()


def test_uart_guardrails_allow_readonly_and_block_destructive() -> None:
    _, bridge_mod = _load_hil_modules()

    safe_cmds = [
        "cat /proc/mtd",
        "dmesg | grep -iE 'spi-nand|nand|flash'",
        "iw dev",
        "ip -br link",
        "uci show network",
        "logread | tail -n 20",
    ]
    for cmd in safe_cmds:
        assert is_dangerous_uart_command(cmd) is None, f"Backend falsely blocked safe command: {cmd}"
        assert bridge_mod.is_dangerous_uart_command(cmd) is None, f"Bridge falsely blocked: {cmd}"

    dangerous_cmds = [
        "mtd write /tmp/fw.bin firmware",
        "mtd -r write /tmp/fw.bin firmware",
        "/sbin/mtd erase rootfs_data",
        "cat /proc/mtd; mtd erase firmware",
        "ubiformat /dev/mtd5",
        "sysupgrade -n /tmp/openwrt.bin",
        "firstboot -y",
        "jffs2reset -y",
        "flashcp /tmp/x /dev/mtd0",
        "nand erase 0x0 0x100000",
        "sf write 0x46000000 0x0 0x10000",
        "saveenv",
        "fw_setenv bootcmd foo",
        "dd if=/tmp/x of=/dev/mtdblock3",
        "echo 1 > /dev/mtd0",
        "rm -rf /",
        "cat /proc/mtd\nreboot",
    ]
    for cmd in dangerous_cmds:
        assert is_dangerous_uart_command(cmd) is not None, f"Backend missed dangerous command: {cmd}"
        assert bridge_mod.is_dangerous_uart_command(cmd) is not None, f"Bridge missed: {cmd}"

    assert bridge_mod.detect_flash_chip("spi-nand spi0.0: ESMT F50L1G41LC SPI NAND") == "F50L1G41LC"
    assert bridge_mod.detect_flash_chip("SPI-NAND Flash: W25N01GV (128 MiB)") == "W25N01GV"

    # BusyBox colored ls output for /sys/class/ieee80211 & standard ip link/addr output
    wifi_ok, wifi_detail = bridge_mod.evaluate_wifi_radios("\x1b[1;36mphy0\x1b[m\n\x1b[1;36mphy1\x1b[m\n")
    assert wifi_ok is True
    assert "phy0,phy1" in wifi_detail

    net_ok, _ = bridge_mod.evaluate_dsa_network(
        "2: eth0: <BROADCAST,MULTICAST,UP> mtu 1500\n"
        "8: br-lan: <BROADCAST,MULTICAST,UP> mtu 1500\n"
        "    inet 192.168.1.1/24 brd 192.168.1.255 scope global br-lan\n"
    )
    assert net_ok is True


def test_hil_bridge_full_ram_only_run_and_guardrails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bridge_mod = _load_hil_modules()
    fake_serial = FakeCudySerialTransport()
    monkeypatch.setattr(bridge_mod, "_serial_factory", lambda port, baud: fake_serial)
    monkeypatch.delenv("HIL_BRIDGE_TOKEN", raising=False)

    img_bytes = b"OPENWRT-CUDY-WR3000S-V1-INITRAMFS" * 16
    img_path = tmp_path / "openwrt-cudy_wr3000s-v1-initramfs.bin"
    img_path.write_bytes(img_bytes)
    img_sha = hashlib.sha256(img_bytes).hexdigest()

    client = TestClient(bridge_mod.app)

    # 1. Health endpoint works
    health = client.get("/health")
    assert health.status_code == 200
    assert health.json()["service"] == "openwrt-forge-hil-bridge"

    # 2. Flash write boot_mode must be blocked with 400
    blocked_run = client.post(
        "/runs",
        json={
            "run_id": "run-blocked",
            "boot_mode": "sysupgrade_flash",
            "serial_port": "/dev/ttyUSB0",
            "image_path": str(img_path),
        },
    )
    assert blocked_run.status_code == 400

    # 3. Guarded UART command endpoint blocks mtd write and allows cat /proc/mtd
    blocked_cmd = client.post(
        "/uart/command",
        json={"serial_port": "/dev/ttyUSB0", "command": "mtd write /tmp/x firmware"},
    )
    assert blocked_cmd.status_code == 400

    safe_cmd = client.post(
        "/uart/command",
        json={"serial_port": "/dev/ttyUSB0", "command": "cat /proc/mtd", "timeout_sec": 5},
    )
    assert safe_cmd.status_code == 200
    assert safe_cmd.json()["ok"] is True
    assert "mtd0" in safe_cmd.json()["output"]

    # 4. Full RAM-only 9-point HIL verification streaming NDJSON
    fake_serial_run = FakeCudySerialTransport()
    monkeypatch.setattr(bridge_mod, "_serial_factory", lambda port, baud: fake_serial_run)
    resp = client.post(
        "/runs",
        json={
            "run_id": "run-cudy-01",
            "boot_mode": "initramfs_ram_only",
            "serial_port": "/dev/ttyUSB0",
            "baud_rate": 115200,
            "tftp_bind_ip": "127.0.0.1",
            "tftp_port": 0,
            "dut_ip": "192.168.1.1",
            "uboot_load_addr": "0x46000000",
            "image_filename": img_path.name,
            "image_path": str(img_path),
            "image_sha256": img_sha,
            "openwrt_version": "25.12.6",
            "expected_packages": ["luci", "curl", "wpad-mesh-mbedtls"],
            "removed_packages": ["wpad-basic-mbedtls"],
            "disabled_services": ["dnsmasq", "odhcpd"],
            "run_wifi_checks": True,
            "run_adoption_check": True,
            "controller_url": "http://192.168.1.88:8000",
            "adoption_test_token": "tok_test_123",
            "power_control_type": "manual",
            "power_cycle_timeout_sec": 10,
            "boot_timeout_sec": 20,
        },
    )
    assert resp.status_code == 200
    events = [json.loads(line) for line in resp.text.splitlines() if line.strip()]
    completed = [e for e in events if e.get("type") == "completed"]
    assert len(completed) == 1
    final = completed[0]
    assert final["status"] == "passed"
    assert final["detected_flash_chip"] == "F50L1G41LC"
    assert len(final["checks"]) == 9
    assert all(c["passed"] for c in final["checks"].values())
    assert "F50L1G41LC" in final["checks"]["flash_nand_mtd"]["detail"]

    # Confirm RAM-only U-Boot commands were used and zero flash writes occurred
    joined_tx = "\n".join(fake_serial_run.written)
    assert "tftpboot 0x46000000" in joined_tx
    assert "bootm 0x46000000" in joined_tx
    assert "nand write" not in joined_tx
    assert "saveenv" not in joined_tx
    assert fake_serial_run.closed is True

    # 5. Optional HIL_BRIDGE_TOKEN enforcement
    monkeypatch.setenv("HIL_BRIDGE_TOKEN", "secret-bench-token")
    assert client.get("/ports").status_code == 401
    assert client.get("/ports", headers={"X-Hil-Bridge-Token": "secret-bench-token"}).status_code == 200


@pytest.mark.asyncio
async def test_hil_orchestrator_end_to_end_with_asu_and_bridge_mocks(tmp_path: Path) -> None:
    db_path = tmp_path / "hil_test.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    initramfs_bytes = b"MOCK-INITRAMFS-CUDY-WR3000S-V1" * 32
    initramfs_sha = hashlib.sha256(initramfs_bytes).hexdigest()

    with session_factory() as db:
        build = FirmwareBuild(
            openwrt_version="25.12.6",
            target="mediatek/filogic",
            profile="cudy_wr3000s-v1",
            role="dumb_ap",
            engine=BuildEngine.ASU.value,
            status="succeeded",
            resolved_packages_json=["luci", "curl", "wpad-mesh-mbedtls", "-wpad-basic-mbedtls"],
            conflict_report_json={
                "adding": ["luci", "curl", "wpad-mesh-mbedtls"],
                "keeping": [],
                "explicitly_removed": ["wpad-basic-mbedtls"],
                "disabled_services": ["dnsmasq", "odhcpd"],
                "adoption_enabled": False,
            },
            uci_defaults_script=(
                "#!/bin/sh\n"
                "uci set wireless.default_radio0.key='SuperSecretWifiPass123'\n"
                "uci set forge.agent.token='secret_enroll_tok'\n"
                "uci commit\n"
            ),
        )
        bench = HilBench(
            name="Cudy WR3000S v1 Lab",
            hardware_target="mediatek/filogic",
            hardware_profile="cudy_wr3000s-v1",
            board_model="Cudy WR3000S v1",
            serial_port="/dev/ttyUSB0",
            baud_rate=115200,
            tftp_bind_ip="192.168.1.88",
            uboot_load_addr="0x46000000",
            power_control_type="manual",
            power_control_config_json={"dut_ip": "192.168.1.1"},
            status="idle",
        )
        db.add(build)
        db.add(bench)
        db.commit()
        build_id = build.id
        bench_id = bench.id

    captured_asu_payload: dict[str, Any] = {}
    captured_bridge_payload: dict[str, Any] = {}

    def asu_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/api/v1/build":
            captured_asu_payload.update(json.loads(request.content.decode()))
            return httpx.Response(
                200,
                json={
                    "bin_dir": "targets/mediatek/filogic",
                    "images": [
                        {
                            "name": "openwrt-25.12.6-mediatek-filogic-cudy_wr3000s-v1-initramfs-kernel.bin",
                            "type": "initramfs",
                            "sha256": initramfs_sha,
                        }
                    ],
                },
            )
        if request.method == "GET" and "/store/" in request.url.path:
            return httpx.Response(200, content=initramfs_bytes)
        return httpx.Response(404)

    def bridge_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/runs":
            captured_bridge_payload.update(json.loads(request.content.decode()))
            ndjson_lines = [
                json.dumps({"type": "status", "status": "tftp_loading"}),
                json.dumps({"type": "uart", "line": "SPI-NAND Flash: ESMT F50L1G41LC"}),
                json.dumps({"type": "flash_chip", "detected_flash_chip": "F50L1G41LC"}),
                json.dumps(
                    {
                        "type": "check",
                        "key": "uboot_tftp_boot",
                        "check": {"label": "1. U-Boot Interrupt & TFTP RAM Boot", "passed": True, "detail": "Booted in 14.2s"},
                    }
                ),
                json.dumps(
                    {
                        "type": "completed",
                        "status": "passed",
                        "boot_duration_sec": 14.2,
                        "detected_flash_chip": "F50L1G41LC",
                        "checks": {
                            "uboot_tftp_boot": {"label": "1. U-Boot Interrupt & TFTP RAM Boot", "passed": True, "detail": "OK"},
                            "flash_nand_mtd": {"label": "2. SPI-NAND & MTD Read-Only Check", "passed": True, "detail": "F50L1G41LC"},
                        },
                    }
                ),
            ]
            return httpx.Response(
                200,
                headers={"content-type": "application/x-ndjson"},
                content=("\n".join(ndjson_lines) + "\n").encode(),
            )
        return httpx.Response(404)

    orchestrator = HilOrchestrator(
        builds_dir=tmp_path / "builds",
        hil_logs_dir=tmp_path / "hil-logs",
        asu_base_url="http://asu.local",
        hil_bridge_url="http://bridge.local:8003",
        hil_bridge_token="bridge-tok",
        image_callback_url="http://host.docker.internal:8000",
        event_hub=HilEventHub(),
        poll_interval_sec=0.01,
    )

    with session_factory() as db:
        run = orchestrator.create_run_record(
            db,
            build_id,
            HilRunCreate(bench_id=bench_id, boot_mode=HilBootMode.INITRAMFS_RAM_ONLY),
        )
        run_id = run.id

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(asu_handler)) as asu_client,
        httpx.AsyncClient(transport=httpx.MockTransport(bridge_handler)) as bridge_client,
    ):
        await orchestrator.execute_hil_run(
            run_id,
            session_factory,
            asu_http_client=asu_client,
            bridge_http_client=bridge_client,
        )

    # Confirm UCI secrets were scrubbed before sending to ASU
    assert "SuperSecretWifiPass123" not in captured_asu_payload.get("defaults", "")
    assert captured_bridge_payload["boot_mode"] == "initramfs_ram_only"
    assert captured_bridge_payload["image_sha256"] == initramfs_sha
    assert f"/api/v1/hil/runs/{run_id}/image?token=" in captured_bridge_payload["image_download_url"]

    with session_factory() as db:
        updated_run = db.get(HilRun, run_id)
        updated_bench = db.get(HilBench, bench_id)
        assert updated_run is not None and updated_bench is not None
        assert updated_run.status == HilRunStatus.PASSED.value
        assert updated_run.boot_duration_sec == 14.2
        assert updated_run.checks_json["flash_nand_mtd"]["passed"] is True
        assert updated_bench.detected_flash_chip == "F50L1G41LC"
        assert updated_bench.status == "idle"
        assert updated_run.uart_log_path is not None
        log_text = Path(updated_run.uart_log_path).read_text(encoding="utf-8")
        assert "F50L1G41LC" in log_text


def test_hil_rest_api_crud_guardrails_image_token_and_auth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "hil_api.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(settings, "require_operator_auth", False)
    monkeypatch.setattr(settings, "data_dir", tmp_path)

    try:
        with TestClient(app) as client:
            # 1. Create HIL bench
            create_resp = client.post(
                "/api/v1/hil/benches",
                json={
                    "name": "Cudy WR3000S v1 Bench",
                    "hardware_target": "mediatek/filogic",
                    "hardware_profile": "cudy_wr3000s-v1",
                    "board_model": "Cudy WR3000S v1",
                    "serial_port": "COM4",
                    "baud_rate": 115200,
                    "tftp_bind_ip": "192.168.1.88",
                    "uboot_load_addr": "0x46000000",
                    "power_control_type": "manual",
                },
            )
            assert create_resp.status_code == 201
            bench = create_resp.json()
            bench_id = bench["id"]
            assert bench["serial_port"] == "COM4"

            # Duplicate bench name -> 409
            dup_resp = client.post(
                "/api/v1/hil/benches",
                json={
                    "name": "Cudy WR3000S v1 Bench",
                    "hardware_target": "mediatek/filogic",
                    "hardware_profile": "cudy_wr3000s-v1",
                    "board_model": "Cudy WR3000S v1",
                    "serial_port": "COM5",
                },
            )
            assert dup_resp.status_code == 409

            # Patch bench
            patch_resp = client.patch(
                f"/api/v1/hil/benches/{bench_id}",
                json={"serial_port": "/dev/ttyUSB0"},
            )
            assert patch_resp.status_code == 200
            assert patch_resp.json()["serial_port"] == "/dev/ttyUSB0"

            # List benches
            listed = client.get("/api/v1/hil/benches")
            assert listed.status_code == 200
            assert len(listed.json()) == 1

            # 2. Seed an uncached local_imagebuilder build and confirm 501 + 400 checks
            with TestingSessionLocal() as db:
                local_build = FirmwareBuild(
                    openwrt_version="25.12.6",
                    target="mediatek/filogic",
                    profile="cudy_wr3000s-v1",
                    role="dumb_ap",
                    engine=BuildEngine.LOCAL_IMAGEBUILDER.value,
                    status="succeeded",
                    resolved_packages_json=["luci"],
                )
                db.add(local_build)
                db.commit()
                local_build_id = local_build.id

            # sysupgrade_flash blocked with 400
            flash_resp = client.post(
                f"/api/v1/builds/{local_build_id}/hil-verify",
                json={"bench_id": bench_id, "boot_mode": "sysupgrade_flash"},
            )
            assert flash_resp.status_code == 400

            # uncached local_imagebuilder blocked with 501
            ib_resp = client.post(
                f"/api/v1/builds/{local_build_id}/hil-verify",
                json={"bench_id": bench_id, "boot_mode": "initramfs_ram_only"},
            )
            assert ib_resp.status_code == 501

            # 3. Guarded UART diagnostic command endpoint
            blocked_uart = client.post(
                f"/api/v1/hil/benches/{bench_id}/uart-command",
                json={"command": "mtd write /tmp/bad.bin firmware"},
            )
            assert blocked_uart.status_code == 200
            assert blocked_uart.json()["blocked"] is True
            assert blocked_uart.json()["ok"] is False

            # Safe command delegates to orchestrator.send_uart_command
            class _StubOrch(HilOrchestrator):
                async def send_uart_command(
                    self, bench_obj: HilBench, command: str, timeout_sec: int = 15
                ) -> dict[str, Any]:
                    return {
                        "ok": True,
                        "blocked": False,
                        "bench_id": bench_obj.id,
                        "serial_port": bench_obj.serial_port,
                        "command": command,
                        "output": 'mtd0: 00100000 00020000 "bl2"',
                    }

            monkeypatch.setattr(
                hil_router,
                "get_hil_orchestrator",
                lambda: _StubOrch(
                    builds_dir=tmp_path / "builds",
                    hil_logs_dir=tmp_path / "hil-logs",
                    asu_base_url="http://asu.local",
                    hil_bridge_url="http://bridge.local:8003",
                ),
            )
            ok_uart = client.post(
                f"/api/v1/hil/benches/{bench_id}/uart-command",
                json={"command": "cat /proc/mtd"},
            )
            assert ok_uart.status_code == 200
            assert ok_uart.json()["ok"] is True
            assert ok_uart.json()["blocked"] is False
            assert "mtd0" in ok_uart.json()["output"]

            # 4. Scoped run-image token download endpoint
            img_file = tmp_path / "staged-initramfs.bin"
            img_data = b"SCOPED-INITRAMFS-PAYLOAD"
            img_file.write_bytes(img_data)
            sha = hashlib.sha256(img_data).hexdigest()
            tok = register_run_image_token("run-token-test", img_file, sha)

            assert client.get("/api/v1/hil/runs/run-token-test/image").status_code == 401
            assert client.get("/api/v1/hil/runs/run-token-test/image?token=wrong").status_code == 404
            dl = client.get(f"/api/v1/hil/runs/run-token-test/image?token={tok}")
            assert dl.status_code == 200
            assert dl.content == img_data
            assert dl.headers["x-image-sha256"] == sha

            # 5. Operator auth enforcement
            monkeypatch.setattr(settings, "require_operator_auth", True)
            monkeypatch.setattr(settings, "operator_api_key", "op-secret-hil-key")
            assert client.get("/api/v1/hil/benches").status_code == 401
            assert (
                client.get(
                    "/api/v1/hil/benches",
                    headers={"X-Forge-API-Key": "op-secret-hil-key"},
                ).status_code
                == 200
            )

            # 6. Delete bench
            del_resp = client.delete(
                f"/api/v1/hil/benches/{bench_id}",
                headers={"X-Forge-API-Key": "op-secret-hil-key"},
            )
            assert del_resp.status_code == 204
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_mcp_hil_tools_and_resource(monkeypatch: pytest.MonkeyPatch) -> None:
    mcp_mod = _load_mcp_module()
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    async def _fake_api_request(
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: dict[str, Any] | None = None,
        timeout: float = 60.0,
    ) -> Any:
        calls.append((method, path, json_body))
        if path == "/api/v1/hil/benches":
            return [{"id": "b1", "name": "Cudy WR3000S v1"}]
        if path == "/api/v1/hil/bridge/status":
            return {"reachable": True, "bridge_url": "http://127.0.0.1:8003", "ports": []}
        if path.endswith("/uart-command"):
            return {"ok": True, "blocked": False, "output": "mtd0"}
        if path.endswith("/uart"):
            return {"run_id": "r1", "status": "passed", "uart": "F50L1G41LC boot log"}
        return {"id": "r1", "status": "passed"}

    monkeypatch.setattr(mcp_mod, "_api_request", _fake_api_request)

    benches = await mcp_mod.hil_list_benches()
    assert benches["bridge"]["reachable"] is True
    assert benches["benches"][0]["id"] == "b1"

    # Flash writes blocked before API call
    blocked_verify = await mcp_mod.hil_run_hardware_verification(
        "build-1", "b1", boot_mode="sysupgrade_flash"
    )
    assert blocked_verify["status"] == "blocked"

    # Destructive UART commands blocked before API call
    blocked_uart = await mcp_mod.hil_send_uart_command("b1", "mtd write /tmp/x firmware")
    assert blocked_uart["blocked"] is True

    # Read-only /proc/mtd command allowed and forwarded
    ok_uart = await mcp_mod.hil_send_uart_command("b1", "cat /proc/mtd")
    assert ok_uart["ok"] is True

    # UART transcript resource
    uart_txt = await mcp_mod.resource_hil_uart("r1")
    assert "F50L1G41LC" in uart_txt


class FakeSoCSerialTransport:
    """Configurable in-memory serial simulator for non-MediaTek SoCs (Rockchip, Qualcomm, Broadcom CFE)."""

    def __init__(
        self,
        *,
        banner: bytes,
        prompt: bytes,
        interrupt_trigger: str,
        boot_trigger_prefix: str,
        storage_body: str,
        net_body: str,
        wifi_body: str = "",
    ) -> None:
        self._rx = bytearray(banner)
        self._prompt = prompt
        self._interrupt_trigger = interrupt_trigger
        self._boot_trigger_prefix = boot_trigger_prefix
        self._storage_body = storage_body
        self._net_body = net_body
        self._wifi_body = wifi_body
        self.written: list[str] = []
        self.closed = False

    def read_available(self, max_bytes: int = 4096) -> bytes:
        if not self._rx:
            return b""
        chunk = bytes(self._rx[:max_bytes])
        del self._rx[:max_bytes]
        return chunk

    def write(self, data: bytes) -> int:
        text = data.decode("utf-8", errors="replace")
        self.written.append(text)

        if self._interrupt_trigger in text:
            self._rx.extend(b"\r\n" + self._prompt)
        elif text.startswith(("setenv ", "tftpboot ", "ifconfig ", "ip_address ", "load ")):
            self._rx.extend(b"OK\r\n" + self._prompt)
        elif text.startswith(self._boot_trigger_prefix):
            self._rx.extend(
                b"Booting OpenWrt initramfs in RAM...\r\n"
                b"[    5.000000] procd: - init complete -\r\n"
                b"root@OpenWrt:/# "
            )
        elif "__FORGE_HIL_" in text:
            m = re.search(r"START_([A-Z0-9_]+)__", text)
            tag = m.group(1) if m else "UNKNOWN"
            if tag == "MTD":
                body = self._storage_body
            elif tag == "UCI":
                body = "CONSUMED"
            elif tag == "PKG":
                body = "luci-25.12.6-r1\ncurl-8.12.0-r1\n"
            elif tag == "SVC":
                body = "dnsmasq:disabled\n"
            elif tag == "WIFI":
                body = self._wifi_body
            elif tag == "NET":
                body = self._net_body
            elif tag == "LUCI":
                body = "HTTP/1.1 200 OK\n<html><title>OpenWrt - LuCI</title></html>"
            else:
                body = "OK"
            self._rx.extend(
                f"__FORGE_HIL_START_{tag}__\r\n{body}\r\n__FORGE_HIL_END_{tag}__\r\nroot@OpenWrt:/# ".encode()
            )
        return len(data)

    def close(self) -> None:
        self.closed = True


def test_soc_agnostic_bootloaders_prompts_and_storage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bridge_mod = _load_hil_modules()
    monkeypatch.delenv("HIL_BRIDGE_TOKEN", raising=False)

    # 1. Multi-SoC prompt regex matching (Qualcomm IPQ, ATH79, Realtek, Rockchip, Broadcom CFE, RedBoot)
    uboot_re = bridge_mod.resolve_bootloader_prompt_regex("uboot")
    for prompt in (
        "MT7981> ",
        "(IPQ6018) # ",
        "IPQ807x# ",
        "ath> ",
        "ar7240> ",
        "RTL838x# ",
        "Marvell>> ",
        "=> ",
    ):
        assert uboot_re.search(prompt), f"Default U-Boot regex failed to match {prompt!r}"

    assert bridge_mod.resolve_bootloader_prompt_regex("cfe").search("CFE> ")
    assert bridge_mod.resolve_bootloader_prompt_regex("redboot").search("RedBoot> ")
    assert bridge_mod.resolve_bootloader_prompt_regex("custom", r"MyBoard>\s*$").search("MyBoard> ")

    # 2. SPI-NOR & eMMC detection + CFE/RedBoot flash-write guardrails
    assert bridge_mod.detect_flash_chip("spi-nor spi0.0: w25q128 (16384 Kbytes)") == "w25q128"
    assert bridge_mod.detect_flash_chip("mmc0: new HS200 MMC card at address 0001") == "MMC"
    assert bridge_mod.is_dangerous_uart_command("flash -noheader 192.168.1.88:fw.bin flash0.trx") is not None
    assert bridge_mod.is_dangerous_uart_command("fis write -f 0xbf030000 -b 0x80060000 -l 0x100000") is not None
    assert is_dangerous_uart_command("flash -noheader 192.168.1.88:fw.bin flash0.trx") is not None

    # 3. Rockchip ARMv8 (1,500,000 baud, eMMC/SD block storage, wired-only, booti)
    rk_img = tmp_path / "openwrt-rockchip-armv8-initramfs.itb"
    rk_bytes = b"ROCKCHIP-ARMV8-INITRAMFS" * 16
    rk_img.write_bytes(rk_bytes)
    rk_serial = FakeSoCSerialTransport(
        banner=b"U-Boot 2024.04-rockchip\r\nHit any key to stop autoboot: 2\r\n",
        prompt=b"=> ",
        interrupt_trigger="\x03",
        boot_trigger_prefix="booti ",
        storage_body=(
            "major minor  #blocks  name\n"
            " 179        0   15267840 mmcblk0\n"
            "mmc0: new HS200 MMC card at address 0001"
        ),
        net_body="eth0 UP 192.168.1.1/24\neth1 UP\n",
    )
    monkeypatch.setattr(bridge_mod, "_serial_factory", lambda port, baud: rk_serial)
    client = TestClient(bridge_mod.app)

    rk_resp = client.post(
        "/runs",
        json={
            "run_id": "run-rockchip-01",
            "boot_mode": "initramfs_ram_only",
            "serial_port": "/dev/ttyUSB0",
            "baud_rate": 1500000,
            "tftp_bind_ip": "127.0.0.1",
            "tftp_port": 0,
            "dut_ip": "192.168.1.1",
            "uboot_load_addr": "0x02080000",
            "bootloader_type": "uboot",
            "boot_command": "booti",
            "image_filename": rk_img.name,
            "image_path": str(rk_img),
            "image_sha256": hashlib.sha256(rk_bytes).hexdigest(),
            "expected_packages": ["luci", "curl"],
            "run_wifi_checks": False,
            "power_cycle_timeout_sec": 10,
            "boot_timeout_sec": 15,
        },
    )
    assert rk_resp.status_code == 200
    rk_events = [json.loads(line) for line in rk_resp.text.splitlines() if line.strip()]
    rk_final = next(e for e in rk_events if e.get("type") == "completed")
    assert rk_final["status"] == "passed"
    assert rk_final["checks"]["flash_nand_mtd"]["passed"] is True
    assert "Block storage" in rk_final["checks"]["flash_nand_mtd"]["detail"]
    assert rk_final["checks"]["wifi_radios"]["skipped"] is True
    assert rk_final["checks"]["dsa_network"]["passed"] is True
    assert any("booti 0x02080000" in w for w in rk_serial.written)

    # 4. Broadcom CFE bootloader (Ctrl-C -> CFE> -> ifconfig eth0 + boot -elf)
    cfe_img = tmp_path / "openwrt-bcm4908-initramfs.elf"
    cfe_bytes = b"BCM4908-CFE-INITRAMFS" * 16
    cfe_img.write_bytes(cfe_bytes)
    cfe_serial = FakeSoCSerialTransport(
        banner=b"CFE version 1.0.38-161.183 for BCM94908\r\n",
        prompt=b"CFE> ",
        interrupt_trigger="\x03",
        boot_trigger_prefix="boot -elf ",
        storage_body='dev: size erasesize name\nmtd0: 00100000 00020000 "cferom"\nspi-nor spi0.0: w25q128',
        net_body="br-lan UP 192.168.1.1/24\nsw0p0 UP\n",
        wifi_body="phy0\nInterface phy0-ap0",
    )
    monkeypatch.setattr(bridge_mod, "_serial_factory", lambda port, baud: cfe_serial)
    cfe_resp = client.post(
        "/runs",
        json={
            "run_id": "run-cfe-01",
            "boot_mode": "initramfs_ram_only",
            "serial_port": "/dev/ttyUSB0",
            "baud_rate": 115200,
            "tftp_bind_ip": "127.0.0.1",
            "tftp_port": 0,
            "dut_ip": "192.168.1.1",
            "uboot_load_addr": "0x01000000",
            "bootloader_type": "cfe",
            "boot_command": "boot -elf",
            "image_filename": cfe_img.name,
            "image_path": str(cfe_img),
            "image_sha256": hashlib.sha256(cfe_bytes).hexdigest(),
            "expected_packages": ["luci"],
            "run_wifi_checks": True,
            "power_cycle_timeout_sec": 10,
            "boot_timeout_sec": 15,
        },
    )
    assert cfe_resp.status_code == 200
    cfe_events = [json.loads(line) for line in cfe_resp.text.splitlines() if line.strip()]
    cfe_final = next(e for e in cfe_events if e.get("type") == "completed")
    assert cfe_final["status"] == "passed"
    assert cfe_final["detected_flash_chip"] == "w25q128"
    assert any("ifconfig eth0 -addr=192.168.1.1" in w for w in cfe_serial.written)
    assert any(f"boot -elf 127.0.0.1:{cfe_img.name}" in w for w in cfe_serial.written)

    # 5. Custom boot template containing flash-write command must be blocked before writing to UART
    bad_custom_serial = FakeSoCSerialTransport(
        banner=b"U-Boot\r\nHit any key to stop autoboot: 1\r\n",
        prompt=b"=> ",
        interrupt_trigger="\x03",
        boot_trigger_prefix="bootm ",
        storage_body="",
        net_body="",
    )
    monkeypatch.setattr(bridge_mod, "_serial_factory", lambda port, baud: bad_custom_serial)
    bad_resp = client.post(
        "/runs",
        json={
            "run_id": "run-bad-custom",
            "boot_mode": "initramfs_ram_only",
            "serial_port": "/dev/ttyUSB0",
            "tftp_bind_ip": "127.0.0.1",
            "tftp_port": 0,
            "bootloader_type": "custom",
            "custom_boot_commands": [
                "tftpboot {load_addr} {filename}",
                "nand write {load_addr} 0x100000 0x800000",
            ],
            "image_filename": rk_img.name,
            "image_path": str(rk_img),
            "image_sha256": hashlib.sha256(rk_bytes).hexdigest(),
            "power_cycle_timeout_sec": 10,
            "boot_timeout_sec": 15,
        },
    )
    assert bad_resp.status_code == 200
    bad_events = [json.loads(line) for line in bad_resp.text.splitlines() if line.strip()]
    failed_events = [e for e in bad_events if e.get("type") == "failed"]
    assert len(failed_events) == 1
    assert "Blocked unsafe bootloader command" in failed_events[0]["error"]
    assert not any("nand write" in w for w in bad_custom_serial.written)


def test_hil_presets_endpoint_and_high_baud_bench(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "hil_presets.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(engine)
    TestingSessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    def _override_get_db():
        db = TestingSessionLocal()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = _override_get_db
    monkeypatch.setattr(settings, "require_operator_auth", False)
    try:
        with TestClient(app) as client:
            presets_resp = client.get("/api/v1/hil/presets")
            assert presets_resp.status_code == 200
            presets = presets_resp.json()
            ids = {p["id"] for p in presets}
            assert {
                "cudy_wr3000s_v1",
                "mediatek_mt7621",
                "qualcomm_ipq",
                "qualcomm_ath79",
                "rockchip_armv8",
                "realtek_switch",
                "broadcom_cfe",
                "generic_uboot",
            }.issubset(ids)

            # Register a 1,500,000-baud Rockchip bench with custom bootloader config
            create_resp = client.post(
                "/api/v1/hil/benches",
                json={
                    "name": "NanoPi R4S Rockchip Bench",
                    "hardware_target": "rockchip/armv8",
                    "hardware_profile": "friendlyarm_nanopi-r4s",
                    "board_model": "NanoPi R4S",
                    "serial_port": "/dev/ttyUSB1",
                    "baud_rate": 1500000,
                    "tftp_bind_ip": "192.168.1.88",
                    "uboot_load_addr": "0x02080000",
                    "power_control_type": "manual",
                    "power_control_config_json": {
                        "dut_ip": "192.168.1.1",
                        "bootloader_type": "uboot",
                        "boot_command": "booti",
                    },
                },
            )
            assert create_resp.status_code == 201
            created = create_resp.json()
            assert created["baud_rate"] == 1500000
            assert created["power_control_config_json"]["boot_command"] == "booti"
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_cp210x_port_detection_priority_sorting_and_by_id_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, bridge_mod = _load_hil_modules()

    chipset, rec = bridge_mod.identify_usb_uart_chipset("10c4:ea60", "CP2102 USB to UART Bridge Controller")
    assert "CP210x" in chipset
    assert rec is True

    chipset_dual, rec_dual = bridge_mod.identify_usb_uart_chipset("10c4:ea70")
    assert "CP2105" in chipset_dual
    assert rec_dual is True

    # Verify list_host_serial_ports sorts CP210x ahead of onboard ttyS0 and attaches by_id_path
    import types

    class _FakePortInfo:
        def __init__(self, device: str, description: str, hwid: str, vid: int | None, pid: int | None):
            self.device = device
            self.description = description
            self.hwid = hwid
            self.vid = vid
            self.pid = pid

    fake_list_ports = types.ModuleType("serial.tools.list_ports")
    fake_list_ports.comports = lambda: [  # type: ignore[attr-defined]
        _FakePortInfo("/dev/ttyS0", "Onboard UART", "PNP0501", None, None),
        _FakePortInfo(
            "/dev/ttyUSB0",
            "CP2102 USB to UART Bridge Controller",
            "USB VID:PID=10C4:EA60 SER=0001",
            0x10C4,
            0xEA60,
        ),
    ]
    fake_tools = types.ModuleType("serial.tools")
    fake_tools.list_ports = fake_list_ports  # type: ignore[attr-defined]
    fake_serial_pkg = types.ModuleType("serial")
    fake_serial_pkg.tools = fake_tools  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "serial", fake_serial_pkg)
    monkeypatch.setitem(sys.modules, "serial.tools", fake_tools)
    monkeypatch.setitem(sys.modules, "serial.tools.list_ports", fake_list_ports)
    by_id_sample = "/dev/serial/by-id/usb-Silicon_Labs_CP2102_USB_to_UART_Bridge_Controller_0001-if00-port0"
    monkeypatch.setattr(bridge_mod, "_build_linux_by_id_map", lambda: {"/dev/ttyUSB0": by_id_sample})

    ports = bridge_mod.list_host_serial_ports()
    assert len(ports) == 2
    assert ports[0]["device"] == "/dev/ttyUSB0"
    assert ports[0]["recommended"] is True
    assert "CP210x" in ports[0]["chipset"]
    assert ports[0]["vid_pid"] == "10c4:ea60"
    assert ports[0]["by_id_path"] == by_id_sample
    assert ports[1]["device"] == "/dev/ttyS0"
    assert ports[1]["recommended"] is False

    # Verify backend schema accepts the full Linux /dev/serial/by-id/ CP210x path (>64 chars)
    from app.schemas.hil import HilBenchCreate

    bench_payload = HilBenchCreate(
        name="CP210x Bench",
        serial_port=by_id_sample,
    )
    assert bench_payload.serial_port == by_id_sample


@pytest.mark.asyncio
async def test_hil_orchestrator_falls_back_to_official_initramfs_when_asu_omits_it(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "hil_fallback.db"
    engine = create_db_engine(f"sqlite:///{db_path}")
    init_db(engine)
    session_factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)

    stock_bytes = b"OFFICIAL-OPENWRT-25.12.7-CUDY-WR3000S-V1-INITRAMFS" * 16
    stock_sha = hashlib.sha256(stock_bytes).hexdigest()

    with session_factory() as db:
        build = FirmwareBuild(
            openwrt_version="25.12.7",
            target="mediatek/filogic",
            profile="cudy_wr3000s-v1",
            role="router",
            engine=BuildEngine.ASU.value,
            status="succeeded",
            resolved_packages_json=["luci"],
        )
        bench = HilBench(
            name="Cudy Fallback Test Bench",
            hardware_target="mediatek/filogic",
            hardware_profile="cudy_wr3000s-v1",
            board_model="Cudy WR3000S v1",
            serial_port="COM4",
            baud_rate=115200,
            tftp_bind_ip="192.168.1.88",
            uboot_load_addr="0x46000000",
            power_control_type="manual",
            status="idle",
        )
        db.add(build)
        db.add(bench)
        db.commit()
        build_id = build.id
        bench_id = bench.id

    captured_bridge_payload: dict[str, Any] = {}

    def asu_and_dl_handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if request.method == "POST" and url.endswith("/api/v1/build"):
            # Realistic public ASU response: only squashfs-sysupgrade, no initramfs
            return httpx.Response(
                200,
                json={
                    "bin_dir": "abc123",
                    "images": [
                        {
                            "filesystem": "squashfs",
                            "name": "openwrt-25.12.7-abc123-mediatek-filogic-cudy_wr3000s-v1-squashfs-sysupgrade.bin",
                            "type": "sysupgrade",
                            "sha256": "0" * 64,
                        }
                    ],
                },
            )
        if url == "http://downloads.local/releases/25.12.7/targets/mediatek/filogic/profiles.json":
            return httpx.Response(
                200,
                json={
                    "profiles": {
                        "cudy_wr3000s-v1": {
                            "images": [
                                {
                                    "filesystem": "initramfs",
                                    "name": "openwrt-25.12.7-mediatek-filogic-cudy_wr3000s-v1-initramfs-kernel.bin",
                                    "sha256": stock_sha,
                                    "type": "kernel",
                                }
                            ]
                        }
                    }
                },
            )
        if url.endswith("openwrt-25.12.7-mediatek-filogic-cudy_wr3000s-v1-initramfs-kernel.bin"):
            return httpx.Response(200, content=stock_bytes)
        return httpx.Response(404)

    def bridge_handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and request.url.path == "/runs":
            captured_bridge_payload.update(json.loads(request.content.decode()))
            return httpx.Response(
                200,
                headers={"content-type": "application/x-ndjson"},
                content=(
                    json.dumps(
                        {
                            "type": "completed",
                            "status": "passed",
                            "boot_duration_sec": 12.0,
                            "checks": {"uboot_tftp_boot": {"label": "1. Boot", "passed": True, "detail": "OK"}},
                        }
                    )
                    + "\n"
                ).encode(),
            )
        return httpx.Response(404)

    orchestrator = HilOrchestrator(
        builds_dir=tmp_path / "builds",
        hil_logs_dir=tmp_path / "hil-logs",
        asu_base_url="http://asu.local",
        downloads_base_url="http://downloads.local",
        hil_bridge_url="http://bridge.local:8003",
        event_hub=HilEventHub(),
        poll_interval_sec=0.01,
    )

    with session_factory() as db:
        run = orchestrator.create_run_record(
            db,
            build_id,
            HilRunCreate(bench_id=bench_id, boot_mode=HilBootMode.INITRAMFS_RAM_ONLY),
        )
        run_id = run.id

    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(asu_and_dl_handler)) as asu_client,
        httpx.AsyncClient(transport=httpx.MockTransport(bridge_handler)) as bridge_client,
    ):
        await orchestrator.execute_hil_run(
            run_id,
            session_factory,
            asu_http_client=asu_client,
            bridge_http_client=bridge_client,
        )

    assert captured_bridge_payload["stock_initramfs_mode"] is True
    assert captured_bridge_payload["image_sha256"] == stock_sha
    assert captured_bridge_payload["image_filename"] == "hil-initramfs-stock-cudy_wr3000s-v1.bin"

    with session_factory() as db:
        finished = db.get(HilRun, run_id)
        assert finished is not None
        assert finished.status == HilRunStatus.PASSED.value
