from __future__ import annotations

from pathlib import Path

from alembic.config import Config
from sqlalchemy import inspect
from sqlalchemy.orm import Session

from alembic import command
from app.db.models import (
    AdoptionEvent,
    ConfigTemplate,
    Device,
    FirmwareBuild,
    HilBench,
    HilRun,
    QemuRun,
    Site,
)
from app.db.session import create_db_engine

EXPECTED_TABLES = {
    "sites",
    "config_templates",
    "devices",
    "firmware_builds",
    "qemu_runs",
    "adoption_events",
    "hil_benches",
    "hil_runs",
}


def test_alembic_upgrade_creates_all_8_tables(tmp_path: Path) -> None:
    db_file = tmp_path / "alembic_test.db"
    db_url = f"sqlite:///{db_file.as_posix()}"

    backend_dir = Path(__file__).resolve().parents[1]
    alembic_cfg = Config(str(backend_dir / "alembic.ini"))
    alembic_cfg.set_main_option("script_location", str(backend_dir / "alembic"))
    alembic_cfg.set_main_option("sqlalchemy.url", db_url)

    command.upgrade(alembic_cfg, "head")

    engine = create_db_engine(db_url)
    inspector = inspect(engine)
    tables = set(inspector.get_table_names())
    assert EXPECTED_TABLES.issubset(tables)

    # Insert and query all 8 models to verify FKs and constraints
    with Session(engine) as session:
        site = Site(
            name="Home Lab",
            timezone="America/Los_Angeles",
            country_code="US",
            controller_url="http://192.168.1.10:8000",
            enrollment_token_hash="sha256:demo",
            auto_adopt=True,
        )
        session.add(site)
        session.flush()

        template = ConfigTemplate(
            site_id=site.id,
            name="Mesh Satellite Baseline",
            role="mesh_node",
            network_schema_json={"lan_ip": "192.168.1.2"},
            wireless_schema_json={"ssid": "ForgeMesh"},
            mesh_schema_json={"mesh_id": "forge-backhaul"},
        )
        session.add(template)
        session.flush()

        build = FirmwareBuild(
            target="mediatek/filogic",
            profile="cudy_wr3000s-v1",
            openwrt_version="25.12.0",
            role="mesh_node",
            builder_mode="simple",
            engine="asu",
            requested_packages_json=["wpad-mesh-mbedtls", "luci"],
            resolved_packages_json=["wpad-mesh-mbedtls", "luci", "-wpad-basic-mbedtls"],
            conflict_report_json={"can_build": True},
            status="succeeded",
        )
        session.add(build)
        session.flush()

        device = Device(
            mac_address="aa:bb:cc:dd:ee:01",
            hostname="mesh-node-01",
            site_id=site.id,
            role="mesh_node",
            template_id=template.id,
            hardware_target="mediatek/filogic",
            hardware_profile="cudy_wr3000s-v1",
            openwrt_version="25.12.0",
            firmware_build_id=build.id,
            adoption_state="adopted",
            ip_address="192.168.1.51",
            uplink_type="mesh",
        )
        session.add(device)
        session.flush()

        qemu_run = QemuRun(
            build_id=build.id,
            qemu_arch="x86_64",
            qemu_target="x86/64",
            shadow_packages_json=["wpad-mesh-mbedtls", "luci"],
            filtered_hw_packages_json=["kmod-mt7915e"],
            status="passed",
            boot_duration_sec=14.2,
            checks_json={"kernel_boot": True, "loopback_adopt": True},
        )
        session.add(qemu_run)

        event = AdoptionEvent(
            device_id=device.id,
            event_type="adopted",
            severity="info",
            payload_json={"method": "auto_adopt"},
        )
        session.add(event)

        bench = HilBench(
            name="cudy-wr3000s-bench-1",
            hardware_target="mediatek/filogic",
            hardware_profile="cudy_wr3000s-v1",
            board_model="Cudy WR3000S v1 (MT7981BA)",
            serial_port="COM4",
            baud_rate=115200,
            tftp_bind_ip="192.168.1.88",
            uboot_load_addr="0x46000000",
            power_control_type="manual",
            detected_flash_chip="F50L1G41LC",
        )
        session.add(bench)
        session.flush()

        hil_run = HilRun(
            build_id=build.id,
            bench_id=bench.id,
            boot_mode="initramfs_ram_only",
            shadow_profile_used="cudy_wr3000s-v1",
            status="passed",
            boot_duration_sec=22.5,
            checks_json={"wifi_bringup": True, "dsa_vlan": True},
        )
        session.add(hil_run)
        session.commit()

        assert session.query(Site).count() == 1
        assert session.query(Device).filter_by(mac_address="aa:bb:cc:dd:ee:01").one().hostname == "mesh-node-01"
        assert session.query(HilBench).filter_by(name="cudy-wr3000s-bench-1").one().detected_flash_chip == "F50L1G41LC"
        assert session.query(HilRun).count() == 1
        assert session.query(QemuRun).count() == 1
        assert session.query(AdoptionEvent).count() == 1

    engine.dispose()
