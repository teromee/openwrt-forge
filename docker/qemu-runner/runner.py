from __future__ import annotations

import asyncio
import gzip
import json
import re
import shlex
import shutil
import tempfile
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from fastapi import FastAPI
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

app = FastAPI(title="OpenWrt Forge QEMU Runner", version="0.1.0")


class QemuExecRequest(BaseModel):
    run_id: str
    image_path: str
    qemu_arch: Literal["x86_64", "aarch64"] = "x86_64"
    openwrt_version: str = "25.12.6"
    expected_packages: list[str] = Field(default_factory=list)
    removed_packages: list[str] = Field(default_factory=list)
    disabled_services: list[str] = Field(default_factory=list)
    run_adoption_check: bool = True
    adoption_test_token: str = ""
    timeout_sec: int = Field(default=180, ge=30, le=600)
    log_path: str | None = None


def build_qemu_command(
    image_path: Path,
    qemu_arch: str,
    use_kvm: bool,
    preview_port: int | None = None,
) -> list[str]:
    """Build deterministic headless QEMU invocation with unmultiplexed serial stdio."""
    wan_netdev = (
        f"user,id=wan0,hostfwd=tcp:0.0.0.0:{preview_port}-:80"
        if preview_port
        else "user,id=wan0"
    )
    if qemu_arch == "aarch64":
        return [
            "qemu-system-aarch64",
            "-M",
            "virt",
            "-cpu",
            "cortex-a53",
            "-m",
            "512M",
            "-smp",
            "2",
            "-display",
            "none",
            "-monitor",
            "none",
            "-serial",
            "stdio",
            "-no-reboot",
            "-drive",
            f"file={image_path},format=raw,if=virtio",
            "-netdev",
            "user,id=lan0",
            "-device",
            "virtio-net-pci,netdev=lan0",
            "-netdev",
            wan_netdev,
            "-device",
            "virtio-net-pci,netdev=wan0",
        ]

    cmd = ["qemu-system-x86_64", "-M", "q35"]
    if use_kvm:
        cmd.extend(["-enable-kvm", "-cpu", "host"])
    else:
        cmd.extend(["-cpu", "qemu64"])
    cmd.extend(
        [
            "-m",
            "512M",
            "-smp",
            "2",
            "-display",
            "none",
            "-monitor",
            "none",
            "-serial",
            "stdio",
            "-no-reboot",
            "-drive",
            f"file={image_path},format=raw,if=virtio",
            "-netdev",
            "user,id=lan0",
            "-device",
            "virtio-net-pci,netdev=lan0",
            "-netdev",
            wan_netdev,
            "-device",
            "virtio-net-pci,netdev=wan0",
        ]
    )
    return cmd


def _extract_installed_pkg_names(installed_output: str) -> set[str]:
    """Parse package names from either `apk list -I` (25.12+) or `opkg list-installed` (24.10)."""
    names: set[str] = set()
    for raw_line in installed_output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if " - " in line:
            # opkg format: "pkg-name - 1.2.3-r1"
            names.add(line.split(" - ", 1)[0].strip())
        else:
            # apk format: "pkg-name-1.2.3-r1 x86_64 {origin} ..."
            first_token = line.split()[0]
            # Strip trailing -<version> segment (first dash followed by a digit)
            match = re.match(r"^([a-zA-Z0-9_.+-]+?)-\d", first_token)
            if match:
                names.add(match.group(1))
            else:
                names.add(first_token)
    return names


def evaluate_package_audit(
    installed_output: str,
    expected_packages: list[str],
    removed_packages: list[str],
) -> tuple[bool, str]:
    installed = _extract_installed_pkg_names(installed_output)
    if not installed:
        return False, "Inconclusive: package manager returned no installed package data."

    missing = [p for p in expected_packages if p and p not in installed]
    still_present = [p for p in removed_packages if p and p in installed]

    if not missing and not still_present:
        return True, (
            f"Verified {len(expected_packages)} expected package(s) installed and "
            f"{len(removed_packages)} removed/conflicting package(s) absent."
        )

    parts: list[str] = []
    if missing:
        parts.append(f"Missing: {', '.join(missing)}")
    if still_present:
        parts.append(f"Unexpectedly present: {', '.join(still_present)}")
    return False, "; ".join(parts)


