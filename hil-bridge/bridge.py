from __future__ import annotations

import asyncio
import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal, Protocol

import httpx
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

try:
    from tftp_server import EmbeddedTftpServer
except ImportError:  # pragma: no cover
    from .tftp_server import EmbeddedTftpServer  # type: ignore[no-redef]

app = FastAPI(title="OpenWrt Forge Host HIL Bridge", version="0.1.0")

_DANGEROUS_UART_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "mtd flash write/erase",
        re.compile(
            r"(?:^|[;&|(`]\s*)(?:/[\w/.-]*/)?mtd(?:\s|$)|\bmtd\s+(?:-[a-zA-Z]|write|erase|unlock|fixtrx|fixseama|jffs2write|refresh|verify)\b",
            re.IGNORECASE,
        ),
    ),
    ("ubiformat/ubi flash write", re.compile(r"\b(ubiformat|ubiupdatevol|ubirmvol|ubimkvol)\b", re.IGNORECASE)),
    ("sysupgrade/reset flash write", re.compile(r"\b(sysupgrade|firstboot|jffs2reset)\b", re.IGNORECASE)),
    ("flashcp/nandwrite", re.compile(r"\b(flashcp|nandwrite|flash_erase|flash_eraseall)\b", re.IGNORECASE)),
    ("U-Boot/CFE/RedBoot flash write", re.compile(r"(\b(nand|sf|mmc)\s+(write|erase|scrub)\b|\bflash\s+-|\bfis\s+(write|create|init|erase|delete)\b)", re.IGNORECASE)),
    ("U-Boot environment save", re.compile(r"\b(saveenv|fw_setenv|env\s+save)\b", re.IGNORECASE)),
    ("raw block/mtd device write", re.compile(r"(\bdd\b.*\bof\s*=\s*/dev/|>\s*/dev/)", re.IGNORECASE)),
    ("destructive filesystem wipe", re.compile(r"\b(mkfs|rm\s+-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*\s+/(\s|$))", re.IGNORECASE)),
)

_FLASH_CHIP_PATTERNS: tuple[re.Pattern[str], ...] = (
    # Common SPI-NAND chips (ESMT/Winbond/GigaDevice/Macronix/Toshiba/Fidelix/XTX/Dosilicon)
    re.compile(
        r"\b(F50L1G41LC|F50L1G41LB|W25N01GV|W25N01KV|GD5F1GQ5[A-Z0-9]*|MX35LF1GE4AB|MX35LF2GE4AD|TC58CVG0S3[A-Z0-9]*|F35SQA001G|XT26G01[A-Z0-9]*|DS35Q1GA[A-Z0-9]*)\b",
        re.IGNORECASE,
    ),
    # Common SPI-NOR chips (Winbond/Macronix/GigaDevice/Spansion/EON/Micron)
    re.compile(
        r"\b(w25q(?:64|128|256|512)[a-z0-9]*|mx25l(?:64|128|256|512)[a-z0-9]*|gd25q(?:64|128|256)[a-z0-9]*|s25fl(?:064|128|256)[a-z0-9]*|en25q(?:64|128)[a-z0-9]*|n25q(?:064|128|256)[a-z0-9]*)\b",
        re.IGNORECASE,
    ),
    re.compile(r"spi-nand[^:\n]*:\s*([A-Za-z0-9_.\- ]{4,64}?)(?:\s+SPI NAND|\s+\(|\n|$)", re.IGNORECASE),
    re.compile(r"spi-nor[^:\n]*:\s*([A-Za-z0-9_.\- ]{4,64}?)(?:\s+\(|\n|$)", re.IGNORECASE),
    re.compile(r"SPI-NAND\s+Flash:\s*([A-Za-z0-9_.\- ]{4,64})", re.IGNORECASE),
    re.compile(r"nand:\s*([A-Za-z0-9_.\- ]{4,64}?)(?:,|\s+\(|\n|$)", re.IGNORECASE),
    re.compile(r"mmc\d+:\s*new\s+(?:HS\d+\s+|high speed\s+|ultra high speed\s+)?(MMC|SDHC|SDXC|SD)\s+card", re.IGNORECASE),
)

_UBOOT_MENU_CONSOLE_RE = re.compile(
    r"(\d+)\.\s*(?:U-Boot\s+console|Ent(?:er|r)\s+boot\s+command\s+line|Boot\s+command\s+line|Command\s+line)",
    re.IGNORECASE,
)

# Matches U-Boot / vendor prompts across MediaTek, Qualcomm IPQ/ATH79, Realtek, Rockchip, Marvell, Allwinner, NXP
_DEFAULT_UBOOT_PROMPT_RE = re.compile(
    r"(?:(?:MT798\d+|MT76\d+|IPQ\d+\w*|\(IPQ[^)\n]+\)|ath|ar7240|hornet|ap147|ap152|qca\d+|RTL83\d+\w*|RTL93\d+\w*|Marvell|sunxi|rockchip|U-Boot|u-boot)\s*[>#]{1,2}|(?:^|\r|\n)\s*=>)\s*$",
    re.IGNORECASE,
)
_CFE_PROMPT_RE = re.compile(r"CFE>\s*$")
_REDBOOT_PROMPT_RE = re.compile(r"RedBoot>\s*$")
_UBOOT_PROMPT_RE = _DEFAULT_UBOOT_PROMPT_RE
_SHELL_PROMPT_RE = re.compile(r"(root@[^:\s]+:[^#]*#\s*$|Please press Enter to activate this console)", re.IGNORECASE)
_SHA256_HEX_RE = re.compile(r"^[0-9a-f]{64}$")

_INTERRUPT_HINTS: tuple[str, ...] = (
    "Hit any key",
    "stop autoboot",
    "Please choose the operation",
    "U-Boot Boot Menu",
    "Autobooting",
    "Booting in",
    "Press Ctrl-C",
    "Press SPACE",
    "Press ESC",
    "Enter 'tpl'",
    "Press 'f' and enter",
)


def resolve_bootloader_prompt_regex(
    bootloader_type: str = "uboot",
    custom_prompt_regex: str | None = None,
) -> re.Pattern[str]:
    """Return a compiled regex matching the target SoC/bootloader CLI prompt."""
    if custom_prompt_regex and custom_prompt_regex.strip():
        try:
            return re.compile(custom_prompt_regex.strip(), re.MULTILINE)
        except re.error as exc:
            raise ValueError(f"Invalid bootloader prompt regex {custom_prompt_regex!r}: {exc}") from exc
    btype = (bootloader_type or "uboot").strip().lower()
    if btype == "cfe":
        return _CFE_PROMPT_RE
    if btype == "redboot":
        return _REDBOOT_PROMPT_RE
    return _DEFAULT_UBOOT_PROMPT_RE


