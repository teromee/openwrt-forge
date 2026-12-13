from __future__ import annotations

import subprocess
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

_SCRIPT = r"""
import { disabledServicesAfterRoleChange, profileSelectionFromDevice, effectiveAddPackages } from "./frontend/src/utils/builderLogic.ts";

const presets = [
  { id: "router", disabled_services: [] },
  { id: "dumb_ap", disabled_services: ["dnsmasq", "odhcpd", "firewall"] },
];

const inherited = disabledServicesAfterRoleChange(
  "dumb_ap",
  "router",
  ["dnsmasq", "odhcpd", "firewall"],
  presets,
);
if (inherited.length !== 0) {
  throw new Error("router inherited AP disabled services: " + inherited.join(","));
}

const override = disabledServicesAfterRoleChange("dumb_ap", "router", ["dnsmasq"], presets);
if (override.join(",") !== "dnsmasq") {
  throw new Error("explicit override was replaced: " + override.join(","));
}

const archer = profileSelectionFromDevice({
  profile_id: "tplink_archer-c7-v5",
  profile_candidates: ["tplink_archer-c7-v5"],
});
if (archer.profile !== "tplink_archer-c7-v5" || archer.verified !== true || archer.requiresChoice) {
  throw new Error("Archer C7 profile was not selected");
}

const xiaomi = profileSelectionFromDevice({
  profile_id: null,
  profile_candidates: ["xiaomi_mi-router-ax3000t", "xiaomi_mi-router-ax3000t-ubootmod"],
});
if (xiaomi.profile !== "" || !xiaomi.requiresChoice) {
  throw new Error("ambiguous device was given a profile: " + xiaomi.profile);
}

const unknown = profileSelectionFromDevice({ profile_id: null, profile_candidates: [] });
if (unknown.profile !== "" || unknown.verified || unknown.requiresChoice) {
  throw new Error("unverified device was slugified: " + JSON.stringify(unknown));
}

const removed = effectiveAddPackages({
  role: "mesh_node",
  useBatmanAdv: true,
  addPackages: [],
  removePackages: ["-batctl-full", "-kmod-batman-adv"],
});
if (removed.includes("batctl-full") || removed.includes("kmod-batman-adv")) {
  throw new Error("explicit removal was re-added: " + removed.join(","));
}

const kept = effectiveAddPackages({
  role: "mesh_node",
  useBatmanAdv: true,
  addPackages: [],
  removePackages: [],
});
if (!kept.includes("batctl-full") || !kept.includes("kmod-batman-adv")) {
  throw new Error("BATMAN-adv packages were not added");
}

console.log("ok");
"""


def test_frontend_profile_role_and_package_helpers() -> None:
    result = subprocess.run(
        ["node", "--experimental-strip-types", "--input-type=module", "-e", _SCRIPT],
        cwd=REPO,
        check=False,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert "ok" in result.stdout