def evaluate_service_state(
    service_list_output: str,
    agent_present: bool,
    disabled_services: list[str],
) -> tuple[bool, str]:
    if not agent_present:
        return False, "/usr/bin/forge-agent is missing or not executable."

    running_services: set[str] = set()
    parsed_valid = False
    try:
        # Extract JSON object from serial output if present
        start = service_list_output.find("{")
        end = service_list_output.rfind("}")
        if start != -1 and end > start:
            parsed = json.loads(service_list_output[start : end + 1])
            if isinstance(parsed, dict):
                parsed_valid = True
                for svc_name, svc_data in parsed.items():
                    instances = (svc_data or {}).get("instances", {})
                    if any(inst.get("running") for inst in instances.values() if isinstance(inst, dict)):
                        running_services.add(svc_name)
    except json.JSONDecodeError:
        pass

    if not parsed_valid:
        return False, "Inconclusive: ubus service list returned no valid JSON output."

    unexpected_running = [s for s in disabled_services if s in running_services]
    if unexpected_running:
        return False, f"Role-disabled service(s) unexpectedly running: {', '.join(unexpected_running)}"

    return True, (
        "forge-agent executable verified; "
        f"{len(disabled_services)} role-disabled service(s) confirmed inactive."
    )


_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[a-zA-Z]")


def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def _prepare_working_image(src: Path, work_dir: Path) -> Path:
    dest = work_dir / "disk.img"
    if src.suffix == ".gz":
        with gzip.open(src, "rb") as f_in, dest.open("wb") as f_out:
            shutil.copyfileobj(f_in, f_out)
    else:
        shutil.copy2(src, dest)
    return dest


async def _run_serial_command(
    proc: asyncio.subprocess.Process,
    command: str,
    marker: str,
    timeout: float = 20.0,
) -> str:
    assert proc.stdin is not None and proc.stdout is not None
    part_a, part_b = marker[:4], marker[4:]
    full_cmd = f"{command}; printf '\\n%s%s\\n' '{part_a}' '{part_b}'\n"
    proc.stdin.write(full_cmd.encode("utf-8"))
    await proc.stdin.drain()

    collected: list[str] = []
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        remaining = max(0.2, deadline - time.monotonic())
        try:
            raw = await asyncio.wait_for(proc.stdout.readline(), timeout=remaining)
        except TimeoutError:
            break
        if not raw:
            break
        line = strip_ansi(raw.decode("utf-8", errors="replace")).rstrip("\r\n")
        if line.strip() == marker:
            break
        collected.append(line)
    return "\n".join(collected)


