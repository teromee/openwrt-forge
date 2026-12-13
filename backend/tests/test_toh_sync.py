from __future__ import annotations

from pathlib import Path

from app.services.toh_sync import TohService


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
