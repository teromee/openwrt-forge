from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path

from app.db.models import Device
from app.services.config_compiler import compile_device_uci_batch

AGENT = Path(__file__).resolve().parents[2] / "agent" / "forge-agent.sh"
REPO = Path(__file__).resolve().parents[2]


def _device(hostname: str = "lab-ap-01") -> Device:
    return Device(
        mac_address="aa:bb:cc:dd:ee:10",
        hostname=hostname,
        site_id="site",
        role="smart_ap",
        hardware_target="ath79/generic",
        hardware_profile="tplink_archer-c7-v5",
        openwrt_version="25.12.0",
    )


def _jsonfilter_stub(bin_dir: Path) -> None:
    stub = bin_dir / "jsonfilter"
    stub.write_text(
        """#!/bin/sh
/usr/bin/python3 -c '
import json, sys
data = json.load(sys.stdin)
args = sys.argv[1:]
expr = args[args.index("-e") + 1]
key = expr.rsplit(".", 1)[-1]
val = data.get(key)
if not isinstance(val, str):
    raise SystemExit(1)
sys.stdout.write(val)
if not val.endswith("\\n"):
    sys.stdout.write("\\n")
sys.stdout.write("\\n")
' "$@"
""",
        encoding="utf-8",
    )
    stub.chmod(0o755)


def _run_pull(tmp_path: Path, payload: dict, *, with_sha256sum: bool) -> subprocess.CompletedProcess[str]:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir(parents=True, exist_ok=True)
    _jsonfilter_stub(bin_dir)
    cfg = tmp_path / "cfg.json"
    cfg.write_text(json.dumps(payload), encoding="utf-8")
    saved = tmp_path / "saved.batch"
    marker = tmp_path / "applied"
    path = f"{bin_dir}:{os.environ.get('PATH', '')}" if with_sha256sum else str(bin_dir)
    script = f"""
. "{AGENT}"
http_get_auth() {{ cat "{cfg}"; }}
http_post_json() {{ return 0; }}
apply_uci_with_rollback() {{ cp "$1" "{saved}"; echo applied > "{marker}"; return 0; }}
pull_and_apply_config "http://controller" "device-1" "secret" "1"
"""
    return subprocess.run(
        ["/bin/sh", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        env={**os.environ, "PATH": path},
    )


def test_config_pull_digest_matches_compiler_and_rejects_hostname_change(tmp_path: Path) -> None:
    batch, digest = compile_device_uci_batch(_device(), None, None)
    assert batch.endswith("\n")
    assert not batch.endswith("\n\n")
    assert hashlib.sha256(batch.encode("utf-8")).hexdigest() == digest

    ok = _run_pull(
        tmp_path / "ok",
        {"config_version": 3, "sha256": digest, "uci_batch": batch},
        with_sha256sum=True,
    )
    assert ok.returncode == 0, ok.stderr
    saved = (tmp_path / "ok" / "saved.batch").read_bytes()
    assert hashlib.sha256(saved).hexdigest() == digest
    assert saved == batch.encode("utf-8")
    assert (tmp_path / "ok" / "applied").is_file()

    changed = batch.replace("lab-ap-01", "lab-ap-02")
    assert changed != batch
    bad = _run_pull(
        tmp_path / "bad",
        {"config_version": 3, "sha256": digest, "uci_batch": changed},
        with_sha256sum=True,
    )
    assert bad.returncode != 0
    assert not (tmp_path / "bad" / "applied").exists()

    missing = _run_pull(
        tmp_path / "nodigest",
        {"config_version": 3, "uci_batch": batch},
        with_sha256sum=True,
    )
    assert missing.returncode != 0
    assert not (tmp_path / "nodigest" / "applied").exists()

    no_tool = _run_pull(
        tmp_path / "notool",
        {"config_version": 3, "sha256": digest, "uci_batch": batch},
        with_sha256sum=False,
    )
    assert no_tool.returncode != 0
    assert not (tmp_path / "notool" / "applied").exists()


def test_json_esc_inform_payload_with_tab_parses(tmp_path: Path) -> None:
    script = f"""
. "{AGENT}"
host=$(printf 'lab\\tname')
quoted=$(printf 'say "hi"\\\\')
payload=$(printf '{{"hostname":"%s","model":"%s"}}' "$(json_esc "$host")" "$(json_esc "$quoted")")
printf '%s' "$payload"
"""
    result = subprocess.run(
        ["/bin/sh", "-c", script],
        check=False,
        capture_output=True,
        text=True,
        cwd=REPO,
    )
    assert result.returncode == 0, result.stderr
    parsed = json.loads(result.stdout)
    assert parsed["hostname"] == "lab\tname"
    assert parsed["model"] == 'say "hi"\\'
