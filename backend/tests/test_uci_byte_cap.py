from __future__ import annotations

from pathlib import Path

import pytest

from app.schemas.builds import FirmwareBuildCreate, UciGenerateRequest
from app.schemas.enums import BuildEngine, BuildMode, DeviceRole
from app.services.build_orchestrator import ASU_UCI_DEFAULTS_MAX_BYTES, UciDefaultsTooLargeError
from tests.test_build_orchestrator import _make_orchestrator


def _request(**kwargs: object) -> FirmwareBuildCreate:
    payload = {
        "openwrt_version": "25.12.0",
        "target": "x86/64",
        "profile": "generic",
        "role": DeviceRole.ROUTER,
        "builder_mode": BuildMode.ADVANCED,
        "engine": BuildEngine.ASU,
    }
    payload.update(kwargs)
    return FirmwareBuildCreate(**payload)  # type: ignore[arg-type]


def test_custom_and_generated_uci_accept_cap_and_reject_one_byte_over(tmp_path: Path) -> None:
    cap = ASU_UCI_DEFAULTS_MAX_BYTES
    exact_bytes = "é" * (cap // 2)
    assert len(exact_bytes.encode("utf-8")) == cap
    over_bytes = exact_bytes + "x"
    assert len(over_bytes.encode("utf-8")) == cap + 1

    engine, SessionFactory, orch = _make_orchestrator(tmp_path)
    try:
        with SessionFactory() as db:
            accepted = orch.create_build_record(
                db, _request(custom_uci_defaults=exact_bytes)
            )
            assert accepted.uci_defaults_script is not None
            assert len(accepted.uci_defaults_script.encode("utf-8")) == cap

        with SessionFactory() as db, pytest.raises(UciDefaultsTooLargeError, match=str(cap + 1)):
            orch.create_build_record(db, _request(custom_uci_defaults=over_bytes))

        generated_ok = "#!/bin/sh\n" + ("#" * (cap - len("#!/bin/sh\n")))
        generated_over = generated_ok + "x"
        assert len(generated_ok.encode("utf-8")) == cap
        assert len(generated_over.encode("utf-8")) == cap + 1

        def _generate(script: str):
            def _inner(_req: UciGenerateRequest):
                from app.schemas.builds import UciGenerateResponse

                return UciGenerateResponse(
                    script=script,
                    size_bytes=len(script.encode("utf-8")),
                    max_asu_bytes=cap,
                    fits_asu_limit=len(script.encode("utf-8")) <= cap,
                    warnings=[],
                )

            return _inner

        orch.uci_generator.generate = _generate(generated_ok)  # type: ignore[method-assign]
        with SessionFactory() as db:
            queued = orch.create_build_record(db, _request(uci_config=UciGenerateRequest()))
            assert queued.uci_defaults_script is not None
            assert len(queued.uci_defaults_script.encode("utf-8")) == cap

        orch.uci_generator.generate = _generate(generated_over)  # type: ignore[method-assign]
        with SessionFactory() as db, pytest.raises(UciDefaultsTooLargeError, match=str(cap + 1)):
            orch.create_build_record(db, _request(uci_config=UciGenerateRequest()))
    finally:
        engine.dispose()
