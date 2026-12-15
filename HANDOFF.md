# OpenWrt Forge & Fleet Controller — Architecture & Schema Design

> **Document Purpose**: Architecture, database schema, wire-protocol, conflict resolution, QEMU/HIL verification, and MCP interface specification for **OpenWrt Forge & Fleet Controller**. Distinguishes between features implemented and tested under mock/offline harnesses vs components requiring live external infrastructure or Phase 3B/5 implementation (see Section 8 Verification Matrix).

---

## 1. System Overview & Architectural Decisions

**OpenWrt Forge & Fleet Controller** integrates four subsystems into a locally hosted Docker Compose platform:

1. **Dual-Mode OpenWrt Firmware Builder**: A guarded **5-Step Simple Wizard** for five network roles (`router`, `dumb_ap`, `smart_ap`, `mesh_node`, `mesh_router`) paired with a bidirectional **Advanced Builder** and a deterministic **3-Bucket Conflict Resolution Engine** supporting both `apk` (OpenWrt 25.12+ / SNAPSHOT) and `opkg` (OpenWrt 24.10).
2. **UniFi-Style Fleet Adoption & Provisioning Controller**: Manages sites, hashed enrollment tokens (shown once on creation/rotation), reusable UCI **Config Templates**, device adoption, hierarchical topology mapping, and safe configuration rollouts with a **45-second monotonic connectivity rollback watchdog** via a zero-dependency POSIX `/bin/sh` agent (`forge-agent`).
3. **Tiered Pre-Flight Verification (Docker QEMU + Hardware-in-the-Loop)**:
   - **Tier 1 (Implemented — Host QEMU/Live Image Verification Pending Hardware/Container Run)**: Headless `qemu-system-x86_64` / `qemu-system-aarch64` container executing a 6-point serial verification suite against cached shadow builds and exposing the emulated router's live OpenWrt LuCI Web UI on loopback port `127.0.0.1:8085`.
   - **Tier 2 (Phase 3B Designed / Schema Ready)**: Host-native `hil-bridge` (`pyserial` + UDP TFTP) driving physical MediaTek Filogic boards (e.g., Cudy WR3000S v1 / RE3000) over 3.3V TTL UART in unbrickable RAM-only `initramfs` mode (`tftpboot` + `bootm`).
4. **Model Context Protocol (MCP) Server**: Standalone FastMCP service (`mcp>=1.2.0,<2`) exposing 16 tools and 5 resources over loopback Streamable HTTP (`127.0.0.1:8002/mcp`) and `stdio` for AI-driven hardware intake, firmware builds, pre-flight verification, and fleet management.

### Key Architectural Decisions

| Dimension | Decision | Rationale |
| :--- | :--- | :--- |
| **Controller Model** | Custom FastAPI Fleet Controller + POSIX `/bin/sh` `forge-agent` | Zero Python/Node runtime footprint on constrained 8–16 MB flash routers; fits inside OpenWrt ASU's 20,480-byte `defaults` limit while supporting mandatory SHA-256 verification and 45s monotonic auto-rollback. |
| **Firmware Build Engine** | OpenWrt ASU API v1 (active primary); `local_imagebuilder` returns HTTP `501` (Phase 5 planned) | Cloud builds via `sysupgrade.openwrt.org/api/v1/build` with `/etc/uci-defaults` injection. `local_imagebuilder` explicitly rejects with `501` (never silently falling back to remote ASU). |
| **Package Manager Compatibility** | Dual `apk` (OpenWrt 25.12+ / SNAPSHOT) & `opkg` (OpenWrt 24.10 and older) | Automatically switches index parsers (`APKINDEX` `!pkg` negative dependencies vs `Packages` `Conflicts:`), fetches versioned package indices with fallback labeling (`resolution_source`), and adapts serial package audit commands. |
| **Tier 1 QEMU Emulation** | Dedicated Linux `qemu-runner` container (`x86/64` & `armsr/armv8` shadow images) + `socat` SLIRP bridge | Uses TCG software emulation out of the box (optional `/dev/kvm` device mapping commented in `docker-compose.yml` for Linux hosts). Sanitizes secrets before remote shadow ASU builds and strips SoC-only kmods/firmware transparently. |
| **Tier 2 Physical HIL (Phase 3B)** | Host-native `hil-bridge` (`pyserial` `115200 8N1` + UDP TFTP `:69`) | Avoids Windows Docker Desktop / WSL2 COM-port passthrough friction and tests physical `mt7915e`/`mt7981` Wi-Fi 6 radios and DSA switch VLANs purely in RAM (`initramfs`) with zero flash wear. |
| **Persistence Layer** | SQLite in WAL mode (`synchronous=NORMAL`, `busy_timeout=15000`, `foreign_keys=ON`) + shared `/data` volume | Consistent 15s lock timeout across `sqlite3` `connect_args` and `PRAGMA busy_timeout` supporting concurrent FastAPI readers, device informs, and orchestrators. |

### High-Level System Architecture

