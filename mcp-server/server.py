from __future__ import annotations

import asyncio
import json
import os
import re
import sys
from typing import Any
from urllib.parse import quote

import httpx
from mcp.server.fastmcp import FastMCP

FORGE_API_URL = os.environ.get("FORGE_API_URL", "http://127.0.0.1:8000").rstrip("/")
FORGE_OPERATOR_API_KEY = (
    os.environ.get("FORGE_OPERATOR_API_KEY") or os.environ.get("FORGE_API_KEY") or ""
).strip()
MCP_HOST = os.environ.get("MCP_HOST", "127.0.0.1")
MCP_PORT = int(os.environ.get("MCP_PORT", "8002"))

_DANGEROUS_FLASH_RE = re.compile(
    r"((?:^|[;&|(`]\s*)(?:/[\w/.-]*/)?mtd(?:\s|$)"
    r"|\b(nand|sf|mmc)\s+(erase|write|scrub|unlock)\b"
    r"|\bflash\s+-|\bfis\s+(write|create|init|erase|delete)\b"
    r"|\bmtd\s+(?:-[a-zA-Z]|erase|write|unlock|fixtrx|fixseama|jffs2write)\b"
    r"|\b(sysupgrade|firstboot|jffs2reset|ubiformat|ubiupdatevol|flashcp|nandwrite|flash_erase|saveenv|fw_setenv|env\s+save)\b"
    r"|\brm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(?:\s|$)"
    r"|\bdd\b.*\bof\s*=\s*/dev/"
    r"|>\s*/dev/"
    r"|/dev/(mtd|ubi|mmcblk|sd[a-z]))",
    re.IGNORECASE,
)

mcp = FastMCP("openwrt-forge", host=MCP_HOST, port=MCP_PORT)


def _q(segment: str) -> str:
    return quote(str(segment).strip(), safe="")


