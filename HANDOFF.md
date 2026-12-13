# OpenWrt Forge & Fleet Controller — Project Handoff for Claude Opus 5.5

**Workspace**: `C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge`  
**Architecture & Design Spec**: `C:\Users\mickel\.gemini\antigravity\brain\9e60d17d-4990-487b-9608-f215a9725a5e\architecture_and_schema_design.md`  
**Host OS**: Windows (Docker Desktop / WSL2 Linux containers)

---

## 1. Executive Summary & Phase Status

**OpenWrt Forge & Fleet Controller** is a locally hosted Docker Compose application that combines:
1. A **Dual-Mode OpenWrt Firmware Builder** (a guarded 5-Step Simple Wizard for `router`, `dumb_ap`, `smart_ap`, `mesh_node`, and `mesh_router` + a bidirectional Advanced Mode with full dropdowns, individual package/exclusion selection, custom `/etc/uci-defaults` editor, and a deterministic 3-Bucket Conflict Resolution Engine supporting both `apk` on 25.12+ and `opkg` on 24.10).
2. A **UniFi-like Fleet Adoption & Management Controller** (`forge-agent` baked into `/etc/uci-defaults/99-forge-bootstrap`, Sites CRUD, reusable Config Templates, live adoption workflow, 45s connectivity-watchdog config rollback, audit event feed, and interactive SVG Network Topology).
3. **Tiered Pre-Flight Verification**: Tier 1 **Docker QEMU** (`qemu-system-x86_64` / `qemu-system-aarch64` with 6-point serial verification, WebSocket console viewer, and live interactive Router LuCI Web UI preview on `http://localhost:8085`).
4. A standalone **FastMCP Server** (`mcp-server/`, `mcp>=1.2.0,<2`) exposing 16 tools and 5 resources over both Streamable HTTP (`http://localhost:8002/mcp`) and `stdio`.

### Milestone Progress

| Phase | Scope | Status | Verification State |
| :--- | :--- | :--- | :--- |
| **Phase 1** | Monorepo scaffold, SQLite/SQLAlchemy 2.0 (8 tables) + Alembic (`0001`, `0002`), ToH sync/seed cache, ASU release/profile sync, `apk`/`opkg` index parser, Conflict Resolution Engine | **Complete** | Automated tests passing (`44/44` total suite) |
| **Phase 2** | ASU build orchestrator, `/etc/uci-defaults/99-forge-bootstrap` Jinja generator, React + Tailwind v4 Dual-Mode UI (Simple 5-Step + Advanced Mode), Sites CRUD, Build History | **Complete** | Verified end-to-end with real OpenWrt ASU builds |
| **Phase 3A** | Docker `qemu-runner`, shadow `x86/64` & `armsr/armv8` builds, 6-point verification suite, WebSocket live console, `Run QEMU` / `Re-run QEMU` / `Stop QEMU` / collapsible console, build-linked shadow caching, live Router LuCI Web UI (`:8085`) | **Complete** | Live-verified in Chromium (`http://localhost:3000` & `http://localhost:8085`) + pytest |
| **Phase 3B** | Windows host-native `hil-bridge` (`pyserial` + UDP TFTP + optional power relay) for physical **MediaTek Filogic** routers (**Cudy WR3000S v1 / RE3000** 3.3V TTL UART + LAN, 9-point RAM-only `initramfs` checks) | **On Hold** | Explicitly paused by user until their 3.3V USB-to-TTL adapter arrives from Amazon; DB models (`hil_benches`, `hil_runs`) & MCP stub tools already exist |
| **Phase 4** | Upgraded POSIX `forge-agent.sh` (config pull + SHA-256 + 45s safe rollback + `/api/v1/agent/ack`), Config Templates CRUD, Device push-config & audit feed, live QEMU preview check-in (`10.0.2.2:8000`), interactive SVG `TopologyView`, FastMCP server (`:8002`) | **Complete** | Live-verified in Chromium (live QEMU router check-in, adopt, template/config push, SVG topology) + FastMCP live HTTP check |
| **Phase 5** | Local Docker `openwrt/imagebuilder` fallback engine (`local_imagebuilder`) for offline / `FILES=` overlays + custom on-router OpenWrt UI (`luci-theme-forge` / `luci-app-forge`) | **Next Up** | Not started yet (`BuildEngine.LOCAL_IMAGEBUILDER` UI option currently stores an informative placeholder note) |

