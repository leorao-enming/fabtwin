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