def decode_interrupt_key(raw_key: str | None, bootloader_type: str = "uboot") -> bytes:
    """Decode human-friendly escape strings like '\\x03', '\\n', 'tpl\\n', or ' ' into raw bytes."""
    if not raw_key:
        return b"\x03"
    key = (
        raw_key.replace("\\x03", "\x03")
        .replace("\\x1b", "\x1b")
        .replace("\\r", "\r")
        .replace("\\n", "\n")
        .replace("\\t", "\t")
    )
    if key.lower() == "ctrl-c":
        return b"\x03"
    if key.lower() == "enter":
        return b"\n"
    if key.lower() == "space":
        return b" "
    if key.lower() == "esc":
        return b"\x1b"
    return key.encode("utf-8", errors="ignore") or b"\x03"


def build_ram_boot_commands(
    *,
    bootloader_type: str,
    dut_ip: str,
    tftp_bind_ip: str,
    load_addr: str,
    image_filename: str,
    boot_command: str = "bootm",
    custom_boot_commands: list[str] | None = None,
) -> list[str]:
    """Generate RAM-only TFTP boot commands for U-Boot, Broadcom CFE, RedBoot, or custom templates."""
    safe_filename = Path(image_filename).name
    if custom_boot_commands:
        rendered: list[str] = []
        for tpl in custom_boot_commands:
            line = tpl.strip()
            if not line:
                continue
            cmd = (
                line.replace("{dut_ip}", dut_ip)
                .replace("{server_ip}", tftp_bind_ip)
                .replace("{load_addr}", load_addr)
                .replace("{filename}", safe_filename)
            )
            rendered.append(cmd)
        if rendered:
            return rendered

    btype = (bootloader_type or "uboot").strip().lower()
    if btype == "cfe":
        cfe_boot = (boot_command or "boot -elf").strip()
        if not cfe_boot.lower().startswith("boot"):
            cfe_boot = "boot -elf"
        return [
            f"ifconfig eth0 -addr={dut_ip} -mask=255.255.255.0",
            f"{cfe_boot} {tftp_bind_ip}:{safe_filename}",
        ]
    if btype == "redboot":
        return [
            f"ip_address -l {dut_ip}/24 -h {tftp_bind_ip}",
            f"load -r -b {load_addr} -m tftp {safe_filename}",
            f"go {load_addr}",
        ]

    uboot_boot = (boot_command or "bootm").strip()
    if uboot_boot.lower() not in ("bootm", "bootz", "booti", "bootelf", "go"):
        uboot_boot = "bootm"
    return [
        f"setenv ipaddr {dut_ip}",
        f"setenv serverip {tftp_bind_ip}",
        f"tftpboot {load_addr} {safe_filename}",
        f"{uboot_boot} {load_addr}",
    ]


def is_dangerous_uart_command(command: str) -> str | None:
    """Return a refusal reason if a command could write/erase flash or bootloader state."""
    cleaned = command.strip()
    if not cleaned:
        return "Empty UART command."
    if any(ch in cleaned for ch in ("\x00", "\r", "\n")):
        return "Multi-line or control-character UART commands are not permitted."
    for label, pattern in _DANGEROUS_UART_PATTERNS:
        if pattern.search(cleaned):
            return f"Safety guardrail blocked potentially destructive command ({label})."
    return None


def detect_flash_chip(log_text: str) -> str | None:
    """Extract flash/storage hardware identifier (SPI-NAND, SPI-NOR, raw NAND, eMMC/SD) from UART logs."""
    for pat in _FLASH_CHIP_PATTERNS:
        match = pat.search(log_text)
        if match:
            chip = match.group(1).strip()
            if chip:
                return chip
    return None


def _extract_installed_pkg_names(installed_output: str) -> set[str]:
    names: set[str] = set()
    for raw_line in installed_output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if " - " in line:
            names.add(line.split(" - ", 1)[0].strip())
        else:
            first_token = line.split()[0]
            match = re.match(r"^([a-zA-Z0-9_.+-]+?)-\d", first_token)
            names.add(match.group(1) if match else first_token)
    return names


def evaluate_package_audit(
    installed_output: str,
    expected_packages: list[str],
    removed_packages: list[str],
) -> tuple[bool, str]:
    installed = _extract_installed_pkg_names(installed_output)
    if not installed:
        return False, "Package manager output was empty or unparseable on physical DUT."
    missing = [p for p in expected_packages if p and p not in installed]
    still_present = [p for p in removed_packages if p and p in installed]
    if missing or still_present:
        parts: list[str] = []
        if missing:
            parts.append(f"missing={','.join(missing)}")
        if still_present:
            parts.append(f"unexpected={','.join(still_present)}")
        return False, "; ".join(parts)
    return True, f"Verified {len(installed)} packages on hardware DUT."


def evaluate_service_state(
    service_output: str,
    disabled_services: list[str],
) -> tuple[bool, str]:
    if not disabled_services:
        return True, "No services required to be disabled for this role."
    parsed_entries = 0
    bad: list[str] = []
    for raw_line in service_output.splitlines():
        line = raw_line.strip()
        if not line or ":" not in line:
            continue
        svc, state = line.split(":", 1)
        svc = svc.strip()
        state = state.strip().lower()
        if svc in disabled_services:
            parsed_entries += 1
            if state in ("enabled", "running"):
                bad.append(f"{svc}={state}")
    if parsed_entries == 0:
        return False, "Service status probe returned no parseable service states."
    if bad:
        return False, f"Services still active/enabled: {', '.join(bad)}"
    return True, f"Verified {parsed_entries} disabled role service(s)."


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


def _strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def evaluate_wifi_radios(wifi_output: str) -> tuple[bool, str]:
    text = _strip_ansi(wifi_output).strip()
    if not text:
        return False, "No wireless PHYs or interfaces reported by iw/sysfs."
    phys = sorted(set(re.findall(r"\bphy\d+\b", text)))
    ifaces = sorted(set(re.findall(r"Interface\s+(\S+)", text)))
    if phys or ifaces:
        parts = []
        if phys:
            parts.append(f"PHYs={','.join(phys)}")
        if ifaces:
            parts.append(f"ifaces={','.join(ifaces)}")
        return True, f"Physical Wi-Fi hardware detected ({'; '.join(parts)})."
    return False, f"No phy0/phy1 radio found in wireless probe output: {text[:180]}"


def evaluate_dsa_network(net_output: str) -> tuple[bool, str]:
    text = _strip_ansi(net_output).strip()
    if not text:
        return False, "Network interface probe returned empty output."
    has_bridge_or_eth = bool(
        re.search(r"\b(br-lan|eth\d+|lan\d+|wan\d*|swp\d+|enp[0-9a-z]+|end\d+|usb\d+)\b", text)
    )
    has_ip = bool(re.search(r"\b\d{1,3}(?:\.\d{1,3}){3}/\d{1,2}\b", text))
    if has_bridge_or_eth and has_ip:
        return True, "Network/switch interfaces and IPv4 address verified."
    if has_bridge_or_eth:
        return True, "Network/switch interfaces detected (no static IPv4 yet)."
    return False, f"Expected network/switch interfaces not detected: {text[:180]}"


