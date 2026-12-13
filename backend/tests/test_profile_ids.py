from __future__ import annotations

import re
from pathlib import Path

from app.services.toh_sync import SEED_FILE, TohService

WIZARD = Path(__file__).resolve().parents[2] / "frontend" / "src" / "components" / "SimpleWizard.tsx"
_QUICK_RE = re.compile(
    r'label:\s*"(?P<label>[^"]+)".*?profile:\s*"(?P<profile>[^"]+)"',
    re.DOTALL,
)


def _quick_picks() -> list[tuple[str, str]]:
    text = WIZARD.read_text(encoding="utf-8")
    block = text.split("const QUICK_HARDWARE", 1)[1].split("];", 1)[0]
    return [(match.group("label"), match.group("profile")) for match in _QUICK_RE.finditer(block)]


def _service(tmp_path: Path) -> TohService:
    return TohService(
        cache_path=tmp_path / "empty-cache" / "toh.json",
        toh_url="https://example.invalid/toh.json",
        seed_path=SEED_FILE,
    )


def test_search_and_quick_picks_agree_for_shared_canonical_devices(tmp_path: Path) -> None:
    picks = _quick_picks()
    assert {profile for _label, profile in picks} >= {
        "cudy_wr3000s-v1",
        "cudy_re3000-v1",
        "tplink_archer-c7-v5",
        "generic",
    }
    service = _service(tmp_path)
    for label, profile in picks:
        matches = service.search(query=label, limit=20).matches
        agreed = [dev for dev in matches if dev.profile_id == profile and dev.profile_verified]
        assert agreed, f"Quick pick {profile!r} ({label}) is not the search profile id"
        assert all(dev.profile_id == profile for dev in agreed)


def test_reviewed_seed_profiles_and_ambiguous_devices_are_not_slugified(tmp_path: Path) -> None:
    devices = _service(tmp_path).load_cached()
    assert len(devices) == 22
    by_model = {(dev.brand, dev.model, dev.version): dev for dev in devices}

    archer = by_model[("TP-Link", "Archer C7", "v5")]
    assert archer.profile_id == "tplink_archer-c7-v5"
    assert archer.profile_id != "tp-link_archer-c7-v5"

    assert by_model[("Belkin", "RT3200", "UBI")].profile_id == "linksys_e8450-ubi"
    assert by_model[("Generic", "x86-64", "QEMU / PC")].profile_id == "generic"
    assert by_model[("Raspberry Pi", "4 Model B", "v1")].profile_id == "rpi-4"
    assert by_model[("Linksys", "E8450", "UBI")].profile_id == "linksys_e8450-ubi"

    xiaomi = by_model[("Xiaomi", "AX3000T", "v1")]
    assert xiaomi.profile_id is None
    assert xiaomi.profile_verified is False
    assert set(xiaomi.profile_candidates) == {
        "xiaomi_mi-router-ax3000t",
        "xiaomi_mi-router-ax3000t-ubootmod",
    }

    nanopi = by_model[("FriendlyElec", "NanoPi R4S", "4GB")]
    assert nanopi.profile_id is None
    assert set(nanopi.profile_candidates) == {
        "friendlyarm_nanopi-r4s",
        "friendlyarm_nanopi-r4s-enterprise",
    }

    for dev in devices:
        assert dev.profile_candidates
        if len(dev.profile_candidates) == 1:
            assert dev.profile_id == dev.profile_candidates[0]
            assert dev.profile_verified is True
        else:
            assert dev.profile_id is None
            assert dev.profile_verified is False


def test_explicit_profile_id_round_trips_and_unknown_cloud_rows_stay_unverified() -> None:
    preserved = TohService.parse_toh_json(
        [
            {
                "brand": "Acme",
                "model": "Widget",
                "version": "v9",
                "target": "ath79",
                "subtarget": "generic",
                "profileid": "acme_widget-v9",
                "profilecandidates": ["acme_widget-v9"],
            }
        ]
    )[0]
    assert preserved.profile_id == "acme_widget-v9"
    assert preserved.profile_verified is True

    again = TohService.parse_toh_json(
        [
            {
                "brand": preserved.brand,
                "model": preserved.model,
                "version": preserved.version,
                "target": preserved.target,
                "subtarget": preserved.subtarget,
                "profileid": preserved.profile_id,
                "profilecandidates": preserved.profile_candidates,
            }
        ]
    )[0]
    assert again.profile_id == "acme_widget-v9"

    unknown = TohService.parse_toh_json(
        [
            {
                "brand": "Acme",
                "model": "Other",
                "version": "v1",
                "target": "ramips",
                "subtarget": "mt7621",
            }
        ]
    )[0]
    assert unknown.profile_id is None
    assert unknown.profile_candidates == []
    assert unknown.profile_verified is False