---

## 2. Running Docker Compose Stack

All 4 containers are defined in `docker-compose.yml` sharing the named volume `forge_data` mounted at `/data`:

| Container / Service | Host Port(s) | Internal URL | Responsibility |
| :--- | :--- | :--- | :--- |
| `openwrt-forge-api` (`api`) | `8000:8000` | `http://api:8000` | FastAPI backend (`app.main:app`), SQLite WAL `/data/forge.db`, WebSockets, mounts `./agent:/app/agent:ro` |
| `openwrt-forge-web` (`web`) | `3000:80` | `http://web:80` | React + Vite + Tailwind v4 SPA served by Nginx (proxies `/api` and WS to `api:8000`) |
| `openwrt-forge-qemu-runner` (`qemu-runner`) | `8085:8085` | `http://qemu-runner:8001` | Runs `qemu-system-x86_64` / `qemu-system-aarch64` (TCG on Windows Docker Desktop; `/dev/kvm` if present on Linux). Runs `socat` forwarder in `entrypoint.sh` (`127.0.0.1:8000 -> api:8000`) so SLIRP guests reach Forge at `http://10.0.2.2:8000`. Publishes LuCI preview on host `:8085`. |
| `openwrt-forge-mcp` (`mcp`) | `8002:8002` | `http://mcp:8002/mcp` | FastMCP server (`server.py`) over Streamable HTTP (`:8002/mcp`) or local stdio (`docker compose exec -T mcp python server.py --stdio`). |

**`/data` Shared Volume Layout**:
- `/data/forge.db` — SQLite database (`alembic/versions/0001_initial_schema.py`, `0002_site_enrollment_token.py`).
- `/data/builds/<build_id>/` — Downloaded firmware artifacts (`<Role>_<Model>_OpenWrt-<ver>-<type>.<ext>`), `sha256sums.txt`, and cached shadow QEMU images (`qemu-shadow-{qemu_arch}.img.gz`).
- `/data/qemu-logs/<run_id>.log` — Full serial console transcripts for QEMU runs.
- `/data/cache/` — Local ToH cache + ASU/index caches.
- `/data/hil-logs/` — Reserved for Phase 3B UART transcripts.

---

## 3. Repository & Codebase Map

### `agent/` (POSIX OpenWrt Target Payload)
- `agent/forge-agent.sh` — Lightweight POSIX `/bin/sh` agent (`curl` / `uclient-fetch`, `jsonfilter`, `uci`, `sha256sum`): informs `/api/v1/agent/inform`, pulls UCI batch from `/api/v1/agent/config/{device_id}`, verifies SHA-256, backs up `/etc/config -> /tmp/forge-backup`, applies changes, waits up to **45 seconds** for `${ctrl_url}/api/v1/health` reachability, rolls back `/etc/config` on failure, and ACKs `/api/v1/agent/ack`.
- `agent/forge-agent.init` — OpenWrt `procd` init script (`/etc/init.d/forge-agent`).
- `agent/99-forge-bootstrap.sh.j2` — Jinja2 template rendered into `/etc/uci-defaults/99-forge-bootstrap` (admin credentials + optional non-root `rpcd` login, SSH keys, role-specific `network`/`dhcp`/`bridge-vlan`/`batman-adv`/`wireless` UCI config, Open/WPA-PSK Legacy/WEP Legacy/WPA2/WPA3 security, disabled services, and conditional `forge-agent` enablement only when `adoption_enabled` is true).

