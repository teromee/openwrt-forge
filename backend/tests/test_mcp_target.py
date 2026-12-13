from __future__ import annotations

import importlib.util
import sys
import types
from pathlib import Path

import pytest

SERVER = Path(__file__).resolve().parents[2] / "mcp-server" / "server.py"


def _load_server():
    mcp_mod = types.ModuleType("mcp")
    mcp_server = types.ModuleType("mcp.server")
    fastmcp = types.ModuleType("mcp.server.fastmcp")

    class FastMCP:
        def __init__(self, *_args, **_kwargs) -> None:
            pass

        def tool(self):
            def deco(fn):
                return fn

            return deco

        def resource(self, *_args, **_kwargs):
            def deco(fn):
                return fn

            return deco

    fastmcp.FastMCP = FastMCP
    sys.modules.setdefault("mcp", mcp_mod)
    sys.modules.setdefault("mcp.server", mcp_server)
    sys.modules.setdefault("mcp.server.fastmcp", fastmcp)
    spec = importlib.util.spec_from_file_location("forge_mcp_server", SERVER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_split_openwrt_target_requires_two_components() -> None:
    module = _load_server()
    assert module.split_openwrt_target("mediatek/filogic") == ("mediatek", "filogic")
    assert module.split_openwrt_target(" x86 / 64 ") == ("x86", "64")

    for raw in ("", "   ", "/", " / ", "x86", "x86/", "/64", "a/b/c"):
        with pytest.raises(ValueError, match="target/subtarget") as exc_info:
            module.split_openwrt_target(raw)
        assert not isinstance(exc_info.value, IndexError)
        assert "generic" not in str(exc_info.value).split("got", 1)[0].lower() or "not treated" in str(
            exc_info.value
        )
