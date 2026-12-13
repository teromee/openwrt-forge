# OpenWrt Forge & Fleet Controller

Local OpenWrt firmware builder, UniFi-like fleet adoption controller, tiered verification pipeline (QEMU + MediaTek Filogic UART/TFTP Hardware-in-the-Loop), and MCP server for AI-driven router automation.

## Quickstart

### Local Backend Development
```powershell
cd backend
uv venv
.\.venv\Scripts\activate
uv pip install -e ".[dev]"
alembic upgrade head
uvicorn app.main:app --reload --port 8000
```

### Run Tests
```powershell
cd backend
.\.venv\Scripts\pytest -v
```

### Docker Compose
```powershell
docker compose up --build
```

## Implementation Roadmap
- [x] **Phase 1**: Core Monorepo, Docker Compose, 8 SQLite/SQLAlchemy schemas + Alembic, ToH + ASU cache, version-aware `apk`/`opkg` index parser, deterministic Conflict Resolution Engine, Phase 1 FastAPI routes & `pytest` suite.
- [ ] **Phase 2**: ASU Firmware Build Orchestrator, `99-forge-bootstrap` generator, and React Web UI (5-Step Simple Wizard + Advanced Mode with live Conflict Diff Panel).
- [ ] **Phase 3A**: Docker `qemu-runner` & 6-point generic boot verification harness.
- [ ] **Phase 3B**: Host-native `hil-bridge` (Windows COMx + TFTP) for Cudy WR3000S v1 / RE3000 RAM-only `initramfs` 9-point verification.
- [ ] **Phase 4**: UniFi-like Fleet Controller Dashboard, `forge-agent`, Topology View, and FastMCP Server.
- [ ] **Phase 5**: Local Docker ImageBuilder Fallback & Custom On-Router OpenWrt Web UI.
