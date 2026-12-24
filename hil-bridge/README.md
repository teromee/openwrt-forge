# OpenWrt Forge Host HIL Bridge (Phase 3B — SoC-Agnostic UART/TFTP)

> **WARNING — EXPERIMENTAL (`dev` branch, may be extremely buggy)**: This host bridge and its multi-SoC bootloader automation are early experimental code and have not yet been validated on every physical router/bootloader variant. Always back up your device's flash/MTD partitions first, wire **TX/RX/GND only (NEVER VCC)**, and keep `boot_mode="initramfs_ram_only"`.

Host-native FastAPI daemon (`:8003`) that connects the Dockerized OpenWrt Forge API (`http://host.docker.internal:8003`) to **any OpenWrt-supported physical router, AP, switch, or SBC** over a **3.3V USB-to-TTL UART dongle** and **read-only UDP TFTP (`:69`)**.

## Supported SoC Families & Bootloaders

`hil-bridge` is SoC-agnostic and adapts per-bench via bootloader type, baud rate (up to `3,000,000` baud), prompt regex, interrupt sequence, RAM load address, and boot command (`bootm`, `bootz`, `booti`, `bootelf`, Broadcom CFE, RedBoot, or guarded custom templates):

| SoC Family / Platform | Typical OpenWrt Target | Bootloader | Typical Baud | Typical RAM Load Addr | Boot Command |
| --- | --- | --- | --- | --- | --- |
| **MediaTek Filogic** (MT7981 / MT7986, e.g. Cudy WR3000S v1) | `mediatek/filogic` | U-Boot (menu or CLI) | `115200` | `0x46000000` | `bootm` |
| **MediaTek MT7621 / Ramips** | `ramips/mt7621` | U-Boot | `115200` (or `57600`) | `0x80a00000` | `bootm` |
| **Qualcomm IPQ60xx / IPQ807x / IPQ50xx** | `qualcommax/*` | U-Boot | `115200` | `0x44000000` | `bootm` |
| **Qualcomm IPQ40xx** | `ipq40xx/generic` | U-Boot | `115200` | `0x84000000` | `bootm` |
| **Qualcomm Atheros ATH79 / MIPS** | `ath79/generic` | U-Boot | `115200` | `0x80060000` | `bootm` |
| **Rockchip ARMv8** (RK3568 / RK3588 / RK3328) | `rockchip/armv8` | U-Boot | `1500000` | `0x02080000` | `bootm` / `booti` |
| **Realtek Managed Switches** (RTL838x / RTL839x / RTL93xx) | `realtek/rtl838x` | U-Boot | `115200` | `0x81000000` | `bootm` |
| **Broadcom BCM4908 / BMIPS** | `bcm4908/generic` | CFE | `115200` | `0x01000000` | `boot -elf` |
| **Custom / Generic U-Boot / RedBoot** | Any | U-Boot / RedBoot / Custom | Any (`9600`–`3000000`) | Board-specific | Configurable |

## Safety First (Hardware Checklist)

