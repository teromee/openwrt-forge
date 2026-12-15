from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from app.services.config_compiler import compile_device_uci_batch

AGENT_SCRIPT = Path(__file__).resolve().parents[2] / "agent" / "forge-agent.sh"


def _write_exec(path: Path, content: str) -> None:
    path.write_text(content, encoding="utf-8")
    path.chmod(0o755)


def _setup_sandbox(tmp_path: Path, *, with_curl: bool = True) -> dict[str, Path]:
    bin_dir = tmp_path / "bin"
    cfg_dir = tmp_path / "etc_config"
    init_dir = tmp_path / "etc_init"
    sysinfo_dir = tmp_path / "sysinfo"
    tmp_run_dir = tmp_path / "tmp_run"
    state_dir = tmp_path / "state"
    for d in (bin_dir, cfg_dir, init_dir, sysinfo_dir, tmp_run_dir, state_dir):
        d.mkdir(parents=True, exist_ok=True)

    # Seed baseline UCI config files
    (cfg_dir / "system").write_text("config system\n\toption hostname 'openwrt-node'\n", encoding="utf-8")
    (cfg_dir / "wireless").write_text("config wifi-device 'radio0'\n", encoding="utf-8")

    # Stub sysinfo, release, uptime, meminfo
    (sysinfo_dir / "board_name").write_text("cudy,wr3000s-v1\n", encoding="utf-8")
    (sysinfo_dir / "model").write_text('Cudy\tWR3000S "Pro" \\ v1\x07\n', encoding="utf-8")
    rel_file = tmp_path / "openwrt_release"
    rel_file.write_text("DISTRIB_RELEASE='25.12.6'\n", encoding="utf-8")
    uptime_file = tmp_path / "uptime"
    uptime_file.write_text("120.5 240.0\n", encoding="utf-8")
    meminfo_file = tmp_path / "meminfo"
    meminfo_file.write_text("MemTotal: 256000 kB\nMemAvailable: 180000 kB\n", encoding="utf-8")

    # Initial UCI key/value state file for stub uci CLI
    uci_kv_file = state_dir / "uci_kv.json"
    uci_kv_file.write_text(
        json.dumps(
            {
                "forge.main.controller_url": "http://controller.local:8000",
                "forge.main.site_id": "site-1",
                "forge.main.enrollment_token": "tok-123",
                "forge.main.device_secret": "",
                "forge.main.device_id": "",
                "forge.main.role": "smart_ap",
                "forge.main.config_version_applied": "0",
                "system.@system[0].hostname": 'lab\trouter "edge"\\01',
            }
        ),
        encoding="utf-8",
    )

    # Stub init.d scripts
    for svc in ("system", "network", "wireless"):
        _write_exec(init_dir / svc, f"#!/bin/sh\necho '{svc}:'$1 >> '{state_dir / 'init.log'}'\n")

    # Symlink core POSIX tools into sandbox bin so PATH can omit real curl/sha256sum cleanly
    for cmd in ("sh", "awk", "tr", "sed", "printf", "cat", "rm", "mkdir", "cp", "basename", "cut", "head", "grep", "sleep", "date", "diff", "cmp", "sha256sum"):
        real = shutil.which(cmd)
        if real and not (bin_dir / cmd).exists():
            os.symlink(real, bin_dir / cmd)

    # Stub logger and ip
    _write_exec(bin_dir / "logger", "#!/bin/sh\nexit 0\n")
    _write_exec(
        bin_dir / "ip",
        "#!/bin/sh\necho '    inet 192.168.1.50/24 brd 192.168.1.255 dev br-lan'\n",
    )

    # Stub uci (supports get, set, delete, commit, batch)
    _write_exec(
        bin_dir / "uci",
        f"""#!{sys.executable}
import json, os, sys
from pathlib import Path

kv_path = Path({str(uci_kv_file)!r})
cfg_dir = Path({str(cfg_dir)!r})
data = json.loads(kv_path.read_text(encoding="utf-8"))
args = sys.argv[1:]
if args and args[0] == "-q":
    args = args[1:]
if not args:
    sys.exit(1)
cmd = args[0]
if cmd == "get" and len(args) >= 2:
    val = data.get(args[1], "")
    if args[1] in data and val != "":
        print(val)
        sys.exit(0)
    sys.exit(1)
elif cmd == "set" and len(args) >= 2 and "=" in args[1]:
    k, v = args[1].split("=", 1)
    data[k] = v
    kv_path.write_text(json.dumps(data), encoding="utf-8")
elif cmd == "delete" and len(args) >= 2:
    data.pop(args[1], None)
    kv_path.write_text(json.dumps(data), encoding="utf-8")
elif cmd == "commit":
    sys.exit(0)
elif cmd == "batch":
    batch_txt = sys.stdin.read()
    (kv_path.parent / "last_batch.txt").write_text(batch_txt, encoding="utf-8")
    if os.environ.get("FAKE_UCI_BATCH_FAIL") == "1":
        sys.exit(1)
    if os.environ.get("FAKE_UCI_MUTATE_FILES") == "1":
        (cfg_dir / "wireless").write_text("BROKEN-BY-BATCH\\n", encoding="utf-8")
        (cfg_dir / "rogue_extra").write_text("should-be-deleted-on-rollback\\n", encoding="utf-8")
    sys.exit(0)
sys.exit(0)
""",
    )

    # OpenWrt-faithful jsonfilter stub: appends trailing newline when outputting raw string value
    _write_exec(
        bin_dir / "jsonfilter",
        f"""#!{sys.executable}
import json, sys

expr = sys.argv[sys.argv.index("-e") + 1] if "-e" in sys.argv else ""
doc = json.load(sys.stdin)
key = expr.removeprefix("@.")
if key not in doc or doc[key] is None:
    sys.exit(1)
val = doc[key]
sys.stdout.write(str(val) + "\\n")
""",
    )

    http_log = state_dir / "http_requests.jsonl"
    responses_file = state_dir / "http_responses.json"
    responses_file.write_text(
        json.dumps({"inform": {}, "config": {}, "ack": {"status": "ok"}, "health": True}),
        encoding="utf-8",
    )

    http_client_script = f"""#!{sys.executable}
import json, sys
from pathlib import Path

log_path = Path({str(http_log)!r})
resp_path = Path({str(responses_file)!r})
responses = json.loads(resp_path.read_text(encoding="utf-8"))
argv = sys.argv[1:]
url = argv[-1] if argv else ""
with log_path.open("a", encoding="utf-8") as fh:
    fh.write(json.dumps({{"tool": Path(sys.argv[0]).name, "argv": argv, "url": url}}) + "\\n")

if "/api/v1/health" in url:
    sys.exit(0 if responses.get("health", True) else 22)
if "/api/v1/agent/inform" in url:
    print(json.dumps(responses["inform"]))
    sys.exit(0)
if "/api/v1/agent/config/" in url:
    print(json.dumps(responses["config"]))
    sys.exit(0)
if "/api/v1/agent/ack" in url:
    print(json.dumps(responses["ack"]))
    sys.exit(0)
sys.exit(22)
"""
    if with_curl:
        _write_exec(bin_dir / "curl", http_client_script)
    _write_exec(bin_dir / "uclient-fetch", http_client_script)

    return {
        "bin_dir": bin_dir,
        "cfg_dir": cfg_dir,
        "init_dir": init_dir,
        "tmp_run_dir": tmp_run_dir,
        "sysinfo_dir": sysinfo_dir,
        "rel_file": rel_file,
        "uptime_file": uptime_file,
        "meminfo_file": meminfo_file,
        "uci_kv_file": uci_kv_file,
        "http_log": http_log,
        "responses_file": responses_file,
    }


