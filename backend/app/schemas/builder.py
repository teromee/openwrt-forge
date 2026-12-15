from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from app.schemas.enums import DeviceRole, PackageManagerType


class PackageMeta(BaseModel):
    name: str
    version: str = ""
    depends: list[str] = Field(default_factory=list)
    provides: list[str] = Field(default_factory=list)
    conflicts: list[str] = Field(default_factory=list)
    installed_size_bytes: int | None = None
    description: str = ""
    section: str = ""


class ProfileCandidate(BaseModel):
    id: str
    label: str
    layout: str = ""


class TohDevice(BaseModel):
    brand: str = ""
    model: str = ""
    version: str = ""
    target: str = ""
    subtarget: str = ""
    package_architecture: str = ""
    flash_mb: float | None = None
    ram_mb: float | None = None
    wlan_hardware: str = ""
    fcc_id: str = ""
    supported_current_rel: str = ""
    device_page: str = ""
    comments: str = ""
    installation_method: str = ""
    recovery_method: str = ""
    asu_profile: str = ""
    install_layout: str = ""
    reviewed_release: str = ""
    profile_status: Literal["verified", "ambiguous", "unverified"] = "unverified"
    candidate_profiles: list[ProfileCandidate] = Field(default_factory=list)
    score: float = 0.0
    warnings: list[str] = Field(default_factory=list)

    @property
    def full_target(self) -> str:
        if self.target and self.subtarget:
            return f"{self.target}/{self.subtarget}"
        return self.target


class ProfileLookupResponse(BaseModel):
    status: Literal[
        "verified",
        "ambiguous",
        "unsupported_in_release",
        "offline_unverified",
    ]
    profile: str = ""
    target: str = ""
    arch_packages: str = ""
    default_packages: list[str] = Field(default_factory=list)
    candidates: list[ProfileCandidate] = Field(default_factory=list)
    detail: str = ""


class TohSearchResponse(BaseModel):
    total_cached: int
    matches: list[TohDevice]


class PackageConflictRemoval(BaseModel):
    removed_package: str
    replaced_by: str
    reason: str


class HardConflict(BaseModel):
    package_a: str
    package_b: str
    reason: str
    options: list[str] = Field(default_factory=list)


class FlashEstimate(BaseModel):
    estimated_added_kb: int
    estimated_removed_kb: int
    net_delta_kb: int
    device_flash_mb: float | None = None
    warnings: list[str] = Field(default_factory=list)


class PackageResolveRequest(BaseModel):
    openwrt_version: str = "25.12.0"
    target: str = ""
    profile: str = ""
    role: DeviceRole | None = None
    profile_default_packages: list[str] = Field(default_factory=list)
    defaults_completeness: Literal["unknown", "partial", "complete"] | None = None
    use_batman_adv: bool = False
    add_packages: list[str] = Field(default_factory=list)
    remove_packages: list[str] = Field(default_factory=list)
    device_flash_mb: float | None = None
    diff_packages: bool = True


class PackageResolveResponse(BaseModel):
    openwrt_version: str
    package_manager: PackageManagerType
    role: DeviceRole | None = None
    defaults_completeness: Literal["unknown", "partial", "complete"] = "unknown"
    resolution_source: Literal["versioned_index", "builtin_rules_estimate"] = "builtin_rules_estimate"
    resolution_note: str = ""
    keeping: list[str] = Field(default_factory=list)
    adding: list[str] = Field(default_factory=list)
    auto_dependencies: list[str] = Field(default_factory=list)
    removing_due_to_conflict: list[PackageConflictRemoval] = Field(default_factory=list)
    explicitly_removed: list[str] = Field(default_factory=list)
    hard_conflicts: list[HardConflict] = Field(default_factory=list)
    disabled_services: list[str] = Field(default_factory=list)
    final_asu_packages: list[str] = Field(default_factory=list)
    flash_estimate: FlashEstimate
    can_build: bool = True