def evaluate_luci_probe(luci_output: str) -> tuple[bool, str]:
    lower = luci_output.lower()
    if any(tok in lower for tok in ("luci", "openwrt", "sysauth", "302", "200 ok", "cgi-bin/luci")):
        return True, "LuCI HTTP endpoint responded on physical DUT."
    if not lower.strip():
        return False, "LuCI HTTP probe returned empty response (uhttpd may not be listening)."
    return False, f"Unexpected LuCI HTTP probe response: {luci_output.strip()[:160]}"


def _verify_bridge_token(
    x_hil_bridge_token: str | None = Header(default=None),
    authorization: str | None = Header(default=None),
) -> None:
    expected = os.environ.get("HIL_BRIDGE_TOKEN", "").strip()
    if not expected:
        return
    provided = (x_hil_bridge_token or "").strip()
    if not provided and authorization and authorization.lower().startswith("bearer "):
        provided = authorization[7:].strip()
    if provided != expected:
        raise HTTPException(status_code=401, detail="Invalid or missing HIL_BRIDGE_TOKEN.")


class SerialTransport(Protocol):
    def read_available(self, max_bytes: int = 4096) -> bytes: ...
    def write(self, data: bytes) -> int: ...
    def close(self) -> None: ...


class PySerialTransport:
    """Thin wrapper around pyserial so hardware I/O can run in worker threads cleanly."""

    def __init__(self, port: str, baud_rate: int = 115200, timeout: float = 0.2) -> None:
        from contextlib import suppress

        try:
            import serial  # type: ignore[import-untyped]
        except ImportError as exc:
            raise RuntimeError(
                "pyserial is not installed on the HIL bridge host. Install with: pip install pyserial"
            ) from exc
        try:
            self._ser = serial.Serial(
                port=port,
                baudrate=baud_rate,
                bytesize=serial.EIGHTBITS,
                parity=serial.PARITY_NONE,
                stopbits=serial.STOPBITS_ONE,
                timeout=timeout,
                xonxoff=False,
                rtscts=False,
                dsrdtr=False,
            )
        except Exception as exc:
            hint = ""
            err_lower = str(exc).lower()
            if "permission denied" in err_lower:
                hint = " (Linux: run 'sudo usermod -aG dialout $USER' and re-login, or check brltty/ModemManager.)"
            elif baud_rate > 921600:
                hint = (
                    " (Note: classic CP2102 maxes out at 921600 baud; "
                    "CP2102N/CP2104/FT232H support 1500000+ baud.)"
                )
            raise RuntimeError(f"Failed to open {port} @ {baud_rate} 8N1: {exc}{hint}") from exc

        # Keep DTR/RTS de-asserted (prevents accidental auto-reset glitches on boards with 6-pin headers)
        # and drop any stale bytes buffered by the CP210x/USB-UART kernel driver before the run starts.
        with suppress(Exception):
            self._ser.dtr = False
        with suppress(Exception):
            self._ser.rts = False
        with suppress(Exception):
            self._ser.reset_input_buffer()
        with suppress(Exception):
            self._ser.reset_output_buffer()

    def read_available(self, max_bytes: int = 4096) -> bytes:
        waiting = getattr(self._ser, "in_waiting", 0) or 0
        size = max(1, min(max_bytes, waiting)) if waiting else 1
        return bytes(self._ser.read(size))

    def write(self, data: bytes) -> int:
        written = self._ser.write(data)
        self._ser.flush()
        return int(written or 0)

    def close(self) -> None:
        from contextlib import suppress

        with suppress(Exception):
            self._ser.close()


SerialFactory = Callable[[str, int], SerialTransport]
_serial_factory: SerialFactory = lambda port, baud: PySerialTransport(port, baud_rate=baud)

_KNOWN_USB_UART_VID_PIDS: dict[str, str] = {
    "10c4:ea60": "Silicon Labs CP210x (CP2102/CP2102N/CP2104)",
    "10c4:ea70": "Silicon Labs CP2105 Dual UART",
    "10c4:ea71": "Silicon Labs CP2108 Quad UART",
    "10c4:ea80": "Silicon Labs CP2110 HID-to-UART",
    "0403:6001": "FTDI FT232R USB-UART",
    "0403:6010": "FTDI FT2232 Dual USB-UART",
    "0403:6014": "FTDI FT232H USB-UART",
    "0403:6015": "FTDI FT231X USB-UART",
    "1a86:7523": "WCH CH340 USB-UART",
    "1a86:5523": "WCH CH341 USB-UART",
    "067b:2303": "Prolific PL2303 USB-UART",
    "067b:23a3": "Prolific PL2303GC USB-UART",
}


def identify_usb_uart_chipset(
    vid_pid: str,
    description: str = "",
    hwid: str = "",
) -> tuple[str, bool]:
    """Identify common USB-to-TTL adapter chipsets (CP210x, FTDI, CH34x, PL2303)."""
    vp = vid_pid.strip().lower()
    if vp in _KNOWN_USB_UART_VID_PIDS:
        return _KNOWN_USB_UART_VID_PIDS[vp], True
    if vp.startswith("10c4:") or "cp210" in description.lower() or "cp210" in hwid.lower():
        return "Silicon Labs CP210x USB-UART", True
    if vp.startswith("0403:") or "ftdi" in description.lower():
        return "FTDI USB-UART", True
    if vp.startswith("1a86:") or "ch340" in description.lower() or "ch341" in description.lower():
        return "WCH CH34x USB-UART", True
    if vp.startswith("067b:") or "pl2303" in description.lower():
        return "Prolific PL2303 USB-UART", True
    return "", False


def _build_linux_by_id_map() -> dict[str, str]:
    by_id_dir = Path("/dev/serial/by-id")
    mapping: dict[str, str] = {}
    if not by_id_dir.is_dir():
        return mapping
    for entry in sorted(by_id_dir.iterdir()):
        try:
            resolved = str(entry.resolve())
            mapping[resolved] = str(entry)
        except OSError:
            continue
    return mapping


def list_host_serial_ports() -> list[dict[str, Any]]:
    """Enumerate USB-to-TTL serial ports on Windows (COM*), Linux (/dev/ttyUSB*), and macOS."""
    try:
        from serial.tools import list_ports  # type: ignore[import-untyped]
    except ImportError:
        return []
    by_id_map = _build_linux_by_id_map()
    ports: list[dict[str, Any]] = []
    for info in list_ports.comports():
        device = str(info.device)
        vid = f"{info.vid:04x}" if info.vid is not None else ""
        pid = f"{info.pid:04x}" if info.pid is not None else ""
        vid_pid = f"{vid}:{pid}" if vid and pid else ""
        desc = str(info.description or "")
        hwid = str(info.hwid or "")
        chipset, recommended = identify_usb_uart_chipset(vid_pid, desc, hwid)
        by_id_path = by_id_map.get(device, "")
        ports.append(
            {
                "device": device,
                "description": desc,
                "hwid": hwid,
                "vid_pid": vid_pid,
                "chipset": chipset,
                "by_id_path": by_id_path,
                "recommended": recommended,
            }
        )
    # Sort recognized USB-to-TTL dongles (CP210x, FTDI, CH34x, PL2303) ahead of onboard ttyS*/COM* ports
    ports.sort(key=lambda p: (not bool(p["recommended"]), str(p["device"])))
    return ports