```mermaid
flowchart TB
    browser["Operator Browser (:3000 Forge UI / :8085 Emulated LuCI)"]
    agent_ai["AI Client (Claude / Antigravity / Cursor)"]

    subgraph docker["Local Docker Compose Stack"]
        web["openwrt-forge-web (React 19 + Tailwind v4 + Nginx :3000)"]
        api["openwrt-forge-api (FastAPI + SQLAlchemy 2.0 :8000)"]
        qemu["openwrt-forge-qemu-runner (QEMU x86_64/aarch64 + socat :8001 / :8085)"]
        mcp["openwrt-forge-mcp (FastMCP Streamable HTTP :8002 & stdio)"]
        ib["imagebuilder (Phase 5 Profile: Local Offline / FILES=)"]
        data[("Shared Volume forge_data (/data: forge.db, cache, builds, qemu-logs)")]
    end

    subgraph hil["Phase 3B: Host-Native HIL Bench (Windows / Linux)"]
        hilbridge["hil-bridge (:8003 pyserial + TFTP 192.168.1.88)"]
        hilboard["MediaTek Filogic DUT (Cudy WR3000S v1 / RE3000 via 3.3V UART + LAN)"]
    end

    subgraph upstream["Upstream OpenWrt Infrastructure"]
        toh["OpenWrt ToH (openwrt.org/toh.json)"]
        asu["OpenWrt ASU v1 (sysupgrade.openwrt.org)"]
        dl["OpenWrt Downloads (downloads.openwrt.org)"]
    end

    subgraph fleet["Adopted OpenWrt Fleet"]
        r1["Gateway / Mesh Router (forge-agent)"]
        ap1["Dumb / Smart AP (forge-agent)"]
        m1["Mesh Satellite Node (forge-agent)"]
    end

    browser -->|"HTTP + WebSocket (3600s timeout)"| web
    browser -->|"HTTP :8085 (hostfwd -> guest :80)"| qemu
    web -->|"Proxy /api/*"| api
    agent_ai -->|"MCP HTTP /mcp or stdio"| mcp
    mcp -->|"REST /api/v1/*"| api
    api --> data
    qemu --> data
    api -->|"ETag / Incremental Diff Sync"| toh
    api -->|"POST /api/v1/build (diff_packages=false)"| asu
    api -->|"Target profiles.json & pkg indices"| dl
    api -->|"NDJSON Stream /runs & /preview/*"| qemu
    qemu -->|"SLIRP 10.0.2.2:8000 -> socat -> api:8000"| api
    api -.->|"Phase 3B HTTP/WS"| hilbridge
    hilbridge -.->|"UART 115200 8N1 + TFTP initramfs"| hilboard
    api -.->|"Phase 5 Local Build"| ib
    r1 & ap1 & m1 -->|"Inform / Config Pull / 45s Safe Ack"| api
```

---

## 2. Repository & Docker Compose Topology

### Monorepo Layout

```text
openwrt-forge/
├── docker-compose.yml
├── .env.example
├── README.md
├── HANDOFF.md
├── agent/
│   ├── 99-forge-bootstrap.sh.j2     # Jinja2 /etc/uci-defaults first-boot template (shquote-hardened)
│   ├── forge-agent.sh               # POSIX adoption, config pull, SHA-256 & 45s rollback daemon
│   └── forge-agent.init             # OpenWrt procd init script
├── backend/
│   ├── Dockerfile
│   ├── pyproject.toml
│   ├── alembic.ini
│   ├── alembic/versions/
│   │   ├── 0001_initial_schema.py   # Core 8-table schema
│   │   └── 0002_site_enrollment_token.py
│   ├── app/
│   │   ├── main.py                  # FastAPI lifespan (init_db + engine.dispose) & CORS
│   │   ├── config.py                # Environment settings & /data directory helpers
│   │   ├── data/toh_seed.json       # Tracked offline OpenWrt Table of Hardware seed
│   │   ├── db/
│   │   │   ├── base.py
│   │   │   ├── models.py            # 8 SQLAlchemy 2.0 ORM models
│   │   │   └── session.py           # SQLite WAL + busy_timeout + foreign_keys pragmas
│   │   ├── schemas/                 # Pydantic v2 contracts & regex input validators
│   │   ├── services/
│   │   │   ├── toh_sync.py          # Live dict/list ToH parser, incremental sync & fuzzy search
│   │   │   ├── asu_client.py        # ASU overview, upstream downloads profiles.json & path guards
│   │   │   ├── pkg_index.py         # Version-aware apk (25.12+) & opkg (24.10) index parsers
│   │   │   ├── conflict_resolver.py # 3-Bucket Conflict Engine & flash delta estimator
│   │   │   ├── uci_generator.py     # Shell-safe Jinja renderer & 20,480-byte ASU cap check
│   │   │   ├── build_orchestrator.py# ASU build poller, SHA-256 verifier, friendly artifact naming
│   │   │   ├── qemu_orchestrator.py # HW kmod filter, per-build shadow cache & NDJSON stream hub
│   │   │   └── config_compiler.py   # Deterministic uci batch compiler + SHA-256 digest
│   │   └── routers/                 # health, builder, builds, qemu, sites, controller
│   └── tests/                       # 48 unit & integration tests across 10 test modules
├── docker/
│   └── qemu-runner/
│       ├── Dockerfile               # Debian bookworm-slim + qemu-system-x86/arm + socat + FastAPI
│       ├── entrypoint.sh            # socat 127.0.0.1:8000 -> api:8000 + uvicorn :8001
│       └── runner.py                # 6-point serial harness & locked PreviewManager (:8085)
├── frontend/
│   ├── Dockerfile                   # Multi-stage Node 22 build -> Nginx Alpine
│   ├── nginx.conf                   # SPA fallback + /api/ WebSocket proxy (3600s timeouts)
│   └── src/
│       ├── App.tsx                  # Persistent localStorage draft/wizard state & fleet polling
│       ├── api/client.ts            # Typed REST/WS client & getEffectiveAddPackages()
│       ├── types/forge.ts           # Shared TypeScript interfaces & security presets
│       ├── utils/clipboard.ts       # HTTPS + plain-HTTP LAN fallback clipboard utility
│       └── components/              # SimpleWizard, AdvancedBuilder, ConflictDiffPanel,
│                                    # BuildOptionsModal, BuildProgressCard, BuildHistory,
│                                    # QemuConsoleModal, QemuPreviewBanner, SitesPanel,
│                                    # TemplatesPanel, TopologyView, SecretInput
└── mcp-server/
    ├── Dockerfile
    ├── pyproject.toml               # Pins mcp>=1.2.0,<2 + httpx>=0.28.0
    └── server.py                    # 16 MCP Tools & 5 MCP Resources (HTTP :8002/mcp + stdio)
```

