"""Case service layer (fabtwin.cases): frozen config -> runs -> KPIs + manifest."""

import json
import tomllib
from pathlib import Path

import jsonschema
import pytest

from fabtwin.cases import (
    CaseConfig,
    config_hash,
    list_case_configs,
    load_case_config,
    run_case,
    wilson_interval,
)

ROOT = Path(__file__).resolve().parent.parent.parent
SCHEMA = json.loads((ROOT / "evidence" / "case-manifest.schema.json").read_text("utf-8"))
CASE1 = ROOT / "configs" / "cases" / "case1_chamber_drift.toml"
VOLATILE = ("run_id", "timestamp_utc", "wall_time_s")

ROW_KEYS = {
    "role",
    "seed",
    "method",
    "limit_type",
    "detected",
    "detection_delay_h",
    "first_alarm_timestamp",
    "pre_fault_false_alarms",
    "post_fault_alarms",
    "faulted_alarm_count",
    "sibling_any_alarm",
    "sibling_alarm_count",
    "limit_multiplier",
    "n_phase_i",
    "n_phase_ii",
}


@pytest.fixture(scope="module")
def mini():
    return run_case("chamber-drift", seeds=[2000, 2001])


def _strip(doc):
    for key in ("manifest", "canonical_manifest"):
        if doc.get(key):
            for v in VOLATILE:
                doc[key].pop(v)
    return doc


def test_case1_config_loads_and_follows_seed_policy():
    cfg = load_case_config(CASE1)
    assert cfg.case.name == "chamber-drift"
    assert len(cfg.seeds.summary) >= 30
    assert cfg.seeds.canonical not in cfg.seeds.summary
    assert [f.fault_type for f in cfg.simulation.faults] == ["linear_drift"]
    assert set(cfg.analysis["methods"]) == {"I-MR", "EWMA", "CUSUM"}
    assert cfg.analysis["limit_types"] == ["classical", "calibrated"]
    assert CASE1 in list_case_configs()
    # the same config is found by case name and by file stem
    assert load_case_config("case1_chamber_drift") == cfg


def test_config_hash_is_stable_and_sensitive():
    cfg = load_case_config(CASE1)
    h = config_hash(cfg)
    assert h.startswith("sha256:") and len(h) == len("sha256:") + 64
    assert config_hash(load_case_config(CASE1)) == h
    raw = tomllib.loads(CASE1.read_text("utf-8"))
    # key order / formatting does not matter, values do
    reordered = {k: raw[k] for k in reversed(list(raw))}
    assert config_hash(CaseConfig.model_validate(reordered)) == h
    raw["simulation"]["faults"][0]["magnitude"] = 0.6
    assert config_hash(CaseConfig.model_validate(raw)) != h


def test_config_rejects_bad_input():
    raw = tomllib.loads(CASE1.read_text("utf-8"))
    bad = json.loads(json.dumps(raw, default=str))
    bad["analysis"]["methods"]["I-MR"] = {"lam": 0.2}
    with pytest.raises(ValueError, match="unsupported parameters"):
        CaseConfig.model_validate(bad)
    bad = json.loads(json.dumps(raw, default=str))
    bad["seeds"]["canonical"] = bad["seeds"]["summary_start"]
    with pytest.raises(ValueError, match="canonical seed"):
        CaseConfig.model_validate(bad)
    bad = json.loads(json.dumps(raw, default=str))
    bad["case"]["kind"] = "nope"
    with pytest.raises(ValueError, match="unknown case kind"):
        CaseConfig.model_validate(bad)


def test_mini_run_manifests_are_schema_valid(mini):
    jsonschema.validate(mini.manifest, SCHEMA)
    jsonschema.validate(mini.canonical_manifest, SCHEMA)
    assert mini.manifest["random_seed"] is None
    assert mini.manifest["seeds"] == {"canonical": 42, "summary": [2000, 2001]}
    # fewer than 30 seeds: not citable, so no seeds_summary block, and a warning says so
    assert "seeds_summary" not in mini.manifest
    assert any("not citable" in w for w in mini.manifest["warnings"])
    assert mini.canonical_manifest["random_seed"] == 42
    assert mini.manifest["config_hash"] == config_hash(load_case_config(CASE1))


def test_mini_run_kpis(mini):
    # canonical + 2 summary seeds, 3 methods x 2 limit types each
    assert len(mini.rows) == 3 * 6
    for row in mini.rows:
        assert set(row) == ROW_KEYS
        assert row["detected"] == (row["detection_delay_h"] is not None)
        assert (row["limit_multiplier"] is not None) == (row["limit_type"] == "calibrated")
        assert row["n_phase_i"] == 20 and row["n_phase_ii"] == 40
    for method in ("I-MR", "EWMA", "CUSUM"):
        for lt in ("classical", "calibrated"):
            s = mini.summary[method][lt]
            assert s["n_seeds"] == 2
            assert set(s["detection_delay_h"]) >= {"median", "q25", "q75", "p2_5", "p97_5"}
            assert 0 <= s["sibling_false_alarm"]["rate"] <= 1
            assert set(mini.manifest["kpis"][f"{method}/{lt}"]) >= {
                "detection_rate",
                "detection_delay_median_h",
                "sibling_false_alarm_rate",
            }
    assert "calibration_check" in mini.summary["EWMA"]["calibrated"]
    assert mini.canonical is not None
    assert len(mini.canonical.faulted_series) == 60


def test_run_is_deterministic(mini):
    again = run_case("chamber-drift", seeds=[2000, 2001])
    first = _strip(json.loads(json.dumps(mini.summary_document())))
    second = _strip(json.loads(json.dumps(again.summary_document())))
    assert first == second
    assert mini.rows == again.rows


def test_wilson_interval():
    lo, hi = wilson_interval(0, 30)
    assert lo == 0.0 and 0.10 < hi < 0.12
    lo, hi = wilson_interval(15, 30)
    assert lo < 0.5 < hi and abs((0.5 - lo) - (hi - 0.5)) < 1e-12
