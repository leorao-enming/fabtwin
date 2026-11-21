"""Integration tests for run_xbar_r / run_xbar_s: simulator output -> subgroup = lot
(per-wafer means) -> Xbar-R / Xbar-S -> detection scoring."""

import statistics
from datetime import datetime, timedelta

import pandas as pd
import pytest

from fabtwin.analysis import extract_lot_subgroups, run_xbar_r, run_xbar_s
from fabtwin.config import (
    FaultEvent,
    HierarchyConfig,
    RandomEffectConfig,
    RecipeConfig,
    SimulationConfig,
    ToolChamberConfig,
)
from fabtwin.detection import score_detection
from fabtwin.simulator import simulate
from fabtwin.spc.phase import ChartPoint

START = datetime(2026, 1, 1)
N_LOTS, PHASE_I, LOT_WAFERS = 50, 25, 6
ONSET = START + timedelta(minutes=30 * 30)  # lot 30, inside Phase II


def _config(fault: FaultEvent | None) -> SimulationConfig:
    return SimulationConfig(
        seed=11,
        start_time=START,
        recipe=RecipeConfig(
            recipe_id="R1", rf_power_w=200, pressure_mtorr=50, gas_flow_sccm=50, etch_time_s=60
        ),
        tool_chambers=[
            ToolChamberConfig(tool_id="TOOL-01", chamber_id="CH-A", depth_offset_sigma_nm=0.0)
        ],
        hierarchy=HierarchyConfig(
            lot_size_wafers=LOT_WAFERS, sites_per_wafer=5, n_lots=N_LOTS, lot_interval_minutes=30
        ),
        # lot-to-lot variation kept small: Xbar limits are built from within-lot ranges
        random_effects=RandomEffectConfig(
            lot_sigma_nm=0.05, wafer_sigma_nm=1.0, site_noise_sigma_nm=0.5
        ),
        faults=[fault] if fault else [],
    )


def _fault(fault_type: str, magnitude: float) -> FaultEvent:
    return FaultEvent(
        event_id="F1",
        fault_type=fault_type,  # type: ignore[arg-type]
        onset=ONSET,
        tool_id="TOOL-01",
        chamber_id="CH-A",
        metric="etch_depth",
        magnitude=magnitude,
    )


def _ts(result):
    return list(pd.to_datetime(result.phase_ii["timestamp"]))


@pytest.fixture(scope="module")
def healthy_obs():
    return simulate(_config(None)).observations


@pytest.fixture(scope="module")
def variance_obs():
    return simulate(_config(_fault("variance_inflation", 6.0))).observations


@pytest.fixture(scope="module")
def shift_obs():
    return simulate(_config(_fault("step_mean_shift", 15.0))).observations


def test_subgroups_are_per_wafer_means_one_per_lot(healthy_obs):
    lots, groups = extract_lot_subgroups(healthy_obs, "TOOL-01", "CH-A", "etch_depth")
    assert len(lots) == len(groups) == N_LOTS
    assert all(len(g) == LOT_WAFERS for g in groups)
    assert list(lots["timestamp"]) == sorted(lots["timestamp"])
    first = healthy_obs[
        (healthy_obs["lot_id"] == lots["lot_id"][0])
        & (healthy_obs["metric"] == "etch_depth")
        & (healthy_obs["chamber_id"] == "CH-A")
    ]
    assert sorted(groups[0]) == pytest.approx(sorted(first.groupby("wafer_id")["value"].mean()))


@pytest.mark.parametrize(
    ("runner", "method", "disp_key"),
    [(run_xbar_r, "Xbar-R", "r"), (run_xbar_s, "Xbar-S", "s")],
)
def test_shapes_and_alignment(healthy_obs, runner, method, disp_key):
    result = runner(healthy_obs, "TOOL-01", "CH-A", "etch_depth", PHASE_I)
    assert result.method == method == result.limits.method
    assert (result.tool_id, result.chamber_id, result.metrics) == (
        "TOOL-01",
        "CH-A",
        ("etch_depth",),
    )
    assert len(result.phase_i) == PHASE_I
    assert len(result.phase_ii) == len(result.points) == N_LOTS - PHASE_I
    assert {"lot_id", "timestamp"} <= set(result.phase_ii.columns)
    assert all(isinstance(p, ChartPoint) for p in result.points)
    assert [p.index for p in result.points] == list(range(len(result.points)))
    assert min(_ts(result)) > max(pd.to_datetime(result.phase_i["timestamp"]))
    params = result.limits.params
    assert params["n"] == LOT_WAFERS
    assert {"center_line", "ucl", "lcl"} <= set(params["xbar"])
    assert {"center_line", "ucl", "lcl"} <= set(params[disp_key])
    assert params["xbar"]["ucl"] == result.limits.ucl
    # healthy process: the chart should be mostly quiet
    assert sum(p.out_of_control for p in result.points) <= 3


@pytest.mark.parametrize(("runner", "disp_key"), [(run_xbar_r, "r"), (run_xbar_s, "s")])
def test_variance_inflation_flagged_by_dispersion_chart(variance_obs, runner, disp_key):
    result = runner(variance_obs, "TOOL-01", "CH-A", "etch_depth", PHASE_I)
    ucl = result.limits.params[disp_key]["ucl"]
    _, groups = extract_lot_subgroups(variance_obs, "TOOL-01", "CH-A", "etch_depth")

    def disp(g):
        return max(g) - min(g) if disp_key == "r" else statistics.stdev(g)

    post = [
        (ts, disp(g)) for ts, g in zip(_ts(result), groups[PHASE_I:], strict=True) if ts >= ONSET
    ]
    assert sum(v > ucl for _, v in post) >= len(post) // 2
    pre = [p for p, ts in zip(result.points, _ts(result), strict=True) if ts < ONSET]
    assert sum(p.out_of_control for p in pre) <= 1
    score = score_detection(result, _fault("variance_inflation", 6.0))
    assert score.event_detected
    assert score.pre_fault_false_alarms <= 1


@pytest.mark.parametrize("runner", [run_xbar_r, run_xbar_s])
def test_step_mean_shift_flagged_by_xbar_part(shift_obs, runner):
    result = runner(shift_obs, "TOOL-01", "CH-A", "etch_depth", PHASE_I)
    ucl, lcl = result.limits.ucl, result.limits.lcl
    for p, ts in zip(result.points, _ts(result), strict=True):
        if ts >= ONSET:
            assert p.value > ucl or p.value < lcl  # the Xbar value itself is out
            assert p.out_of_control
    score = score_detection(result, _fault("step_mean_shift", 15.0))
    assert score.event_detected
    assert score.detection_delay == timedelta(0)
    assert score.pre_fault_false_alarms == 0


def test_phase_i_too_long_raises(healthy_obs):
    with pytest.raises(ValueError, match="no Phase II"):
        run_xbar_r(healthy_obs, "TOOL-01", "CH-A", "etch_depth", N_LOTS)


def test_xbar_r_rejects_lot_size_outside_nist_table():
    cfg = _config(None)
    cfg = cfg.model_copy(
        update={"hierarchy": cfg.hierarchy.model_copy(update={"lot_size_wafers": 12})}
    )
    obs = simulate(cfg).observations
    with pytest.raises(ValueError, match="2..10"):
        run_xbar_r(obs, "TOOL-01", "CH-A", "etch_depth", PHASE_I)
    assert run_xbar_s(obs, "TOOL-01", "CH-A", "etch_depth", PHASE_I).limits.params["n"] == 12