### Shared `/data` Volume Layout (`forge_data`)

- `/data/forge.db` — SQLite WAL database managed by Alembic (`alembic upgrade head` runs automatically on `api` startup).
- `/data/cache/toh.json` — Locally cached OpenWrt Table of Hardware merged incrementally from `openwrt.org/toh.json` (falls back seamlessly to `backend/app/data/toh_seed.json` offline).
- `/data/cache/asu/` — TTL-cached `overview.json` and per-target `profiles/<version>/<target>_<subtarget>.json`.
- `/data/builds/<build_id>/` — Downloaded firmware images renamed to `<Role>_<Model>_OpenWrt-<ver>-<type>.<ext>`, `sha256sums.txt`, and deterministic cached QEMU shadow images (`qemu-shadow-x86_64.img.gz` / `qemu-shadow-aarch64.img.gz`).
- `/data/qemu-logs/<run_id>.log` — Complete stripped-ANSI `ttyS0` serial boot transcripts.
- `/data/hil-logs/<run_id>.log` — Reserved for Phase 3B physical UART transcripts.

---

## 3. Database Schema (SQLite WAL + SQLAlchemy 2.0)

All 8 tables are created and versioned via `backend/alembic/versions/0001_initial_schema.py` and `0002_site_enrollment_token.py`. Every SQLite connection enforces:
- `PRAGMA journal_mode=WAL;`
- `PRAGMA synchronous=NORMAL;`
- `PRAGMA busy_timeout=5000;` (paired with SQLAlchemy `timeout=15`)
- `PRAGMA foreign_keys=ON;`

### 1. `sites`
Deployment boundaries grouping fleet devices, regulatory settings, and adoption tokens.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | UUID primary key |
| `name` | `VARCHAR(128)` | `UNIQUE NOT NULL` (e.g., `"Home Lab"`) |
| `timezone` | `VARCHAR(64)` | Default `"UTC"` |
| `country_code` | `VARCHAR(2)` | ISO-3166 wireless regulatory domain, default `"US"` |
| `controller_url` | `VARCHAR(255)` | Controller base URL (`http://10.0.2.2:8000` for Docker QEMU or host LAN IP) |
| `enrollment_token` | `VARCHAR(255)` | Legacy nullable column (kept `NULL`; raw token shown once on create/rotate and omitted from `SiteRead`) |
| `enrollment_token_hash` | `VARCHAR(255)` | `NOT NULL` SHA-256 digest compared via constant-time `secrets.compare_digest` |
| `auto_adopt` | `BOOLEAN` | If `true`, valid token immediately issues `device_secret`; if `false`, enters `pending_adoption` |
| `created_at` | `DATETIME` | UTC timestamp |

### 2. `config_templates`
Reusable role-scoped UCI configuration blueprints assigned to one or many devices within a site.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | UUID primary key |
| `site_id` | `VARCHAR(36)` | `FK -> sites.id ON DELETE CASCADE` |
| `name` | `VARCHAR(128)` | Template display name |
| `role` | `VARCHAR(32)` | `router \| dumb_ap \| smart_ap \| mesh_node \| mesh_router` |
| `network_schema_json` | `JSON` | `lan_proto`, `lan_ip`, `lan_netmask`, `gateway`, `dns`, `wan_proto`, `vlans` |
| `wireless_schema_json` | `JSON` | `radio`, `ssid` (or `ssids[]`), `encryption`, `key`, `isolate`, `fast_roaming` (`ConfigTemplateRead` redacts `key` to `has_key`) |
| `mesh_schema_json` | `JSON` | `radio`, `mesh_id`, `mesh_key`, `use_batman_adv` (`ConfigTemplateRead` redacts `mesh_key` to `has_mesh_key`) |
| `version` | `INTEGER` | Monotonic revision (`PATCH /templates/{id}` increments `version`, preserves omitted secrets, and cascades `config_version_desired` to assigned devices) |
| `updated_at` | `DATETIME` | UTC timestamp |