class HilBridgeRunRequest(BaseModel):
    run_id: str
    boot_mode: Literal["initramfs_ram_only", "sysupgrade_flash"] = "initramfs_ram_only"
    serial_port: str
    baud_rate: int = Field(default=115200, ge=9600, le=3000000)
    tftp_bind_ip: str = "192.168.1.88"
    tftp_port: int = Field(default=69, ge=0, le=65535)
    dut_ip: str = "192.168.1.1"
    uboot_load_addr: str = "0x46000000"
    bootloader_type: Literal["uboot", "cfe", "redboot", "custom"] = "uboot"
    boot_command: str = "bootm"
    uboot_prompt_regex: str | None = None
    uboot_interrupt_key: str | None = None
    custom_boot_commands: list[str] = Field(default_factory=list)
    stock_initramfs_mode: bool = False
    image_filename: str = "openwrt-initramfs.bin"
    image_path: str | None = None
    image_download_url: str | None = None
    image_sha256: str = ""
    openwrt_version: str = "25.12.6"
    expected_packages: list[str] = Field(default_factory=list)
    removed_packages: list[str] = Field(default_factory=list)
    disabled_services: list[str] = Field(default_factory=list)
    run_wifi_checks: bool = True
    run_adoption_check: bool = False
    controller_url: str = ""
    adoption_test_token: str = ""
    power_control_type: Literal["manual", "usb_relay", "tasmota_http", "shelly_http"] = "manual"
    power_control_config_json: dict[str, Any] = Field(default_factory=dict)
    power_cycle_timeout_sec: int = Field(default=90, ge=5, le=300)
    boot_timeout_sec: int = Field(default=180, ge=15, le=600)
    skip_tftp_server: bool = False


class HilBridgeUartCmdRequest(BaseModel):
    serial_port: str
    baud_rate: int = Field(default=115200, ge=9600, le=3000000)
    command: str
    timeout_sec: int = Field(default=15, ge=2, le=60)


_active_stop_events: dict[str, asyncio.Event] = {}
_port_locks: dict[str, asyncio.Lock] = {}


def _get_port_lock(serial_port: str) -> asyncio.Lock:
    lock = _port_locks.get(serial_port)
    if lock is None:
        lock = asyncio.Lock()
        _port_locks[serial_port] = lock
    return lock


async def _trigger_power_cycle(
    power_type: str,
    cfg: dict[str, Any],
    emit: Callable[[dict[str, Any]], None],
) -> None:
    if power_type == "manual":
        emit(
            {
                "type": "status",
                "status": "awaiting_power_cycle",
                "message": "Power-cycle the target hardware now (unplug/replug power) while hil-bridge watches UART for the bootloader...",
            }
        )
        return

    host = str(cfg.get("host", "")).strip()
    if power_type == "tasmota_http" and host:
        base = host if host.startswith(("http://", "https://")) else f"http://{host}"
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.get(f"{base.rstrip('/')}/cm", params={"cmnd": "Power Off"})
            await asyncio.sleep(float(cfg.get("off_seconds", 2.0)))
            await client.get(f"{base.rstrip('/')}/cm", params={"cmnd": "Power On"})
        emit({"type": "uart", "line": f"[hil-power] Tasmota smart plug {base} power-cycled."})
        return

    if power_type == "shelly_http" and host:
        base = host if host.startswith(("http://", "https://")) else f"http://{host}"
        relay_idx = int(cfg.get("relay_index", 0))
        async with httpx.AsyncClient(timeout=5.0) as client:
            await client.get(f"{base.rstrip('/')}/relay/{relay_idx}", params={"turn": "off"})
            await asyncio.sleep(float(cfg.get("off_seconds", 2.0)))
            await client.get(f"{base.rstrip('/')}/relay/{relay_idx}", params={"turn": "on"})
        emit({"type": "uart", "line": f"[hil-power] Shelly relay {base} power-cycled."})
        return

    emit(
        {
            "type": "status",
            "status": "awaiting_power_cycle",
            "message": f"Power controller '{power_type}' has no automated host configured; please power-cycle the DUT manually.",
        }
    )


async def _stage_initramfs_image(req: HilBridgeRunRequest, work_dir: Path) -> Path:
    safe_name = Path(req.image_filename).name or "openwrt-initramfs.bin"
    dest = work_dir / safe_name

    if req.image_path:
        src = Path(req.image_path)
        if src.is_file():
            data = src.read_bytes()
            if req.image_sha256:
                actual = hashlib.sha256(data).hexdigest().lower()
                if actual != req.image_sha256.lower().strip():
                    raise ValueError(
                        f"Local initramfs SHA-256 mismatch: expected {req.image_sha256}, got {actual}"
                    )
            dest.write_bytes(data)
            return dest

    if req.image_download_url:
        headers: dict[str, str] = {}
        api_key = os.environ.get("FORGE_OPERATOR_API_KEY", "").strip()
        if api_key:
            headers["X-Forge-API-Key"] = api_key
        async with httpx.AsyncClient(timeout=60.0, follow_redirects=True) as client:
            resp = await client.get(req.image_download_url, headers=headers)
            resp.raise_for_status()
            data = resp.content
        expected_sha = req.image_sha256.lower().strip() or resp.headers.get("x-image-sha256", "").lower().strip()
        if expected_sha and _SHA256_HEX_RE.match(expected_sha):
            actual = hashlib.sha256(data).hexdigest().lower()
            if actual != expected_sha:
                raise ValueError(
                    f"Downloaded initramfs SHA-256 mismatch: expected {expected_sha}, got {actual}"
                )
        dest.write_bytes(data)
        return dest

    raise FileNotFoundError(
        f"Initramfs image not found locally ({req.image_path}) and no image_download_url provided."
    )


async def _read_until(
    ser: SerialTransport,
    predicate: Callable[[str], bool],
    timeout_sec: float,
    stop_event: asyncio.Event,
    on_line: Callable[[str], None],
    *,
    poll_write: Callable[[str], bytes | None] | None = None,
) -> tuple[bool, str]:
    buf = ""
    line_buf = ""
    deadline = time.monotonic() + timeout_sec
    last_poke = 0.0
    while time.monotonic() < deadline:
        if stop_event.is_set():
            return False, buf
        chunk = await asyncio.to_thread(ser.read_available, 4096)
        if chunk:
            text = chunk.decode("utf-8", errors="replace")
            buf += text
            line_buf += text
            while "\n" in line_buf:
                line, line_buf = line_buf.split("\n", 1)
                clean = line.rstrip("\r")
                if clean:
                    on_line(clean)
            if predicate(buf):
                if line_buf.strip():
                    on_line(line_buf.rstrip("\r"))
                return True, buf
        else:
            await asyncio.sleep(0.05)

        if poll_write is not None and (time.monotonic() - last_poke) >= 0.4:
            to_send = poll_write(buf)
            if to_send:
                await asyncio.to_thread(ser.write, to_send)
                last_poke = time.monotonic()

    if line_buf.strip():
        on_line(line_buf.rstrip("\r"))
    return predicate(buf), buf


