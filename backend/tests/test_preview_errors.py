from __future__ import annotations

import asyncio
import gzip
import importlib.util
from pathlib import Path

import pytest

RUNNER = Path(__file__).resolve().parents[2] / "docker" / "qemu-runner" / "runner.py"


def _load_runner():
    spec = importlib.util.spec_from_file_location("forge_qemu_runner", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_preview_failure_classification_and_truncated_gzip(tmp_path: Path) -> None:
    runner = _load_runner()
    assert runner.classify_preview_failure(asyncio.CancelledError()) is None

    eof = EOFError("Compressed file ended before the end-of-stream marker was reached")
    eof_message = runner.classify_preview_failure(eof)
    assert eof_message is not None
    assert "decompression" in eof_message.lower()

    bad_gzip = runner.classify_preview_failure(gzip.BadGzipFile("not a gzip file"))
    assert bad_gzip is not None
    assert "decompression" in bad_gzip.lower()

    assert runner.classify_preview_failure(RuntimeError("boot failed")) == "boot failed"
    unexpected = runner.classify_preview_failure(KeyError("missing"))
    assert unexpected is not None
    assert unexpected.startswith("Unexpected preview failure:")

    src = tmp_path / "disk.img.gz"
    # A gzip header with a truncated deflate stream.
    src.write_bytes(gzip.compress(b"openwrt-disk-image")[:12])
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises((EOFError, gzip.BadGzipFile)) as exc_info:
        runner._prepare_working_image(src, work)
    classified = runner.classify_preview_failure(exc_info.value)
    assert classified is not None
    assert "decompression" in classified.lower()