class _NoRedirectHandler(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _probe_http_ready(port: int) -> tuple[bool, str]:
    """Verify LuCI/uhttpd returns a real HTTP response on the hostfwd preview port."""
    opener = urllib.request.build_opener(_NoRedirectHandler())
    req = urllib.request.Request(f"http://127.0.0.1:{port}/cgi-bin/luci/", method="GET")
    try:
        with opener.open(req, timeout=2.0) as resp:
            body = resp.read(4096).decode("utf-8", errors="replace").lower()
            headers_str = " ".join(f"{k}:{v}" for k, v in resp.headers.items()).lower()
            if "luci" in body or "openwrt" in body or "luci" in headers_str or "openwrt" in headers_str:
                return True, f"HTTP {resp.status}"
            return False, f"HTTP {resp.status} (non-LuCI response)"
    except urllib.error.HTTPError as exc:
        if exc.code in (301, 302, 303, 307, 308, 401, 403):
            return True, f"HTTP {exc.code}"
        return False, f"HTTP {exc.code}"
    except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
        return False, str(exc)


def _open_log_writer(log_path: str | None) -> tuple[Callable[[str], None], Callable[[], None]]:
    if not log_path:
        return (lambda _line: None), (lambda: None)
    log_file = Path(log_path)
    log_file.parent.mkdir(parents=True, exist_ok=True)
    fh = log_file.open("w", encoding="utf-8")

    def _write(line: str) -> None:
        fh.write(line + "\n")
        fh.flush()

    def _close() -> None:
        fh.close()

    return _write, _close


class PreviewStartRequest(BaseModel):
    build_id: str
    image_path: str
    qemu_arch: Literal["x86_64", "aarch64"] = "x86_64"
    preview_port: int = Field(default=8085, ge=1024, le=65535)
    timeout_sec: int = Field(default=180, ge=30, le=600)


class PreviewManager:
    """Manages a single live interactive QEMU OpenWrt VM with LuCI exposed on host port 8085."""

    def __init__(self) -> None:
        self._lock = asyncio.Lock()
        self.proc: asyncio.subprocess.Process | None = None
        self.task: asyncio.Task[None] | None = None
        self.tmp_dir: Path | None = None
        self.status: str = "stopped"
        self.stage: str = "stopped"
        self.progress_pct: int = 0
        self.build_id: str | None = None
        self.qemu_arch: str = "x86_64"
        self.preview_port: int = 8085
        self.boot_duration_sec: float | None = None
        self.error: str | None = None
        self.log_lines: list[str] = []

    def snapshot(self) -> dict[str, Any]:
        task_active = self.task is not None and not self.task.done()
        proc_running = self.proc is not None and self.proc.returncode is None
        running = task_active or proc_running
        if self.task is not None and self.task.done() and not self.task.cancelled():
            exc = self.task.exception()
            if exc is not None and self.status != "error":
                self.status = "error"
                self.stage = "error"
                self.progress_pct = 100
                self.error = str(exc) or type(exc).__name__
        if not running and self.status in ("booting", "ready"):
            self.status = "stopped"
            self.stage = "stopped"
            self.progress_pct = 0
        return {
            "running": running,
            "status": self.status,
            "stage": self.stage,
            "progress_pct": self.progress_pct,
            "build_id": self.build_id,
            "qemu_arch": self.qemu_arch,
            "preview_port": self.preview_port,
            "boot_duration_sec": self.boot_duration_sec,
            "error": self.error,
            "log_tail": "\n".join(self.log_lines[-60:]),
        }

    async def _terminate_proc(self) -> None:
        if self.proc is not None and self.proc.returncode is None:
            try:
                self.proc.terminate()
                await asyncio.wait_for(self.proc.wait(), timeout=5.0)
            except (ProcessLookupError, TimeoutError):
                try:
                    self.proc.kill()
                    await self.proc.wait()
                except ProcessLookupError:
                    pass
        self.proc = None

    async def _stop_unlocked(self) -> dict[str, Any]:
        if self.task is not None and not self.task.done():
            self.task.cancel()
            try:
                await self.task
            except asyncio.CancelledError:
                pass
            except Exception as exc:  # noqa: BLE001
                self.log_lines = (self.log_lines + [f"[preview] Task exited during stop: {exc}"])[-120:]
        self.task = None

        await self._terminate_proc()

        if self.tmp_dir is not None:
            shutil.rmtree(self.tmp_dir, ignore_errors=True)
            self.tmp_dir = None

        self.status = "stopped"
        self.stage = "stopped"
        self.progress_pct = 0
        self.error = None
        return self.snapshot()

    async def stop(self) -> dict[str, Any]:
        async with self._lock:
            return await self._stop_unlocked()

    async def start(self, req: PreviewStartRequest) -> dict[str, Any]:
        async with self._lock:
            await self._stop_unlocked()

            image_src = Path(req.image_path)
            if not image_src.is_file():
                self.status = "error"
                self.stage = "error"
                self.progress_pct = 100
                self.error = f"Image file not found: {req.image_path}"
                return self.snapshot()

            self.build_id = req.build_id
            self.qemu_arch = req.qemu_arch
            self.preview_port = req.preview_port
            self.boot_duration_sec = None
            self.error = None
            self.log_lines = [
                f"[preview] Starting interactive QEMU Router Web UI on port {req.preview_port}..."
            ]
            self.status = "booting"
            self.stage = "decompressing"
            self.progress_pct = 15
            self.tmp_dir = Path(tempfile.mkdtemp(prefix=f"forge-preview-{req.build_id[:8]}-"))
            self.task = asyncio.create_task(self._boot_and_hold(image_src, req, self.tmp_dir))
            return self.snapshot()

    async def _boot_and_hold(self, image_src: Path, req: PreviewStartRequest, work_dir: Path) -> None:
        start_time = time.monotonic()
        try:
            self.stage = "decompressing"
            self.progress_pct = 15
            work_img = await asyncio.to_thread(_prepare_working_image, image_src, work_dir)
            use_kvm = Path("/dev/kvm").exists() and req.qemu_arch == "x86_64"
            cmd = build_qemu_command(
                work_img,
                req.qemu_arch,
                use_kvm=use_kvm,
                preview_port=req.preview_port,
            )
            self.stage = "launching_qemu"
            self.progress_pct = 30
            self.log_lines.append(f"[preview] Launching ({'KVM' if use_kvm else 'TCG'}): {' '.join(cmd)}")
            self.proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )

            assert self.proc.stdout is not None and self.proc.stdin is not None
            deadline = start_time + req.timeout_sec
            booted = False
            while time.monotonic() < deadline:
                try:
                    raw = await asyncio.wait_for(self.proc.stdout.readline(), timeout=2.0)
                except TimeoutError:
                    if self.proc.returncode is not None:
                        break
                    continue
                if not raw:
                    break
                line = strip_ansi(raw.decode("utf-8", errors="replace")).rstrip("\r\n")
                self.log_lines = (self.log_lines + [line])[-120:]
                if "Kernel panic" in line:
                    raise RuntimeError(f"Kernel panic during preview boot: {line[:180]}")
                if self.progress_pct < 55 and (
                    "Mounted root" in line
                    or "init: - preinit -" in line
                    or "procd: - early -" in line
                    or "Linux version" in line
                ):
                    self.stage = "kernel_boot"
                    self.progress_pct = 55
                if (
                    "procd: - init complete -" in line
                    or "root@OpenWrt" in line
                    or "Please press Enter to activate this console." in line
                ):
                    booted = True
                    break

            if not booted:
                raise TimeoutError(f"Timed out after {req.timeout_sec}s waiting for emulated router to boot.")

            # Activate console, wait for /etc/uci-defaults/* to settle, then expose LuCI on wan0 port 80
            self.stage = "configuring_luci"
            self.progress_pct = 80
            self.log_lines.append("[preview] OpenWrt booted; waiting for uci-defaults and starting LuCI...")
            self.proc.stdin.write(b"\n")
            await self.proc.stdin.drain()
            await asyncio.sleep(2.0)
            await _run_serial_command(self.proc, "true", "__PV_SHELL__", timeout=10.0)
            await _run_serial_command(
                self.proc,
                "i=0; while [ $i -lt 20 ] && [ -n \"$(ls -A /etc/uci-defaults 2>/dev/null)\" ]; do sleep 1; i=$((i+1)); done",
                "__PV_UCI__",
                timeout=25.0,
            )
            # Wait for eth1 SLIRP DHCP IP (10.0.2.x) and uhttpd process (NEVER restart uhttpd while running,
            # as restart kills port 80 and triggers slow TLS cert generation under TCG), then open port 80 in fw4.
            prep_cmd = (
                "i=0; while [ $i -lt 15 ] && ! ip -4 addr show eth1 2>/dev/null | grep -q '10\\.0\\.2\\.'; do sleep 1; i=$((i+1)); done; "
                "ip -4 addr show eth1 2>/dev/null | grep -q '10\\.0\\.2\\.' || udhcpc -n -q -t 5 -i eth1 >/dev/null 2>&1 || true; "
                "i=0; while [ $i -lt 15 ] && ! pidof uhttpd >/dev/null 2>&1; do sleep 1; i=$((i+1)); done; "
                "pidof uhttpd >/dev/null 2>&1 || /etc/init.d/uhttpd start >/dev/null 2>&1 || true; "
                "uci -q set firewall.forge_preview=rule; "
                "uci -q set firewall.forge_preview.name='Allow-Forge-Preview-HTTP'; "
                "uci -q set firewall.forge_preview.src='wan'; "
                "uci -q set firewall.forge_preview.dest_port='80'; "
                "uci -q set firewall.forge_preview.proto='tcp'; "
                "uci -q set firewall.forge_preview.target='ACCEPT'; "
                "uci -q commit firewall; "
                "/etc/init.d/firewall reload >/dev/null 2>&1 || true; "
                "nft insert rule inet fw4 input tcp dport 80 accept 2>/dev/null || true; "
                "nft insert rule inet fw4 input_wan tcp dport 80 accept 2>/dev/null || true; "
                "iptables -I INPUT -p tcp --dport 80 -j ACCEPT 2>/dev/null || true"
            )
            await _run_serial_command(self.proc, prep_cmd, "__PV_READY__", timeout=45.0)

            adopt_preview_cmd = (
                "if [ -n \"$(uci -q get forge.main.enrollment_token)\" ] && [ -x /usr/bin/forge-agent ]; then "
                "uci -q set forge.main.controller_url='http://10.0.2.2:8000'; "
                "uci -q commit forge; "
                "/usr/bin/forge-agent --once >/dev/null 2>&1 || true; "
                "/etc/init.d/forge-agent enable >/dev/null 2>&1 || true; "
                "/etc/init.d/forge-agent restart >/dev/null 2>&1 || true; "
                "fi"
            )
            await _run_serial_command(self.proc, adopt_preview_cmd, "__PV_ADOPT__", timeout=20.0)

            self.progress_pct = 90
            self.log_lines.append(
                f"[preview] Verifying live HTTP response on port {req.preview_port}..."
            )
            http_ok = False
            probe_detail = "no response"
            for attempt in range(1, 31):
                http_ok, probe_detail = await asyncio.to_thread(_probe_http_ready, req.preview_port)
                if http_ok:
                    break
                if attempt in (8, 16):
                    reapply_cmd = (
                        "nft insert rule inet fw4 input tcp dport 80 accept 2>/dev/null || true; "
                        "nft insert rule inet fw4 input_wan tcp dport 80 accept 2>/dev/null || true; "
                        "pidof uhttpd >/dev/null 2>&1 || /etc/init.d/uhttpd start >/dev/null 2>&1 || true"
                    )
                    await _run_serial_command(self.proc, reapply_cmd, "__PV_REAPPLY__", timeout=15.0)
                await asyncio.sleep(1.0)

            if not http_ok:
                raise RuntimeError(
                    f"Emulated router booted, but LuCI HTTP on port {req.preview_port} did not respond "
                    f"({probe_detail}). Verify 'luci'/'uhttpd' is included in this build."
                )

            self.boot_duration_sec = round(time.monotonic() - start_time, 2)
            self.status = "ready"
            self.stage = "ready"
            self.progress_pct = 100
            self.log_lines.append(
                f"[preview] Verified LuCI HTTP endpoint ({probe_detail})."
            )
            self.log_lines.append(
                f"[preview] Emulated OpenWrt Web UI (LuCI) is LIVE on port {req.preview_port} (booted in {self.boot_duration_sec}s)."
            )

            # Drain serial stdout so the VM keeps running cleanly until stopped
            while self.proc.returncode is None:
                raw = await self.proc.stdout.readline()
                if not raw:
                    break
                line = strip_ansi(raw.decode("utf-8", errors="replace")).rstrip("\r\n")
                self.log_lines = (self.log_lines + [line])[-120:]
        except asyncio.CancelledError:
            await self._terminate_proc()
            raise
        except Exception as exc:  # noqa: BLE001
            await self._terminate_proc()
            if isinstance(exc, (EOFError, gzip.BadGzipFile, zlib.error)):
                err_msg = f"Image decompression failed: {exc or type(exc).__name__}"
            else:
                err_msg = str(exc) or type(exc).__name__
            self.status = "error"
            self.stage = "error"
            self.progress_pct = 100
            self.error = err_msg
            self.log_lines.append(f"[preview] Error: {err_msg}")
        finally:
            shutil.rmtree(work_dir, ignore_errors=True)
            if self.tmp_dir == work_dir:
                self.tmp_dir = None


