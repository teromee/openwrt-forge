# OpenWrt Forge & Fleet Controller v0.001 alpha (`dev`)

> **WARNING — EXPERIMENTAL `dev` BRANCH (MAY BE EXTREMELY BUGGY)**: This branch includes newly added **Phase 3B SoC-Agnostic UART/TFTP Hardware-in-the-Loop (HIL)** testing and **CP210x USB-to-TTL** host bridge support that has **not yet been battle-tested across all physical boards/bootloaders** and **may be extremely buggy**. Before connecting physical hardware, always back up all flash/MTD partitions (e.g., `MTD 0–5`), wire **TX/RX/GND only (NEVER VCC)**, and keep `boot_mode="initramfs_ram_only"` so your router boots purely in RAM.

[![OpenWrt 25.12 & 24.10](https://img.shields.io/badge/OpenWrt-25.12%20(apk)%20%7C%2024.10%20(opkg)-00B5E2?logo=openwrt&logoColor=white)](https://openwrt.org/)
[![Backend](https://img.shields.io/badge/FastAPI-Python%203.12-009688?logo=fastapi&logoColor=white)](./backend)
[![Frontend](https://img.shields.io/badge/React%2019-Vite%20%2B%20Tailwind%20v4-61DAFB?logo=react&logoColor=black)](./frontend)
[![Verification](https://img.shields.io/badge/Verification-Docker%20QEMU%20%2B%20UART%2FTFTP%20HIL-7C3AED)](./hil-bridge)
[![MCP Server](https://img.shields.io/badge/FastMCP-16%20Tools%20%7C%205%20Resources-4F46E5)](./mcp-server)
[![Tests](https://img.shields.io/badge/pytest-92%20passing-10B981)](./backend/tests)

**OpenWrt Forge & Fleet Controller** is a self-hosted Docker Compose platform that turns off-the-shelf OpenWrt routers, access points, and mesh nodes into UniFi-style managed network infrastructure.

It unifies **custom firmware image building**, **deterministic package conflict resolution**, **pre-flight Docker QEMU boot & live LuCI Web UI verification**, **SoC-agnostic physical UART/TFTP RAM-only HIL bench testing** *(experimental)*, **offline/local ASU & ToH mirror settings**, **zero-touch fleet adoption with automatic 45-second config rollback**, and a **Model Context Protocol (MCP) server** for AI-driven hardware intake and fleet automation.

> **Architecture & Schema Reference**: See [HANDOFF.md](./HANDOFF.md) for the full system architecture, 8-table database schema, wire protocols, conflict engine design, and verification specifications.

---

## Screenshots

### Firmware Builder (Simple 5-Step Wizard)
![OpenWrt Forge Firmware Builder UI](./docs/screenshots/firmware-builder.png)

### Fleet Topology & FastMCP Server
![OpenWrt Forge Fleet Topology UI](./docs/screenshots/fleet-topology.png)

### Hardware-in-the-Loop (SoC-Agnostic UART / TFTP HIL Bench) *(Experimental)*
![OpenWrt Forge HIL Bench UI](./docs/screenshots/hil-bench.png)

---

## Highlights

### 1. Dual-Mode OpenWrt Firmware Builder & Offline Mirror Settings
- **5-Step Guided Simple Wizard**: Build experimental custom firmware images in five sequential steps (**Role → Hardware → Network & Wi-Fi → Fleet Adoption → Review & Build**) across five opinionated roles:
  - **Router (Gateway)** — WAN/LAN NAT, DHCP/DNS, `firewall4`, LuCI
  - **Dumb Wireless AP** — Bridged L2 AP with `802.11r` fast roaming and local DHCP/firewall disabled
  - **Smart Wireless AP** — `802.1Q` bridge VLAN filtering, guest isolation, and `usteer` band steering
  - **Mesh Node (Satellite)** — Encrypted `802.11s` SAE mesh backhaul with optional `batman-adv` (`bat0`)
  - **Mesh Router (Root Gateway)** — WAN NAT gateway + encrypted `802.11s` / `batman-adv` mesh root
- **Live Table of Hardware (ToH) Cache & Incremental Diff Sync**: Instant fuzzy search by brand, model, chipset, or FCC ID backed by an offline seed and ETag/incremental cloud sync against `openwrt.org/toh.json` (including hardware revision advisories such as late-2025 SPI-NAND flash notices).
- **Application Settings & Local/Offline Mirrors**: Configure custom/local ASU servers, package/download mirrors, ToH JSON URLs, source priority (`remote_first`, `local_first`, `local_only`), and local ToH DB snapshots/imports so the app keeps working even if upstream OpenWrt servers go down or Docker runs air-gapped.
- **Version-Aware `apk` & `opkg` Support**: Two-tier release branch and point-version selector supporting **OpenWrt 25.12+ / SNAPSHOT (`apk`)** and **OpenWrt 24.10 (`opkg`)**.
- **Bidirectional Advanced Mode & 3-Bucket Conflict Resolver**: Switch seamlessly between Simple and Advanced Mode without losing state. Tweak IP addressing, `802.1Q` VLAN trunks, WPA3/WPA2/Legacy wireless modes, `batman-adv`, init services, individual packages, and custom `/etc/uci-defaults` scripts while viewing a live diff of **Keeping**, **Adding**, **Removing due to Conflict**, **Hard Conflicts**, and **Estimated Flash Delta**.

### 2. Tier 1 Docker QEMU Pre-Flight Verification & Live Router Web UI
- **6-Point Automated Boot Verification**: Validates your resolved package manifest and generated `/etc/uci-defaults/99-forge-bootstrap` inside an isolated `x86_64` or `aarch64` QEMU VM before you flash physical hardware:
  1. *Kernel & Rootfs Boot*
  2. *`procd` Init Complete*
  3. *UCI Defaults Execution (`99-forge-bootstrap` exit 0 + `uci show` syntax check)*
  4. *Package Manifest Audit (`apk info` / `opkg list-installed`)*
  5. *Role Service State (`ubus call service list` & `forge-agent` presence)*
  6. *Loopback Controller Adoption Check (automatically active when Fleet Adoption is enabled)*
- **Build-Linked Shadow Image Caching**: Shadow QEMU images are cached per build (`qemu-shadow-{arch}.img.gz`) so re-runs boot directly in ~15–20s without hitting OpenWrt ASU again.
- **Interactive Emulated Router LuCI Web UI (`:8085`)**: Launch any built image in QEMU and open its live OpenWrt LuCI interface directly in your browser at `http://localhost:8085`, complete with live bring-up progress and collapsible `ttyS0` serial logs.

### 3. Tier 2 SoC-Agnostic Physical UART/TFTP HIL Bench *(Experimental — May Be Extremely Buggy)*
- **Host-Native `hil-bridge/` Daemon (`:8003` + Read-Only UDP TFTP `:69`)**: Connects the Dockerized Forge API (`http://host.docker.internal:8003`) to real routers, APs, switches, or SBCs via a 3.3V USB-to-TTL serial dongle and an embedded pure-Python RFC 1350/2347/2348 read-only TFTP server (`blksize`/`tsize`, blocks `WRQ`).
- **SoC-Agnostic Bootloader Engine & 8 Hardware Presets**: Supports **U-Boot** (`bootm`, `bootz`, `booti`, `bootelf`, `go`), **Broadcom CFE** (`boot -elf` / `boot -raw`), **RedBoot**, and guarded custom boot command templates at up to `3,000,000` baud — with built-in presets for **MediaTek Filogic (Cudy WR3000S v1)**, **MediaTek MT7621**, **Qualcomm IPQ60xx/807x/50xx**, **Qualcomm ATH79**, **Rockchip ARMv8 (`1500000` baud eMMC/SD)**, **Realtek Managed Switches**, **Broadcom BCM4908/BMIPS (CFE)**, and **Generic U-Boot**.
- **Silicon Labs CP210x & USB-to-TTL Auto-Detection**: Automatically detects and prioritizes **Silicon Labs CP210x** (`10c4:ea60` CP2102/CP2102N/CP2104, `ea70` CP2105, `ea71` CP2108, plus FTDI, CH34x, PL2303), supports stable Linux `/dev/serial/by-id/...` paths, de-asserts `DTR`/`RTS`, and flushes stale RX buffers before every run.
- **RAM-Only Testing with Flash-Write Safeguards & 9-Point Hardware Suite**: Enforces `boot_mode="initramfs_ram_only"` and blocks destructive flash/bootloader commands (`mtd`, `ubiformat`, `sysupgrade`, `firstboot`, `nand/sf/mmc write|erase`, `saveenv`, CFE `flash -`, RedBoot `fis write|erase`, `dd of=/dev/...`) across UI, backend, `hil-bridge`, and MCP while running a live WebSocket 9-point verification suite (bootloader TFTP RAM boot, read-only MTD/SPI-NAND/SPI-NOR/eMMC check including `F50L1G41LC` detection, UCI defaults, package audit, role services, wireless radios, network/switch interfaces, LuCI HTTP, and Fleet adoption) plus a guarded diagnostic UART shell.

### 4. UniFi-Style Fleet Adoption & Safe Rollback Controller
- **Zero-Dependency POSIX `forge-agent`**: A ~5 KB `/bin/sh` agent (`uci`, `ubus`, `jsonfilter`, `curl`/`uclient-fetch`, `sha256sum`) baked directly into built firmware—compatible even with constrained 16 MB flash devices.
- **Sites & Reusable UCI Config Templates**: Group devices by site with pre-shared enrollment tokens (manual approval or `Auto-Adopt`). Assign role-based **Config Templates**; editing a template automatically bumps its revision and cascades desired config updates to every assigned node.
- **45-Second Connectivity Watchdog & Auto-Rollback**: Before applying a new `uci batch`, `forge-agent` verifies the SHA-256 digest and backs up `/etc/config`. If the controller becomes unreachable for 45 seconds after reload (e.g., due to a bad VLAN or firewall push), the router automatically restores `/etc/config` and reports a `rolled_back` audit event.
- **Live Fleet Topology & Audit Feed**: Interactive hierarchical SVG map showing controller, gateways, downstream APs, and wired vs `802.11s` mesh uplinks with one-click node inspection and config push.

### 5. FastMCP Server for AI Agents
- Exposes **16 MCP Tools** and **5 MCP Resources** over both **Streamable HTTP (`http://localhost:8002/mcp`)** and **`stdio`**, enabling AI coding agents and automation pipelines to evaluate cheap routers against the OpenWrt ToH, resolve package conflicts, generate UCI bootstrap scripts, build, QEMU-test, & HIL-verify firmware, and manage adopted fleet devices.

---

## System Architecture

```mermaid
flowchart TB
    operator["Operator Browser (:3000 / :8085)"]
    ai["AI Agent / MCP Client"]

    subgraph compose["Docker Compose Stack"]
        web["web: React 19 + Tailwind v4 + Nginx (:3000)"]
        api["api: FastAPI + Conflict Resolver + Fleet Controller (:8000)"]
        qemu["qemu-runner: QEMU x86_64 / aarch64 + LuCI Preview (:8001 / :8085)"]
        mcp["mcp: FastMCP Server (:8002/mcp & stdio)"]
        vol[("forge_data Volume (/data: SQLite WAL, Cache, Builds, Logs)")]
    end

    subgraph openwrt_cloud["Upstream OpenWrt Services"]
        toh["OpenWrt ToH (openwrt.org/toh.json)"]
        asu["OpenWrt ASU API v1 (sysupgrade.openwrt.org)"]
        dl["OpenWrt Downloads (downloads.openwrt.org)"]
    end

    subgraph fleet["Physical & Emulated OpenWrt Fleet"]
        gw["Gateway / Mesh Root (forge-agent)"]
        ap["Dumb / Smart AP (forge-agent)"]
        mesh["802.11s / batman-adv Mesh Node (forge-agent)"]
    end

    operator -->|"Web UI + WebSocket"| web
    operator -->|"Live Emulated LuCI"| qemu
    web -->|"REST + WS /api/*"| api
    ai -->|"Streamable HTTP or stdio"| mcp
    mcp -->|"REST /api/v1/*"| api
    api --> vol
    qemu --> vol
    api -->|"Incremental ToH Sync"| toh
    api -->|"POST /api/v1/build"| asu
    api -->|"Profiles & Package Indices"| dl
    api -->|"6-Point Boot & LuCI Preview"| qemu
    qemu -->|"SLIRP Loopback Inform (10.0.2.2:8000)"| api
    gw & ap & mesh -->|"Inform / Config Pull / 45s Safe Ack"| api
```

---

## Quick Start (Docker Compose)

### Prerequisites
- **Docker** and **Docker Compose v2** (Docker Desktop on Windows/macOS or Docker Engine on Linux; QEMU runs with TCG software emulation out of the box, and Linux hosts with `/dev/kvm` can uncomment the `devices: ["/dev/kvm:/dev/kvm"]` mapping under `qemu-runner` in `docker-compose.yml` for KVM hardware acceleration).

### Launch the Stack

```bash
git clone https://github.com/teromee/openwrt-forge.git
cd openwrt-forge
cp .env.example .env   # Set FORGE_OPERATOR_API_KEY before starting
docker compose up -d --build
```

> **Security & Network Exposure**: By default, management ports (`3000`, `8000`, `8085`, `8002`) bind to `127.0.0.1` only and `FORGE_REQUIRE_OPERATOR_AUTH=true` requires `FORGE_OPERATOR_API_KEY` across management API/WebSocket routes. To accept device check-ins from physical LAN routers without exposing operator routes, enable the `fleet-ingress` profile (`docker compose --profile fleet-ingress up -d`), which routes only `/api/v1/health` and `/api/v1/agent/*`.

### Operator Authentication Token (`FORGE_OPERATOR_API_KEY`)

When `FORGE_REQUIRE_OPERATOR_AUTH=true` (the default in `.env.example`), the API returns **`401 Unauthorized`** on management endpoints until you provide a matching key. The Web UI stores this key in browser **`sessionStorage` only**, so it clears every time you close the tab—if the sidebar/views look empty or broken in a new tab, enter your key in **Operator Auth (Session)** and click **Save / Apply**.

There is no special token format or built-in generator; any strong random string works:

```bash
# Linux / macOS
openssl rand -hex 32

# Cross-platform (Python)
python3 -c "import secrets; print(secrets.token_urlsafe(32))"
```

```powershell
# Windows PowerShell
[Convert]::ToBase64String((1..32 | ForEach-Object { Get-Random -Maximum 256 }))
```

1. Set `FORGE_OPERATOR_API_KEY=<paste-generated-key>` in `.env` and restart (`docker compose up -d`).
2. Paste that exact key into the Web UI sidebar under **Operator Auth (Session)** → **Save / Apply** (and pass the same value as `FORGE_OPERATOR_API_KEY` to MCP).
3. **Local-only shortcut (optional):** If you are only running on your own machine with the default `127.0.0.1` bindings, you can disable auth in `.env` and restart:
   ```env
   FORGE_REQUIRE_OPERATOR_AUTH=false
   FORGE_OPERATOR_API_KEY=
   ```

### Services & Endpoints

| Service | Container / Host | URL / Port | Purpose |
| :--- | :--- | :--- | :--- |
| **Forge Web UI** | `openwrt-forge-web` | `http://127.0.0.1:3000` | 5-Step Wizard, Advanced Builder, Build History, HIL Bench, Sites, Settings & Topology |
| **FastAPI Backend** | `openwrt-forge-api` | `http://127.0.0.1:8000/docs` | Interactive OpenAPI docs, REST API, WebSocket build/QEMU/HIL streams & Agent endpoints |
| **Emulated Router LuCI** | `openwrt-forge-qemu-runner` | `http://127.0.0.1:8085` | Live OpenWrt LuCI Web UI when **Router Web UI** preview is active |
| **FastMCP AI Server** | `openwrt-forge-mcp` | `http://127.0.0.1:8002/mcp` | Streamable HTTP MCP endpoint (also supports local `stdio` via `docker compose exec`) |
| **Host HIL Bridge** *(Optional / Experimental)* | Host-native (`hil-bridge/`) | `http://127.0.0.1:8003` + UDP `:69` | Physical USB-to-TTL UART (CP210x/FTDI/CH34x) + read-only TFTP RAM boot for any OpenWrt SoC |

> **Tip — Testing Live Fleet Adoption Inside QEMU**: When creating a Fleet Site for local QEMU testing, click **Use Docker QEMU URL** (`http://10.0.2.2:8000`). Any adoption-enabled firmware launched via **Router Web UI** will automatically check into your local Fleet Controller and appear on the **Fleet Topology** map!

---

## Connecting AI Agents (MCP)

Connect Claude Desktop, Antigravity, Cursor, or custom MCP clients via either **Streamable HTTP** (`127.0.0.1:8002/mcp`) or **`stdio`**:

```json
{
  "mcpServers": {
    "openwrt-forge-http": {
      "url": "http://127.0.0.1:8002/mcp"
    },
    "openwrt-forge-stdio": {
      "command": "docker",
      "args": ["compose", "exec", "-T", "mcp", "python", "server.py", "--stdio"]
    }
  }
}
```

### Available MCP Tools (16) & Resources (5)

| Category | Tools / URIs |
| :--- | :--- |
| **Hardware & Metadata** | `toh_search_hardware`, `toh_get_device_details`, `list_openwrt_versions_and_profiles`, `list_role_presets` |
| **Conflict Engine & Build** | `resolve_package_plan`, `generate_firmware_config`, `build_firmware_image` |
| **Verification (QEMU & HIL)** | `run_qemu_verification`, `hil_list_benches`, `hil_run_hardware_verification`, `hil_send_uart_command` *(flash-write guarded)* |
| **Fleet Controller** | `controller_list_sites`, `controller_list_devices`, `controller_adopt_device`, `controller_push_config`, `controller_get_topology` |
| **MCP Resources** | `openwrt://toh/stats`, `openwrt://builds/{build_id}`, `openwrt://qemu/{run_id}/console`, `openwrt://hil/{run_id}/uart`, `openwrt://fleet/topology` |

---

## Repository Structure

```text
openwrt-forge/
├── docker-compose.yml               # 4-service stack (api, web, qemu-runner, mcp) + optional fleet-ingress
├── HANDOFF.md                       # Architecture, Schema Design & Verification Matrix
├── agent/                           # Embedded OpenWrt target scripts (<20 KB ASU defaults budget)
│   ├── 99-forge-bootstrap.sh.j2     # Jinja2 /etc/uci-defaults first-boot provisioner
│   ├── forge-agent.sh               # POSIX /bin/sh inform, config pull, SHA-256 & 45s rollback agent
│   └── forge-agent.init             # OpenWrt procd service script
├── backend/                         # FastAPI + SQLAlchemy 2.0 + Alembic + Pydantic v2
│   ├── alembic/                     # Schema migrations (8 SQLite WAL tables)
│   ├── app/
│   │   ├── data/toh_seed.json       # Offline Table of Hardware seed cache
│   │   ├── data/profile_mappings.json # Audited ToH -> canonical ASU profile mappings
│   │   ├── db/                      # Models & SQLite WAL session management
│   │   ├── routers/                 # health, builder, builds, qemu, hil, settings, sites, controller
│   │   ├── schemas/                 # Strict Pydantic v2 models & shell-safe validators
│   │   └── services/                # ToH sync, ASU client, apk/opkg parser, conflict resolver,
│   │                                # UCI generator, build/QEMU/HIL orchestrators, settings, config compiler
│   └── tests/                       # Backend + HIL test suite (pytest + httpx MockTransport)
├── docker/agent-ingress/            # Device-only reverse proxy (/api/v1/health, /api/v1/agent/*)
├── docker/qemu-runner/              # Headless QEMU x86_64/aarch64 harness, socat bridge & LuCI preview
├── docs/screenshots/                # README UI screenshots (Firmware Builder, Fleet Topology, HIL Bench)
├── hil-bridge/                      # Host-native SoC-agnostic UART/TFTP HIL daemon (CP210x/FTDI/CH34x) [Experimental]
├── frontend/                        # React 19 + TypeScript + Vite 6 + Tailwind CSS v4 SPA
└── mcp-server/                      # Standalone FastMCP server (Streamable HTTP + stdio)
```

---

## Local Development & Testing

### Backend (`pytest` + `ruff`)

```bash
cd backend
python -m venv .venv
# Windows: .\.venv\Scripts\activate   |   Linux/macOS: source .venv/bin/activate
pip install -e ".[dev]"

# Run full test suite
pytest -v

# Lint backend, QEMU runner, MCP server, and HIL bridge
ruff check app tests ../docker/qemu-runner/runner.py ../mcp-server/server.py ../hil-bridge/bridge.py ../hil-bridge/tftp_server.py
```

### Host HIL Bridge (`hil-bridge/` — Experimental)

See [`hil-bridge/README.md`](./hil-bridge/README.md) for wiring checklists, Silicon Labs CP210x driver/Linux `dialout`/`brltty` notes, and SoC bootloader defaults:

```bash
cd hil-bridge
python3 -m venv .venv
source .venv/bin/activate   # Windows PowerShell: .\.venv\Scripts\Activate.ps1
pip install -e .
python bridge.py            # Listens on :8003 and opens read-only UDP TFTP :69 during runs
```

### Frontend (`tsc` + `vite`)

```bash
cd frontend
npm install
npm run dev      # Local dev server on http://localhost:3000 (proxies /api to :8000)
npm run build    # TypeScript typecheck + production bundle
```

---

## Project Roadmap

- [x] **Phase 1 — Core Foundation & Conflict Engine**: Monorepo, 8-table SQLite WAL schema + Alembic migrations, offline/incremental OpenWrt ToH cache + canonical 22-device mapping, version-aware `apk`/`opkg` index parser, and deterministic 3-Bucket Conflict Resolution Engine.
- [x] **Phase 2 — Firmware Build Orchestrator & Dual-Mode UI**: OpenWrt ASU v1 build pipeline, mandatory 64-hex SHA-256 verification, `/etc/uci-defaults/99-forge-bootstrap` generator, guarded 5-Step Simple Wizard, bidirectional Advanced Builder, and Application Settings with offline/local ASU, package, and ToH mirrors.
- [x] **Phase 3A — Docker QEMU Pre-Flight & Live Router Web UI**: Headless `qemu-system-x86_64` / `aarch64` runner, hardware kmod filtering, per-build shadow image caching, 6-point verification suite, live WebSocket `ttyS0` console, and interactive LuCI Web UI preview (`127.0.0.1:8085`).
- [x] **Phase 3B — SoC-Agnostic Physical UART/TFTP HIL Bench** *(Experimental on `dev` — May Be Extremely Buggy)*: Host-native `hil-bridge` (`pyserial` with Silicon Labs CP210x/FTDI/CH34x auto-detection + embedded read-only UDP TFTP `:69`) supporting U-Boot, Broadcom CFE, RedBoot, and custom RAM-only `initramfs` boot templates across MediaTek, Qualcomm, Rockchip, Realtek, and Broadcom SoCs with 9-point UART hardware verification and flash-write guardrails.
- [x] **Phase 4 — Fleet Adoption Controller & FastMCP Server**: POSIX `forge-agent` with SHA-256 config verification & 45-second monotonic rollback, Config Templates with revision cascading, interactive SVG Fleet Topology view, append-only audit events, and 16-tool FastMCP server.
- [ ] **Phase 5 — Local Docker ImageBuilder & Custom On-Router Web UI** *(HTTP 501 — No Remote ASU Fallback)*: On-demand `openwrt/imagebuilder` container engine for offline builds and `FILES=` rootfs overlays (`local_imagebuilder` currently rejects builds with `501` rather than falling back to remote ASU), plus a lightweight `luci-theme-forge` / `luci-app-forge` on-router adoption dashboard.
