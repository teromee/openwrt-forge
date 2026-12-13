"""Reviewed OpenWrt profile ids for the offline hardware catalog.

Keys are normalized brand, model, and version. Values are the published
profile ids from the hardware audit. A single id is canonical. Multiple ids
are installation layouts the operator must choose between.
"""

from __future__ import annotations

import re

_SPACE_RE = re.compile(r"\s+")

# (brand, model, version) -> published OpenWrt profile keys
REVIEWED_PROFILE_IDS: dict[tuple[str, str, str], tuple[str, ...]] = {
    ("cudy", "wr3000s", "v1"): ("cudy_wr3000s-v1",),
    ("cudy", "wr3000", "v1"): ("cudy_wr3000-v1",),
    ("cudy", "re3000", "v1"): ("cudy_re3000-v1",),
    ("cudy", "tr3000", "v1"): ("cudy_tr3000-v1",),
    ("gl.inet", "gl-mt3000", "beryl ax"): ("glinet_gl-mt3000",),
    ("gl.inet", "gl-mt6000", "flint 2"): ("glinet_gl-mt6000",),
    ("tp-link", "archer c7", "v5"): ("tplink_archer-c7-v5",),
    ("tp-link", "archer ax23", "v1"): ("tplink_archer-ax23-v1",),
    ("tp-link", "eap225-outdoor", "v1"): ("tplink_eap225-outdoor-v1",),
    ("tp-link", "tl-wr841n", "v13"): ("tplink_tl-wr841n-v13",),
    ("linksys", "e8450", "ubi"): ("linksys_e8450-ubi",),
    ("belkin", "rt3200", "ubi"): ("linksys_e8450-ubi",),
    ("netgear", "wax202", "v1"): ("netgear_wax202",),
    ("netgear", "wax206", "v1"): ("netgear_wax206",),
    ("netgear", "r7800", "v1"): ("netgear_r7800",),
    ("xiaomi", "ax3000t", "v1"): (
        "xiaomi_mi-router-ax3000t",
        "xiaomi_mi-router-ax3000t-ubootmod",
    ),
    ("xiaomi", "ax3600", "v1"): ("xiaomi_ax3600",),
    ("ubiquiti", "unifi 6 lite", "u6-lite"): ("ubnt_unifi-6-lite",),
    ("ubiquiti", "unifi ac pro", "uap-ac-pro"): ("ubnt_unifiac-pro",),
    ("friendlyelec", "nanopi r4s", "4gb"): (
        "friendlyarm_nanopi-r4s",
        "friendlyarm_nanopi-r4s-enterprise",
    ),
    ("raspberry pi", "4 model b", "v1"): ("rpi-4",),
    ("generic", "x86-64", "qemu / pc"): ("generic",),
}


def profile_identity(brand: str, model: str, version: str) -> tuple[str, str, str]:
    def norm(value: str) -> str:
        return _SPACE_RE.sub(" ", value.strip().lower())

    return (norm(brand), norm(model), norm(version))


def reviewed_profile_ids(brand: str, model: str, version: str) -> tuple[str, ...]:
    return REVIEWED_PROFILE_IDS.get(profile_identity(brand, model, version), ())
