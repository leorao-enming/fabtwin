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
    run_degradation_recovery,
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


# --------------------------------------------------------------------------- case 2


CASE2 = ROOT / "configs" / "cases" / "case2_chamber_comparison.toml"
CASE3 = ROOT / "configs" / "cases" / "case3_degradation_recovery.toml"


@pytest.fixture(scope="module")
def mini2():
    return run_case("tool-chamber-comparison", seeds=[2000, 2001, 2002])


@pytest.fixture(scope="module")
def mini3():
    return run_case("degradation-maintenance-recovery", seeds=[2000, 2001])


def test_case2_config_follows_design():
    cfg = load_case_config(CASE2)
    assert cfg.case.name == "tool-chamber-comparison"
    assert cfg.case.kind == "chamber_comparison"
    assert cfg.simulation.faults == []  # steady state: no fault events (ADR 0004)
    mult = {tc.chamber_id: tc.process_sigma_multiplier for tc in cfg.simulation.tool_chambers}
    assert mult["CH-A"] == 1.0 and mult["CH-B"] > 1.0
    assert len(cfg.seeds.summary) >= 30 and cfg.seeds.canonical not in cfg.seeds.summary
    assert cfg.analysis["spec"]["lsl"] < cfg.analysis["spec"]["usl"]


def test_case2_mini_run(mini2):
    jsonschema.validate(mini2.manifest, SCHEMA)
    jsonschema.validate(mini2.canonical_manifest, SCHEMA)
    assert "seeds_summary" not in mini2.manifest
    # canonical + 3 summary seeds, two chambers each
    assert len(mini2.rows) == 4 * 2
    for row in mini2.rows:
        assert row["n_measurements"] == 50 * 25 * 5
        assert row["n_wafers"] == 50 * 25
        # site-level overall sigma includes lot-to-lot, so Pp <= Cp and Ppk <= Cpk here
        assert row["ppk"] <= row["cpk"]
        assert row["wafer_yield_ci95_lo"] <= row["wafer_yield"] <= row["wafer_yield_ci95_hi"]
        # lots are clusters: the cluster-aware interval contains the naive Wilson one
        assert row["wafer_yield_design_effect"] >= 1.0
        assert row["wafer_yield_ci95_lo"] <= row["wafer_yield_wilson_ci95_lo"]
        assert row["wafer_yield_ci95_hi"] >= row["wafer_yield_wilson_ci95_hi"]
        assert 0.0 <= row["lot_yield"] <= row["wafer_yield"] <= 1.0
    s = mini2.summary
    assert s["chambers"]["CH-B"]["ppk"]["median"] < s["chambers"]["CH-A"]["ppk"]["median"]
    assert s["comparison"]["sigma_ratio_overall"]["median"] > 1.2
    assert s["comparison"]["comparison_lower_ppk"]["n"] == 3
    assert set(mini2.manifest["kpis"]) == {"CH-A", "CH-B", "comparison"}
    assert set(mini2.canonical.series) == {"CH-A", "CH-B"}


def test_case2_deterministic(mini2):
    again = run_case("tool-chamber-comparison", seeds=[2000, 2001, 2002])
    assert _strip(json.loads(json.dumps(mini2.summary_document()))) == _strip(
        json.loads(json.dumps(again.summary_document()))
    )


def test_site_capability_uses_site_level_sigma():
    import pandas as pd

    from fabtwin.cases import TwoSidedSpec, site_capability

    # two lots, readings +-1 around lot means 99 and 101
    site = pd.DataFrame(
        {
            "lot_id": ["L0"] * 4 + ["L1"] * 4,
            "timestamp": ["t0"] * 4 + ["t1"] * 4,
            "value": [98, 100, 98, 100, 100, 102, 100, 102],
        }
    )
    cap = site_capability(site, TwoSidedSpec(lsl=94, usl=106))
    # within-lot: pooled sd of +-1 deviations with 8 - 2 dof
    assert cap["sigma_within"] == pytest.approx((8 / 6) ** 0.5, rel=1e-6)
    assert cap["cp"] == pytest.approx(12 / (6 * (8 / 6) ** 0.5), rel=1e-5)
    assert cap["sigma_overall"] > cap["sigma_within"]
    assert cap["n_measurements"] == 8 and cap["n_lots"] == 2


# --------------------------------------------------------------------------- case 3