async def _run_uart_probe(
    ser: SerialTransport,
    command: str,
    tag: str,
    timeout_sec: float,
    stop_event: asyncio.Event,
    on_line: Callable[[str], None],
) -> tuple[bool, str]:
    start_marker = f"__FORGE_HIL_START_{tag}__"
    end_marker = f"__FORGE_HIL_END_{tag}__"
    # Split sentinels across printf arguments so command echo never prematurely matches
    wrapped = (
        f"printf '%s%s\\n' '__FORGE_HIL_' 'START_{tag}__'; "
        f"{command}; "
        f"printf '\\n%s%s\\n' '__FORGE_HIL_' 'END_{tag}__'\n"
    )
    await asyncio.to_thread(ser.write, wrapped.encode("utf-8"))
    matched, raw = await _read_until(
        ser,
        lambda b: end_marker in b,
        timeout_sec=timeout_sec,
        stop_event=stop_event,
        on_line=on_line,
    )
    if not matched or start_marker not in raw:
        return False, _strip_ansi(raw)
    after_start = raw.split(start_marker, 1)[1]
    body = after_start.split(end_marker, 1)[0]
    return True, _strip_ansi(body).strip()


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "service": "openwrt-forge-hil-bridge",
        "active_runs": list(_active_stop_events.keys()),
        "serial_ports": list_host_serial_ports(),
    }


@app.get("/ports", dependencies=[Depends(_verify_bridge_token)])
def get_ports() -> dict[str, Any]:
    return {"ports": list_host_serial_ports()}


@app.post("/runs/{run_id}/stop", dependencies=[Depends(_verify_bridge_token)])
def stop_run(run_id: str) -> dict[str, Any]:
    ev = _active_stop_events.get(run_id)
    if ev is None:
        return {"run_id": run_id, "stopped": False, "detail": "Run is not currently active."}
    ev.set()
    return {"run_id": run_id, "stopped": True}


@app.post("/uart/command", dependencies=[Depends(_verify_bridge_token)])
async def send_uart_command(req: HilBridgeUartCmdRequest) -> dict[str, Any]:
    refusal = is_dangerous_uart_command(req.command)
    if refusal is not None:
        raise HTTPException(status_code=400, detail=refusal)

    lock = _get_port_lock(req.serial_port)
    if lock.locked():
        raise HTTPException(
            status_code=409,
            detail=f"Serial port '{req.serial_port}' is currently busy with an active HIL run.",
        )

    lines: list[str] = []
    async with lock:
        try:
            ser = await asyncio.to_thread(_serial_factory, req.serial_port, req.baud_rate)
        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail=f"Unable to open serial port '{req.serial_port}': {exc}",
            ) from exc

        stop_event = asyncio.Event()
        try:
            # Wake console prompt
            await asyncio.to_thread(ser.write, b"\n")
            await asyncio.sleep(0.15)
            ok, output = await _run_uart_probe(
                ser,
                req.command.strip(),
                tag=f"CMD_{int(time.time())}",
                timeout_sec=float(req.timeout_sec),
                stop_event=stop_event,
                on_line=lines.append,
            )
            return {
                "ok": ok,
                "serial_port": req.serial_port,
                "command": req.command.strip(),
                "output": output,
            }
        finally:
            await asyncio.to_thread(ser.close)


