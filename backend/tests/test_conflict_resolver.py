from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import settings
from app.main import app
from app.schemas.builder import PackageResolveRequest
from app.schemas.enums import DeviceRole, PackageManagerType
from app.services.conflict_resolver import ConflictResolver
from app.services.pkg_index import parse_opkg_packages
from tests.conftest import SAMPLE_OPKG_PACKAGES

BASE_DEFAULTS = [
    "base-files",
    "busybox",
    "dnsmasq",
    "firewall4",
    "odhcpd-ipv6only",
    "wpad-basic-mbedtls",
    "kmod-mt7915e",
]


def test_mesh_node_swaps_wpad_basic_for_wpad_mesh() -> None:
    resolver = ConflictResolver()
    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.0",
            role=DeviceRole.MESH_NODE,
            profile_default_packages=BASE_DEFAULTS,
            device_flash_mb=128,
        )
    )

    assert res.can_build is True
    assert res.package_manager == PackageManagerType.APK
    assert "wpad-mesh-mbedtls" in res.adding
    assert any(
        c.removed_package == "wpad-basic-mbedtls" and c.replaced_by == "wpad-mesh-mbedtls"
        for c in res.removing_due_to_conflict
    )
    assert "-wpad-basic-mbedtls" in res.final_asu_packages
    assert "wpad-mesh-mbedtls" in res.final_asu_packages
    assert "wpad-basic-mbedtls" not in res.keeping
    assert "dnsmasq" in res.disabled_services


def test_smart_ap_swaps_wpad_and_adds_usteer() -> None:
    resolver = ConflictResolver()
    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="24.10.5",
            role=DeviceRole.SMART_AP,
            profile_default_packages=BASE_DEFAULTS,
            device_flash_mb=16,
        )
    )

    assert res.can_build is True
    assert res.package_manager == PackageManagerType.OPKG
    assert "wpad-mbedtls" in res.adding
    assert "usteer" in res.adding
    assert any(c.removed_package == "wpad-basic-mbedtls" for c in res.removing_due_to_conflict)


def test_dnsmasq_full_and_firewall_legacy_auto_remove_defaults() -> None:
    resolver = ConflictResolver()
    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.0",
            profile_default_packages=BASE_DEFAULTS,
            add_packages=["dnsmasq-full", "firewall"],
        )
    )

    assert res.can_build is True
    removed_names = {c.removed_package for c in res.removing_due_to_conflict}
    assert "dnsmasq" in removed_names
    assert "firewall4" in removed_names
    assert "-dnsmasq" in res.final_asu_packages
    assert "-firewall4" in res.final_asu_packages


def test_hard_conflict_detected_for_mutually_exclusive_user_packages() -> None:
    resolver = ConflictResolver()
    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.0",
            profile_default_packages=BASE_DEFAULTS,
            add_packages=["wpad-mbedtls", "wpad-mesh-mbedtls", "dnsmasq", "dnsmasq-full"],
        )
    )

    assert res.can_build is False
    pairs = {frozenset((hc.package_a, hc.package_b)) for hc in res.hard_conflicts}
    assert frozenset(("wpad-mbedtls", "wpad-mesh-mbedtls")) in pairs
    assert frozenset(("dnsmasq", "dnsmasq-full")) in pairs


def test_index_driven_conflicts_and_dependencies() -> None:
    resolver = ConflictResolver()
    pkg_index = parse_opkg_packages(SAMPLE_OPKG_PACKAGES)

    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="24.10.5",
            profile_default_packages=["base-files", "custom-dns-b"],
            add_packages=["custom-dns-a"],
        ),
        pkg_index=pkg_index,
    )

    assert res.can_build is True
    assert any(
        c.removed_package == "custom-dns-b" and c.replaced_by == "custom-dns-a"
        for c in res.removing_due_to_conflict
    )
    assert "helper-lib" in res.auto_dependencies


def test_flash_estimator_warns_on_constrained_8mb_device() -> None:
    resolver = ConflictResolver()
    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="24.10.5",
            role=DeviceRole.MESH_ROUTER,
            profile_default_packages=BASE_DEFAULTS,
            add_packages=["kmod-batman-adv", "batctl-full"],
            device_flash_mb=8,
        )
    )

    assert res.flash_estimate.device_flash_mb == 8
    assert res.flash_estimate.net_delta_kb > 1536
    assert len(res.flash_estimate.warnings) >= 2


