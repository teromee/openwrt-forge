from __future__ import annotations

import ipaddress
import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.schemas.enums import HilBootMode, PowerControlType

_HEX_ADDR_RE = re.compile(r"^0x[0-9a-fA-F]{4,16}$")
_SAFE_PORT_RE = re.compile(r"^[A-Za-z0-9_./:-]{2,256}$")


def _validate_serial_port(value: str) -> str:
    cleaned = value.strip()
    if not cleaned or not _SAFE_PORT_RE.match(cleaned) or ".." in cleaned:
        raise ValueError(
            f"Invalid serial_port {value!r}; expected e.g. 'COM3', '/dev/ttyUSB0', or '/dev/serial/by-id/usb-Silicon_Labs_CP2102...'"
        )
    return cleaned


def _validate_ipv4(value: str) -> str:
    cleaned = value.strip()
    try:
        ipaddress.IPv4Address(cleaned)
    except ValueError as exc:
        raise ValueError(f"Invalid IPv4 address: {value!r}") from exc
    return cleaned


def _validate_hex_addr(value: str) -> str:
    cleaned = value.strip()
    if not _HEX_ADDR_RE.match(cleaned):
        raise ValueError(f"Invalid hex load address {value!r}; expected e.g. '0x46000000'.")
    return cleaned


class HilBenchCreate(BaseModel):
    name: str = Field(min_length=2, max_length=128)
    hardware_target: str = Field(default="mediatek/filogic", min_length=3, max_length=128)
    hardware_profile: str = Field(default="generic", min_length=2, max_length=128)
    board_model: str = Field(default="Generic OpenWrt Board", min_length=2, max_length=128)
    serial_port: str = Field(default="/dev/ttyUSB0", min_length=2, max_length=256)
    baud_rate: int = Field(default=115200, ge=9600, le=3000000)
    tftp_bind_ip: str = Field(default="192.168.1.88")
    uboot_load_addr: str = Field(default="0x46000000")
    power_control_type: PowerControlType = PowerControlType.MANUAL
    power_control_config_json: dict[str, Any] = Field(default_factory=dict)

    @field_validator("serial_port")
    @classmethod
    def check_serial_port(cls, v: str) -> str:
        return _validate_serial_port(v)

    @field_validator("tftp_bind_ip")
    @classmethod
    def check_tftp_ip(cls, v: str) -> str:
        return _validate_ipv4(v)

    @field_validator("uboot_load_addr")
    @classmethod
    def check_load_addr(cls, v: str) -> str:
        return _validate_hex_addr(v)


class HilBenchUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=128)
    hardware_target: str | None = Field(default=None, min_length=3, max_length=128)
    hardware_profile: str | None = Field(default=None, min_length=2, max_length=128)
    board_model: str | None = Field(default=None, min_length=2, max_length=128)
    serial_port: str | None = Field(default=None, min_length=2, max_length=256)
    baud_rate: int | None = Field(default=None, ge=9600, le=3000000)
    tftp_bind_ip: str | None = None
    uboot_load_addr: str | None = None
    power_control_type: PowerControlType | None = None
    power_control_config_json: dict[str, Any] | None = None

    @field_validator("serial_port")
    @classmethod
    def check_serial_port(cls, v: str | None) -> str | None:
        return None if v is None else _validate_serial_port(v)

    @field_validator("tftp_bind_ip")
    @classmethod
    def check_tftp_ip(cls, v: str | None) -> str | None:
        return None if v is None else _validate_ipv4(v)

    @field_validator("uboot_load_addr")
    @classmethod
    def check_load_addr(cls, v: str | None) -> str | None:
        return None if v is None else _validate_hex_addr(v)


class HilBenchRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    name: str
    hardware_target: str
    hardware_profile: str
    board_model: str
    serial_port: str
    baud_rate: int
    tftp_bind_ip: str
    uboot_load_addr: str
    power_control_type: str
    power_control_config_json: dict[str, Any]
    status: str
    detected_flash_chip: str | None
    last_seen_at: datetime | None


class HilRunCreate(BaseModel):
    bench_id: str
    boot_mode: HilBootMode = HilBootMode.INITRAMFS_RAM_ONLY
    run_wifi_checks: bool = True
    run_adoption_check: bool | None = None
    power_cycle_timeout_sec: int = Field(default=90, ge=5, le=300)
    boot_timeout_sec: int = Field(default=180, ge=15, le=600)


class HilRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    build_id: str
    bench_id: str
    boot_mode: str
    shadow_profile_used: str
    status: str
    boot_duration_sec: float | None
    checks_json: dict[str, Any]
    uart_log_path: str | None
    started_at: datetime
    finished_at: datetime | None


class HilSerialPort(BaseModel):
    device: str
    description: str = ""
    hwid: str = ""
    vid_pid: str = ""
    chipset: str = ""
    by_id_path: str = ""
    recommended: bool = False


class HilBridgeStatus(BaseModel):
    online: bool
    bridge_url: str
    active_runs: list[str] = Field(default_factory=list)
    serial_ports: list[HilSerialPort] = Field(default_factory=list)
    error: str | None = None


class HilUartCommandRequest(BaseModel):
    command: str = Field(min_length=1, max_length=512)
    timeout_sec: int = Field(default=15, ge=2, le=60)


class HilUartCommandResponse(BaseModel):
    ok: bool
    bench_id: str
    serial_port: str
    command: str
    output: str = ""
    blocked: bool = False
    reason: str | None = None


class HilSocPreset(BaseModel):
    id: str
    label: str
    soc_family: str
    hardware_target: str
    hardware_profile: str
    board_model: str
    bootloader_type: str = "uboot"
    baud_rate: int = 115200
    uboot_load_addr: str = "0x46000000"
    boot_command: str = "bootm"
    uboot_interrupt_key: str = "\\x03"
    uboot_prompt_regex: str = ""
    default_wifi_check: bool = True
    notes: str = ""