### `backend/` (FastAPI + SQLAlchemy 2.0 + Pydantic v2)
- **Local Python venv**: `C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\backend\.venv` (Python 3.12.8).
- **Routers (`backend/app/routers/`)**:
  - `health.py` — `GET /api/v1/health`
  - `builder.py` — Role presets (`/builder/roles`), ToH search/status/incremental sync (`/toh/search`, `/toh/status`, `/toh/sync`), ASU releases & profiles (`/asu/releases`, `/asu/profiles`), package conflict resolver (`POST /builder/resolve`), UCI generator (`POST /builder/generate-uci`).
  - `builds.py` — Firmware builds CRUD + `DELETE /api/v1/builds/{build_id}` (removes DB row, cascaded QEMU runs/logs, and disk artifacts), artifact download, WS `/ws/builds/{build_id}`.
  - `qemu.py` — `POST /builds/{id}/qemu-verify`, `/qemu/runs/{id}`, `/qemu/runs/{id}/console`, `POST /qemu/runs/{id}/stop`, WS `/ws/qemu/{id}`, and live Router Web UI preview endpoints (`/builds/{id}/qemu-preview/start`, `/qemu/preview/status`, `/qemu/preview/stop`).
  - `sites.py` — Sites CRUD (`/api/v1/sites`, `PATCH`, `POST /{id}/rotate-token`, `DELETE`).
  - `controller.py` — Phase 4 Fleet Controller: agent `/agent/inform`, `/agent/config/{id}`, `/agent/ack`; devices CRUD + `/devices/{id}/adopt` + `/devices/{id}/push-config`; templates `/templates` (`PATCH` bumps template version + cascades `config_version_desired` to assigned devices); `/fleet/topology`; `/fleet/events`.
- **Services (`backend/app/services/`)**:
  - `conflict_resolver.py` & `pkg_index.py` — Dual `apk` / `opkg` index parser + curated mutual-exclusion rules (`wpad`, `dnsmasq`, `firewall4`/`firewall`, `batctl`, `ip`, `iw`, `tcpdump`, `luci-ssl`) returning 3 buckets + hard conflicts + flash estimate.
  - `toh_sync.py` (+ `backend/app/data/toh_seed.json`) — Handles live OpenWrt `toh.json` dict-mapped columns + incremental ETag diff sync (reports `added` / `updated` counts) + fuzzy scoring & hardware warnings (such as late-2025 Cudy 3000-series `F50L1G41LC` SPI-NAND note).
  - `asu_client.py` — Caches `overview.json` / `profiles.json` and parses two-tier OpenWrt release branches (`latest` + point releases).
  - `uci_generator.py` — Strict `_safe_shquote` shell sanitizer (`\0`/`\n`/`\r` rejected), enforces 20,480-byte ASU defaults cap.
  - `build_orchestrator.py` — ASU submission & polling, role-prefixed artifact naming (e.g., `SmartAP_WR3000S_OpenWrt-25.12.6-sysupgrade.bin`), image format filtering (`selected_image_types`), `adoption_enabled` tracking in `conflict_report_json`.
  - `qemu_orchestrator.py` — Separates hardware-only kmods/firmware (`filtered_hw_packages_json`), reuses build-linked cached shadow images (`_find_reusable_local_image` & `find_cached_shadow_image`), coordinates `qemu-runner`, preserves `stopped` status on user abort.
  - `config_compiler.py` — Compiles Device + `ConfigTemplate` + `Site` into deterministic `uci batch` script + SHA-256 hex digest.
- **Database (`backend/app/db/models.py`)**: All 8 tables exist (`sites`, `config_templates`, `firmware_builds`, `qemu_runs`, `devices`, `adoption_events`, `hil_benches`, `hil_runs`).

