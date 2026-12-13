from __future__ import annotations

import json
from pathlib import Path

import pytest

from app.config import settings

# The API lifespan opens the import-time SQLite file. Create its directory so a
# clean checkout can run the suite before anyone has started the server.
settings.ensure_dirs()

SAMPLE_TOH_JSON = {
    "columns": [
        "brand",
        "model",
        "version",
        "target",
        "subtarget",
        "packagearchitecture",
        "flashmb",
        "rammb",
        "wlanhardware",
        "fccid",
        "supportedcurrentrel",
        "devicepage",
        "comments",
        "installationmethod",
        "recoverymethod",
    ],
    "entries": [
        [
            "Cudy",
            "WR3000S",
            "v1",
            "mediatek",
            "filogic",
            "aarch64_cortex-a53",
            "128NAND",
            "256",
            "MediaTek MT7981BA / MT7976CN",
            "2APR5-WR3000S",
            "24.10.5",
            "toh/cudy/wr3000s_v1",
            "Wi-Fi 6 AX3000 Filogic 820 router",
            "OEM Web UI / TFTP",
            "U-Boot TFTP",
        ],
        [
            "Cudy",
            "RE3000",
            "v1",
            "mediatek",
            "filogic",
            "aarch64_cortex-a53",
            "16",
            "256",
            "MediaTek MT7981BA",
            "2APR5-RE3000",
            "24.10.5",
            "toh/cudy/re3000_v1",
            "Wall-plug AX3000 range extender",
            "OEM Web UI",
            "U-Boot TFTP",
        ],
        [
            "TP-Link",
            "Archer C7",
            "v5",
            "ath79",
            "generic",
            "mips_24kc",
            "16",
            "128",
            "Qualcomm Atheros QCA9563 / QCA9880",
            "TE7C7V5",
            "24.10.5",
            "toh/tp-link/archer_c7",
            "Classic AC1750 gigabit router",
            "OEM Web UI",
            "TFTP recovery",
        ],
        [
            "TP-Link",
            "TL-WR841N",
            "v13",
            "ramips",
            "mt76x8",
            "mipsel_24kc",
            "8",
            "64",
            "MediaTek MT7628NN",
            "TE7WR841NV13",
            "23.05.5",
            "toh/tp-link/tl-wr841n",
            "Constrained legacy budget router",
            "OEM Web UI",
            "TFTP",
        ],
    ],
}

SAMPLE_OPKG_PACKAGES = """\
Package: wpad-basic-mbedtls
Version: 2024.09.15-r1
Depends: libc, libubus20231128, libmbedtls21
Provides: wpad
Conflicts: wpad-mbedtls, wpad-mesh-mbedtls
Section: net
Installed-Size: 430080
Description: Basic hostapd/wpa_supplicant with mbedtls

Package: wpad-mesh-mbedtls
Version: 2024.09.15-r1
Depends: libc, libubus20231128, libmbedtls21
Provides: wpad
Conflicts: wpad-basic-mbedtls, wpad-mbedtls
Section: net
Installed-Size: 778240
Description: Full 802.11s mesh hostapd/wpa_supplicant with mbedtls

Package: custom-dns-a
Version: 1.0.0
Depends: libc, helper-lib
Provides: custom-resolver
Section: net
Installed-Size: 51200
Description: Custom resolver A

Package: custom-dns-b
Version: 1.0.0
Depends: libc
Provides: custom-resolver
Conflicts: custom-dns-a
Section: net
Installed-Size: 61440
Description: Custom resolver B

Package: helper-lib
Version: 1.0.0
Depends: libc
Section: libs
Installed-Size: 20480
Description: Shared helper library
"""

SAMPLE_APK_INDEX = """\
P:wpad-basic-mbedtls
V:2025.12.0-r1
T:Basic wpad with mbedtls
S:390000
I:430080
D:libc libubus !wpad-mesh-mbedtls !wpad-mbedtls
p:wpad=2025.12.0-r1

P:wpad-mesh-mbedtls
V:2025.12.0-r1
T:Mesh 802.11s wpad with mbedtls
S:710000
I:778240
D:libc libubus !wpad-basic-mbedtls !wpad-mbedtls
p:wpad=2025.12.0-r1

P:usteer
V:2025.10.0-r1
T:OpenWrt AP steering daemon
S:60000
I:97280
D:libc libubus libblobmsg-json
"""


@pytest.fixture()
def sample_toh_file(tmp_path: Path) -> Path:
    path = tmp_path / "cache" / "toh.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(SAMPLE_TOH_JSON), encoding="utf-8")
    return path
