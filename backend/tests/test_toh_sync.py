from __future__ import annotations

import json
import re
from pathlib import Path

import httpx
import pytest
from sqlalchemy.orm import sessionmaker

from app.db.session import create_db_engine, init_db
from app.schemas.builds import FirmwareBuildCreate
from app.schemas.enums import DeviceRole
from app.services.asu_client import AsuMetadataService, parse_full_target
from app.services.build_orchestrator import BuildOrchestrator
from app.services.toh_sync import TohService
from app.services.uci_generator import UciGeneratorService

AGENT_DIR = Path(__file__).resolve().parents[2] / "agent"


def test_toh_search_cudy_wr3000s_with_flash_revision_warning(sample_toh_file: Path) -> None:
    service = TohService(cache_path=sample_toh_file, toh_url="https://example.invalid/toh.json")
    result = service.search(query="Cudy WR3000S")

    assert result.total_cached == 4
    assert len(result.matches) >= 1
    top = result.matches[0]
    assert top.brand == "Cudy"
    assert top.model == "WR3000S"
    assert top.full_target == "mediatek/filogic"
    assert top.flash_mb == 128.0
    assert top.ram_mb == 256.0
    assert any("F50L1G41LC" in w for w in top.warnings)


def test_toh_search_by_fcc_id_and_resource_filters(sample_toh_file: Path) -> None:
    service = TohService(cache_path=sample_toh_file, toh_url="https://example.invalid/toh.json")

    fcc_res = service.search(fcc_id="TE7C7V5")
    assert len(fcc_res.matches) == 1
    assert fcc_res.matches[0].model == "Archer C7"

    filtered = service.search(min_flash_mb=16, min_ram_mb=128)
    models = {d.model for d in filtered.matches}
    assert "TL-WR841N" not in models
    assert {"WR3000S", "RE3000", "Archer C7"} == models

    legacy = service.search(model="TL-WR841N").matches[0]
    assert any("Low flash" in w for w in legacy.warnings)
    assert any("Low RAM" in w for w in legacy.warnings)


def test_all_22_seed_entries_match_canonical_mappings_and_quick_picks(tmp_path: Path) -> None:
    backend_app = Path(__file__).resolve().parents[1] / "app"
    mappings = json.loads((backend_app / "data" / "profile_mappings.json").read_text(encoding="utf-8"))
    assert len(mappings) == 22

    svc = TohService(cache_path=tmp_path / "toh_seed_cache.json", toh_url="https://example.invalid/toh.json")
    devices = svc.load_cached()
    assert len(devices) == 22

    ambiguous = [d for d in devices if d.profile_status == "ambiguous"]
    verified = [d for d in devices if d.profile_status == "verified"]
    assert {(d.brand, d.model) for d in ambiguous} == {
        ("Xiaomi", "AX3000T"),
        ("FriendlyElec", "NanoPi R4S"),
    }
    assert all(len(d.candidate_profiles) == 2 and d.asu_profile == "" for d in ambiguous)
    assert len(verified) == 20
    assert all(d.asu_profile for d in verified)

    # Every Quick Picks device in SimpleWizard.tsx must agree with ToH canonical mapping
    wizard_src = (
        Path(__file__).resolve().parents[2]
        / "frontend"
        / "src"
        / "components"
        / "SimpleWizard.tsx"
    ).read_text(encoding="utf-8")
    block_match = re.search(r"const QUICK_HARDWARE = \[(.*?)\];", wizard_src, re.DOTALL)
    assert block_match is not None
    picks = re.findall(
        r'label:\s*"([^"]+)".*?target:\s*"([^"]+)".*?profile:\s*"([^"]+)"',
        block_match.group(1),
        re.DOTALL,
    )
    assert len(picks) == 4
    by_profile = {d.asu_profile: d for d in verified}
    for label, target, profile in picks:
        assert profile in by_profile, f"Quick Pick {label} missing from canonical ToH mappings"
        assert by_profile[profile].full_target == target


@pytest.mark.asyncio
async def test_toh_sync_incremental_preserves_canonical_mappings(tmp_path: Path) -> None:
    svc = TohService(cache_path=tmp_path / "toh.json", toh_url="https://toh.mock/toh.json")
    svc.load_cached()

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"ETag": '"rev-2"'},
            json={
                "columns": {
                    "brand": 0,
                    "model": 1,
                    "version": 2,
                    "target": 3,
                    "subtarget": 4,
                    "rammb": 5,
                },
                "entries": [
                    ["TP-Link", "Archer C7", "v5", "ath79", "generic", "128"],
                ],
            },
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        res = await svc.sync_incremental(http_client=client)
    assert res["status"] == "updated"

    c7 = svc.search(brand="TP-Link", model="Archer C7").matches[0]
    assert c7.asu_profile == "tplink_archer-c7-v5"
    assert c7.profile_status == "verified"
    assert c7.ram_mb == 128.0


