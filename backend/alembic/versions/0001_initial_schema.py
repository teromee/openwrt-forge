"""Initial schema with all 8 OpenWrt Forge tables.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-12 00:00:00
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "sites",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("timezone", sa.String(length=64), nullable=False),
        sa.Column("country_code", sa.String(length=2), nullable=False),
        sa.Column("controller_url", sa.String(length=255), nullable=False),
        sa.Column("enrollment_token_hash", sa.String(length=255), nullable=False),
        sa.Column("auto_adopt", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "config_templates",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("site_id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("network_schema_json", sa.JSON(), nullable=False),
        sa.Column("wireless_schema_json", sa.JSON(), nullable=False),
        sa.Column("mesh_schema_json", sa.JSON(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "firmware_builds",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("target", sa.String(length=128), nullable=False),
        sa.Column("profile", sa.String(length=128), nullable=False),
        sa.Column("openwrt_version", sa.String(length=32), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("builder_mode", sa.String(length=16), nullable=False),
        sa.Column("engine", sa.String(length=32), nullable=False),
        sa.Column("requested_packages_json", sa.JSON(), nullable=False),
        sa.Column("resolved_packages_json", sa.JSON(), nullable=False),
        sa.Column("conflict_report_json", sa.JSON(), nullable=False),
        sa.Column("uci_defaults_script", sa.Text(), nullable=True),
        sa.Column("asu_request_hash", sa.String(length=128), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("artifacts_json", sa.JSON(), nullable=False),
        sa.Column("qemu_run_id", sa.String(length=36), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "devices",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("mac_address", sa.String(length=17), nullable=False),
        sa.Column("hostname", sa.String(length=128), nullable=False),
        sa.Column("site_id", sa.String(length=36), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False),
        sa.Column("template_id", sa.String(length=36), nullable=True),
        sa.Column("hardware_target", sa.String(length=128), nullable=False),
        sa.Column("hardware_profile", sa.String(length=128), nullable=False),
        sa.Column("openwrt_version", sa.String(length=32), nullable=False),
        sa.Column("firmware_build_id", sa.String(length=36), nullable=True),
        sa.Column("adoption_state", sa.String(length=32), nullable=False),
        sa.Column("ip_address", sa.String(length=64), nullable=True),
        sa.Column("uplink_device_id", sa.String(length=36), nullable=True),
        sa.Column("uplink_type", sa.String(length=16), nullable=False),
        sa.Column("config_version_desired", sa.Integer(), nullable=False),
        sa.Column("config_version_applied", sa.Integer(), nullable=False),
        sa.Column("device_secret_hash", sa.String(length=255), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("telemetry_json", sa.JSON(), nullable=False),
        sa.ForeignKeyConstraint(["firmware_build_id"], ["firmware_builds.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["site_id"], ["sites.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["template_id"], ["config_templates.id"], ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["uplink_device_id"], ["devices.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("mac_address"),
    )

    op.create_table(
        "qemu_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("build_id", sa.String(length=36), nullable=False),
        sa.Column("qemu_arch", sa.String(length=16), nullable=False),
        sa.Column("qemu_target", sa.String(length=32), nullable=False),
        sa.Column("shadow_packages_json", sa.JSON(), nullable=False),
        sa.Column("filtered_hw_packages_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("boot_duration_sec", sa.Float(), nullable=True),
        sa.Column("checks_json", sa.JSON(), nullable=False),
        sa.Column("console_log_path", sa.String(length=512), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["build_id"], ["firmware_builds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "adoption_events",
        sa.Column("id", sa.Integer(), autoincrement=True, nullable=False),
        sa.Column("device_id", sa.String(length=36), nullable=True),
        sa.Column("event_type", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("payload_json", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["device_id"], ["devices.id"], ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id"),
    )

    op.create_table(
        "hil_benches",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("hardware_target", sa.String(length=128), nullable=False),
        sa.Column("hardware_profile", sa.String(length=128), nullable=False),
        sa.Column("board_model", sa.String(length=128), nullable=False),
        sa.Column("serial_port", sa.String(length=64), nullable=False),
        sa.Column("baud_rate", sa.Integer(), nullable=False),
        sa.Column("tftp_bind_ip", sa.String(length=64), nullable=False),
        sa.Column("uboot_load_addr", sa.String(length=32), nullable=False),
        sa.Column("power_control_type", sa.String(length=32), nullable=False),
        sa.Column("power_control_config_json", sa.JSON(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("detected_flash_chip", sa.String(length=128), nullable=True),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("name"),
    )

    op.create_table(
        "hil_runs",
        sa.Column("id", sa.String(length=36), nullable=False),
        sa.Column("build_id", sa.String(length=36), nullable=False),
        sa.Column("bench_id", sa.String(length=36), nullable=False),
        sa.Column("boot_mode", sa.String(length=32), nullable=False),
        sa.Column("shadow_profile_used", sa.String(length=128), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("boot_duration_sec", sa.Float(), nullable=True),
        sa.Column("checks_json", sa.JSON(), nullable=False),
        sa.Column("uart_log_path", sa.String(length=512), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["bench_id"], ["hil_benches.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["build_id"], ["firmware_builds.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
    )


def downgrade() -> None:
    op.drop_table("hil_runs")
    op.drop_table("hil_benches")
    op.drop_table("adoption_events")
    op.drop_table("qemu_runs")
    op.drop_table("devices")
    op.drop_table("firmware_builds")
    op.drop_table("config_templates")
    op.drop_table("sites")