### 3. `devices`
Inventory, adoption state, topology links, and config sync state for every discovered or adopted OpenWrt node.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | UUID primary key |
| `mac_address` | `VARCHAR(17)` | `UNIQUE NOT NULL`, normalized lowercase `aa:bb:cc:dd:ee:ff` |
| `hostname` | `VARCHAR(128)` | Device system hostname |
| `site_id` | `VARCHAR(36)` | `FK -> sites.id ON DELETE CASCADE` |
| `role` | `VARCHAR(32)` | Assigned device role |
| `template_id` | `VARCHAR(36)` | Nullable `FK -> config_templates.id ON DELETE SET NULL` |
| `hardware_target` | `VARCHAR(128)` | Reported board target (e.g., `"mediatek/filogic"`, `"x86/64"`) |
| `hardware_profile` | `VARCHAR(128)` | Reported model/profile (e.g., `"cudy_wr3000s-v1"`) |
| `openwrt_version` | `VARCHAR(32)` | Running `DISTRIB_RELEASE` |
| `firmware_build_id` | `VARCHAR(36)` | Nullable `FK -> firmware_builds.id ON DELETE SET NULL` |
| `adoption_state` | `VARCHAR(32)` | `discovered \| pending_adoption \| adopting \| adopted \| provisioning \| online \| offline \| degraded \| error` |
| `ip_address` | `VARCHAR(64)` | Last reported LAN/management IPv4 address |
| `uplink_device_id` | `VARCHAR(36)` | Nullable self-`FK -> devices.id ON DELETE SET NULL` (validated against cross-site links, cycles & missing IDs) |
| `uplink_type` | `VARCHAR(16)` | `wired \| mesh \| wireless \| unknown` |
| `config_version_desired` | `INTEGER` | Target config revision queued on controller (default `1`) |
| `config_version_applied` | `INTEGER` | Last revision confirmed via `/api/v1/agent/ack` (default `0`) |
| `device_secret_hash` | `VARCHAR(255)` | Nullable SHA-256 hash of per-device Bearer secret issued upon adoption |
| `last_seen_at` | `DATETIME` | UTC timestamp of last inform/pull/ack |
| `telemetry_json` | `JSON` | `uptime_sec`, `mem_available_kb`, `suspended_config_version`, and interface/radio stats |

### 4. `firmware_builds`
Record of every firmware build, resolved package plan, UCI script, and verified output artifacts.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | UUID primary key |
| `target` | `VARCHAR(128)` | OpenWrt `target/subtarget` |
| `profile` | `VARCHAR(128)` | OpenWrt ASU profile ID |
| `openwrt_version` | `VARCHAR(32)` | Exact release version or `SNAPSHOT` |
| `role` | `VARCHAR(32)` | Role preset or `"custom"` |
| `builder_mode` | `VARCHAR(16)` | `simple \| advanced` |
| `engine` | `VARCHAR(32)` | `asu \| local_imagebuilder` (`local_imagebuilder` returns HTTP `501` without remote ASU fallback) |
| `requested_packages_json` | `JSON` | User/role requested package additions |
| `resolved_packages_json` | `JSON` | Final package array including `-pkg` exclusions |
| `conflict_report_json` | `JSON` | 3-bucket diff report + `resolution_source`, `adoption_enabled`, `selected_image_types`, `image_filter_fallback`, `current_stage`, `progress_pct`, `build_logs`, `build_error` |
| `uci_defaults_script` | `TEXT` | Exact rendered `99-forge-bootstrap` script (redacted from `FirmwareBuildRead` -> exposes `has_uci_defaults` / `uci_defaults_size_bytes`) |
| `asu_request_hash` | `VARCHAR(128)` | Upstream ASU request hash |
| `status` | `VARCHAR(32)` | `queued \| building \| succeeded \| failed` |
| `artifacts_json` | `JSON` | Array of `{filename, original_filename, image_type, size_bytes, sha256, sha256_verified}` |
| `qemu_run_id` | `VARCHAR(36)` | Most recent linked `qemu_runs.id` |
| `created_at` | `DATETIME` | UTC timestamp |

### 5. `qemu_runs`
Tracks Tier 1 Docker QEMU generic boot verification runs.

