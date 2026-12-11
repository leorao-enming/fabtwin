"""Report builder: generic over case kinds, traceable numbers, honest external chapter."""

from __future__ import annotations

import importlib.util
import json
import re
import shutil
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
_spec = importlib.util.spec_from_file_location("build_report", ROOT / "scripts" / "build_report.py")
assert _spec and _spec.loader
br = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(br)


def _validation() -> dict[str, Any]:
    return {
        "run_id": "v-1",
        "timestamp_utc": "2026-01-01T00:00:00+00:00",
        "git_sha": "abc123",
        "app_version": "0.0.0",
        "checks": [{"name": "k", "mandatory": True, "passed": True}],
    }


def _fake_case(root: Path, name: str, kind: str) -> Path:
    d = root / "cases" / name
    d.mkdir(parents=True)
    (d / "summary.json").write_text(
        json.dumps(
            {
                "case": {"name": name, "kind": kind, "title": f"Case {name}", "question": "q?"},
                "config_hash": "sha256:cfg",
                "summary": {"a": {"rate": 0.123456, "count": 7}, "b": 4.5},
                "manifest": {
                    "git_sha": "deadbeef",
                    "dependency_lock_hash": None,
                    "seeds": {"canonical": 1, "summary": [10, 11]},
                    "run_id": "r",
                    "timestamp_utc": "2026-01-02T00:00:00+00:00",
                    "warnings": [],
                },
            }
        )
    )
    return d


def test_missing_evidence_is_clear_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert br.main(["--root", str(tmp_path)]) == 1
    assert "no evidence found" in capsys.readouterr().err


def test_synthetic_tree_generic_fallback(tmp_path: Path) -> None:
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "validation-summary.json").write_text(json.dumps(_validation()))
    _fake_case(tmp_path, "x", "some_new_kind")
    md = br.build_markdown(tmp_path)
    assert "Generic rendering" in md
    assert "`summary.a.rate`" in md and "0.123456" in md
    assert "synthetic" in md.lower()
    # external chapter: files absent
    assert "External Validation & Methodology Audit" in md
    assert md.count("Not run yet - data not obtained") == 2
    assert "deadbeef" in md and "sha256:cfg" in md
    assert br.main(["--root", str(tmp_path)]) == 0
    assert (tmp_path / "docs/report/report.html").read_text().startswith("<!doctype html>")


def test_external_chapter_when_present(tmp_path: Path) -> None:
    _fake_case(tmp_path, "x", "k")
    (tmp_path / "evidence").mkdir()
    (tmp_path / "evidence" / "lam9600-comparison.json").write_text(json.dumps({"auc": 0.61}))
    md = br.build_markdown(tmp_path)
    assert md.count("Not run yet - data not obtained") == 1
    assert "`evidence/lam9600-comparison.json` `auc`" in md


def test_format_keeps_integer_digits() -> None:
    assert br._f(10.0, 0) == "10"
    assert br._f(100.0, 0) == "100"
    assert br._f(0.1500, 3) == "0.15"
    assert br._f(10.0, 2) == "10"


def test_secom_section_numbers_traceable(tmp_path: Path) -> None:
    src = ROOT / "evidence" / "secom-audit.json"
    if not src.exists():
        pytest.skip("SECOM audit evidence not present")
    _fake_case(tmp_path, "x", "k")
    (tmp_path / "evidence").mkdir()
    shutil.copy(src, tmp_path / "evidence" / "secom-audit.json")
    md = br.build_markdown(tmp_path)
    data = json.loads(src.read_text())
    values = [v for _, v in br._flatten_numeric(data)]
    rows = [
        ln for ln in md.splitlines() if re.match(r"\| (correct|wrong_)\w* \| (logreg|rf) \|", ln)
    ]
    assert len(rows) == sum(len(m) for m in data["variants"].values())
    for ln in rows:
        for num in re.findall(r"-?\d+\.?\d*", ln):
            x = float(num)
            assert any(abs(x - v) <= 5e-4 for v in values), (num, ln)
    assert "Thresholds: accuracy and cost use the cost threshold" in md
    assert "at the separately chosen F1 threshold recall is " in md
    assert "at the cost-chosen threshold recall is " not in md
    assert "The separate all-pass baseline has accuracy" in md
    assert "cost ratio FN:FP = 10:1" in md
    assert "Not run yet" in md  # LAM9600 still absent in tmp tree


