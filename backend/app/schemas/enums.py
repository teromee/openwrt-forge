from __future__ import annotations

from enum import StrEnum


class DeviceRole(StrEnum):
    ROUTER = "router"
    DUMB_AP = "dumb_ap"
    SMART_AP = "smart_ap"
    MESH_NODE = "mesh_node"
    MESH_ROUTER = "mesh_router"


class AdoptionState(StrEnum):
    DISCOVERED = "discovered"
    PENDING_ADOPTION = "pending_adoption"
    ADOPTING = "adopting"
    ADOPTED = "adopted"
    PROVISIONING = "provisioning"
    ONLINE = "online"
    OFFLINE = "offline"
    DEGRADED = "degraded"
    ERROR = "error"


class BuildMode(StrEnum):
    SIMPLE = "simple"
    ADVANCED = "advanced"


class BuildEngine(StrEnum):
    ASU = "asu"
    LOCAL_IMAGEBUILDER = "local_imagebuilder"


class BuildStatus(StrEnum):
    QUEUED = "queued"
    BUILDING = "building"
    SUCCEEDED = "succeeded"
    FAILED = "failed"


class QemuRunStatus(StrEnum):
    QUEUED = "queued"
    BUILDING_TEST_IMAGE = "building_test_image"
    BOOTING = "booting"
    RUNNING_CHECKS = "running_checks"
    PASSED = "passed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"


class HilBootMode(StrEnum):
    INITRAMFS_RAM_ONLY = "initramfs_ram_only"
    SYSUPGRADE_FLASH = "sysupgrade_flash"


class HilRunStatus(StrEnum):
    QUEUED = "queued"
    BUILDING_INITRAMFS = "building_initramfs"
    AWAITING_POWER_CYCLE = "awaiting_power_cycle"
    TFTP_LOADING = "tftp_loading"
    BOOTING = "booting"
    RUNNING_CHECKS = "running_checks"
    PASSED = "passed"
    FAILED = "failed"
    TIMED_OUT = "timed_out"
    STOPPED = "stopped"


class PowerControlType(StrEnum):
    MANUAL = "manual"
    USB_RELAY = "usb_relay"
    TASMOTA_HTTP = "tasmota_http"
    SHELLY_HTTP = "shelly_http"


class PackageManagerType(StrEnum):
    APK = "apk"
    OPKG = "opkg"
