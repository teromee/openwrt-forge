from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class QemuRunCreate(BaseModel):
    qemu_arch: Literal["x86_64", "aarch64"] = "x86_64"
    run_adoption_check: bool | None = None
    timeout_sec: int = Field(default=180, ge=30, le=600)


class QemuRunRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: str
    build_id: str
    qemu_arch: str
    qemu_target: str
    shadow_packages_json: list[Any]
    filtered_hw_packages_json: list[Any]
    status: str
    boot_duration_sec: float | None
    checks_json: dict[str, Any]
    console_log_path: str | None
    started_at: datetime
    finished_at: datetime | None