@pytest.mark.asyncio
async def test_asu_resolve_or_validate_profile_statuses_and_mirror(tmp_path: Path) -> None:
    asu = AsuMetadataService(
        cache_dir=tmp_path / "asu",
        base_url="https://asu.mock.local",
        downloads_url="https://mirror.example.org",
    )
    requested_urls: list[str] = []

    profiles_payload = {
        "target": "mediatek/filogic",
        "arch_packages": "aarch64_cortex-a53",
        "default_packages": ["base-files", "dnsmasq"],
        "profiles": {
            "cudy_wr3000s-v1": {
                "titles": [{"vendor": "Cudy", "model": "WR3000S", "variant": "v1"}],
                "supported_devices": ["cudy,wr3000s-v1"],
                "device_packages": ["kmod-mt7915e"],
            },
            "xiaomi_mi-router-ax3000t": {
                "titles": [{"vendor": "Xiaomi", "model": "Mi Router AX3000T", "variant": ""}],
                "supported_devices": ["xiaomi,mi-router-ax3000t"],
                "device_packages": [],
            },
            "xiaomi_mi-router-ax3000t-ubootmod": {
                "titles": [{"vendor": "Xiaomi", "model": "Mi Router AX3000T", "variant": "OpenWrt U-Boot layout"}],
                "supported_devices": ["xiaomi,mi-router-ax3000t-ubootmod"],
                "device_packages": [],
            },
        },
    }

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        if request.url.path == "/releases/25.12.6/targets/mediatek/filogic/profiles.json":
            return httpx.Response(200, json=profiles_payload)
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        verified = await asu.resolve_or_validate_profile(
            "25.12.6", "mediatek", "filogic", profile="cudy_wr3000s-v1", http_client=client
        )
        assert verified.status == "verified"
        assert verified.profile == "cudy_wr3000s-v1"
        assert "kmod-mt7915e" in verified.default_packages
        assert requested_urls[0].startswith("https://mirror.example.org/releases/25.12.6/")

        ambiguous = await asu.resolve_or_validate_profile(
            "25.12.6",
            "mediatek",
            "filogic",
            brand="Xiaomi",
            model="AX3000T",
            http_client=client,
        )
        assert ambiguous.status == "ambiguous"
        assert {c.id for c in ambiguous.candidates} == {
            "xiaomi_mi-router-ax3000t",
            "xiaomi_mi-router-ax3000t-ubootmod",
        }

        unsupported_prof = await asu.resolve_or_validate_profile(
            "25.12.6", "mediatek", "filogic", profile="tp-link_archer-c7-v5", http_client=client
        )
        assert unsupported_prof.status == "unsupported_in_release"

        unsupported_target = await asu.resolve_or_validate_profile(
            "25.12.6", "missing", "subtarget", profile="generic", http_client=client
        )
        assert unsupported_target.status == "unsupported_in_release"

    def offline_handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(offline_handler)) as offline_client:
        offline = await asu.resolve_or_validate_profile(
            "25.12.6", "ath79", "generic", profile="tplink_archer-c7-v5", http_client=offline_client
        )
        assert offline.status == "offline_unverified"
        assert offline.profile == "tplink_archer-c7-v5"


def test_parse_full_target_and_cached_profile_build_validation(tmp_path: Path) -> None:
    for bad in ("", "/", "x86", "mediatek/", "/filogic", "a/b/c"):
        with pytest.raises(ValueError, match="target/subtarget"):
            parse_full_target(bad)

    asu_cache = tmp_path / "asu"
    prof_file = asu_cache / "profiles" / "25.12.6" / "mediatek_filogic.json"
    prof_file.parent.mkdir(parents=True, exist_ok=True)
    prof_file.write_text(
        json.dumps(
            {
                "default_packages": ["base-files"],
                "profiles": {"cudy_wr3000s-v1": {"device_packages": []}},
            }
        ),
        encoding="utf-8",
    )

    engine = create_db_engine(f"sqlite:///{(tmp_path / 'prof.db').as_posix()}")
    init_db(engine)
    SessionFactory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    orch = BuildOrchestrator(
        builds_dir=tmp_path / "builds",
        asu_base_url="https://asu.mock.local",
        uci_generator=UciGeneratorService(agent_dir=AGENT_DIR),
        asu_metadata=AsuMetadataService(cache_dir=asu_cache, base_url="https://asu.mock.local"),
    )
    try:
        with SessionFactory() as db, pytest.raises(ValueError, match="not published"):
            orch.create_build_record(
                db,
                FirmwareBuildCreate(
                    openwrt_version="25.12.6",
                    target="mediatek/filogic",
                    profile="invalid_profile",
                    role=DeviceRole.ROUTER,
                ),
            )
    finally:
        engine.dispose()

