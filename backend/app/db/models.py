from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base


def _uuid() -> str:
    return str(uuid4())


def _utcnow() -> datetime:
    return datetime.now(UTC)


class Site(Base):
    __tablename__ = "sites"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    timezone: Mapped[str] = mapped_column(String(64), default="UTC", nullable=False)
    country_code: Mapped[str] = mapped_column(String(2), default="US", nullable=False)
    controller_url: Mapped[str] = mapped_column(String(255), nullable=False)
    enrollment_token: Mapped[str | None] = mapped_column(String(255), nullable=True)
    enrollment_token_enc: Mapped[str | None] = mapped_column(String(512), nullable=True)
    enrollment_token_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    auto_adopt: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    templates: Mapped[list[ConfigTemplate]] = relationship(back_populates="site", cascade="all, delete-orphan")
    devices: Mapped[list[Device]] = relationship(back_populates="site", cascade="all, delete-orphan")


class ConfigTemplate(Base):
    __tablename__ = "config_templates"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    site_id: Mapped[str] = mapped_column(String(36), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    network_schema_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    wireless_schema_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    mesh_schema_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_utcnow, onupdate=_utcnow, nullable=False
    )

    site: Mapped[Site] = relationship(back_populates="templates")
    devices: Mapped[list[Device]] = relationship(back_populates="template")


class FirmwareBuild(Base):
    __tablename__ = "firmware_builds"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    target: Mapped[str] = mapped_column(String(128), nullable=False)
    profile: Mapped[str] = mapped_column(String(128), nullable=False)
    openwrt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    role: Mapped[str] = mapped_column(String(32), default="custom", nullable=False)
    builder_mode: Mapped[str] = mapped_column(String(16), default="simple", nullable=False)
    engine: Mapped[str] = mapped_column(String(32), default="asu", nullable=False)
    requested_packages_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    resolved_packages_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    conflict_report_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    uci_defaults_script: Mapped[str | None] = mapped_column(Text, nullable=True)
    asu_request_hash: Mapped[str | None] = mapped_column(String(128), nullable=True)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    artifacts_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    qemu_run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    qemu_runs: Mapped[list[QemuRun]] = relationship(back_populates="build", cascade="all, delete-orphan")
    hil_runs: Mapped[list[HilRun]] = relationship(back_populates="build", cascade="all, delete-orphan")


class Device(Base):
    __tablename__ = "devices"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    mac_address: Mapped[str] = mapped_column(String(17), unique=True, nullable=False)
    hostname: Mapped[str] = mapped_column(String(128), nullable=False)
    site_id: Mapped[str] = mapped_column(String(36), ForeignKey("sites.id", ondelete="CASCADE"), nullable=False)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    template_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("config_templates.id", ondelete="SET NULL"), nullable=True
    )
    hardware_target: Mapped[str] = mapped_column(String(128), nullable=False)
    hardware_profile: Mapped[str] = mapped_column(String(128), nullable=False)
    openwrt_version: Mapped[str] = mapped_column(String(32), nullable=False)
    firmware_build_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("firmware_builds.id", ondelete="SET NULL"), nullable=True
    )
    adoption_state: Mapped[str] = mapped_column(String(32), default="discovered", nullable=False)
    ip_address: Mapped[str | None] = mapped_column(String(64), nullable=True)
    uplink_device_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("devices.id", ondelete="SET NULL"), nullable=True
    )
    uplink_type: Mapped[str] = mapped_column(String(16), default="unknown", nullable=False)
    config_version_desired: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    config_version_applied: Mapped[int] = mapped_column(Integer, default=0, nullable=False)
    device_secret_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    telemetry_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)

    site: Mapped[Site] = relationship(back_populates="devices")
    template: Mapped[ConfigTemplate | None] = relationship(back_populates="devices")
    # adoption_events are append-only. The FK is ON DELETE SET NULL, so deleting
    # a device detaches the audit row instead of erasing it. passive_deletes lets
    # SQLite apply that action; delete-orphan would remove the history in the ORM.
    events: Mapped[list[AdoptionEvent]] = relationship(
        back_populates="device",
        passive_deletes=True,
    )


class QemuRun(Base):
    __tablename__ = "qemu_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    build_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("firmware_builds.id", ondelete="CASCADE"), nullable=False
    )
    qemu_arch: Mapped[str] = mapped_column(String(16), default="x86_64", nullable=False)
    qemu_target: Mapped[str] = mapped_column(String(32), default="x86/64", nullable=False)
    shadow_packages_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    filtered_hw_packages_json: Mapped[list] = mapped_column(JSON, default=list, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    boot_duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    checks_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    console_log_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    build: Mapped[FirmwareBuild] = relationship(back_populates="qemu_runs")


class AdoptionEvent(Base):
    __tablename__ = "adoption_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    device_id: Mapped[str | None] = mapped_column(
        String(36), ForeignKey("devices.id", ondelete="SET NULL"), nullable=True
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), default="info", nullable=False)
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)

    device: Mapped[Device | None] = relationship(back_populates="events")


class HilBench(Base):
    __tablename__ = "hil_benches"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(128), unique=True, nullable=False)
    hardware_target: Mapped[str] = mapped_column(String(128), nullable=False)
    hardware_profile: Mapped[str] = mapped_column(String(128), nullable=False)
    board_model: Mapped[str] = mapped_column(String(128), nullable=False)
    serial_port: Mapped[str] = mapped_column(String(256), nullable=False)
    baud_rate: Mapped[int] = mapped_column(Integer, default=115200, nullable=False)
    tftp_bind_ip: Mapped[str] = mapped_column(String(64), default="192.168.1.88", nullable=False)
    uboot_load_addr: Mapped[str] = mapped_column(String(32), default="0x46000000", nullable=False)
    power_control_type: Mapped[str] = mapped_column(String(32), default="manual", nullable=False)
    power_control_config_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="idle", nullable=False)
    detected_flash_chip: Mapped[str | None] = mapped_column(String(128), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    runs: Mapped[list[HilRun]] = relationship(back_populates="bench", cascade="all, delete-orphan")


class HilRun(Base):
    __tablename__ = "hil_runs"

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=_uuid)
    build_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("firmware_builds.id", ondelete="CASCADE"), nullable=False
    )
    bench_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("hil_benches.id", ondelete="CASCADE"), nullable=False
    )
    boot_mode: Mapped[str] = mapped_column(String(32), default="initramfs_ram_only", nullable=False)
    shadow_profile_used: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), default="queued", nullable=False)
    boot_duration_sec: Mapped[float | None] = mapped_column(Float, nullable=True)
    checks_json: Mapped[dict] = mapped_column(JSON, default=dict, nullable=False)
    uart_log_path: Mapped[str | None] = mapped_column(String(512), nullable=True)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_utcnow, nullable=False)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    build: Mapped[FirmwareBuild] = relationship(back_populates="hil_runs")
    bench: Mapped[HilBench] = relationship(back_populates="runs")
