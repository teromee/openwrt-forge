from __future__ import annotations

import pytest

from app.schemas.enums import PackageManagerType
from app.services.pkg_index import (
    detect_package_manager,
    parse_apk_index,
    parse_asu_package_json,
    parse_opkg_packages,
)
from tests.conftest import SAMPLE_APK_INDEX, SAMPLE_OPKG_PACKAGES


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("25.12.0", PackageManagerType.APK),
        ("25.12.3", PackageManagerType.APK),
        ("26.05.0", PackageManagerType.APK),
        ("SNAPSHOT", PackageManagerType.APK),
        ("24.10.5", PackageManagerType.OPKG),
        ("24.10.0", PackageManagerType.OPKG),
        ("23.05.5", PackageManagerType.OPKG),
    ],
)
def test_detect_package_manager(version: str, expected: PackageManagerType) -> None:
    assert detect_package_manager(version) == expected


def test_parse_opkg_packages() -> None:
    index = parse_opkg_packages(SAMPLE_OPKG_PACKAGES)
    assert "wpad-basic-mbedtls" in index
    assert "wpad-mesh-mbedtls" in index

    mesh = index["wpad-mesh-mbedtls"]
    assert "wpad" in mesh.provides
    assert "wpad-basic-mbedtls" in mesh.conflicts
    assert "libmbedtls21" in mesh.depends
    assert mesh.installed_size_bytes == 778240


def test_parse_apk_index_extracts_negative_dep_conflicts() -> None:
    index = parse_apk_index(SAMPLE_APK_INDEX)
    assert "wpad-mesh-mbedtls" in index
    assert "usteer" in index

    mesh = index["wpad-mesh-mbedtls"]
    assert "wpad-basic-mbedtls" in mesh.conflicts
    assert "wpad-mbedtls" in mesh.conflicts
    assert "wpad" in mesh.provides
    assert "libubus" in mesh.depends
    assert mesh.installed_size_bytes == 778240


def test_parse_asu_package_json() -> None:
    index = parse_asu_package_json({"packages": {"luci": "git-25.12", "usteer": "2025.10"}})
    assert set(index.keys()) == {"luci", "usteer"}
    assert index["luci"].version == "git-25.12"


def test_parse_opkg_preserves_libc_prefixed_dependencies() -> None:
    stanza = """\
Package: curl
Version: 8.11.0-r1
Depends: libc, libcurl4 (>= 8.11.0), libcap, ca-bundle
Installed-Size: 286720
"""
    index = parse_opkg_packages(stanza)
    assert "libcurl4" in index["curl"].depends
    assert "libcap" in index["curl"].depends
    assert "ca-bundle" in index["curl"].depends
