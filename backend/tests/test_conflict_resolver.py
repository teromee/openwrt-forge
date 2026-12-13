from __future__ import annotations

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


def _assert_signed_packages_disjoint_when_buildable(res) -> None:
    if not res.can_build:
        return
    positive = {pkg for pkg in res.final_asu_packages if not pkg.startswith("-")}
    negative = {pkg[1:] for pkg in res.final_asu_packages if pkg.startswith("-")}
    assert positive.isdisjoint(negative)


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
    _assert_signed_packages_disjoint_when_buildable(res)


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
    _assert_signed_packages_disjoint_when_buildable(res)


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
    _assert_signed_packages_disjoint_when_buildable(res)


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
    _assert_signed_packages_disjoint_when_buildable(res)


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
    _assert_signed_packages_disjoint_when_buildable(res)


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
    _assert_signed_packages_disjoint_when_buildable(res)


def test_explicit_add_and_remove_of_same_package_is_a_hard_conflict() -> None:
    """Mesh BATMAN-adv checked plus an explicit -batctl-full must not build."""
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
    positive = {pkg for pkg in res.final_asu_packages if not pkg.startswith("-")}
    negative = {pkg[1:] for pkg in res.final_asu_packages if pkg.startswith("-")}
    assert "batctl-full" not in positive or "batctl-full" not in negative
    assert positive.isdisjoint(negative)