def test_case3_config_follows_design():
    cfg = load_case_config(CASE3)
    assert cfg.case.kind == "degradation_recovery"
    scored = [f for f in cfg.simulation.faults if f.event_id == cfg.analysis["fault_event_id"]]
    assert len(scored) == 1
    fault = scored[0]
    assert fault.fault_type == "monotonic_equipment_degradation"
    assert fault.duration_s is None and fault.recovery_action is not None


def test_case3_counterfactual_matches_real_run_before_maintenance():
    from fabtwin.cases import DegradationRecoveryAnalysis, counterfactual_config
    from fabtwin.simulator import simulate

    cfg = load_case_config(CASE3)
    analysis = DegradationRecoveryAnalysis.model_validate(cfg.analysis)
    recovery = cfg.simulation.faults[0].recovery_action.timestamp.isoformat()
    real = simulate(cfg.simulation_for(2000)).observations
    cf_cfg = counterfactual_config(cfg, analysis, 2000)
    assert all(f.recovery_action is None for f in cf_cfg.faults)
    assert cf_cfg.hierarchy.n_lots == cfg.simulation.hierarchy.n_lots + 60
    cf = simulate(cf_cfg).observations
    real_a = real[(real["chamber_id"] == "CH-A") & (real["timestamp"] < recovery)]
    cf_a = cf[cf["timestamp"] < recovery]
    assert real_a.reset_index(drop=True).equals(cf_a.reset_index(drop=True))
    # after maintenance the counterfactual stays degraded: its etch_depth is higher
    after = real[(real["chamber_id"] == "CH-A") & (real["timestamp"] >= recovery)]
    cf_after = cf[(cf["timestamp"] >= recovery) & cf["lot_id"].isin(after["lot_id"])]
    depth = after[after["metric"] == "etch_depth"]["value"].to_numpy()
    cf_depth = cf_after[cf_after["metric"] == "etch_depth"]["value"].to_numpy()
    assert (cf_depth > depth).all()


def test_case3_mini_run(mini3):
    jsonschema.validate(mini3.manifest, SCHEMA)
    jsonschema.validate(mini3.canonical_manifest, SCHEMA)
    assert len(mini3.rows) == 3 * 6
    for row in mini3.rows:
        assert row["n_phase_i"] == 20 and row["n_phase_ii"] == 70
        if row["detected"]:
            # detections only while the fault is active: onset (30 h) to maintenance (60 h)
            assert 0 <= row["detection_delay_h"] < 30
        else:
            assert row["lead_time_h"] is None
        if row["lead_time_h"] is not None and not row["cf_breach_censored"]:
            assert row["alarm_before_breach"] == (row["lead_time_h"] > 0)
        assert row["breach_before_maintenance"] == (
            row["cf_breach_h_after_onset"] is not None and row["cf_breach_h_after_onset"] < 30
        )
        # the defect_count degradation raises DPPM while degraded
        assert row["degraded_dppm"] > row["baseline_dppm"]
        for w in ("baseline", "degraded", "post_maintenance"):
            assert row[f"{w}_wafer_yield_ci95_lo"] <= row[f"{w}_wafer_yield_wilson_ci95_lo"]
            assert row[f"{w}_wafer_yield_wilson_ci95_hi"] <= row[f"{w}_wafer_yield_ci95_hi"]
    s = mini3.summary
    assert set(s["windows"]) == {"baseline", "degraded", "post_maintenance"}
    assert s["detection"]["EWMA"]["calibrated"]["calibration_check"]["target"] == 0.05
    assert s["counterfactual"]["breach_censored"]["n"] == 2
    kpis = mini3.manifest["kpis"]
    assert {"I-MR/classical", "CUSUM/calibrated", "baseline", "post_maintenance"} <= set(kpis)
    assert mini3.canonical.extra["counterfactual_series"] is not None
    assert len(mini3.canonical.extra["counterfactual_series"]) == 150


def test_case3_deterministic(mini3):
    again = run_case("degradation-maintenance-recovery", seeds=[2000, 2001])
    assert _strip(json.loads(json.dumps(mini3.summary_document()))) == _strip(
        json.loads(json.dumps(again.summary_document()))
    )
    assert mini3.rows == again.rows


def test_case3_rejects_fault_without_maintenance():
    raw = tomllib.loads(CASE3.read_text("utf-8"))
    raw["simulation"]["faults"][0].pop("recovery_action")
    cfg = CaseConfig.model_validate(raw)
    with pytest.raises(ValueError, match="recovery_action"):
        run_degradation_recovery(cfg, [2000], None)
