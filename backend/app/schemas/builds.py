from __future__ import annotations

import re
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.enums import BuildEngine, BuildMode, BuildStatus, DeviceRole

_RADIO_NAME_RE = re.compile(r"^[a-zA-Z0-9_]+$")
_ADMIN_USER_RE = re.compile(r"^[a-z_][a-z0-9_-]{0,31}$")
_SERVICE_NAME_RE = re.compile(r"^[a-zA-Z0-9._-]+$")
_HEREDOC_DELIMITERS = {"EOF_SSH", "EOF_FORGE_CFG", "EOF_FORGE_AGENT", "EOF_FORGE_INIT"}


class VlanEntry(BaseModel):
    vlan_id: int = Field(ge=1, le=4094)
    name: str = "vlan"
    ports: list[str] = Field(default_factory=lambda: ["lan1:t", "lan2:u*"])


class NetworkConfig(BaseModel):
    lan_proto: str = "static"  # static | dhcp
    lan_ip: str = "192.168.1.1"
    lan_netmask: str = "255.255.255.0"
    gateway: str = ""
    dns: str = ""
    wan_proto: str = "dhcp"  # dhcp | pppoe | static
    vlans: list[VlanEntry] = Field(default_factory=list)


class WirelessSsidConfig(BaseModel):
    radio: str = "radio0"
    ssid: str = "OpenWrt-Forge"
    encryption: str = "sae-mixed"  # sae | sae-mixed | psk2+ccmp | none
    key: str = ""
    network: str = "lan"
    isolate: bool = False
    fast_roaming: bool = True

    @field_validator("radio")
    @classmethod
    def _validate_radio(cls, v: str) -> str:
        cleaned = v.strip()
        if not _RADIO_NAME_RE.match(cleaned):
            raise ValueError("Radio identifier must match ^[a-zA-Z0-9_]+$ (e.g. radio0).")
        return cleaned


class MeshConfig(BaseModel):
    radio: str = "radio1"
    mesh_id: str = "forge-mesh"
    mesh_key: str = ""
    use_batman_adv: bool = False

    @field_validator("radio")
    @classmethod
    def _validate_radio(cls, v: str) -> str:
        cleaned = v.strip()
        if not _RADIO_NAME_RE.match(cleaned):
            raise ValueError("Radio identifier must match ^[a-zA-Z0-9_]+$ (e.g. radio1).")
        return cleaned


class AdoptionBindingConfig(BaseModel):
    enabled: bool | None = None
    site_id: str = ""
    controller_url: str = "http://192.168.1.10:8000"
    enrollment_token: str = ""
    auto_adopt: bool = False

    @property
    def is_enabled(self) -> bool:
        if self.enabled is not None:
            return self.enabled
        return bool(self.site_id.strip() or self.enrollment_token.strip())


class UciGenerateRequest(BaseModel):
    role: DeviceRole = DeviceRole.ROUTER
    hostname: str = Field(default="openwrt-forge-node", min_length=1, max_length=63)
    timezone: str = "UTC"
    country_code: str = Field(default="US", min_length=2, max_length=2)
    network: NetworkConfig = Field(default_factory=NetworkConfig)
    wireless: list[WirelessSsidConfig] = Field(default_factory=list)
    mesh: MeshConfig | None = None
    adoption: AdoptionBindingConfig = Field(default_factory=AdoptionBindingConfig)
    admin_username: str = Field(default="root", min_length=1, max_length=32)
    admin_password: str = ""
    root_password: str = ""
    ssh_authorized_key: str = ""
    disabled_services: list[str] | None = None

    @field_validator("admin_username")
    @classmethod
    def _validate_admin_username(cls, v: str) -> str:
        cleaned = v.strip() or "root"
        if not _ADMIN_USER_RE.match(cleaned):
            raise ValueError(
                "admin_username must match POSIX username format ^[a-z_][a-z0-9_-]{0,31}$."
            )
        return cleaned

    @model_validator(mode="after")
    def _validate_separate_admin_passwords(self) -> UciGenerateRequest:
        if (
            self.admin_username != "root"
            and self.root_password
            and self.admin_password
            and self.root_password == self.admin_password
        ):
            raise ValueError(
                "root_password and admin_password must differ when creating a non-root admin user."
            )
        return self

    @field_validator("ssh_authorized_key")
    @classmethod
    def _validate_ssh_key(cls, v: str) -> str:
        if "\x00" in v:
            raise ValueError("Null bytes are not permitted in ssh_authorized_key.")
        for line in v.splitlines():
            if line.strip() in _HEREDOC_DELIMITERS:
                raise ValueError("Reserved heredoc delimiter is not permitted in ssh_authorized_key.")
        return v

    @field_validator("disabled_services")
    @classmethod
    def _validate_disabled_services(cls, v: list[str] | None) -> list[str] | None:
        if v is None:
            return None
        cleaned_list: list[str] = []
        for svc in v:
            s = svc.strip()
            if not s:
                continue
            if not _SERVICE_NAME_RE.match(s):
                raise ValueError(f"Invalid init.d service name: {svc!r}")
            cleaned_list.append(s)
        return cleaned_list


class UciGenerateResponse(BaseModel):
    script: str
    size_bytes: int
    max_asu_bytes: int
    fits_asu_limit: bool
    warnings: list[str] = Field(default_factory=list)


class BuildArtifact(BaseModel):
    filename: str
    original_filename: str = ""
    image_type: str = "sysupgrade"
    size_bytes: int = 0
    sha256: str = ""
    sha256_verified: bool = False


class FirmwareBuildCreate(BaseModel):
    openwrt_version: str = "25.12.0"
    target: str = Field(min_length=1, max_length=128)
    profile: str = Field(min_length=1, max_length=128)
    role: DeviceRole | None = DeviceRole.ROUTER
    builder_mode: BuildMode = BuildMode.SIMPLE
    engine: BuildEngine = BuildEngine.ASU
    profile_default_packages: list[str] = Field(default_factory=list)
    defaults_completeness: Literal["unknown", "partial", "complete"] | None = None
    use_batman_adv: bool = False
    add_packages: list[str] = Field(default_factory=list)
    remove_packages: list[str] = Field(default_factory=list)
    device_flash_mb: float | None = None
    uci_config: UciGenerateRequest | None = None
    custom_uci_defaults: str | None = None
    selected_image_types: list[str] = Field(default_factory=lambda: ["sysupgrade", "squashfs"])
    run_qemu_preflight: bool = False


class FirmwareBuildRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    target: str
    profile: str
    openwrt_version: str
    role: str
    builder_mode: str
    engine: str
    requested_packages_json: list[Any]
    resolved_packages_json: list[Any]
    conflict_report_json: dict[str, Any]
    has_uci_defaults: bool = False
    uci_defaults_size_bytes: int | None = None
    asu_request_hash: str | None
    status: BuildStatus | str
    artifacts_json: list[Any]
    qemu_run_id: str | None
    created_at: datetime