### `docker/qemu-runner/`
- `entrypoint.sh` — Starts `socat TCP-LISTEN:8000,fork,reuseaddr TCP:api:8000` (so QEMU guest `10.0.2.2:8000` reaches `openwrt-forge-api`) and launches Uvicorn on `:8001`.
- `runner.py` — Runs 6-point serial verification (`POST /runs`, `POST /runs/{run_id}/stop`) and single-instance interactive LuCI preview VM (`POST /preview/start`, `GET /preview/status`, `POST /preview/stop`).

### `mcp-server/`
- `server.py` (`pyproject.toml`, `Dockerfile`) — `FastMCP` server (`mcp>=1.2.0,<2`) backed by `FORGE_API_URL` exposing:
  - **16 Tools**: `toh_search_hardware`, `toh_get_device_details`, `list_openwrt_versions_and_profiles`, `list_role_presets`, `resolve_package_plan`, `generate_firmware_config`, `build_firmware_image`, `run_qemu_verification`, `hil_list_benches`, `hil_run_hardware_verification`, `hil_send_uart_command` (blocks `nand/sf/mtd erase|write` & `sysupgrade`!), `controller_list_sites`, `controller_list_devices`, `controller_adopt_device`, `controller_push_config`, `controller_get_topology`.
  - **5 Resources**: `openwrt://toh/stats`, `openwrt://builds/{build_id}`, `openwrt://qemu/{run_id}/console`, `openwrt://hil/{run_id}/uart`, `openwrt://fleet/topology`.

