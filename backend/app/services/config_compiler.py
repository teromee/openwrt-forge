from __future__ import annotations

import hashlib
import shlex
from typing import Any

from app.db.models import ConfigTemplate, Device, Site


def _uci_quote(value: object) -> str:
    text = str(value)
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ValueError("Control characters and newlines are not permitted in UCI batch values.")
    return shlex.quote(text)


def compile_device_uci_batch(
    device: Device,
    template: ConfigTemplate | None,
    site: Site | None,
) -> tuple[str, str]:
    """Compile a device + optional ConfigTemplate into a deterministic `uci batch` payload + SHA-256."""
    lines: list[str] = [
        f"set system.@system[0].hostname={_uci_quote(device.hostname)}",
    ]
    if site and site.timezone:
        lines.append(f"set system.@system[0].timezone={_uci_quote(site.timezone)}")

    lines.append(f"set forge.main.role={_uci_quote(device.role)}")

    if template is not None:
        net: dict[str, Any] = dict(template.network_schema_json or {})
        wifi: dict[str, Any] = dict(template.wireless_schema_json or {})
        mesh: dict[str, Any] = dict(template.mesh_schema_json or {})

        lan_proto = str(net.get("lan_proto", "")).strip()
        if lan_proto in ("static", "dhcp"):
            lines.append(f"set network.lan.proto={_uci_quote(lan_proto)}")
            if lan_proto == "static":
                if net.get("lan_ip"):
                    lines.append(f"set network.lan.ipaddr={_uci_quote(net['lan_ip'])}")
                if net.get("lan_netmask"):
                    lines.append(f"set network.lan.netmask={_uci_quote(net['lan_netmask'])}")
                if net.get("gateway"):
                    lines.append(f"set network.lan.gateway={_uci_quote(net['gateway'])}")
        if net.get("dns"):
            lines.append("delete network.lan.dns")
            lines.append(f"add_list network.lan.dns={_uci_quote(net['dns'])}")

        if wifi.get("ssid"):
            radio = str(wifi.get("radio", "radio0")).strip() or "radio0"
            enc = str(wifi.get("encryption", "sae-mixed")).strip() or "sae-mixed"
            lines.append("set wireless.forge_ap_0=wifi-iface")
            lines.append(f"set wireless.forge_ap_0.device={_uci_quote(radio)}")
            lines.append("set wireless.forge_ap_0.mode='ap'")
            lines.append("set wireless.forge_ap_0.network='lan'")
            lines.append(f"set wireless.forge_ap_0.ssid={_uci_quote(wifi['ssid'])}")
            lines.append(f"set wireless.forge_ap_0.encryption={_uci_quote(enc)}")
            if enc == "none":
                lines.append("delete wireless.forge_ap_0.key")
            elif wifi.get("key"):
                lines.append(f"set wireless.forge_ap_0.key={_uci_quote(wifi['key'])}")
            if wifi.get("isolate") is not None:
                lines.append(
                    f"set wireless.forge_ap_0.isolate={'1' if wifi['isolate'] else '0'}"
                )
            if wifi.get("fast_roaming") is not None:
                lines.append(
                    f"set wireless.forge_ap_0.ieee80211r={'1' if wifi['fast_roaming'] else '0'}"
                )

        country = str(wifi.get("country_code") or (site.country_code if site else "")).strip().upper()
        if len(country) == 2:
            lines.append(f"set wireless.radio0.country={_uci_quote(country)}")

        if mesh.get("mesh_id"):
            m_radio = str(mesh.get("radio", "radio1")).strip() or "radio1"
            lines.append("set wireless.forge_mesh=wifi-iface")
            lines.append(f"set wireless.forge_mesh.device={_uci_quote(m_radio)}")
            lines.append("set wireless.forge_mesh.mode='mesh'")
            lines.append(f"set wireless.forge_mesh.mesh_id={_uci_quote(mesh['mesh_id'])}")
            lines.append("set wireless.forge_mesh.encryption='sae'")
            if mesh.get("mesh_key"):
                lines.append(f"set wireless.forge_mesh.key={_uci_quote(mesh['mesh_key'])}")

    lines.append("commit")
    batch_text = "\n".join(lines) + "\n"
    digest = hashlib.sha256(batch_text.encode("utf-8")).hexdigest()
    return batch_text, digest
