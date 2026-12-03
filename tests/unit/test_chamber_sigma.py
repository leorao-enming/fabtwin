"""ADR 0004: per-chamber steady-state process sigma multiplier."""

from __future__ import annotations

from datetime import datetime

import numpy as np
import pytest
from pydantic import ValidationError

from fabtwin.config import (
    FaultEvent,
    HierarchyConfig,
    RandomEffectConfig,
    RecipeConfig,
    SimulationConfig,
    ToolChamberConfig,
)
from fabtwin.simulator import SimulationResult, simulate

T0 = datetime(2026, 1, 1)
RECIPE = RecipeConfig(
    recipe_id="R1", rf_power_w=200, pressure_mtorr=50, gas_flow_sccm=50, etch_time_s=60
)
PROCESS_ONLY = RandomEffectConfig(
    lot_sigma_nm=2.0,
    wafer_sigma_nm=1.0,
    site_noise_sigma_nm=0.0,
    cd_bias_lot_sigma_nm=0.8,
    cd_bias_wafer_sigma_nm=0.4,
    cd_bias_noise_sigma_nm=0.0,
)
NOISE_ONLY = RandomEffectConfig(
    lot_sigma_nm=0.0,
    wafer_sigma_nm=0.0,
    site_noise_sigma_nm=2.0,
    cd_bias_lot_sigma_nm=0.0,
    cd_bias_wafer_sigma_nm=0.0,
    cd_bias_noise_sigma_nm=0.5,
)


def sim(mult_a=None, mult_b=None, random_effects=None, faults=()) -> SimulationResult:
    def tc(c, m):
        kw = {} if m is None else {"process_sigma_multiplier": m}
        return ToolChamberConfig(tool_id="T1", chamber_id=c, **kw)

    return simulate(
        SimulationConfig(
            seed=7,
            start_time=T0,
            recipe=RECIPE,
            tool_chambers=[tc("A", mult_a), tc("B", mult_b)],
            hierarchy=HierarchyConfig(lot_size_wafers=5, sites_per_wafer=5, n_lots=20),
            random_effects=random_effects or RandomEffectConfig(),
            faults=list(faults),
        )
    )


def pick(df, chamber, metric):
    return df[(df.chamber_id == chamber) & (df.metric == metric)].value.to_numpy()


def test_default_is_bit_identical_to_explicit_one():
    a, b = sim(), sim(1.0, 1.0)
    assert a.observations.equals(b.observations)
    assert b.hidden_truth["chamber_process_sigma_multipliers"] == {
        ("T1", "A"): 1.0,
        ("T1", "B"): 1.0,
    }


@pytest.mark.parametrize("metric", ["etch_depth", "cd_bias"])
def test_process_deviation_scales_exactly(metric):
    base, scaled = sim(random_effects=PROCESS_ONLY), sim(3.0, random_effects=PROCESS_ONLY)
    a, b = pick(base.observations, "A", metric), pick(scaled.observations, "A", metric)
    # value = const + lot + wafer; scaling lot/wafer by 3 -> b = const + 3 (a - const)
    const = (b - 3.0 * a) / (1.0 - 3.0)
    assert np.allclose(const, const[0], atol=1e-8)
    assert not np.allclose(a, b)
    assert scaled.hidden_truth["chamber_process_sigma_multipliers"][("T1", "A")] == 3.0


def test_site_noise_only_unaffected():
    a, b = sim(random_effects=NOISE_ONLY), sim(4.0, random_effects=NOISE_ONLY)
    assert a.observations.equals(b.observations)


def test_other_chamber_unaffected():
    a, b = sim(), sim(3.0)
    ra, rb = a.observations, b.observations
    assert ra[ra.chamber_id == "B"].equals(rb[rb.chamber_id == "B"])
    assert not np.allclose(pick(ra, "A", "etch_depth"), pick(rb, "A", "etch_depth"))


def test_compounds_with_variance_inflation_fault():
    f = FaultEvent(
        event_id="E",
        fault_type="variance_inflation",
        onset=T0,
        tool_id="T1",
        chamber_id="A",
        metric="etch_depth",
        magnitude=2.0,
    )
    both = sim(3.0, random_effects=PROCESS_ONLY, faults=[f]).observations
    six = sim(6.0, random_effects=PROCESS_ONLY).observations
    assert np.allclose(pick(both, "A", "etch_depth"), pick(six, "A", "etch_depth"), atol=1e-9)


@pytest.mark.parametrize("bad", [0.0, -1.0])
def test_validation_rejects_non_positive(bad):
    with pytest.raises(ValidationError):
        ToolChamberConfig(tool_id="T1", chamber_id="A", process_sigma_multiplier=bad)
