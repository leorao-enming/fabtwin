"""Dashboard smoke tests (streamlit AppTest). Overview 4.6: the default run must finish
within 90 s; bad inputs and missing data show messages, not tracebacks."""

from __future__ import annotations

import time
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from fabtwin import app_service as svc

APP = str(Path(__file__).resolve().parents[2] / "app" / "main.py")
TIMEOUT = 120


def _app() -> AppTest:
    return AppTest.from_file(APP, default_timeout=TIMEOUT)


def _interactive(at: AppTest) -> AppTest:
    at.radio(key="view").set_value("Interactive run").run()
    return at


def test_app_loads_with_banner_and_no_exception() -> None:
    at = _app().run()
    assert not at.exception
    assert any("SYNTHETIC" in e.value for e in at.error)


def test_default_interactive_run_completes_within_90s(capsys: pytest.CaptureFixture[str]) -> None:
    at = _interactive(_app().run())
    _check_default_run(at, capsys)


def _check_default_run(at: AppTest, capsys: pytest.CaptureFixture[str]) -> None:
    t0 = time.perf_counter()
    at.button(key="run").click().run()
    wall = time.perf_counter() - t0
    with capsys.disabled():
        print(f"\n[dashboard] default interactive run wall time: {wall:.2f} s")
    assert not at.exception
    assert wall < 90
    assert not [e for e in at.error if "Cannot run" in e.value]
    assert at.dataframe  # KPI table
    assert any("Provenance" in s.value for s in at.subheader)


def test_frozen_view_renders_all_case_kinds() -> None:
    options = svc.list_case_options()
    assert {o.kind for o in options} >= {
        "detection_comparison",
        "chamber_comparison",
        "degradation_recovery",
    }
    at = _app().run()
    assert not at.exception
    # every case expander is present and every case produced at least one table
    assert len(at.expander) >= len(options)
    assert len(at.dataframe) >= len(options)


def test_frozen_tables_unknown_kind_and_malformed_never_raise() -> None:
    generic = svc.frozen_tables("brand_new_kind", {"summary": {"a": {"b": 1}, "c": [1, 2]}})
    assert generic and generic[0][1][0] == {"field": "a.b", "value": "1"}
    # a known kind with an unexpected summary falls back instead of raising
    assert svc.frozen_tables("degradation_recovery", {"summary": {"detection": 3}})
    assert svc.frozen_tables("chamber_comparison", {})


def test_interactive_default_run_per_kind(capsys: pytest.CaptureFixture[str]) -> None:
    walls: dict[str, float] = {}
    for opt in svc.list_case_options():
        at = _interactive(_app().run())
        label = f"{opt.title} ({opt.name})"
        at.selectbox(key="case").set_value(label).run()
        assert not at.exception
        t0 = time.perf_counter()
        at.button(key="run").click().run()
        walls[opt.kind] = time.perf_counter() - t0
        assert not at.exception, opt.kind
        assert not [e for e in at.error if "Cannot run" in e.value or "Unexpected" in e.value]
        assert at.dataframe, opt.kind
        assert any("Provenance" in s.value for s in at.subheader), opt.kind
        assert walls[opt.kind] < 90
    with capsys.disabled():
        for kind, wall in walls.items():
            print(f"\n[dashboard] {kind} default interactive run wall time: {wall:.2f} s")


def test_invalid_phase_i_length_shows_error() -> None:
    at = _interactive(_app().run())
    at.number_input(key="phase_i").set_value(10_000)
    at.button(key="run").click().run()
    assert not at.exception
    assert any("Phase I length" in e.value for e in at.error)


def test_missing_cases_dir_message(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("FABTWIN_CASES_DIR", str(tmp_path / "nope"))
    at = _app().run()
    assert not at.exception
    assert any("make cases" in i.value for i in at.info)


def test_override_validation_in_service() -> None:
    cfg = svc.load_case_config(svc.list_case_options()[0].path)
    with pytest.raises(ValueError):
        svc.build_overridden_config(cfg, phase_i_n_lots=1)
    with pytest.raises(ValueError):
        svc.build_overridden_config(cfg, seed=-1)
    ok = svc.build_overridden_config(cfg, seed=7, limit_type="calibrated")
    assert ok.seeds.canonical == 7