async def _api_request(
    method: str,
    path: str,
    *,
    params: dict[str, Any] | None = None,
    json_body: dict[str, Any] | None = None,
    timeout: float = 60.0,
) -> Any:
    url = f"{FORGE_API_URL}{path}"
    headers: dict[str, str] = {}
    if FORGE_OPERATOR_API_KEY:
        headers["X-Forge-API-Key"] = FORGE_OPERATOR_API_KEY
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.request(
            method, url, params=params, json=json_body, headers=headers or None
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Forge API {method} {path} failed ({resp.status_code}): {resp.text[:400]}")
        if resp.status_code == 204:
            return {"status": "deleted"}
        return resp.json()


# ---------------------------------------------------------------------------
# Hardware & Metadata Tools (ToH + ASU + Role Presets)
# ---------------------------------------------------------------------------


@mcp.tool()
async def toh_search_hardware(
    query: str,
    brand: str | None = None,
    model: str | None = None,
    version: str | None = None,
    fcc_id: str | None = None,
    chipset: str | None = None,
    min_flash_mb: float | None = None,
    min_ram_mb: float | None = None,
    limit: int = 10,
) -> dict[str, Any]:
    """Fuzzy-search the cached OpenWrt Table of Hardware (ToH) by brand, model, chipset, or FCC ID."""
    terms = [t for t in (query, brand, model, version, fcc_id, chipset) if t]
    combined = " ".join(terms).strip()
    data = await _api_request("GET", "/api/v1/toh/search", params={"q": combined, "limit": max(limit, 25)})
    matches = list(data.get("matches", []))
    if min_flash_mb is not None:
        matches = [m for m in matches if (m.get("flash_mb") or 0) >= min_flash_mb]
    if min_ram_mb is not None:
        matches = [m for m in matches if (m.get("ram_mb") or 0) >= min_ram_mb]
    return {
        "total_cached": data.get("total_cached", 0),
        "query": combined,
        "matches": matches[:limit],
    }


@mcp.tool()
async def toh_get_device_details(device_id_or_profile: str) -> dict[str, Any]:
    """Look up complete OpenWrt Table of Hardware specs and ASU target/profile mapping for a router."""
    query = device_id_or_profile.replace("_", " ").replace("-", " ")
    data = await _api_request("GET", "/api/v1/toh/search", params={"q": query, "limit": 5})
    matches = data.get("matches", [])
    if not matches:
        return {"found": False, "query": device_id_or_profile, "matches": []}
    best = matches[0]
    target = f"{best.get('target', '')}/{best.get('subtarget', '')}".strip("/")
    return {
        "found": True,
        "device": best,
        "asu_target": target,
        "asu_profile": best.get("asu_profile", ""),
        "profile_status": best.get("profile_status", "unverified"),
        "candidate_profiles": best.get("candidate_profiles", []),
        "alternatives": matches[1:],
    }


@mcp.tool()
async def list_openwrt_versions_and_profiles(
    version: str | None = None,
    target: str | None = None,
) -> dict[str, Any]:
    """List available OpenWrt release branches (25.12 apk, 24.10 opkg, SNAPSHOT) and optional target profiles."""
    releases = await _api_request("GET", "/api/v1/asu/releases")
    result: dict[str, Any] = {"releases": releases}
    if version and target is not None:
        raw_target = target.strip()
        if not raw_target or raw_target.startswith("/") or raw_target.endswith("/"):
            raise ValueError(f"Invalid target {target!r}; expected 'target/subtarget'.")
        parts = raw_target.split("/")
        if len(parts) != 2 or not parts[0].strip() or not parts[1].strip():
            suggestions: list[str] = []
            if len(parts) == 1 and parts[0].strip():
                prefix = f"{parts[0].strip().lower()}/"
                try:
                    overview = await _api_request("GET", "/api/v1/asu/overview")
                    for branch in (overview.get("branches") or {}).values():
                        for cand in branch.get("targets") or []:
                            if isinstance(cand, str) and cand.lower().startswith(prefix):
                                suggestions.append(cand)
                    suggestions = sorted(set(suggestions))[:8]
                except RuntimeError:
                    pass
            hint = f" Available subtargets: {', '.join(suggestions)}." if suggestions else ""
            raise ValueError(f"Invalid target {target!r}; expected 'target/subtarget'.{hint}")
        target_name = parts[0].strip()
        subtarget_name = parts[1].strip()
        result["target_profiles"] = await _api_request(
            "GET",
            f"/api/v1/asu/profiles/{_q(version)}/{_q(target_name)}/{_q(subtarget_name)}",
        )
    return result


@mcp.tool()
async def list_role_presets() -> list[dict[str, Any]]:
    """Return the 5 built-in OpenWrt Forge device roles (router, dumb_ap, smart_ap, mesh_node, mesh_router)."""
    return await _api_request("GET", "/api/v1/builder/roles")


# ---------------------------------------------------------------------------
# Package Conflict Resolution, UCI Config & Firmware Build Tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def resolve_package_plan(
    version: str,
    target: str,
    profile: str,
    role: str | None = "router",
    use_batman_adv: bool = False,
    profile_default_packages: list[str] | None = None,
    defaults_completeness: str | None = None,
    add_packages: list[str] | None = None,
    remove_packages: list[str] | None = None,
    device_flash_mb: float | None = None,
) -> dict[str, Any]:
    """Run the OpenWrt Forge Conflict Resolution Engine and return the 3-bucket diff plan and flash estimate."""
    body: dict[str, Any] = {
        "openwrt_version": version,
        "target": target,
        "profile": profile,
        "role": role,
        "use_batman_adv": use_batman_adv,
        "profile_default_packages": profile_default_packages or [],
        "add_packages": add_packages or [],
        "remove_packages": remove_packages or [],
        "device_flash_mb": device_flash_mb,
        "diff_packages": True,
    }
    if defaults_completeness is not None:
        body["defaults_completeness"] = defaults_completeness
    return await _api_request(
        "POST",
        "/api/v1/builder/resolve",
        json_body=body,
    )


@mcp.tool()
async def generate_firmware_config(
    role: str = "router",
    hostname: str = "forge-node-01",
    site_id: str = "",
    controller_url: str = "http://10.0.2.2:8000",
    enrollment_token: str = "",
    adoption_enabled: bool = True,
    ssid: str = "OpenWrt-Forge",
    wifi_encryption: str = "sae-mixed",
    wifi_key: str = "",
    lan_proto: str = "static",
    lan_ip: str = "192.168.1.1",
    country_code: str = "US",
) -> dict[str, Any]:
    """Generate and validate an OpenWrt /etc/uci-defaults/99-forge-bootstrap script against ASU's byte limit."""
    return await _api_request(
        "POST",
        "/api/v1/builder/generate-uci",
        json_body={
            "role": role,
            "hostname": hostname,
            "country_code": country_code,
            "network": {
                "lan_proto": lan_proto,
                "lan_ip": lan_ip,
                "lan_netmask": "255.255.255.0",
            },
            "wireless": [
                {
                    "radio": "radio0",
                    "ssid": ssid,
                    "encryption": wifi_encryption,
                    "key": "" if wifi_encryption == "none" else wifi_key,
                    "network": "lan",
                }
            ]
            if ssid
            else [],
            "adoption": {
                "enabled": adoption_enabled,
                "site_id": site_id,
                "controller_url": controller_url if adoption_enabled else "",
                "enrollment_token": enrollment_token if adoption_enabled else "",
                "auto_adopt": adoption_enabled,
            },
        },
    )


