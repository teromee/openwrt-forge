from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.enums import DeviceRole


class RolePreset(BaseModel):
    id: DeviceRole
    display_name: str
    summary: str
    routing_enabled: bool
    dhcp_dns_enabled: bool
    firewall_enabled: bool
    vlan_aware: bool
    mesh_enabled: bool
    add_packages: list[str] = Field(default_factory=list)
    optional_packages: list[str] = Field(default_factory=list)
    remove_packages: list[str] = Field(default_factory=list)
    disabled_services: list[str] = Field(default_factory=list)


ROLE_PRESETS: dict[DeviceRole, RolePreset] = {
    DeviceRole.ROUTER: RolePreset(
        id=DeviceRole.ROUTER,
        display_name="Router (Gateway)",
        summary="Full WAN/LAN NAT gateway with DHCP, DNS, firewall4, and LuCI.",
        routing_enabled=True,
        dhcp_dns_enabled=True,
        firewall_enabled=True,
        vlan_aware=False,
        mesh_enabled=False,
        add_packages=["luci", "curl", "ca-bundle"],
        optional_packages=["luci-app-sqm", "sqm-scripts"],
        remove_packages=[],
        disabled_services=[],
    ),
    DeviceRole.DUMB_AP: RolePreset(
        id=DeviceRole.DUMB_AP,
        display_name="Dumb Wireless Access Point",
        summary="Bridged L2 AP with DHCP/DNS/firewall disabled and 802.11r/k/v roaming support.",
        routing_enabled=False,
        dhcp_dns_enabled=False,
        firewall_enabled=False,
        vlan_aware=False,
        mesh_enabled=False,
        add_packages=["luci", "curl", "ca-bundle", "wpad-mbedtls"],
        optional_packages=["usteer"],
        remove_packages=["wpad-basic-mbedtls"],
        disabled_services=["dnsmasq", "odhcpd", "firewall"],
    ),
    DeviceRole.SMART_AP: RolePreset(
        id=DeviceRole.SMART_AP,
        display_name="Smart Wireless Access Point",
        summary="802.1Q VLAN-aware AP with multi-SSID bindings, guest isolation, and usteer band steering.",
        routing_enabled=False,
        dhcp_dns_enabled=False,
        firewall_enabled=False,
        vlan_aware=True,
        mesh_enabled=False,
        add_packages=["luci", "curl", "ca-bundle", "wpad-mbedtls", "usteer"],
        optional_packages=["hostapd-utils"],
        remove_packages=["wpad-basic-mbedtls"],
        disabled_services=["dnsmasq", "odhcpd", "firewall"],
    ),
    DeviceRole.MESH_NODE: RolePreset(
        id=DeviceRole.MESH_NODE,
        display_name="Mesh Node (Satellite)",
        summary="Encrypted 802.11s SAE mesh satellite bridged to local AP/LAN with optional batman-adv.",
        routing_enabled=False,
        dhcp_dns_enabled=False,
        firewall_enabled=False,
        vlan_aware=False,
        mesh_enabled=True,
        add_packages=["luci", "curl", "ca-bundle", "wpad-mesh-mbedtls"],
        optional_packages=["kmod-batman-adv", "batctl-full"],
        remove_packages=["wpad-basic-mbedtls", "wpad-mbedtls"],
        disabled_services=["dnsmasq", "odhcpd", "firewall"],
    ),
    DeviceRole.MESH_ROUTER: RolePreset(
        id=DeviceRole.MESH_ROUTER,
        display_name="Mesh Router (Root Gateway)",
        summary="WAN NAT gateway + DHCP/DNS combined with encrypted 802.11s/batman-adv mesh root.",
        routing_enabled=True,
        dhcp_dns_enabled=True,
        firewall_enabled=True,
        vlan_aware=False,
        mesh_enabled=True,
        add_packages=["luci", "curl", "ca-bundle", "wpad-mesh-mbedtls"],
        optional_packages=["kmod-batman-adv", "batctl-full", "luci-app-sqm"],
        remove_packages=["wpad-basic-mbedtls", "wpad-mbedtls"],
        disabled_services=[],
    ),
}