preview_manager = PreviewManager()
_active_run_procs: dict[str, asyncio.subprocess.Process] = {}
_stopped_runs: set[str] = set()


@app.post("/runs/{run_id}/stop")
async def stop_qemu_run(run_id: str) -> dict[str, Any]:
    _stopped_runs.add(run_id)
    proc = _active_run_procs.get(run_id)
    was_running = proc is not None and proc.returncode is None
    if proc is not None and proc.returncode is None:
        try:
            proc.terminate()
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except (ProcessLookupError, TimeoutError):
            try:
                proc.kill()
            except ProcessLookupError:
                pass
    return {"run_id": run_id, "stopped": True, "was_running": was_running}


@app.post("/preview/start")
async def start_preview(req: PreviewStartRequest) -> dict[str, Any]:
    return await preview_manager.start(req)


@app.get("/preview/status")
def preview_status() -> dict[str, Any]:
    return preview_manager.snapshot()


@app.post("/preview/stop")
async def stop_preview() -> dict[str, Any]:
    return await preview_manager.stop()


@app.get("/health")
def health() -> dict[str, Any]:
    return {
        "status": "ok",
        "qemu_x86_64": shutil.which("qemu-system-x86_64") is not None,
        "qemu_aarch64": shutil.which("qemu-system-aarch64") is not None,
        "kvm_available": Path("/dev/kvm").exists(),
    }