def test_role_and_user_removals_emitted_when_profile_defaults_empty() -> None:
    resolver = ConflictResolver()
    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.6",
            role=DeviceRole.SMART_AP,
            profile_default_packages=[],
            remove_packages=["ppp"],
        )
    )
    assert res.can_build is True
    assert "wpad-basic-mbedtls" in res.explicitly_removed
    assert "ppp" in res.explicitly_removed
    assert "-wpad-basic-mbedtls" in res.final_asu_packages
    assert "-ppp" in res.final_asu_packages


def _assert_disjoint_final(final_asu_packages: list[str]) -> None:
    pos = {p for p in final_asu_packages if not p.startswith("-")}
    neg = {p[1:] for p in final_asu_packages if p.startswith("-")}
    assert pos.isdisjoint(neg), f"Intersecting positive and negative packages: {pos & neg}"


def test_batman_adv_and_explicit_contradictions_are_blocked() -> None:
    resolver = ConflictResolver()
    batman_conflict = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.6",
            role=DeviceRole.MESH_NODE,
            use_batman_adv=True,
            profile_default_packages=["base-files", "wpad-basic-mbedtls"],
            remove_packages=["batctl-full"],
        )
    )
    assert batman_conflict.can_build is False
    assert any(
        hc.package_a == "batctl-full"
        and hc.package_b == "-batctl-full"
        and "Disable BATMAN-adv" in hc.options
        and "Retain batctl-full" in hc.options
        for hc in batman_conflict.hard_conflicts
    )
    _assert_disjoint_final(batman_conflict.final_asu_packages)

    direct_conflict = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.6",
            role=DeviceRole.ROUTER,
            profile_default_packages=BASE_DEFAULTS,
            add_packages=["curl"],
            remove_packages=["curl"],
        )
    )
    assert direct_conflict.can_build is False
    assert any(
        hc.package_a == "curl" and hc.package_b == "-curl"
        for hc in direct_conflict.hard_conflicts
    )
    _assert_disjoint_final(direct_conflict.final_asu_packages)


def test_defaults_completeness_credits_only_known_removals() -> None:
    resolver = ConflictResolver()
    unknown = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.6",
            role=DeviceRole.SMART_AP,
            profile_default_packages=[],
            remove_packages=["ppp"],
        )
    )
    assert unknown.defaults_completeness == "unknown"
    assert unknown.flash_estimate.estimated_removed_kb == 0
    _assert_disjoint_final(unknown.final_asu_packages)

    partial = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.6",
            role=DeviceRole.SMART_AP,
            profile_default_packages=["base-files"],
            defaults_completeness="partial",
            remove_packages=["ppp"],
        )
    )
    assert partial.defaults_completeness == "partial"
    assert partial.flash_estimate.estimated_removed_kb == 0
    assert "-wpad-basic-mbedtls" in partial.final_asu_packages
    assert "-ppp" in partial.final_asu_packages
    _assert_disjoint_final(partial.final_asu_packages)

    complete = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.6",
            role=DeviceRole.SMART_AP,
            profile_default_packages=BASE_DEFAULTS,
            defaults_completeness="complete",
            remove_packages=["ppp"],
        )
    )
    assert complete.defaults_completeness == "complete"
    assert complete.flash_estimate.estimated_removed_kb == 420
    assert "-wpad-basic-mbedtls" in complete.final_asu_packages
    assert "-ppp" in complete.final_asu_packages
    _assert_disjoint_final(complete.final_asu_packages)