@mcp.tool()
async def build_firmware_image(
    version: str,
    target: str,
    profile: str,
    role: str | None = "router",
    add_packages: list[str] | None = None,
    remove_packages: list[str] | None = None,
    uci_defaults: str | None = None,
    selected_image_types: list[str] | None = None,
    wait: bool = False,
) -> dict[str, Any]:
    """Submit a firmware build to OpenWrt ASU and optionally wait for artifacts and SHA-256 checksums."""
    created = await _api_request(
        "POST",
        "/api/v1/builds",
        json_body={
            "openwrt_version": version,
            "target": target,
            "profile": profile,
            "role": role,
            "builder_mode": "advanced",
            "engine": "asu",
            "add_packages": add_packages or [],
            "remove_packages": remove_packages or [],
            "custom_uci_defaults": uci_defaults,
            "selected_image_types": selected_image_types or ["sysupgrade", "squashfs"],
            "run_qemu_preflight": False,
        },
    )
    if not wait:
        return created

    build_id = created["id"]
    for _ in range(120):
        current = await _api_request("GET", f"/api/v1/builds/{_q(build_id)}")
        if current.get("status") in ("succeeded", "failed"):
            return current
        await asyncio.sleep(2.0)
    return await _api_request("GET", f"/api/v1/builds/{_q(build_id)}")


# ---------------------------------------------------------------------------
# Tier 1 QEMU & Tier 2 HIL Verification Tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def run_qemu_verification(
    build_id: str,
    arch: str = "x86_64",
    run_adoption_check: bool | None = None,
    wait: bool = True,
) -> dict[str, Any]:
    """Run Tier 1 Docker QEMU generic boot verification (6-point suite) on a completed firmware build."""
    body: dict[str, Any] = {"qemu_arch": "aarch64" if arch == "aarch64" else "x86_64"}
    if run_adoption_check is not None:
        body["run_adoption_check"] = run_adoption_check
    run = await _api_request("POST", f"/api/v1/builds/{_q(build_id)}/qemu-verify", json_body=body)
    if not wait:
        return run

    run_id = run["id"]
    for _ in range(120):
        current = await _api_request("GET", f"/api/v1/qemu/runs/{_q(run_id)}")
        if current.get("status") in ("passed", "failed", "timed_out", "stopped"):
            return current
        await asyncio.sleep(2.0)
    return await _api_request("GET", f"/api/v1/qemu/runs/{_q(run_id)}")


@mcp.tool()
async def hil_list_benches() -> dict[str, Any]:
    """List registered SoC-agnostic physical UART/TFTP HIL test benches and host bridge status."""
    benches = await _api_request("GET", "/api/v1/hil/benches")
    bridge = await _api_request("GET", "/api/v1/hil/bridge/status")
    return {
        "bridge": bridge,
        "benches": benches,
    }


@mcp.tool()
async def hil_run_hardware_verification(
    build_id: str,
    bench_id: str,
    boot_mode: str = "initramfs_ram_only",
    run_wifi_checks: bool = True,
    run_adoption_check: bool | None = None,
    wait: bool = False,
) -> dict[str, Any]:
    """Run Tier 2 RAM-only UART/TFTP verification (9-point suite) on any physical OpenWrt HIL bench (U-Boot/CFE/RedBoot/custom)."""
    if boot_mode != "initramfs_ram_only":
        return {
            "status": "blocked",
            "reason": "Flash writes are disabled by default; use boot_mode='initramfs_ram_only'.",
        }
    body: dict[str, Any] = {
        "bench_id": bench_id,
        "boot_mode": "initramfs_ram_only",
        "run_wifi_checks": run_wifi_checks,
    }
    if run_adoption_check is not None:
        body["run_adoption_check"] = run_adoption_check

    run = await _api_request("POST", f"/api/v1/builds/{_q(build_id)}/hil-verify", json_body=body)
    if not wait:
        return run

    run_id = run["id"]
    for _ in range(150):
        current = await _api_request("GET", f"/api/v1/hil/runs/{_q(run_id)}")
        if current.get("status") in ("passed", "failed", "timed_out", "stopped"):
            return current
        await asyncio.sleep(2.0)
    return await _api_request("GET", f"/api/v1/hil/runs/{_q(run_id)}")


