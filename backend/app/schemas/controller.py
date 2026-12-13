from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class AgentInformRequest(BaseModel):
    mac_address: str = Field(min_length=11, max_length=17)
    hostname: str = Field(default="openwrt-node", max_length=128)
    site_id: str = ""
    role: str = "router"
    board_name: str = ""
    model: str = ""
    openwrt_version: str = "unknown"
    ip_address: str = ""
    enrollment_token: str = ""
    test_mode: bool = False
    config_version_applied: int | None = None
    uplink_type: str | None = None
    telemetry: dict[str, Any] = Field(default_factory=dict)


class AgentInformResponse(BaseModel):
    status: str
    adoption_state: str
    device_id: str | None = None
    device_secret: str | None = None
    config_version_desired: int = 1


class AgentConfigResponse(BaseModel):
    device_id: str
    config_version: int
    uci_batch: str
    sha256: str
    template_name: str | None = None


class AgentAckRequest(BaseModel):
    device_id: str
    config_version_applied: int = Field(ge=0)
    status: Literal["ok", "rolled_back", "error"]
    error_detail: str = ""


class AgentAckResponse(BaseModel):
    status: str
    adoption_state: str
    config_version_applied: int


class DeviceAdoptRequest(BaseModel):
    role: str | None = None
    hostname: str | None = None
    template_id: str | None = None
    uplink_device_id: str | None = None
    uplink_type: str | None = None


class DeviceUpdateRequest(BaseModel):
    hostname: str | None = Field(default=None, min_length=1, max_length=128)
    role: str | None = None
    template_id: str | None = None
    clear_template: bool = False
    uplink_device_id: str | None = None
    uplink_type: str | None = None
    ip_address: str | None = None


class DevicePushConfigRequest(BaseModel):
    template_id: str | None = None
    note: str = ""


class DeviceRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    mac_address: str
    hostname: str
    site_id: str
    role: str
    template_id: str | None = None
    hardware_target: str
    hardware_profile: str
    openwrt_version: str
    firmware_build_id: str | None = None
    adoption_state: str
    ip_address: str | None
    uplink_device_id: str | None = None
    uplink_type: str
    config_version_desired: int
    config_version_applied: int
    last_seen_at: datetime | None
    telemetry_json: dict[str, Any]


class ConfigTemplateCreate(BaseModel):
    site_id: str
    name: str = Field(min_length=1, max_length=128)
    role: str = "router"
    network_schema_json: dict[str, Any] = Field(default_factory=dict)
    wireless_schema_json: dict[str, Any] = Field(default_factory=dict)
    mesh_schema_json: dict[str, Any] = Field(default_factory=dict)


class ConfigTemplateUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=128)
    role: str | None = None
    network_schema_json: dict[str, Any] | None = None
    wireless_schema_json: dict[str, Any] | None = None
    mesh_schema_json: dict[str, Any] | None = None


class ConfigTemplateRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    site_id: str
    name: str
    role: str
    network_schema_json: dict[str, Any]
    wireless_schema_json: dict[str, Any]
    mesh_schema_json: dict[str, Any]
    version: int
    updated_at: datetime
    assigned_device_count: int = 0


class AdoptionEventRead(BaseModel):
    id: int
    device_id: str | None = None
    device_hostname: str | None = None
    event_type: str
    severity: str
    payload_json: dict[str, Any]
    created_at: datetime


class TopologyNode(BaseModel):
    id: str
    hostname: str
    mac_address: str
    site_id: str
    site_name: str
    role: str
    adoption_state: str
    ip_address: str | None = None
    openwrt_version: str
    hardware_profile: str
    template_id: str | None = None
    template_name: str | None = None
    uplink_device_id: str | None = None
    uplink_type: str = "unknown"
    config_version_desired: int
    config_version_applied: int
    tier: Literal["gateway", "downstream"]
    last_seen_at: datetime | None = None
    telemetry_json: dict[str, Any] = Field(default_factory=dict)


class TopologyEdge(BaseModel):
    source: str
    target: str
    link_type: str = "wired"
    inferred: bool = False


class FleetTopologyResponse(BaseModel):
    sites: list[dict[str, Any]]
    nodes: list[TopologyNode]
    edges: list[TopologyEdge]
    summary: dict[str, int]