| Column | Type | Constraints / Notes |
| :--- | :--- | :--- |
| `id` | `VARCHAR(36)` | UUID primary key |
| `build_id` | `VARCHAR(36)` | `FK -> firmware_builds.id ON DELETE CASCADE` |
| `qemu_arch` | `VARCHAR(16)` | `x86_64 \| aarch64` |
| `qemu_target` | `VARCHAR(32)` | `x86/64 \| armsr/armv8` |
| `shadow_packages_json` | `JSON` | Generic-compatible packages tested in QEMU |
| `filtered_hw_packages_json` | `JSON` | SoC/radio `kmod-*`, firmware blobs, and bootloader tools excluded from the generic VM |
| `status` | `VARCHAR(32)` | `queued \| building_test_image \| booting \| running_checks \| passed \| failed \| timed_out \| stopped` |
| `boot_duration_sec` | `FLOAT` | Seconds from QEMU launch to `procd` / console ready |
| `checks_json` | `JSON` | Pass/fail/skipped dictionary for Checks 1–6 + `run_adoption_check` flag |
| `console_log_path` | `VARCHAR(512)` | Log file path under `/data/qemu-logs/<run_id>.log` |
| `started_at` | `DATETIME` | UTC timestamps |

### 6. `adoption_events`
Append-only fleet audit log (`id INTEGER AUTOINCREMENT`, `device_id FK -> devices.id ON DELETE SET NULL`, `event_type`, `severity`, `payload_json`, `created_at`). Records `device_discovered`, `adoption_approved`, `adopted`, `device_updated`, `template_updated`, `config_pushed`, `config_pulled`, `config_applied`, `config_rollback`, `config_error`, `device_deleted`, and `site_deleted`. Deleting a device or site detaches `device_id` to `NULL` and retains events with `archived_device_id` / `archived_device_hostname` / `archived_site_id` metadata.

### 7. `hil_benches` & 8. `hil_runs` (Phase 3B Schema Ready)
- **`hil_benches`**: Registers physical UART/TFTP routers (`id`, `name`, `hardware_target`, `hardware_profile`, `board_model`, `serial_port`, `baud_rate=115200`, `tftp_bind_ip="192.168.1.88"`, `uboot_load_addr="0x46000000"`, `power_control_type`, `power_control_config_json`, `status`, `detected_flash_chip`, `last_seen_at`).
- **`hil_runs`**: Tracks RAM-only `initramfs` hardware verification runs (`id`, `build_id FK`, `bench_id FK`, `boot_mode="initramfs_ram_only"`, `shadow_profile_used`, `status`, `boot_duration_sec`, `checks_json`, `uart_log_path`, `started_at`, `finished_at`).

---

## 4. Adoption Agent (`forge-agent`) & Safe Provisioning Protocol

