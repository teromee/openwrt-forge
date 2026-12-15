from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from app.schemas.builds import (
    AdoptionBindingConfig,
    MeshConfig,
    NetworkConfig,
    UciGenerateRequest,
    VlanEntry,
    WirelessSsidConfig,
)
from app.schemas.enums import DeviceRole
from app.services.uci_generator import UciGeneratorService

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"


@pytest.mark.parametrize(
    "role",
    [
        DeviceRole.ROUTER,
        DeviceRole.DUMB_AP,
        DeviceRole.SMART_AP,
        DeviceRole.MESH_NODE,
        DeviceRole.MESH_ROUTER,
    ],
)
def test_generate_uci_for_all_5_roles_fits_asu_limit(role: DeviceRole) -> None:
    svc = UciGeneratorService(agent_dir=AGENT_DIR, max_asu_bytes=20480)
    req = UciGenerateRequest(
        role=role,
        hostname=f"forge-{role.value.replace('_', '-')}",
        timezone="America/Los_Angeles",
        country_code="US",
        network=NetworkConfig(
            lan_proto="static",
            lan_ip="192.168.10.2",
            gateway="192.168.10.1",
            vlans=[VlanEntry(vlan_id=10, name="corp", ports=["lan1:t", "lan2:u*"])],
        ),
        wireless=[
            WirelessSsidConfig(
                radio="radio0",
                ssid="ForgeCorp",
                encryption="sae-mixed",
                key="supersecretpass",
                isolate=(role == DeviceRole.SMART_AP),
                fast_roaming=True,
            )
        ],
        mesh=MeshConfig(
            radio="radio1",
            mesh_id="forge-mesh-01",
            mesh_key="meshsecretkey",
            use_batman_adv=True,
        ),
        adoption=AdoptionBindingConfig(
            site_id="site-123",
            controller_url="http://192.168.10.5:8000",
            enrollment_token="tok_abc123",
            auto_adopt=True,
        ),
    )

    res = svc.generate(req)
    assert res.fits_asu_limit is True
    assert res.size_bytes < 20480
    subprocess.run(["sh", "-n"], input=res.script, text=True, check=True)
    assert "#!/bin/sh" in res.script
    assert "/usr/bin/forge-agent" in res.script
    assert "/etc/init.d/forge-agent enable" in res.script
    assert "http://192.168.10.5:8000" in res.script

    if role == DeviceRole.DUMB_AP:
        assert "dhcp.lan.ignore='1'" in res.script
        assert '"/etc/init.d/dnsmasq" disable' in res.script
    if role == DeviceRole.SMART_AP:
        assert "vlan_filtering='1'" in res.script
        assert "/etc/init.d/usteer enable" in res.script
        assert "isolate='1'" in res.script
    if role in (DeviceRole.MESH_NODE, DeviceRole.MESH_ROUTER):
        assert "wireless.forge_mesh.mode='mesh'" in res.script
        assert "wireless.forge_mesh.encryption='sae'" in res.script
        assert "network.bat0.proto='batadv'" in res.script
        expected_gw = "server" if role == DeviceRole.MESH_ROUTER else "client"
        assert f"network.bat0.gw_mode={expected_gw}" in res.script or f"'{expected_gw}'" in res.script


def test_uci_generator_rejects_newline_injection() -> None:
    svc = UciGeneratorService(agent_dir=AGENT_DIR)
    req = UciGenerateRequest(
        role=DeviceRole.ROUTER,
        hostname="bad\nhost",
    )
    with pytest.raises(ValueError, match="newlines"):
        svc.generate(req)


def test_uci_request_rejects_shell_injection_vectors_and_escapes_json() -> None:
    with pytest.raises(ValueError, match="admin_username"):
        UciGenerateRequest(admin_username='root"; reboot #')

    with pytest.raises(ValueError, match="Radio identifier"):
        WirelessSsidConfig(radio="radio0; rm -rf /")

    with pytest.raises(ValueError, match="service name"):
        UciGenerateRequest(disabled_services=["dnsmasq", "../etc/passwd"])

    with pytest.raises(ValueError, match="heredoc delimiter"):
        UciGenerateRequest(ssh_authorized_key="ssh-ed25519 AAAA...\nEOF_SSH\nreboot")

    svc = UciGeneratorService(agent_dir=AGENT_DIR, max_asu_bytes=20480)
    res = svc.generate(
        UciGenerateRequest(
            role=DeviceRole.ROUTER,
            admin_username="forgeadmin",
            admin_password="StrongPassword123!",
        )
    )
    assert res.fits_asu_limit is True
    assert "printf '%s:x:1000:\\n' forgeadmin >> /etc/group" in res.script
    assert "printf '%s:x:1000:1000:Forge Admin:/home/%s:/bin/ash\\n' forgeadmin forgeadmin >> /etc/passwd" in res.script
    assert "uci add_list rpcd.forge_admin.read='luci-base'" in res.script
    assert "uci add_list rpcd.forge_admin.write='luci-mod-system'" in res.script
    assert "rpcd.forge_admin.read='*'" not in res.script
    assert "rpcd.forge_admin.write='*'" not in res.script
    assert "json_esc()" in res.script

    default_res = svc.generate(
        UciGenerateRequest(
            role=DeviceRole.ROUTER,
            admin_username="root",
            admin_password="RootOnlyPassword123!",
        )
    )
    assert "passwd root" in default_res.script
    assert "/etc/passwd" not in default_res.script
    assert "rpcd.forge_admin" not in default_res.script

    with pytest.raises(ValueError, match="root_password and admin_password must differ"):
        UciGenerateRequest(
            admin_username="opsadmin",
            admin_password="SharedPassword123!",
            root_password="SharedPassword123!",
        )