def test_deterministic(tmp_path: Path) -> None:
    _fake_case(tmp_path, "x", "k")
    assert br.build_markdown(tmp_path) == br.build_markdown(tmp_path)


def test_real_chamber_drift_numbers_traceable(tmp_path: Path) -> None:
    src = ROOT / "cases" / "chamber-drift"
    dst = tmp_path / "cases" / "chamber-drift"
    shutil.copytree(src, dst)
    md = br.build_markdown(tmp_path)
    data = json.loads((dst / "summary.json").read_text())
    values = [v for _, v in br._flatten_numeric(data)]
    table = [
        ln
        for ln in md.splitlines()
        if re.match(r"\| (I-MR|EWMA|CUSUM) (classical|calibrated) \|", ln)
    ]
    assert len(table) >= 18  # three tables x six rows (main, chance window, canonical may differ)
    for ln in table:
        cells = ln.strip("|").split("|")
        body = "|".join(cells[:-1])  # drop source column
        for tok in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", body):
            dec = len(tok.split(".")[1]) if "." in tok else 0
            tol = 0.5 * 10**-dec + 1e-9
            assert any(abs(v - float(tok)) <= tol for v in values), (tok, ln)
    assert "DEMO ONLY" in md
    assert "../../cases/chamber-drift/figures/canonical_run.png" in md
    assert "Not run yet - data not obtained" in md


@pytest.mark.parametrize(
    "case_dir, kind",
    [
        ("chamber-drift", "detection_comparison"),
        ("tool-chamber-comparison", "chamber_comparison"),
        ("degradation-maintenance-recovery", "degradation_recovery"),
    ],
)
def test_case_tables_numbers_come_from_source_json(
    tmp_path: Path, case_dir: str, kind: str
) -> None:
    dst = tmp_path / "cases" / case_dir
    shutil.copytree(ROOT / "cases" / case_dir, dst)
    md = br.build_markdown(tmp_path)
    data = json.loads((dst / "summary.json").read_text())
    assert data["case"]["kind"] == kind
    assert br.RENDERERS[kind] is not br.render_generic
    assert "Generic rendering" not in md
    values = [v for _, v in br._flatten_numeric(data)]
    src = f"`cases/{case_dir}/summary.json`"
    table = [
        ln
        for ln in md.splitlines()
        if ln.startswith("| ") and (f"{src} `summary" in ln or f"{src} `canonical" in ln)
    ]
    assert len(table) >= 5
    for ln in table:
        body = "|".join(ln.strip("|").split("|")[:-1])  # drop the source column
        for tok in re.findall(r"(?<![\w.])-?\d+(?:\.\d+)?", body):
            dec = len(tok.split(".")[1]) if "." in tok else 0
            tol = 0.5 * 10**-dec + 1e-9
            assert any(abs(v - float(tok)) <= tol for v in values), (tok, ln)
    assert "DEMO ONLY" in md
    for fig in sorted((dst / "figures").glob("*.png")):
        assert f"../../cases/{case_dir}/figures/{fig.name}" in md


def test_limitations_mention_known_caveats() -> None:
    text = " ".join(br.LIMITATIONS)
    # the clustered-wafer caveat now describes the fix (design-effect-adjusted interval)
    assert "too narrow" in text and "lots as clusters" in text and "design-effect" in text
    assert "not reset at maintenance" in text
    assert "fixed PM slot" in text


def test_lam9600_section_numbers_traceable(tmp_path: Path) -> None:
    src = ROOT / "evidence" / "lam9600-comparison.json"
    if not src.exists():
        pytest.skip("LAM9600 evidence not present")
    _fake_case(tmp_path, "x", "k")
    (tmp_path / "evidence").mkdir()
    shutil.copy(src, tmp_path / "evidence" / "lam9600-comparison.json")
    md = br.build_markdown(tmp_path)
    data = json.loads(src.read_text())
    values = [v for _, v in br._flatten_numeric(data)]
    rows = [ln for ln in md.splitlines() if re.match(r"\| (I-MR|EWMA|CUSUM|PCA-T2|PCA-SPE) \|", ln)]
    assert len(rows) == 5 * len(data["experiments"])
    for ln in rows:
        for num in re.findall(r"\d+\.?\d*", ln.split("|", 2)[2]):
            assert any(abs(float(num) - v) <= 5e-3 for v in values), (num, ln)
    assert "never pooled" in md