@app.post("/runs", dependencies=[Depends(_verify_bridge_token)])
async def run_hil_verification(req: HilBridgeRunRequest) -> StreamingResponse:
    if req.boot_mode != "initramfs_ram_only":
        raise HTTPException(
            status_code=400,
            detail="Flash writes are blocked in HIL verification; use boot_mode='initramfs_ram_only' for unbrickable RAM-only testing.",
        )

    async def event_stream():
        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        stop_event = asyncio.Event()
        _active_stop_events[req.run_id] = stop_event

        def emit(ev: dict[str, Any]) -> None:
            queue.put_nowait(ev)

        async def worker() -> None:
            work_dir = Path(tempfile.mkdtemp(prefix=f"forge-hil-{req.run_id[:8]}-"))
            tftp_srv: EmbeddedTftpServer | None = None
            ser: SerialTransport | None = None
            all_uart_log: list[str] = []
            checks: dict[str, dict[str, Any]] = {}
            detected_chip: str | None = None

            def log_line(line: str) -> None:
                all_uart_log.append(line)
                emit({"type": "uart", "line": line})

            lock = _get_port_lock(req.serial_port)
            try:
                async with lock:
                    emit(
                        {
                            "type": "status",
                            "status": "tftp_loading",
                            "message": f"Staging RAM-only initramfs image '{req.image_filename}'...",
                        }
                    )
                    staged_path = await _stage_initramfs_image(req, work_dir)
                    log_line(
                        f"[hil-bridge] Staged initramfs {staged_path.name} ({staged_path.stat().st_size} bytes)"
                    )

                    if not req.skip_tftp_server:
                        tftp_srv = EmbeddedTftpServer(
                            req.tftp_bind_ip,
                            {staged_path.name: staged_path},
                            port=req.tftp_port,
                            on_event=log_line,
                        )
                        await tftp_srv.start()
                        log_line(
                            f"[hil-bridge] Read-only UDP TFTP listening on {req.tftp_bind_ip}:{tftp_srv.bound_port}"
                        )

                    ser = await asyncio.to_thread(_serial_factory, req.serial_port, req.baud_rate)
                    log_line(
                        f"[hil-bridge] Opened UART {req.serial_port} at {req.baud_rate} 8N1 (TX/RX/GND only)"
                    )

                    await _trigger_power_cycle(
                        req.power_control_type, req.power_control_config_json, emit
                    )

                    # 1. Wait for bootloader menu or prompt (U-Boot, CFE, RedBoot, or custom)
                    cfg_btype = str(
                        req.power_control_config_json.get("bootloader_type") or req.bootloader_type or "uboot"
                    ).strip().lower()
                    cfg_prompt_re = str(
                        req.power_control_config_json.get("uboot_prompt_regex")
                        or req.uboot_prompt_regex
                        or ""
                    ).strip() or None
                    cfg_interrupt_raw = str(
                        req.power_control_config_json.get("uboot_interrupt_key")
                        or req.uboot_interrupt_key
                        or ""
                    ).strip() or None
                    cfg_boot_cmd = str(
                        req.power_control_config_json.get("boot_command") or req.boot_command or "bootm"
                    ).strip()
                    raw_custom_cmds = (
                        req.custom_boot_commands
                        or req.power_control_config_json.get("custom_boot_commands")
                        or []
                    )
                    cfg_custom_cmds = (
                        [str(c) for c in raw_custom_cmds if str(c).strip()]
                        if isinstance(raw_custom_cmds, list)
                        else []
                    )

                    prompt_re = resolve_bootloader_prompt_regex(cfg_btype, cfg_prompt_re)
                    interrupt_bytes = decode_interrupt_key(cfg_interrupt_raw, cfg_btype)
                    uboot_menu_sent = False

                    def _interrupt_bootloader(buf: str) -> bytes | None:
                        nonlocal uboot_menu_sent
                        if prompt_re.search(buf):
                            return None
                        menu_match = _UBOOT_MENU_CONSOLE_RE.search(buf)
                        if menu_match and not uboot_menu_sent:
                            uboot_menu_sent = True
                            return f"{menu_match.group(1)}\n".encode("ascii")
                        if any(hint in buf for hint in _INTERRUPT_HINTS):
                            return interrupt_bytes
                        # For CFE / boards that don't print an autoboot hint before timing out,
                        # periodically send the interrupt key once any bootloader banner appears.
                        if cfg_btype == "cfe" and buf.strip():
                            return interrupt_bytes
                        return None

                    got_uboot, uboot_banner = await _read_until(
                        ser,
                        lambda b: bool(prompt_re.search(b)),
                        timeout_sec=float(req.power_cycle_timeout_sec),
                        stop_event=stop_event,
                        on_line=log_line,
                        poll_write=_interrupt_bootloader,
                    )
                    if stop_event.is_set():
                        emit({"type": "completed", "status": "stopped", "checks": checks})
                        return

                    detected_chip = detect_flash_chip(uboot_banner)
                    if detected_chip:
                        emit({"type": "flash_chip", "detected_flash_chip": detected_chip})

                    if not got_uboot:
                        checks["uboot_tftp_boot"] = {
                            "label": "1. Bootloader Interrupt & TFTP RAM Boot",
                            "passed": False,
                            "detail": f"Timed out waiting for {cfg_btype.upper()} console prompt on UART.",
                        }
                        emit({"type": "check", "key": "uboot_tftp_boot", "check": checks["uboot_tftp_boot"]})
                        emit(
                            {
                                "type": "completed",
                                "status": "timed_out",
                                "checks": checks,
                                "detected_flash_chip": detected_chip,
                            }
                        )
                        return

                    emit(
                        {
                            "type": "status",
                            "status": "tftp_loading",
                            "message": f"Loading {staged_path.name} into RAM at {req.uboot_load_addr} via TFTP ({cfg_btype.upper()})...",
                        }
                    )
                    tftp_cmds = build_ram_boot_commands(
                        bootloader_type=cfg_btype,
                        dut_ip=req.dut_ip,
                        tftp_bind_ip=req.tftp_bind_ip,
                        load_addr=req.uboot_load_addr,
                        image_filename=staged_path.name,
                        boot_command=cfg_boot_cmd,
                        custom_boot_commands=cfg_custom_cmds,
                    )
                    for idx, cmd in enumerate(tftp_cmds):
                        refusal = is_dangerous_uart_command(cmd)
                        if refusal is not None:
                            raise RuntimeError(f"Blocked unsafe bootloader command '{cmd}': {refusal}")
                        log_line(f"[hil-{cfg_btype}] >> {cmd}")
                        await asyncio.to_thread(ser.write, f"{cmd}\n".encode("ascii"))

                        is_last_cmd = idx == len(tftp_cmds) - 1
                        if not is_last_cmd:
                            cmd_lower = cmd.lower()
                            is_transfer = any(
                                tok in cmd_lower for tok in ("tftp", "load ", "loadb", "loady", "dhcp")
                            )
                            wait_sec = 90.0 if is_transfer else 10.0
                            got_next_prompt, cmd_out = await _read_until(
                                ser,
                                lambda b: bool(prompt_re.search(b)),
                                timeout_sec=wait_sec,
                                stop_event=stop_event,
                                on_line=log_line,
                            )
                            if stop_event.is_set():
                                emit({"type": "completed", "status": "stopped", "checks": checks})
                                return
                            if is_transfer and (
                                "Retry count exceeded" in cmd_out or "TFTP error:" in cmd_out
                            ):
                                raise RuntimeError(
                                    f"TFTP transfer failed during '{cmd}'. Check Ethernet cable, static host IP "
                                    f"{req.tftp_bind_ip}, and firewall UDP port {req.tftp_port}."
                                )
                            if not got_next_prompt:
                                raise RuntimeError(
                                    f"Timed out waiting for {cfg_btype.upper()} prompt after '{cmd}'."
                                )
                            await asyncio.sleep(0.1)

                    emit(
                        {
                            "type": "status",
                            "status": "booting",
                            "message": "Booting OpenWrt initramfs purely in RAM (waiting for shell)...",
                        }
                    )
                    boot_start = time.monotonic()

                    def _poke_shell(buf: str) -> bytes | None:
                        if "Please press Enter to activate this console" in buf or "procd: - init complete -" in buf:
                            return b"\n"
                        return None

                    got_shell, boot_buf = await _read_until(
                        ser,
                        lambda b: bool(re.search(r"root@[^:\s]+:[^#]*#\s*$", b, re.MULTILINE)),
                        timeout_sec=float(req.boot_timeout_sec),
                        stop_event=stop_event,
                        on_line=log_line,
                        poll_write=_poke_shell,
                    )
                    boot_duration = round(time.monotonic() - boot_start, 2)

                    if not detected_chip:
                        detected_chip = detect_flash_chip(boot_buf)
                        if detected_chip:
                            emit({"type": "flash_chip", "detected_flash_chip": detected_chip})

                    if stop_event.is_set():
                        emit({"type": "completed", "status": "stopped", "checks": checks})
                        return

                    checks["uboot_tftp_boot"] = {
                        "label": "1. Bootloader Interrupt & TFTP RAM Boot",
                        "passed": got_shell,
                        "detail": (
                            f"RAM-only initramfs booted via {cfg_btype.upper()} to root shell in {boot_duration}s (zero flash writes)."
                            if got_shell
                            else f"Timed out after {boot_duration}s waiting for OpenWrt shell prompt."
                        ),
                    }
                    emit({"type": "check", "key": "uboot_tftp_boot", "check": checks["uboot_tftp_boot"]})
                    if not got_shell:
                        emit(
                            {
                                "type": "completed",
                                "status": "timed_out",
                                "boot_duration_sec": boot_duration,
                                "checks": checks,
                                "detected_flash_chip": detected_chip,
                            }
                        )
                        return

                    emit(
                        {
                            "type": "status",
                            "status": "running_checks",
                            "message": "Executing 9-point physical hardware verification suite over UART...",
                        }
                    )

                    # Silence kernel console printks on ttyS0 so boot dmesg lines don't interleave
                    # with UART probe sentinels (dmesg ring buffer remains fully readable).
                    await asyncio.to_thread(ser.write, b"dmesg -n 1 2>/dev/null || true\n")
                    await asyncio.sleep(0.4)

                    # 2. Flash / Storage Read-Only Inspection (MTD for SPI-NAND/NOR/NAND, or /proc/partitions for eMMC/SD)
                    ok_mtd, mtd_out = await _run_uart_probe(
                        ser,
                        "cat /proc/mtd 2>/dev/null; cat /proc/partitions 2>/dev/null; dmesg | grep -iE 'spi-nand|spi-nor|nand|mmc|emmc|flash' | head -n 15",
                        "MTD",
                        15.0,
                        stop_event,
                        log_line,
                    )
                    chip_from_kernel = detect_flash_chip(mtd_out) or detected_chip
                    if chip_from_kernel and chip_from_kernel != detected_chip:
                        detected_chip = chip_from_kernel
                        emit({"type": "flash_chip", "detected_flash_chip": detected_chip})
                    has_mtd = "mtd0" in mtd_out or "dev:" in mtd_out
                    has_block = bool(re.search(r"\b(mmcblk\d+|sd[a-z]\d*|nvme\d+n\d+)\b", mtd_out))
                    mtd_ok = ok_mtd and (has_mtd or has_block)
                    if has_mtd:
                        mtd_detail = f"MTD flash partition table readable (chip: {detected_chip or 'detected'})."
                    elif has_block:
                        mtd_detail = f"Block storage partitions readable (storage: {detected_chip or 'eMMC/SD'})."
                    else:
                        mtd_detail = "Unable to verify /proc/mtd or /proc/partitions storage layout."
                    if detected_chip and "f50l1g41lc" in detected_chip.lower():
                        mtd_detail += " Late-2025 F50L1G41LC SPI-NAND detected (requires OpenWrt >= 24.10.5)."
                    checks["flash_nand_mtd"] = {
                        "label": "2. Flash / Storage Read-Only Check",
                        "passed": mtd_ok,
                        "detail": mtd_detail,
                    }
                    emit({"type": "check", "key": "flash_nand_mtd", "check": checks["flash_nand_mtd"]})

                    # 3. UCI Defaults Execution
                    if req.stock_initramfs_mode:
                        checks["uci_defaults"] = {
                            "label": "3. UCI Defaults Execution",
                            "passed": True,
                            "skipped": True,
                            "detail": "Official stock OpenWrt initramfs used (public ASU only builds sysupgrade/factory images); UCI defaults verified in Tier 1 QEMU.",
                        }
                    else:
                        ok_uci, uci_out = await _run_uart_probe(
                            ser,
                            "if [ -f /etc/uci-defaults/99-forge-bootstrap ]; then echo STILL_PRESENT; else echo CONSUMED; fi; logread 2>/dev/null | grep -i 'uci:' | tail -n 5 || true",
                            "UCI",
                            15.0,
                            stop_event,
                            log_line,
                        )
                        uci_passed = ok_uci and "CONSUMED" in uci_out and "STILL_PRESENT" not in uci_out
                        checks["uci_defaults"] = {
                            "label": "3. UCI Defaults Execution",
                            "passed": uci_passed,
                            "detail": (
                                "99-forge-bootstrap executed and consumed cleanly."
                                if uci_passed
                                else f"Bootstrap script not consumed or probe failed: {uci_out[:160]}"
                            ),
                        }
                    emit({"type": "check", "key": "uci_defaults", "check": checks["uci_defaults"]})

                    # 4. Package Manifest Audit
                    if req.stock_initramfs_mode:
                        checks["package_audit"] = {
                            "label": "4. Package Manifest Audit",
                            "passed": True,
                            "skipped": True,
                            "detail": "Official stock OpenWrt initramfs used (public ASU only builds sysupgrade/factory images); custom package manifest verified in Tier 1 QEMU.",
                        }
                    else:
                        pkg_cmd = (
                            "apk list -I 2>/dev/null || opkg list-installed 2>/dev/null"
                            if req.openwrt_version.startswith(("25.", "26.", "SNAPSHOT"))
                            else "opkg list-installed 2>/dev/null || apk list -I 2>/dev/null"
                        )
                        ok_pkg, pkg_out = await _run_uart_probe(
                            ser, pkg_cmd, "PKG", 20.0, stop_event, log_line
                        )
                        if ok_pkg:
                            pkg_pass, pkg_detail = evaluate_package_audit(
                                pkg_out, req.expected_packages, req.removed_packages
                            )
                        else:
                            pkg_pass, pkg_detail = False, "Package audit command timed out over UART."
                        checks["package_audit"] = {
                            "label": "4. Package Manifest Audit",
                            "passed": pkg_pass,
                            "detail": pkg_detail,
                        }
                    emit({"type": "check", "key": "package_audit", "check": checks["package_audit"]})

                    # 5. Disabled Services Check
                    if req.stock_initramfs_mode:
                        checks["service_state"] = {
                            "label": "5. Role Service State",
                            "passed": True,
                            "skipped": True,
                            "detail": "Official stock OpenWrt initramfs used; role service state verified in Tier 1 QEMU.",
                        }
                    elif req.disabled_services:
                        svc_list = " ".join(shlex.quote(s) for s in req.disabled_services)
                        svc_cmd = (
                            f"for s in {svc_list}; do "
                            "if [ ! -x /etc/init.d/$s ]; then echo \"$s:missing\"; "
                            "elif /etc/init.d/$s enabled 2>/dev/null; then echo \"$s:enabled\"; "
                            "elif /etc/init.d/$s running 2>/dev/null; then echo \"$s:running\"; "
                            "else echo \"$s:disabled\"; fi; done"
                        )
                        ok_svc, svc_out = await _run_uart_probe(
                            ser, svc_cmd, "SVC", 15.0, stop_event, log_line
                        )
                        svc_pass, svc_detail = (
                            evaluate_service_state(svc_out, req.disabled_services)
                            if ok_svc
                            else (False, "Service state probe timed out.")
                        )
                        checks["service_state"] = {
                            "label": "5. Role Service State",
                            "passed": svc_pass,
                            "detail": svc_detail,
                        }
                    else:
                        checks["service_state"] = {
                            "label": "5. Role Service State",
                            "passed": True,
                            "detail": "No services required to be disabled for this role.",
                        }
                    emit({"type": "check", "key": "service_state", "check": checks["service_state"]})

                    # 6. Physical Wi-Fi Radio Enumeration (SoC-agnostic: mt76, ath9k/10k/11k, brcm, etc.)
                    if req.run_wifi_checks:
                        ok_wifi, wifi_out = await _run_uart_probe(
                            ser,
                            "for i in 1 2 3 4 5; do [ -n \"$(ls /sys/class/ieee80211 2>/dev/null)\" ] && break; sleep 1; done; (ls -1 --color=never /sys/class/ieee80211 2>/dev/null || ls -1 /sys/class/ieee80211 2>/dev/null); iw dev 2>/dev/null || iwinfo 2>/dev/null || true",
                            "WIFI",
                            20.0,
                            stop_event,
                            log_line,
                        )
                        wifi_pass, wifi_detail = (
                            evaluate_wifi_radios(wifi_out)
                            if ok_wifi
                            else (False, "Wi-Fi radio probe timed out.")
                        )
                        checks["wifi_radios"] = {
                            "label": "6. Wireless Radio Hardware",
                            "passed": wifi_pass,
                            "detail": wifi_detail,
                        }
                    else:
                        checks["wifi_radios"] = {
                            "label": "6. Wireless Radio Hardware",
                            "passed": True,
                            "skipped": True,
                            "detail": "Wi-Fi radio checks disabled for this run (wired-only or skipped).",
                        }
                    emit({"type": "check", "key": "wifi_radios", "check": checks["wifi_radios"]})

                    # 7. Network & Switch Interfaces (DSA, swconfig, multi-NIC, managed switches — BusyBox ip compatible)
                    ok_net, net_out = await _run_uart_probe(
                        ser,
                        "ip link show 2>/dev/null; ip -4 addr show 2>/dev/null; ls -1 /sys/class/net 2>/dev/null; bridge vlan show 2>/dev/null | head -n 10 || true",
                        "NET",
                        15.0,
                        stop_event,
                        log_line,
                    )
                    net_pass, net_detail = (
                        evaluate_dsa_network(net_out)
                        if ok_net
                        else (False, "Network interface probe timed out.")
                    )
                    checks["dsa_network"] = {
                        "label": "7. Network & Switch Interfaces",
                        "passed": net_pass,
                        "detail": net_detail,
                    }
                    emit({"type": "check", "key": "dsa_network", "check": checks["dsa_network"]})

                    # 8. Local LuCI Web UI Probe
                    ok_luci, luci_out = await _run_uart_probe(
                        ser,
                        "uclient-fetch -qO- http://127.0.0.1/cgi-bin/luci/ 2>/dev/null | head -c 512 || curl -sS -m 5 -i http://127.0.0.1/cgi-bin/luci/ 2>/dev/null | head -c 512 || true",
                        "LUCI",
                        15.0,
                        stop_event,
                        log_line,
                    )
                    luci_pass, luci_detail = (
                        evaluate_luci_probe(luci_out)
                        if ok_luci
                        else (False, "LuCI HTTP probe timed out.")
                    )
                    if not luci_pass and req.stock_initramfs_mode:
                        checks["luci_http"] = {
                            "label": "8. LuCI Web UI HTTP Probe",
                            "passed": True,
                            "skipped": True,
                            "detail": "Official stock OpenWrt initramfs does not bundle LuCI; LuCI verified in Tier 1 QEMU.",
                        }
                    else:
                        checks["luci_http"] = {
                            "label": "8. LuCI Web UI HTTP Probe",
                            "passed": luci_pass,
                            "detail": luci_detail,
                        }
                    emit({"type": "check", "key": "luci_http", "check": checks["luci_http"]})

                    # 9. Fleet Controller Adoption Probe
                    if req.stock_initramfs_mode:
                        checks["adoption_check"] = {
                            "label": "9. Fleet Adoption Probe",
                            "passed": True,
                            "skipped": True,
                            "detail": "Official stock OpenWrt initramfs does not bundle forge-agent; adoption verified in Tier 1 QEMU.",
                        }
                    elif req.run_adoption_check:
                        ctrl_target = req.controller_url.rstrip("/")
                        if ctrl_target and req.adoption_test_token:
                            payload_json = json.dumps(
                                {
                                    "mac_address": "02:fe:00:00:30:00",
                                    "hostname": "hil-probe-node",
                                    "enrollment_token": req.adoption_test_token,
                                    "test_mode": True,
                                }
                            )
                            adopt_cmd = (
                                f"test -x /usr/bin/forge-agent && "
                                f"(curl -sS -m 8 -H 'Content-Type: application/json' -d {shlex.quote(payload_json)} "
                                f"{shlex.quote(ctrl_target + '/api/v1/agent/inform')} || "
                                f"uclient-fetch -qO- --header='Content-Type: application/json' --post-data={shlex.quote(payload_json)} "
                                f"{shlex.quote(ctrl_target + '/api/v1/agent/inform')})"
                            )
                        else:
                            adopt_cmd = "test -x /usr/bin/forge-agent && echo AGENT_PRESENT || echo AGENT_MISSING"
                        ok_adopt, adopt_out = await _run_uart_probe(
                            ser, adopt_cmd, "ADOPT", 20.0, stop_event, log_line
                        )
                        adopt_pass = ok_adopt and (
                            "test_verified" in adopt_out or "AGENT_PRESENT" in adopt_out
                        )
                        checks["adoption_check"] = {
                            "label": "9. Fleet Adoption Probe",
                            "passed": adopt_pass,
                            "detail": (
                                "forge-agent verified on physical hardware."
                                if adopt_pass
                                else f"Adoption probe failed: {adopt_out[:180]}"
                            ),
                        }
                    else:
                        checks["adoption_check"] = {
                            "label": "9. Fleet Adoption Probe",
                            "passed": True,
                            "skipped": True,
                            "detail": "Adoption probe disabled for this build/run.",
                        }
                    emit({"type": "check", "key": "adoption_check", "check": checks["adoption_check"]})

                    all_passed = all(
                        bool(c.get("passed")) or bool(c.get("skipped")) for c in checks.values()
                    )
                    emit(
                        {
                            "type": "completed",
                            "status": "passed" if all_passed else "failed",
                            "boot_duration_sec": boot_duration,
                            "checks": checks,
                            "detected_flash_chip": detected_chip,
                        }
                    )
            except Exception as exc:  # noqa: BLE001
                log_line(f"[hil-bridge] Error: {exc}")
                emit(
                    {
                        "type": "failed",
                        "status": "failed",
                        "error": str(exc),
                        "checks": checks,
                        "detected_flash_chip": detected_chip,
                    }
                )
            finally:
                if ser is not None:
                    await asyncio.to_thread(ser.close)
                if tftp_srv is not None:
                    tftp_srv.close()
                shutil.rmtree(work_dir, ignore_errors=True)
                _active_stop_events.pop(req.run_id, None)
                queue.put_nowait(None)

        task = asyncio.create_task(worker())
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield json.dumps(item) + "\n"
        finally:
            if not task.done():
                stop_event.set()
                await asyncio.gather(task, return_exceptions=True)

    return StreamingResponse(event_stream(), media_type="application/x-ndjson")


if __name__ == "__main__":  # pragma: no cover
    import uvicorn

    host = os.environ.get("HIL_BRIDGE_HOST", "0.0.0.0")
    port = int(os.environ.get("HIL_BRIDGE_PORT", "8003"))
    uvicorn.run(app, host=host, port=port)