@mcp.tool()
async def hil_send_uart_command(
    bench_id: str,
    command: str,
    timeout_sec: int = 15,
) -> dict[str, Any]:
    """Execute a guarded diagnostic shell command over UART on an active HIL bench (blocks flash-write commands)."""
    if _DANGEROUS_FLASH_RE.search(command):
        return {
            "status": "blocked",
            "blocked": True,
            "bench_id": bench_id,
            "reason": "Safety guardrail blocked destructive flash/erase command over UART.",
        }
    return await _api_request(
        "POST",
        f"/api/v1/hil/benches/{_q(bench_id)}/uart-command",
        json_body={"command": command, "timeout_sec": timeout_sec},
    )


# ---------------------------------------------------------------------------
# Fleet Adoption Controller & Topology Tools
# ---------------------------------------------------------------------------


@mcp.tool()
async def controller_list_sites() -> list[dict[str, Any]]:
    """List configured OpenWrt Forge Fleet Controller sites and auto-adopt settings."""
    return await _api_request("GET", "/api/v1/sites")


@mcp.tool()
async def controller_list_devices(
    site_id: str | None = None,
    adoption_state: str | None = None,
) -> list[dict[str, Any]]:
    """List discovered, pending, and adopted OpenWrt devices with telemetry and config sync status."""
    params: dict[str, Any] = {}
    if site_id:
        params["site_id"] = site_id
    if adoption_state:
        params["adoption_state"] = adoption_state
    return await _api_request("GET", "/api/v1/devices", params=params)


@mcp.tool()
async def controller_adopt_device(
    device_id: str,
    role: str | None = None,
    hostname: str | None = None,
    template_id: str | None = None,
) -> dict[str, Any]:
    """Approve adoption of a pending OpenWrt router and optionally assign its role and Config Template."""
    body: dict[str, Any] = {}
    if role:
        body["role"] = role
    if hostname:
        body["hostname"] = hostname
    if template_id:
        body["template_id"] = template_id
    return await _api_request("POST", f"/api/v1/devices/{_q(device_id)}/adopt", json_body=body)


@mcp.tool()
async def controller_push_config(
    device_id: str,
    template_id: str | None = None,
    note: str = "",
) -> dict[str, Any]:
    """Queue a new UCI configuration revision for an adopted OpenWrt device (with 45s safe rollback)."""
    body: dict[str, Any] = {"note": note}
    if template_id:
        body["template_id"] = template_id
    return await _api_request("POST", f"/api/v1/devices/{_q(device_id)}/push-config", json_body=body)


@mcp.tool()
async def controller_get_topology(site_id: str | None = None) -> dict[str, Any]:
    """Return the live UniFi-like Fleet Network Topology graph (sites, nodes, uplink edges, and summary)."""
    params = {"site_id": site_id} if site_id else None
    return await _api_request("GET", "/api/v1/fleet/topology", params=params)


# ---------------------------------------------------------------------------
# MCP Resources
# ---------------------------------------------------------------------------


@mcp.resource("openwrt://toh/stats")
async def resource_toh_stats() -> str:
    """OpenWrt Table of Hardware cache statistics and freshness metadata."""
    data = await _api_request("GET", "/api/v1/toh/status")
    return json.dumps(data, indent=2)


@mcp.resource("openwrt://builds/{build_id}")
async def resource_build_details(build_id: str) -> str:
    """Full firmware build manifest, conflict report, and artifact metadata."""
    data = await _api_request("GET", f"/api/v1/builds/{_q(build_id)}")
    return json.dumps(data, indent=2)


@mcp.resource("openwrt://qemu/{run_id}/console")
async def resource_qemu_console(run_id: str) -> str:
    """Complete serial console transcript for a QEMU verification run."""
    data = await _api_request("GET", f"/api/v1/qemu/runs/{_q(run_id)}/console")
    return str(data.get("console", ""))


@mcp.resource("openwrt://hil/{run_id}/uart")
async def resource_hil_uart(run_id: str) -> str:
    """Captured UART transcript for a physical HIL verification run."""
    data = await _api_request("GET", f"/api/v1/hil/runs/{_q(run_id)}/uart")
    return str(data.get("uart", ""))


@mcp.resource("openwrt://fleet/topology")
async def resource_fleet_topology() -> str:
    """Live JSON graph of fleet sites, devices, roles, and wired/mesh uplinks."""
    data = await _api_request("GET", "/api/v1/fleet/topology")
    return json.dumps(data, indent=2)


def main() -> None:
    if "--stdio" in sys.argv:
        mcp.run(transport="stdio")
    else:
        mcp.run(transport="streamable-http")


if __name__ == "__main__":
    main()