1. **3.3V TTL Only — NEVER connect VCC**: Connect only **TX -> RX**, **RX -> TX**, and **GND -> GND** (match your board's logic voltage—most OpenWrt boards are 3.3V, some older/specialized SoCs use 1.8V). Leave `VCC` disconnected.
2. **RAM-Only Testing with Flash-Write Safeguards**: Automated HIL verification enforces **`boot_mode = initramfs_ram_only`**. Flash/bootloader write commands (`mtd`, `ubiformat`, `sysupgrade`, `firstboot`, `nand write/erase`, `sf write/erase`, `mmc write/erase`, `saveenv`, CFE `flash -`, RedBoot `fis write/erase`, `dd of=/dev/...`) are blocked across the UI, backend API, `hil-bridge`, and MCP server.
3. **Ethernet TFTP Host IP**: Set a static IP on the host Ethernet NIC connected to a LAN port of the target hardware (e.g. `192.168.1.88/24`) and allow inbound UDP port `69` in your host firewall.
4. **Automatic Storage Detection**: Read-only storage checks inspect both `/proc/mtd` (SPI-NAND, SPI-NOR, raw NAND — including late-2025 `F50L1G41LC` SPI-NAND detection) and `/proc/partitions` (eMMC/SD/NVMe on SBCs and Rockchip/x86 targets).

## Running with Docker Compose (Default)

`hil-bridge` is integrated directly into the root `docker-compose.yml` (`openwrt-forge-hil-bridge`, sharing `forge_data:/data:ro`) and starts automatically with `docker compose up -d`. The `api` container connects to `http://hil-bridge:8003` by default.

- **Linux**: Uncomment `devices: ["${FORGE_HIL_SERIAL_DEVICE:-/dev/ttyUSB0}:/dev/ttyUSB0"]` under `hil-bridge` in `docker-compose.yml` (or set it in a `docker-compose.override.yml`) so the container sees your USB-to-TTL dongle.
- **Windows / macOS Docker Desktop**: Containers cannot directly see host `COMx` ports. Either attach your CP210x dongle into WSL2 using `usbipd-win`, **or** keep running the host-native bridge below and set `FORGE_HIL_BRIDGE_URL=http://host.docker.internal:8003` in `.env`.

## Running Natively on the Host (Windows / Linux / macOS)

```bash
cd hil-bridge
python3 -m venv .venv

# Linux / macOS
source .venv/bin/activate
# Windows PowerShell
# .\.venv\Scripts\Activate.ps1

pip install -e .

# Optional: require a shared token matching backend FORGE_HIL_BRIDGE_TOKEN
# export HIL_BRIDGE_TOKEN="your-shared-secret"

# On Linux, UDP port 69 requires CAP_NET_BIND_SERVICE or sudo, e.g.:
# sudo setcap cap_net_bind_service=+ep "$(readlink -f .venv/bin/python3)"
python bridge.py
```

Once running on port `8003`, open **HIL Bench** in the OpenWrt Forge Web UI, verify the bridge status shows **Online**, select a **SoC / Bootloader Preset** (or customize any field), pick your USB-to-TTL serial port (`COM3` / `/dev/ttyUSB0`), and register your bench.

## Silicon Labs CP210x USB-to-TTL Notes (`10c4:ea60` / `ea70` / `ea71`)

`hil-bridge` automatically identifies Silicon Labs **CP210x** adapters (`CP2102`, `CP2102N`, `CP2104`, `CP2105`, `CP2108`), prioritizes them ahead of onboard `ttyS*`/`COM*` ports, de-asserts `DTR`/`RTS`, and flushes stale kernel RX buffers before each run.

- **3-Wire 3.3V Pinout**: Connect **TXD -> Router RX**, **RXD -> Router TX**, and **GND -> Router GND** only. Leave the CP210x **`3V3`** and **`5V`** pins disconnected.
- **Linux**: Uses the built-in `cp210x` kernel driver (`/dev/ttyUSB0` and stable `/dev/serial/by-id/usb-Silicon_Labs_CP210...` symlinks).
  - Grant non-root serial access: `sudo usermod -aG dialout $USER` (then log out/in).
  - On Ubuntu/Debian, if `/dev/ttyUSB0` disappears right after plugging in, `brltty` may be grabbing `10c4:ea60` — check `dmesg | tail` and remove/disable `brltty` if not needed.
- **Windows**: Install the official **Silicon Labs CP210x Universal Windows Driver**; your dongle will appear as `COMx` in Device Manager and in **HIL Bench -> Scan Ports**.
- **High-Baud SoCs (e.g. Rockchip `1500000` baud)**: Classic `CP2102` supports up to `921600` baud (great for MediaTek, Qualcomm, Realtek, Broadcom at `115200`), while `CP2102N` / `CP2104` / `FT232H` support `1500000`+ baud.