### Security & Footprint Design
- **Rendered Size & Enforced Cap**: Complete `/etc/uci-defaults/99-forge-bootstrap` (including embedded `/usr/bin/forge-agent` and `/etc/init.d/forge-agent`) renders to **~15.6–16.6 KB** across all 5 roles, within ASU's 20,480 UTF-8 byte limit enforced server-side in `BuildOrchestrator.create_build_record` for both generated and custom ASU scripts.
- **Privilege & Wireless Hygiene**: Only creates a separate UID 1000 non-root `rpcd` login with explicit read/write ACLs when `admin_username != "root"`, deletes stock `default_radio0..2` / `wireless.@wifi-iface[0]` open SSID entries, disables unused stock radios, and enables only radios configured by the selected role/design.
- **Shell & JSON Injection Hardening**:
  - `UciGenerateRequest` enforces strict regex validation on `admin_username` (`^[a-z_][a-z0-9_-]{0,31}$`), wireless/mesh `radio` names (`^[a-zA-Z0-9_]+$`), `disabled_services` (`^[a-zA-Z0-9._-]+$`), and rejects heredoc delimiter lines (`EOF_SSH`, `EOF_FORGE_*`) and control characters (`\0`, `\r`, `\n`).
  - `forge-agent.sh` escapes all control characters (`0x00–0x1f`, `\`, `"`) via POSIX `awk` `json_esc()`, sends authenticated headers properly with `uclient-fetch`, restores exactly one trailing newline after `jsonfilter -e '@.uci_batch'` before mandatory `sha256sum` verification, enforces a monotonic 45s rollback deadline with backup restoration verification, and tracks failed versions to prevent retry loops.
  - `config_compiler.py` deterministically compiles `Device + ConfigTemplate + Site` into an executable `uci batch` script + SHA-256 hex digest, rejecting control characters in scalar UCI values.

### Provisioning & 45-Second Auto-Rollback Sequence

```mermaid
sequenceDiagram
    autonumber
    participant Dev as "OpenWrt Node (forge-agent)"
    participant Ctrl as "FastAPI Controller (:8000)"
    participant Op as "Operator UI / MCP Client"

    Note over Dev: First boot runs /etc/uci-defaults/99-forge-bootstrap
    Dev->>Ctrl: POST /api/v1/agent/inform (MAC, hostname, role, enrollment_token, telemetry)

    alt Site auto_adopt = true
        Ctrl-->>Dev: 200 OK (state=adopted, device_id, device_secret, config_version_desired=1)
    else Site auto_adopt = false
        Ctrl-->>Dev: 200 OK (state=pending_adoption, device_id)
        Op->>Ctrl: POST /api/v1/devices/{id}/adopt (assign role / template_id)
        Dev->>Ctrl: POST /api/v1/agent/inform (next 30s cycle)
        Ctrl-->>Dev: 200 OK (state=online, device_id, device_secret, config_version_desired)
    end

    Note over Dev,Ctrl: Whenever config_version_desired > config_version_applied
    Dev->>Ctrl: GET /api/v1/agent/config/{device_id} (Authorization: Bearer device_secret)
    Ctrl-->>Dev: 200 OK (config_version, uci_batch, sha256)
    Dev->>Dev: Restore single LF after jsonfilter & verify sha256sum == sha256
    Dev->>Dev: Backup /etc/config -> /tmp/forge-backup, apply uci batch, commit & reload

    alt GET /api/v1/health reachable within 45s monotonic deadline
        Dev->>Ctrl: POST /api/v1/agent/ack (status="ok", config_version_applied)
        Ctrl-->>Dev: 200 OK (adoption_state="online")
    else Controller unreachable for 45s
        Dev->>Dev: Restore /tmp/forge-backup/config -> /etc/config, verify & reload
        Dev->>Ctrl: POST /api/v1/agent/ack (status="rolled_back", error_detail)
        Ctrl-->>Dev: 200 OK (adoption_state="degraded", suspends attempted revision)
    end
```

---

## 5. Dual-Mode Builder & Deterministic Conflict Resolution Engine

### Built-In 5-Role Preset Matrix (`backend/app/schemas/presets.py`)

| Role ID | NAT / Firewall / DHCP | Baseline Added Packages | Auto-Excluded Packages | Disabled Init Services |
| :--- | :--- | :--- | :--- | :--- |
| `router` | Enabled | `luci`, `curl`, `ca-bundle` | *(none)* | *(none)* |
| `dumb_ap` | Disabled (Bridged L2) | `luci`, `curl`, `ca-bundle`, `wpad-mbedtls` | `-wpad-basic-mbedtls` | `dnsmasq`, `odhcpd`, `firewall` |
| `smart_ap` | Disabled (`802.1Q` VLANs) | `luci`, `curl`, `ca-bundle`, `wpad-mbedtls`, `usteer` | `-wpad-basic-mbedtls` | `dnsmasq`, `odhcpd`, `firewall` |
| `mesh_node` | Disabled (`802.11s` / `bat0` client) | `luci`, `curl`, `ca-bundle`, `wpad-mesh-mbedtls` (+ optional `kmod-batman-adv`, `batctl-full`) | `-wpad-basic-mbedtls`, `-wpad-mbedtls` | `dnsmasq`, `odhcpd`, `firewall` |
| `mesh_router` | Enabled (`802.11s` / `bat0` server) | `luci`, `curl`, `ca-bundle`, `wpad-mesh-mbedtls` (+ optional `kmod-batman-adv`, `batctl-full`) | `-wpad-basic-mbedtls`, `-wpad-mbedtls` | *(none)* |

### Conflict Resolution Rules (`backend/app/services/conflict_resolver.py`)

`ConflictResolver.resolve()` combines fetched/cached versioned package indices (`APKINDEX` on 25.12+, `Packages` on 24.10) with curated mutual-exclusion groups (`wpad`, `dnsmasq`, `firewall4`/`firewall`, `batctl`, `ip`, `iw`, `tcpdump`, `luci-ssl`), labeling every response with `resolution_source` (`"versioned_index"` vs `"builtin_rules_estimate"`):

1. **Hard Conflicts (`can_build = False`)**: Blocked whenever two explicitly requested packages conflict OR a required feature package (e.g., `batctl-full` when BATMAN-adv is enabled) contradicts an explicit removal (`-batctl-full`). Positive and negative sets never intersect.
2. **3-Bucket Diff Output**:
   - `keeping`: Non-conflicting profile default packages.
   - `adding` + `auto_dependencies`: Newly requested packages and non-conflicting transitive dependencies.
   - `removing_due_to_conflict` + `explicitly_removed`: Profile defaults (or explicit/role exclusions when `defaults_completeness != "complete"`) emitted as `-<package>` in `final_asu_packages`.
3. **Flash Footprint Estimator**: Computes net KB delta against `device_flash_mb` (crediting removals only when present in known defaults) and raises graduated warnings for `<= 4 MB`, `<= 8 MB`, and `<= 16 MB` flash devices.

---

## 6. Build & Tiered Verification Pipeline

### A. OpenWrt ASU Build Orchestrator (`build_orchestrator.py`)
- Submits `Engine.ASU` builds to `POST https://sysupgrade.openwrt.org/api/v1/build` with `"diff_packages": False`; `local_imagebuilder` is explicitly rejected with HTTP `501` (zero remote ASU fallback).
- Filters returned artifacts against user-selected formats (`sysupgrade`, `squashfs`, `ext4`), sets `image_filter_fallback=True` + warning if keyword filtering fell back, **requires a valid 64-hex `sha256` digest** and verifies the downloaded bytes before marking any artifact verified (`sha256_verified=True`), fails cleanly on missing/mismatched digests or zero artifacts, and renames outputs to `<Role>_<Model>_OpenWrt-<version>-<type>.<ext>`.

### B. Tier 1: Docker QEMU Verification & Live LuCI Preview (`qemu-runner`)
1. **Shadow Image Strategy**:
   - Native `x86/64` or `armsr/armv8` builds reuse their compiled combined `.img.gz` artifact directly; uncached `local_imagebuilder` builds reject with `501` rather than falling back to remote ASU.
   - Remote shadow builds **sanitize fleet secrets** (`sanitize_uci_for_shadow_build` strips passwords, PSKs, SSH keys, and enrollment tokens before sending `defaults` to ASU), verify a valid 64-hex `sha256` digest on the shadow disk download, and supply any real `adoption_test_token` only locally to `qemu-runner`.
2. **6-Point Serial Harness (`POST /runs`)**:
   - Decompresses into isolated per-run temporary directories under `asyncio.Lock()`, explicitly catching gzip/decompression failures cleanly.
   - Invokes QEMU with `-display none -monitor none -serial stdio`, splits serial sentinel markers across `printf` args, reports empty/unparseable package or service checks as failed/inconclusive, and probes `/cgi-bin/luci/` over HTTP discriminating 200/redirect/401 LuCI responses from non-LuCI or 404/500 pages.
3. **Interactive LuCI Preview (`POST /preview/start` -> `127.0.0.1:8085`)**:
   - Uses per-request IDs to cancel stale download/preparation races when `/preview/stop` or a superseding request arrives mid-flight.

### C. Tier 2 (Phase 3B Specification): Physical MediaTek Filogic UART/TFTP HIL
- **Target Hardware**: MediaTek MT7981BA / Filogic 820 routers (e.g., **Cudy WR3000S v1**, **Cudy RE3000**) wired via 3.3V TTL UART (**TX, RX, GND only** at `115200 8N1`) + Ethernet (`192.168.1.88` TFTP host).
- **Zero-Flash-Wear Boot (`boot_mode="initramfs_ram_only"`)**: `hil-bridge` (`:8003` on the host) interrupts U-Boot, runs `tftpboot 0x46000000 openwrt-initramfs.bin` + `bootm 0x46000000`, and executes a **9-Point Verification Suite** (pending physical bench implementation).

---

## 7. API & FastMCP Reference

### Security & Ingress Boundaries
- Operator management endpoints (`builder`, `builds`, `qemu`, `sites`, and controller `/devices*`, `/templates*`, `/fleet/*` HTTP + WebSocket routes) enforce `X-Forge-API-Key`, `Authorization: Bearer <key>`, or `?api_key=<key>` when `FORGE_OPERATOR_API_KEY` or `FORGE_REQUIRE_OPERATOR_AUTH=true` is configured (`docker-compose.yml` enables auth and binds management ports `3000`, `8000`, `8085`, `8002` to `127.0.0.1` by default).
- Device endpoints (`/api/v1/health`, `/api/v1/agent/inform`, `/api/v1/agent/config/{id}`, `/api/v1/agent/ack`) remain accessible to managed routers using hashed site enrollment tokens / per-device Bearer secrets (`fleet-ingress` reverse proxy profile exposes ONLY `/api/v1/health` and `/api/v1/agent/*`).

### FastAPI REST & WebSocket Endpoints (`/api/v1`)

| Router | Endpoints | Description |
| :--- | :--- | :--- |
| `health.py` | `GET /health` | DB connectivity, cached ToH count, supported package managers |
| `builder.py` | `GET /builder/roles`, `POST /builder/resolve`, `GET /toh/search`, `GET /toh/status`, `POST /toh/sync`, `GET /asu/releases`, `GET /asu/overview`, `GET /asu/profiles/{version}/{target}/{subtarget}` | Hardware search/sync, canonical 22-device ToH profile lookup/validation, versioned pkg index resolution & 3-bucket diffing |
| `builds.py` | `POST /builder/generate-uci`, `POST /builds`, `GET /builds`, `GET /builds/{id}`, `DELETE /builds/{id}`, `GET /builds/{id}/artifacts/{filename}`, `WS /ws/builds/{id}` | UCI script generation, ASU build lifecycle (HTTP `501` for `local_imagebuilder`), SHA-256 verified downloads & WebSocket logs |
| `qemu.py` | `POST /builds/{id}/qemu-verify`, `GET /qemu/runs`, `GET /qemu/runs/{id}`, `GET /qemu/runs/{id}/console`, `POST /qemu/runs/{id}/stop`, `WS /ws/qemu/{id}`, `POST /builds/{id}/qemu-preview/start`, `GET /qemu/preview/status`, `POST /qemu/preview/stop` | 6-point QEMU verification runs, console streaming, VM stop control & `127.0.0.1:8085` LuCI preview |
| `sites.py` | `GET /sites`, `POST /sites`, `PATCH /sites/{id}`, `POST /sites/{id}/rotate-token`, `DELETE /sites/{id}` | Fleet Sites CRUD, one-time token issuance, redacted `SiteRead`, append-only event retention on site deletion |
| `controller.py` | `POST /agent/inform`, `GET /agent/config/{device_id}`, `POST /agent/ack`, `GET /devices`, `GET /devices/{id}`, `PATCH /devices/{id}`, `POST /devices/{id}/adopt`, `POST /devices/{id}/push-config`, `DELETE /devices/{id}`, `GET /templates`, `POST /templates`, `PATCH /templates/{id}`, `DELETE /templates/{id}`, `GET /fleet/topology`, `GET /fleet/events` | Site-bound enrollment, cycle/cross-site uplink validation, redacted templates, topology graph & append-only audit events |

### FastMCP Tools & Resources (`mcp-server/server.py`)

- **16 Tools**: `toh_search_hardware`, `toh_get_device_details`, `list_openwrt_versions_and_profiles`, `list_role_presets`, `resolve_package_plan`, `generate_firmware_config`, `build_firmware_image`, `run_qemu_verification`, `hil_list_benches`, `hil_run_hardware_verification`, `hil_send_uart_command` *(blocks flash/destructive commands)*, `controller_list_sites`, `controller_list_devices`, `controller_adopt_device`, `controller_push_config`, `controller_get_topology`.
- **5 Resources**: `openwrt://toh/stats`, `openwrt://builds/{build_id}`, `openwrt://qemu/{run_id}/console`, `openwrt://hil/{run_id}/uart`, `openwrt://fleet/topology`.

---

## 8. Verification Matrix & Technical Invariants

### Verification Evidence Matrix

| Area | Verification Method & Status | Not Yet Executed / Future Scope |
| :--- | :--- | :--- |
| **Backend Services, Auth, DB & APIs** | **Automated (`pytest` — 74 tests across 11 modules + `httpx.MockTransport` + SQLite temp DBs)**: covers ToH 22-device canonical mappings, `ConflictResolver` contradiction blocking & versioned indices, cross-site/cycle uplink checks, operator auth & secret redaction, mandatory 64-hex SHA-256 checks, 20,480-byte UTF-8 ASU cap, append-only event retention, and 10-thread SQLite concurrency. | Live build submission against `sysupgrade.openwrt.org`. |
| **Agent & Bootstrap Shell Logic** | **Automated (`sh -n`, `/bin/sh` harness with stubbed `uci`/`jsonfilter`)**: syntax check + end-to-end pull/SHA-256/rollback/suspension simulation and bootstrap AP->Router/stock-SSID cleanup tests. | Execution on live physical OpenWrt hardware flash/radios. |
| **QEMU Runner Harness** | **Automated (`TestClient`, corrupt gzip fixture, local HTTP probe server, sanitized shadow tests)**: error handling, request ID stop/supersede races, secret stripping, strict package/service/LuCI probe assertions. | Full live QEMU VM boot & LuCI preview in container. |
| **Frontend UI & Draft State** | **Automated (`tsc --noEmit`, `vite build`, Node `--experimental-strip-types` `draftState` tests)**: strict compilation, secret sanitization in storage, role switching reset, stale override detection. | Interactive browser E2E suite (Playwright/Cypress). |
| **HIL Bench & Local ImageBuilder** | Schemas & HIL command safety filters tested; `local_imagebuilder` returns HTTP `501` as designed. | Physical UART/TFTP flashing (Phase 3B) & container ImageBuilder execution (Phase 5). |

### Operational Invariants (Do Not Regress)
1. **Keep `"diff_packages": False` in ASU `/api/v1/build` requests** (`build_orchestrator.py`, `qemu_orchestrator.py`): ASU's `diff_packages: true` replaces the entire base profile package set and strips essential OpenWrt packages.
2. **Never combine `-nographic` with `-serial stdio` in QEMU**: Always use `-display none -monitor none -serial stdio` and split serial echo markers across `printf` arguments.
3. **Never call `/etc/init.d/uhttpd restart` during QEMU LuCI preview bring-up**: Only `start` `uhttpd` if `pidof uhttpd` is empty, always insert `fw4` rules at the top of `input` / `input_wan` with `nft insert rule`, and probe `/cgi-bin/luci/` before transitioning to `ready`.
4. **Preserve `< 20,480` UTF-8 byte rendered `99-forge-bootstrap` budget**: Enforced across all 5 roles in `test_uci_generator.py` and server-side in `BuildOrchestrator.create_build_record`.
5. **Never silently fall back to remote ASU when `engine == "local_imagebuilder"`**: Unimplemented local builds and uncached local previews/runs must fail with `501`.
6. **Pin `mcp>=1.2.0,<2` in `mcp-server/`**: `mcp 2.x` breakingly relocated `mcp.server.fastmcp.FastMCP`.

### Verification Suite

```bash
# 1. Lint all Python services (backend, QEMU runner, FastMCP server)
cd backend && .venv/bin/ruff check app tests ../docker/qemu-runner/runner.py ../mcp-server/server.py

# 2. Run full backend test suite
cd backend && .venv/bin/pytest -v

# 3. Typecheck and build production frontend bundle
cd frontend && npm run build

# 4. POSIX syntax check on embedded agent
sh -n agent/forge-agent.sh
```