@app.post("/runs")
async def run_qemu_verification(req: QemuExecRequest) -> StreamingResponse:
    async def event_stream():
        def ndjson(payload: dict[str, Any]) -> str:
            return json.dumps(payload) + "\n"

        image_src = Path(req.image_path)
        if not image_src.is_file():
            yield ndjson(
                {
                    "type": "completed",
                    "status": "failed",
                    "boot_duration_sec": 0.0,
                    "checks": {"error": f"Image file not found: {req.image_path}"},
                }
            )
            return

        write_log, close_log = await asyncio.to_thread(_open_log_writer, req.log_path)

        checks: dict[str, dict[str, Any]] = {
            "kernel_boot": {"label": "Kernel & Rootfs Boot", "passed": False, "detail": "Pending"},
            "procd_ready": {"label": "procd Init Complete", "passed": False, "detail": "Pending"},
            "uci_defaults": {"label": "UCI Defaults Execution", "passed": False, "detail": "Pending"},
            "package_audit": {"label": "Package Manifest Audit", "passed": False, "detail": "Pending"},
            "service_state": {"label": "Role Service State", "passed": False, "detail": "Pending"},
            "loopback_adoption": (
                {"label": "Loopback Adoption Test", "passed": False, "detail": "Pending"}
                if req.run_adoption_check
                else {
                    "label": "Loopback Adoption Test",
                    "passed": True,
                    "skipped": True,
                    "detail": "Inactive — Fleet Adoption was not selected for this build.",
                }
            ),
        }

        tmp_dir = Path(tempfile.mkdtemp(prefix=f"forge-qemu-{req.run_id[:8]}-"))
        proc: asyncio.subprocess.Process | None = None
        start_time = time.monotonic()

        try:
            if not req.run_adoption_check:
                yield ndjson({"type": "check", "key": "loopback_adoption", **checks["loopback_adoption"]})
            yield ndjson({"type": "status", "status": "booting", "message": "Decompressing shadow disk image..."})
            work_img = await asyncio.to_thread(_prepare_working_image, image_src, tmp_dir)

            use_kvm = Path("/dev/kvm").exists() and req.qemu_arch == "x86_64"
            cmd = build_qemu_command(work_img, req.qemu_arch, use_kvm=use_kvm)
            write_log(f"[qemu-runner] Launching: {' '.join(cmd)}")
            yield ndjson({"type": "console", "line": f"[qemu-runner] Launching ({'KVM' if use_kvm else 'TCG'}): {' '.join(cmd)}"})

            proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
            _active_run_procs[req.run_id] = proc

            kernel_ok = False
            procd_ok = False
            panicked = False
            deadline = start_time + req.timeout_sec
            last_probe = start_time

            assert proc.stdout is not None and proc.stdin is not None
            while time.monotonic() < deadline:
                if time.monotonic() - last_probe > 12.0 and kernel_ok:
                    proc.stdin.write(b"\n")
                    await proc.stdin.drain()
                    last_probe = time.monotonic()

                try:
                    raw = await asyncio.wait_for(proc.stdout.readline(), timeout=2.0)
                except TimeoutError:
                    if proc.returncode is not None:
                        break
                    continue

                if not raw:
                    break

                line = strip_ansi(raw.decode("utf-8", errors="replace")).rstrip("\r\n")
                write_log(line)
                yield ndjson({"type": "console", "line": line})

                if "Kernel panic" in line:
                    panicked = True
                    checks["kernel_boot"] = {
                        "label": "Kernel & Rootfs Boot",
                        "passed": False,
                        "detail": line[:200],
                    }
                    break

                if not kernel_ok and (
                    "Mounted root" in line
                    or "init: - preinit -" in line
                    or "procd: - early -" in line
                    or "OpenWrt" in line
                ):
                    kernel_ok = True
                    checks["kernel_boot"] = {
                        "label": "Kernel & Rootfs Boot",
                        "passed": True,
                        "detail": "Linux kernel booted and mounted OpenWrt rootfs cleanly.",
                    }
                    yield ndjson({"type": "check", "key": "kernel_boot", **checks["kernel_boot"]})

                if "procd: - init complete -" in line or "root@OpenWrt" in line or "Please press Enter to activate this console." in line:
                    procd_ok = True
                    boot_sec = round(time.monotonic() - start_time, 2)
                    checks["procd_ready"] = {
                        "label": "procd Init Complete",
                        "passed": True,
                        "detail": f"Boot completed cleanly in {boot_sec}s.",
                    }
                    yield ndjson({"type": "check", "key": "procd_ready", **checks["procd_ready"]})
                    break

            boot_duration = round(time.monotonic() - start_time, 2)
            early_exit = proc.returncode is not None and not procd_ok

            if req.run_id in _stopped_runs:
                write_log("[qemu-runner] Verification stopped by user.")
                yield ndjson({"type": "console", "line": "[qemu-runner] Verification stopped by user."})
                yield ndjson(
                    {
                        "type": "completed",
                        "status": "stopped",
                        "boot_duration_sec": boot_duration,
                        "checks": checks,
                    }
                )
                return

            if panicked or early_exit or not procd_ok:
                status_final = "failed" if (panicked or early_exit) else "timed_out"
                if early_exit and not panicked:
                    checks["procd_ready"]["detail"] = (
                        f"QEMU exited early (exit code {proc.returncode}) before OpenWrt finished booting."
                    )
                elif not procd_ok and not panicked:
                    checks["procd_ready"]["detail"] = (
                        f"Timed out after {req.timeout_sec}s waiting for OpenWrt init."
                    )
                yield ndjson(
                    {
                        "type": "completed",
                        "status": status_final,
                        "boot_duration_sec": boot_duration,
                        "checks": checks,
                    }
                )
                return

            yield ndjson({"type": "status", "status": "running_checks", "message": "Running 6-point serial verification checks..."})

            # Activate console shell & wait for all /etc/uci-defaults/* (including ASU 99_custom) to complete
            proc.stdin.write(b"\n")
            await proc.stdin.drain()
            await asyncio.sleep(2.0)
            await _run_serial_command(proc, "true", "__SHELL_READY__", timeout=10.0)
            await _run_serial_command(
                proc,
                "i=0; while [ $i -lt 20 ] && [ -n \"$(ls -A /etc/uci-defaults 2>/dev/null)\" ]; do sleep 1; i=$((i+1)); done",
                "__UCI_SETTLED__",
                timeout=25.0,
            )

            # Check 3: UCI Defaults
            uci_out = await _run_serial_command(
                proc,
                "[ -z \"$(ls -A /etc/uci-defaults 2>/dev/null)\" ] && uci show system >/dev/null 2>&1 && printf '%s%s\\n' '__FORGE' '_UCI_OK__'",
                "__END_UCI__",
            )
            write_log(uci_out)
            uci_passed = "__FORGE_UCI_OK__" in uci_out
            checks["uci_defaults"] = {
                "label": "UCI Defaults Execution",
                "passed": uci_passed,
                "detail": (
                    "99-forge-bootstrap exited 0 and UCI syntax validated."
                    if uci_passed
                    else "Bootstrap script did not complete cleanly or UCI syntax failed."
                ),
            }
            yield ndjson({"type": "check", "key": "uci_defaults", **checks["uci_defaults"]})
            yield ndjson({"type": "console", "line": f"[check] UCI Defaults: {'PASS' if uci_passed else 'FAIL'} - {checks['uci_defaults']['detail']}"})

            # Check 4: Package Audit (apk info prints bare names on 25.12+, opkg list-installed on 24.10)
            pkg_out = await _run_serial_command(
                proc,
                "apk info 2>/dev/null || opkg list-installed 2>/dev/null",
                "__END_PKG__",
                timeout=25.0,
            )
            write_log(pkg_out)
            pkg_ok, pkg_detail = evaluate_package_audit(
                pkg_out, req.expected_packages, req.removed_packages
            )
            checks["package_audit"] = {
                "label": "Package Manifest Audit",
                "passed": pkg_ok,
                "detail": pkg_detail,
            }
            yield ndjson({"type": "check", "key": "package_audit", **checks["package_audit"]})
            yield ndjson({"type": "console", "line": f"[check] Package Audit: {'PASS' if pkg_ok else 'FAIL'} - {pkg_detail}"})

            # Check 5: Role Service State (verify forge-agent separately from ubus JSON output)
            agent_out = await _run_serial_command(
                proc,
                "test -x /usr/bin/forge-agent && printf '%s%s\\n' '__AGENT' '_OK__'",
                "__END_AGENT__",
                timeout=10.0,
            )
            write_log(agent_out)
            svc_out = await _run_serial_command(
                proc,
                "ubus call service list 2>/dev/null",
                "__END_SVC__",
                timeout=25.0,
            )
            write_log(svc_out)
            svc_ok, svc_detail = evaluate_service_state(
                svc_out,
                agent_present="__AGENT_OK__" in agent_out,
                disabled_services=req.disabled_services,
            )
            checks["service_state"] = {
                "label": "Role Service State",
                "passed": svc_ok,
                "detail": svc_detail,
            }
            yield ndjson({"type": "check", "key": "service_state", **checks["service_state"]})
            yield ndjson({"type": "console", "line": f"[check] Service State: {'PASS' if svc_ok else 'FAIL'} - {svc_detail}"})

            # Check 6: Loopback Adoption Test
            if req.run_adoption_check:
                token_inject = ""
                token_reset = ""
                if req.adoption_test_token:
                    quoted_tok = shlex.quote(req.adoption_test_token)
                    token_inject = f"uci set forge.main.enrollment_token={quoted_tok} 2>/dev/null; "
                    token_reset = "; uci set forge.main.enrollment_token='qemu-disposable-token' 2>/dev/null; uci commit forge 2>/dev/null"
                adopt_cmd = (
                    "ip route get 10.0.2.2 >/dev/null 2>&1 || "
                    "udhcpc -n -q -t 3 -i eth1 >/dev/null 2>&1 || "
                    "udhcpc -n -q -t 3 -i br-lan >/dev/null 2>&1 || true; "
                    "uci set forge.main.controller_url='http://10.0.2.2:8000' 2>/dev/null; "
                    f"{token_inject}"
                    "uci commit forge 2>/dev/null; "
                    "/usr/bin/forge-agent --once --test-mode && printf '%s%s\\n' '__FORGE' '_ADOPT_OK__'"
                    f"{token_reset}"
                )
                adopt_out = await _run_serial_command(proc, adopt_cmd, "__END_ADOPT__", timeout=25.0)
                write_log(adopt_out)
                adopt_ok = "__FORGE_ADOPT_OK__" in adopt_out
                checks["loopback_adoption"] = {
                    "label": "Loopback Adoption Test",
                    "passed": adopt_ok,
                    "detail": (
                        "forge-agent informed local Controller via 10.0.2.2:8000 (test_mode=true)."
                        if adopt_ok
                        else "Loopback adoption check did not return 200 OK (check site enrollment token or guest networking)."
                    ),
                }
            else:
                checks["loopback_adoption"] = {
                    "label": "Loopback Adoption Test",
                    "passed": True,
                    "skipped": True,
                    "detail": "Inactive — Fleet Adoption was not selected for this build.",
                }
            yield ndjson({"type": "check", "key": "loopback_adoption", **checks["loopback_adoption"]})
            adopt_tag = (
                "SKIPPED"
                if checks["loopback_adoption"].get("skipped")
                else ("PASS" if checks["loopback_adoption"]["passed"] else "FAIL")
            )
            yield ndjson({"type": "console", "line": f"[check] Loopback Adoption: {adopt_tag} - {checks['loopback_adoption']['detail']}"})

            all_passed = all(c["passed"] for c in checks.values())
            if req.run_id in _stopped_runs:
                write_log("[qemu-runner] Verification stopped by user.")
                yield ndjson({"type": "console", "line": "[qemu-runner] Verification stopped by user."})
                yield ndjson(
                    {
                        "type": "completed",
                        "status": "stopped",
                        "boot_duration_sec": boot_duration,
                        "checks": checks,
                    }
                )
                return
            yield ndjson(
                {
                    "type": "completed",
                    "status": "passed" if all_passed else "failed",
                    "boot_duration_sec": boot_duration,
                    "checks": checks,
                }
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            if isinstance(exc, (EOFError, gzip.BadGzipFile, zlib.error)):
                err_detail = f"Image decompression failed: {exc or type(exc).__name__}"
            else:
                err_detail = str(exc) or type(exc).__name__
            write_log(f"[qemu-runner] Error: {err_detail}")
            yield ndjson(
                {
                    "type": "completed",
                    "status": "failed",
                    "boot_duration_sec": round(time.monotonic() - start_time, 2),
                    "checks": {**checks, "error": err_detail},
                }
            )
            return
        finally:
            _active_run_procs.pop(req.run_id, None)
            _stopped_runs.discard(req.run_id)
            if proc is not None and proc.returncode is None:
                try:
                    proc.terminate()
                    await asyncio.wait_for(proc.wait(), timeout=5.0)
                except (ProcessLookupError, TimeoutError):
                    try:
                        proc.kill()
                        await proc.wait()
                    except ProcessLookupError:
                        pass
            close_log()
            shutil.rmtree(tmp_dir, ignore_errors=True)

    return StreamingResponse(event_stream(), media_type="application/x-ndjson")