def _run_agent(paths: dict[str, Path], extra_env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
    env = {
        "PATH": str(paths["bin_dir"]),
        "FORGE_UCI_CONFIG_DIR": str(paths["cfg_dir"]),
        "FORGE_INIT_DIR": str(paths["init_dir"]),
        "FORGE_TMP_DIR": str(paths["tmp_run_dir"]),
        "FORGE_SYSINFO_DIR": str(paths["sysinfo_dir"]),
        "FORGE_RELEASE_FILE": str(paths["rel_file"]),
        "FORGE_PROC_MEMINFO": str(paths["meminfo_file"]),
        "FORGE_ROLLBACK_TIMEOUT_SEC": "1",
        "FORGE_ROLLBACK_POLL_SEC": "1",
    }
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        ["/bin/sh", str(AGENT_SCRIPT), "--once"],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def test_json_esc_preserves_control_chars_and_trailing_newlines() -> None:
    sample = 'line1\ttab "quoted"\\back\x07bell\r\nline2\n'
    fn_out = subprocess.run(
        [
            "/bin/sh",
            "-c",
            "eval \"$(sed -n '/^json_esc()/,/^}/p' \"$1\")\"; json_esc \"$2\"",
            "sh",
            str(AGENT_SCRIPT),
            sample,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    decoded = json.loads(f'"{fn_out.stdout}"')
    assert decoded == sample


def test_forge_agent_inform_pull_sha256_contract_and_uclient_fetch(tmp_path: Path) -> None:
    from types import SimpleNamespace

    paths = _setup_sandbox(tmp_path, with_curl=False)
    fake_device = SimpleNamespace(
        hostname="mesh-node-01",
        role="smart_ap",
        uplink_device_id=None,
        uplink_type="wired",
    )
    batch_text, batch_sha = compile_device_uci_batch(fake_device, None, None)

    paths["responses_file"].write_text(
        json.dumps(
            {
                "inform": {
                    "status": "ok",
                    "adoption_state": "online",
                    "device_id": "dev-123",
                    "device_secret": "sec-abc",
                    "config_version_desired": 2,
                },
                "config": {
                    "device_id": "dev-123",
                    "config_version": 2,
                    "uci_batch": batch_text,
                    "sha256": batch_sha,
                },
                "ack": {"status": "ok"},
                "health": True,
            }
        ),
        encoding="utf-8",
    )

    res = _run_agent(paths)
    assert res.returncode == 0, res.stderr

    kv = json.loads(paths["uci_kv_file"].read_text(encoding="utf-8"))
    assert kv["forge.main.device_id"] == "dev-123"
    assert kv["forge.main.device_secret"] == "sec-abc"
    assert kv["forge.main.config_version_applied"] == "2"
    assert "forge.main.config_version_failed" not in kv

    reqs = [json.loads(line) for line in paths["http_log"].read_text(encoding="utf-8").splitlines()]
    assert [r["tool"] for r in reqs][:3] == ["uclient-fetch", "uclient-fetch", "uclient-fetch"]
    inform_req, cfg_req, health_req, ack_req = reqs
    assert "--header=Content-Type: application/json" in inform_req["argv"]
    post_arg = next(a for a in inform_req["argv"] if a.startswith("--post-data="))
    inform_json = json.loads(post_arg.split("=", 1)[1])
    assert inform_json["hostname"] == 'lab\trouter "edge"\\01'
    assert inform_json["model"] == 'Cudy\tWR3000S "Pro" \\ v1\x07'
    assert "--header=Authorization: Bearer sec-abc" in cfg_req["argv"]
    assert "/api/v1/health" in health_req["url"]
    ack_arg = next(a for a in ack_req["argv"] if a.startswith("--post-data="))
    assert json.loads(ack_arg.split("=", 1)[1])["status"] == "ok"


def test_forge_agent_sha256_mismatch_and_missing_verifier_abort(tmp_path: Path) -> None:
    paths = _setup_sandbox(tmp_path, with_curl=True)
    batch_text = "set system.@system[0].hostname='ok'\ncommit\n"
    wrong_sha = hashlib.sha256(b"tampered\n").hexdigest()

    paths["responses_file"].write_text(
        json.dumps(
            {
                "inform": {
                    "device_id": "dev-1",
                    "device_secret": "sec-1",
                    "config_version_desired": 2,
                },
                "config": {
                    "device_id": "dev-1",
                    "config_version": 2,
                    "uci_batch": batch_text,
                    "sha256": wrong_sha,
                },
                "ack": {"status": "error"},
                "health": True,
            }
        ),
        encoding="utf-8",
    )
    res = _run_agent(paths)
    assert res.returncode == 0
    assert not (paths["tmp_run_dir"] / "forge.batch").exists()
    kv = json.loads(paths["uci_kv_file"].read_text(encoding="utf-8"))
    assert kv["forge.main.config_version_applied"] == "0"
    assert kv["forge.main.config_version_failed"] == "2"

    # Missing sha256sum binary also aborts cleanly with error ack
    (paths["bin_dir"] / "sha256sum").unlink()
    paths["uci_kv_file"].write_text(
        json.dumps(
            {
                "forge.main.controller_url": "http://controller.local:8000",
                "forge.main.site_id": "site-1",
                "forge.main.enrollment_token": "tok-123",
                "forge.main.device_secret": "sec-1",
                "forge.main.device_id": "dev-1",
                "forge.main.role": "smart_ap",
                "forge.main.config_version_applied": "0",
                "system.@system[0].hostname": "ok",
            }
        ),
        encoding="utf-8",
    )
    paths["responses_file"].write_text(
        json.dumps(
            {
                "inform": {"config_version_desired": 3},
                "config": {
                    "device_id": "dev-1",
                    "config_version": 3,
                    "uci_batch": batch_text,
                    "sha256": hashlib.sha256(batch_text.encode("utf-8")).hexdigest(),
                },
                "ack": {"status": "error"},
                "health": True,
            }
        ),
        encoding="utf-8",
    )
    res2 = _run_agent(paths)
    assert res2.returncode == 0
    kv2 = json.loads(paths["uci_kv_file"].read_text(encoding="utf-8"))
    assert kv2["forge.main.config_version_failed"] == "3"


def test_forge_agent_monotonic_rollback_and_suspended_revision_skip(tmp_path: Path) -> None:
    paths = _setup_sandbox(tmp_path, with_curl=True)
    orig_wireless = (paths["cfg_dir"] / "wireless").read_text(encoding="utf-8")
    batch_text = "set wireless.radio0.disabled='0'\ncommit\n"
    batch_sha = hashlib.sha256(batch_text.encode("utf-8")).hexdigest()

    paths["responses_file"].write_text(
        json.dumps(
            {
                "inform": {
                    "device_id": "dev-rb",
                    "device_secret": "sec-rb",
                    "config_version_desired": 2,
                },
                "config": {
                    "device_id": "dev-rb",
                    "config_version": 2,
                    "uci_batch": batch_text,
                    "sha256": batch_sha,
                },
                "ack": {"status": "ok"},
                "health": False,
            }
        ),
        encoding="utf-8",
    )

    res = _run_agent(paths, extra_env={"FAKE_UCI_MUTATE_FILES": "1"})
    assert res.returncode == 0
    # Restored wireless and deleted rogue extra file added during batch apply
    assert (paths["cfg_dir"] / "wireless").read_text(encoding="utf-8") == orig_wireless
    assert not (paths["cfg_dir"] / "rogue_extra").exists()

    kv = json.loads(paths["uci_kv_file"].read_text(encoding="utf-8"))
    assert kv["forge.main.config_version_applied"] == "0"
    assert kv["forge.main.config_version_failed"] == "2"

    reqs = [json.loads(line) for line in paths["http_log"].read_text(encoding="utf-8").splitlines()]
    ack_req = [r for r in reqs if "/api/v1/agent/ack" in r["url"]][-1]
    assert json.loads(ack_req["argv"][ack_req["argv"].index("-d") + 1])["status"] == "rolled_back"

    # Second run receiving the same failed revision 2 skips pulling config altogether
    paths["http_log"].write_text("", encoding="utf-8")
    res2 = _run_agent(paths)
    assert res2.returncode == 0
    reqs2 = [json.loads(line) for line in paths["http_log"].read_text(encoding="utf-8").splitlines()]
    assert len(reqs2) == 1
    assert "/api/v1/agent/inform" in reqs2[0]["url"]