@pytest.mark.asyncio
async def test_api_and_mcp_resolve_with_absent_partial_and_complete_defaults(
    tmp_path: Path, monkeypatch
) -> None:
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    monkeypatch.setattr(settings, "asu_base_url", "http://127.0.0.1:9")
    monkeypatch.setattr(settings, "openwrt_downloads_url", "http://127.0.0.1:9")
    settings.ensure_dirs()

    with TestClient(app) as client:
        for defaults, expected_comp, expected_removed_kb in [
            ([], "unknown", 0),
            (["base-files"], "partial", 0),
            (BASE_DEFAULTS, "complete", 420),
        ]:
            resp = client.post(
                "/api/v1/builder/resolve",
                json={
                    "openwrt_version": "25.12.6",
                    "role": "smart_ap",
                    "profile_default_packages": defaults,
                    "defaults_completeness": expected_comp if defaults else None,
                    "remove_packages": ["ppp"],
                },
            )
            assert resp.status_code == 200
            body = resp.json()
            assert body["defaults_completeness"] == expected_comp
            assert body["flash_estimate"]["estimated_removed_kb"] == expected_removed_kb
            assert "-wpad-basic-mbedtls" in body["final_asu_packages"]

        conflict_resp = client.post(
            "/api/v1/builder/resolve",
            json={
                "openwrt_version": "25.12.6",
                "role": "mesh_node",
                "use_batman_adv": True,
                "profile_default_packages": ["base-files", "wpad-basic-mbedtls"],
                "remove_packages": ["batctl-full"],
            },
        )
        assert conflict_resp.status_code == 200
        assert conflict_resp.json()["can_build"] is False

        import sys
        import types

        class _FakeFastMCP:
            def __init__(self, *_args, **_kwargs) -> None:
                pass

            def tool(self):
                return lambda fn: fn

            def resource(self, *_args, **_kwargs):
                return lambda fn: fn

            def run(self, *_args, **_kwargs) -> None:
                pass

        mcp_pkg = types.ModuleType("mcp")
        mcp_srv_pkg = types.ModuleType("mcp.server")
        mcp_fast_pkg = types.ModuleType("mcp.server.fastmcp")
        mcp_fast_pkg.FastMCP = _FakeFastMCP  # type: ignore[attr-defined]
        monkeypatch.setitem(sys.modules, "mcp", mcp_pkg)
        monkeypatch.setitem(sys.modules, "mcp.server", mcp_srv_pkg)
        monkeypatch.setitem(sys.modules, "mcp.server.fastmcp", mcp_fast_pkg)

        mcp_path = Path(__file__).resolve().parents[2] / "mcp-server" / "server.py"
        spec = importlib.util.spec_from_file_location("mcp_server_test_mod", mcp_path)
        assert spec is not None and spec.loader is not None
        mcp_mod = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = mcp_mod
        spec.loader.exec_module(mcp_mod)

        async def _fake_api_request(method: str, path: str, *, json_body=None, **_kwargs):
            api_resp = client.request(method, path, json=json_body)
            return api_resp.json()

        monkeypatch.setattr(mcp_mod, "_api_request", _fake_api_request)
        mcp_res = await mcp_mod.resolve_package_plan(
            version="25.12.6",
            target="mediatek/filogic",
            profile="cudy_wr3000s-v1",
            role="mesh_node",
            use_batman_adv=True,
            profile_default_packages=["base-files", "wpad-basic-mbedtls"],
            defaults_completeness="partial",
            remove_packages=["batctl-full"],
        )
        assert mcp_res["can_build"] is False
        assert mcp_res["defaults_completeness"] == "partial"

        # Seed cached profiles.json and confirm MCP/API upgrades unknown -> complete
        import json

        prof_cache = settings.asu_cache_dir / "profiles" / "25.12.6" / "mediatek_filogic.json"
        prof_cache.parent.mkdir(parents=True, exist_ok=True)
        prof_cache.write_text(
            json.dumps(
                {
                    "default_packages": ["base-files", "wpad-basic-mbedtls", "dnsmasq"],
                    "profiles": {"cudy_wr3000s-v1": {"device_packages": ["kmod-mt7915e"]}},
                }
            ),
            encoding="utf-8",
        )
        mcp_hydrated = await mcp_mod.resolve_package_plan(
            version="25.12.6",
            target="mediatek/filogic",
            profile="cudy_wr3000s-v1",
            role="mesh_node",
            use_batman_adv=True,
            profile_default_packages=[],
            remove_packages=["batctl-full"],
        )
        assert mcp_hydrated["can_build"] is False
        assert mcp_hydrated["defaults_completeness"] == "complete"
        assert "kmod-mt7915e" in mcp_hydrated["keeping"]


def test_explicit_add_and_remove_of_same_package_is_a_hard_conflict() -> None:
    """Mesh BATMAN-adv packages requested alongside explicit -batctl-full must not build."""
    resolver = ConflictResolver()
    res = resolver.resolve(
        PackageResolveRequest(
            openwrt_version="25.12.0",
            role=DeviceRole.MESH_NODE,
            profile_default_packages=["base-files", "wpad-basic-mbedtls"],
            add_packages=["kmod-batman-adv", "batctl-full"],
            remove_packages=["-batctl-full"],
            device_flash_mb=128,
        )
    )

    assert res.can_build is False
    assert any("batctl-full" in conflict.reason for conflict in res.hard_conflicts)
    assert any("BATMAN-adv" in conflict.reason for conflict in res.hard_conflicts)
    _assert_disjoint_final(res.final_asu_packages)