### `frontend/` (React 19 + Vite 6 + Tailwind v4 + TypeScript)
- `src/App.tsx` — Persists wizard step, max unlocked step, mode, and `BuilderDraftState` in `localStorage` (`openwrt_forge_state_v1`), auto-polls fleet state when viewing `sites` or `topology`.
- `src/components/SimpleWizard.tsx` — Locked/sequential 5-step stepper, ToH autocomplete + incremental sync, two-tier branch/version dropdowns, Open/WPA Legacy/WEP Legacy security options, `SecretInput` reveal eye icons, Router Admin credentials for all roles, Step 4 `Enable Fleet Adoption` toggle + Site auto-fill + `Use Docker QEMU (10.0.2.2:8000)` helper, Step 5 `BuildOptionsModal` (`sysupgrade` / `squashfs` / `ext4`).
- `src/components/AdvancedBuilder.tsx` — 6-section full configurator sharing bidirectional draft state with `SimpleWizard`, live `ConflictDiffPanel`.
- `src/components/BuildProgressCard.tsx` & `src/components/BuildHistory.tsx` — Progress bar, artifact downloads, Delete button with confirm, `Run QEMU` → `Re-run QEMU` transition, `QEMU Console`, and `Router Web UI`.
- `src/components/QemuConsoleModal.tsx` — 6-point checklist (with neutral `Inactive` state for Check #6 when adoption is off), header actions (`Launch Router UI`, `Re-run QEMU`, `Stop QEMU`, status badge), collapsible `Live Serial Console (ttyS0)` (`Minimize` / `Open Console`).
- `src/components/QemuPreviewBanner.tsx` — Bring-up progress bar + 4 milestone pills + auto-expanded boot log while booting + persistent `Boot Log` toggle + `Open Router Web UI` (`http://localhost:8085`).
- `src/components/SitesPanel.tsx`, `TemplatesPanel.tsx`, `TopologyView.tsx` — Sites create/edit/token-rotate, Config Templates CRUD, Fleet Devices sync badges/template selector/`Adopt`/`Push Config`, Fleet Audit Events feed, interactive SVG Network Topology map + Node Inspector, and FastMCP connection/tools card.

---

## 4. Critical Technical Invariants & Hard-Won Fixes (Do Not Regress!)

1. **ASU `"diff_packages": False` is Mandatory**:
   OpenWrt ASU treats `diff_packages: true` as an exact absolute manifest and strips default core packages (`uci`, `apk`, `netifd`, `base-files`, `uhttpd`), causing broken images in QEMU (`Missing: luci, ...` and `/usr/bin/forge-agent` missing). Both `build_orchestrator.py` and `qemu_orchestrator.py` must send `"diff_packages": False` when submitting to `/api/v1/build` (passing additive packages plus explicit `-pkg` removals).
2. **OpenWrt 25.12+ uses `apk`, 24.10 uses `opkg`**:
   Use `apk info 2>/dev/null || opkg list-installed 2>/dev/null` for clean bare package name auditing over serial.
3. **QEMU Serial Console Flags & Split Echo Markers**:
   - **Never** combine `-nographic` with `-serial stdio` (`cannot use stdio by multiple character devices`). Always use `-display none -monitor none -serial stdio`.
   - Always split serial markers with `printf` (e.g., `printf '\n%s%s\n' '__EN' 'D_...'` and `printf '%s%s\n' '__FORGE' '_UCI_OK__'`) so 80-column serial echo line wrapping never triggers false marker matches.
   - Wait up to 20s for `/etc/uci-defaults` to become empty before asserting UCI checks because ASU executes `defaults` via `/etc/uci-defaults/99_custom` asynchronously relative to early console prompts.
4. **Live LuCI Preview (`http://localhost:8085`) Invariants**:
   - **NEVER** call `/etc/init.d/uhttpd restart` during preview bring-up — it kills the running `uhttpd` listening on `:80` and triggers slow self-signed TLS cert generation under TCG QEMU. Wait for `pidof uhttpd` and only `start` if absent.
   - Wait for `eth1` SLIRP DHCP (`10.0.2.x`) and use **`nft insert rule`** (top of `inet fw4 input` and `input_wan`), **never** `nft add rule` (which appends *after* `jump reject_from_wan` on `router` / `mesh_router` roles and causes `ERR_EMPTY_RESPONSE`).
   - OpenWrt LuCI sends `X-Frame-Options: sameorigin`, blocking cross-origin `<iframe>` embedding from `:3000`. Always link out (`target="_blank"`) to `http://localhost:8085` rather than adding an iframe back.
   - Always verify live HTTP (`/cgi-bin/luci/`) with `_probe_http_ready` before transitioning `PreviewManager` to `ready`, and keep `PreviewManager.snapshot()` checking `task_active or proc_running`.
5. **QEMU Caching & Button Semantics**:
   - Build-linked cached shadow images use deterministic per-build, per-arch filenames: `/data/builds/{build_id}/qemu-shadow-{qemu_arch}.img.gz`. Never regress `execute_qemu_run` back to `_find_reusable_local_image` only.
   - Untested builds must display **`Run QEMU`**; tested builds display **`QEMU Console`** + **`Re-run QEMU`**.
   - Check #6 (`Loopback Adoption Test`) must only run when `adoption_enabled` is true on the build; otherwise `QemuRun` stores `run_adoption_check = False` and displays as neutral **Inactive**.
6. **20 KB ASU `defaults` Limit & `forge-agent.sh` Size**:
   ASU enforces `max_defaults_length` (~20,480 bytes). Keep `agent/forge-agent.sh` and `99-forge-bootstrap.sh.j2` compact POSIX `/bin/sh` (`test_uci_generator.py` explicitly asserts `res.size_bytes < 20480` across all 5 roles).
7. **FastMCP Version Pin (`mcp>=1.2.0,<2`)**:
   `mcp 2.x` removed `mcp.server.fastmcp.FastMCP` (renaming it to `MCPServer`). Keep `"mcp>=1.2.0,<2"` in `mcp-server/pyproject.toml` and `mcp-server/Dockerfile` unless migrating `mcp-server/server.py` intentionally to `mcp 2.x`.
8. **Windows Development / Test Environment Constraints**:
   - **Sandboxed Python `asyncio` hang**: Inside network-isolated Windows sandboxes, `asyncio.new_event_loop()` (and FastAPI `TestClient` / `pytest-asyncio`) hangs trying to create a loopback socketpair. Run `pytest` and `docker compose` commands **unsandboxed** (`BypassSandbox: true`). `ruff` and `npm run build` run cleanly inside the sandbox.

---

## 5. Verification Commands (All Passing as of Handoff)

Run these from Windows PowerShell (`backend` & `frontend` checks):

```powershell
# 1. Backend lint (0 errors)
C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\backend\.venv\Scripts\ruff.exe check `
  C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\backend\app `
  C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\backend\tests

# 2. Full backend pytest suite (44 passed across 10 files)
C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\backend\.venv\Scripts\pytest.exe -v `
  C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\backend\tests

# 3. Frontend TypeScript typecheck + Vite production bundle
npm --prefix C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\frontend run build

# 4. Rebuild & start all 4 Docker Compose services
docker compose -f C:\Users\mickel\.gemini\antigravity\scratch\openwrt-forge\docker-compose.yml up -d --build
```

---

## 6. Roadmap for Next Sessions (Claude Opus 5.5)

### Immediate Next Milestone: **Phase 5 — Local Docker ImageBuilder & Custom On-Router Web UI**
1. **Local ImageBuilder Service (`docker/imagebuilder/`)**:
   - Add an on-demand `imagebuilder` service (e.g., Compose profile `local-builder` or dynamic container orchestration using official `openwrt/imagebuilder` tarballs/images for the chosen `target/subtarget` + `openwrt_version`) wired to `BuildEngine.LOCAL_IMAGEBUILDER` in `backend/app/services/build_orchestrator.py`.
   - Support custom `FILES=` rootfs overlays (including pre-installed `forge-agent`, TLS CA certs, custom LuCI packages, and offline builds when ASU does not carry custom packages).
   - Stream build logs live over existing `/api/v1/ws/builds/{build_id}` and save resulting artifacts under `/data/builds/<build_id>/` using the same `format_friendly_artifact_name` naming convention.
2. **Custom On-Router OpenWrt Web UI (`luci-theme-forge` / `luci-app-forge`)**:
   - Build lightweight on-router UI assets (~150 KB footprint for 8–16 MB flash devices) in a new `router-ui/` or `feeds/forge/` directory:
     - Clean dark/UniFi-inspired LuCI theme CSS (`luci-theme-forge`) + client-side status/adoption dashboard (`luci-app-forge`) backed by OpenWrt `ubus`/`rpcd` + `/etc/config/forge` status (showing adoption state, controller URL, last inform, config version, mesh/VLAN overview, and one-click re-inform).
     - Inject into `local_imagebuilder` `FILES=` overlays (or package as `.apk`/`.ipk`), and verify the custom UI live inside our QEMU preview at `http://localhost:8085`.

### Deferred Hardware Milestone: **Phase 3B — Physical MediaTek Filogic UART/TFTP HIL (`hil-bridge/`)**
Wait for user confirmation that their **3.3V USB-to-TTL adapter** has arrived before implementing Phase 3B. When ready, implement per Sections 2 & 5.C of `architecture_and_schema_design.md`:
- Host-native Python `hil-bridge` (`:8003`, `pyserial` at `115200 8N1` with COM-port mutex + UDP TFTP server on `:69` for `192.168.1.88`) communicating with Docker `api` via `FORGE_HIL_BRIDGE_URL=http://host.docker.internal:8003`.
- RAM-only U-Boot `tftpboot 0x46000000` + `bootm` automation (`boot_mode="initramfs_ram_only"`, zero flash wear, destructive U-Boot/flash commands blocked unless explicitly authorized).
- 9-point HIL verification checks (`Checks 1-6` + real Wi-Fi 6/mesh radio bring-up, DSA `bridge vlan show`, bootloader/SPI-NAND flash ID detection for `F50L1G41LC`) + wire up `hil_list_benches`, `hil_run_hardware_verification`, and `hil_send_uart_command` in `mcp-server/server.py`.
