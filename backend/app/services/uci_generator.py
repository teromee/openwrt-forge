from __future__ import annotations

import shlex
from pathlib import Path

from jinja2 import Environment, FileSystemLoader

from app.schemas.builds import UciGenerateRequest, UciGenerateResponse
from app.schemas.enums import DeviceRole
from app.schemas.presets import ROLE_PRESETS


def _safe_shquote(value: object) -> str:
    text = str(value)
    if "\x00" in text or "\n" in text or "\r" in text:
        raise ValueError("Control characters and newlines are not permitted in UCI scalar values.")
    return shlex.quote(text)


class UciGeneratorService:
    """Renders OpenWrt /etc/uci-defaults/99-forge-bootstrap scripts with embedded forge-agent."""

    def __init__(self, agent_dir: Path, max_asu_bytes: int = 20480) -> None:
        self.agent_dir = agent_dir
        self.max_asu_bytes = max_asu_bytes
        self.env = Environment(
            loader=FileSystemLoader(str(agent_dir)),
            autoescape=False,
            trim_blocks=True,
            lstrip_blocks=True,
        )
        self.env.filters["shquote"] = _safe_shquote

    def generate(self, req: UciGenerateRequest) -> UciGenerateResponse:
        template = self.env.get_template("99-forge-bootstrap.sh.j2")
        agent_script = (self.agent_dir / "forge-agent.sh").read_text(encoding="utf-8").strip()
        agent_init = (self.agent_dir / "forge-agent.init").read_text(encoding="utf-8").strip()

        disabled_services = req.disabled_services
        if disabled_services is None and req.role in ROLE_PRESETS:
            disabled_services = list(ROLE_PRESETS[req.role].disabled_services)
        disabled_services = disabled_services or []

        configured_radios: list[str] = []
        for ssid in req.wireless:
            if ssid.radio not in configured_radios:
                configured_radios.append(ssid.radio)
        if (
            req.role in (DeviceRole.MESH_NODE, DeviceRole.MESH_ROUTER)
            and req.mesh
            and req.mesh.mesh_id
            and req.mesh.radio not in configured_radios
        ):
            configured_radios.append(req.mesh.radio)

        rendered = template.render(
            role=req.role.value,
            hostname=req.hostname,
            timezone=req.timezone,
            country_code=req.country_code.upper(),
            network=req.network,
            wireless=req.wireless,
            mesh=req.mesh,
            configured_radios=configured_radios,
            adoption=req.adoption,
            adoption_enabled=req.adoption.is_enabled,
            admin_username=req.admin_username.strip() or "root",
            admin_password=req.admin_password,
            root_password=req.root_password,
            ssh_authorized_key=req.ssh_authorized_key.strip(),
            disabled_services=disabled_services,
            agent_script=agent_script,
            agent_init=agent_init,
        )

        # Ensure Unix LF line endings for OpenWrt /bin/sh compatibility
        script = rendered.replace("\r\n", "\n").strip() + "\n"
        size_bytes = len(script.encode("utf-8"))
        fits_asu_limit = size_bytes <= self.max_asu_bytes

        warnings: list[str] = []
        if not fits_asu_limit:
            warnings.append(
                f"Generated UCI defaults script is {size_bytes} bytes, exceeding ASU's "
                f"{self.max_asu_bytes}-byte limit. Use Local Docker ImageBuilder or trim comments."
            )
        if req.adoption.is_enabled and not req.adoption.controller_url:
            warnings.append("No controller_url specified; device will not auto-inform after boot.")

        return UciGenerateResponse(
            script=script,
            size_bytes=size_bytes,
            max_asu_bytes=self.max_asu_bytes,
            fits_asu_limit=fits_asu_limit,
            warnings=warnings,
        )
