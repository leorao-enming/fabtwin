"""Wires the T1 simulator's observation table into the T2 SPC/capability
layer - the first place simulator output and SPC methods actually meet.
Everything in spc/ has so far only been exercised against static NIST data
or synthetic lists built by hand in tests; this module is what proves the
two layers actually fit together.

Spec limits (usl/lsl) are passed in as explicit analysis-time arguments
here, not read from SimulationConfig: SimulationConfig only describes how
the process behaves (data-dictionary.md sections 1-6), not what counts as
acceptable. Case-level spec limits become a configs/ concern at Gate T4;
until then, callers supply them directly.

The Phase I/II window is a prefix/suffix split of the per-lot series in
timestamp order - callers choose phase_i_n_lots to mark where the
"known-healthy history" ends, per Overview section 4.2's requirement that
Phase I never include data a case is trying to detect a fault in.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

import numpy as np
import pandas as pd

from fabtwin.config import Metric
from fabtwin.spc.calibration import Calibration, pca_multiplier, univariate_multiplier
from fabtwin.spc.capability import CapabilityResult, cp_cpk, sigma_within
from fabtwin.spc.cusum import apply_phase_ii as cusum_apply_phase_ii
from fabtwin.spc.cusum import fit_phase_i as cusum_fit_phase_i
from fabtwin.spc.ewma import apply_phase_ii as ewma_apply_phase_ii
from fabtwin.spc.ewma import fit_phase_i as ewma_fit_phase_i
from fabtwin.spc.imr import apply_phase_ii as imr_apply_phase_ii
from fabtwin.spc.imr import fit_phase_i as imr_fit_phase_i
from fabtwin.spc.pca_monitor import apply_phase_ii as pca_apply_phase_ii
from fabtwin.spc.pca_monitor import fit_phase_i as pca_fit_phase_i
from fabtwin.spc.phase import ChartPoint, FrozenLimits
from fabtwin.spc.xbar_r import apply_phase_ii as xbar_r_apply_phase_ii
from fabtwin.spc.xbar_r import fit_phase_i as xbar_r_fit_phase_i
from fabtwin.spc.xbar_s import apply_phase_ii as xbar_s_apply_phase_ii
from fabtwin.spc.xbar_s import fit_phase_i as xbar_s_fit_phase_i


def extract_lot_series(
    observations: pd.DataFrame, tool_id: str, chamber_id: str, metric: Metric
) -> pd.DataFrame:
    """One row per lot: lot_id, timestamp, mean `metric` value across that
    lot's site/wafer readings, for one (tool_id, chamber_id), in
    timestamp order.

    A per-lot mean is the v1 monitoring granularity - matching how the
    simulator advances time lot-by-lot (simulator.py) rather than treating
    every individual site reading as its own time point.
    """
    subset = observations[
        (observations["tool_id"] == tool_id)
        & (observations["chamber_id"] == chamber_id)
        & (observations["metric"] == metric)
    ]
    if subset.empty:
        raise ValueError(
            f"no observations for tool_id={tool_id!r} chamber_id={chamber_id!r} metric={metric!r}"
        )
    return (
        subset.groupby(["lot_id", "timestamp"], as_index=False)["value"]
        .mean()
        .sort_values("timestamp")
        .reset_index(drop=True)
    )


def split_phase_i_ii(
    series: pd.DataFrame, phase_i_n_lots: int
) -> tuple[pd.DataFrame, pd.DataFrame]:
    if phase_i_n_lots < 2:
        raise ValueError("Phase I window needs at least 2 lots to estimate a moving-range sigma")
    if phase_i_n_lots >= len(series):
        raise ValueError(
            f"phase_i_n_lots={phase_i_n_lots} leaves no Phase II data "
            f"(series has {len(series)} lots total)"
        )
    return series.iloc[:phase_i_n_lots].reset_index(drop=True), series.iloc[
        phase_i_n_lots:
    ].reset_index(drop=True)


@dataclass
class SPCRunResult:
    """Phase I fit + Phase II scoring, bundled with the exact data each
    phase was computed from - so a result is always traceable back to
    which lots were "healthy history" vs "monitored", not just a bare
    pass/fail.
    """

    method: str
    limits: FrozenLimits
    phase_i: pd.DataFrame
    phase_ii: pd.DataFrame
    points: list[ChartPoint]
    # what the chart was computed on; detection.score_detection checks a fault against it
    tool_id: str
    chamber_id: str
    metrics: tuple[Metric, ...]

    @property
    def any_out_of_control(self) -> bool:
        return any(p.out_of_control for p in self.points)

    @property
    def first_alarm_index(self) -> int | None:
        """Index into `points` (i.e. into phase_ii) of the first alarm, or
        None. This is scaffolding, not the T3 detection-scoring API -
        Overview section 4.3's event_detected/detection_delay/
        pre_fault_false_alarms/missed_event fields (which need the
        simulator's hidden-truth fault ground truth, not just this
        observation-only result) still belong to Gate T3.
        """
        for p in self.points:
            if p.out_of_control:
                return p.index
        return None


def run_imr(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
    false_alarm_target: float | None = None,
) -> SPCRunResult:
    """`false_alarm_target`: if given, the 3-sigma multiplier is replaced by one calibrated
    so that P(at least one false alarm over this Phase II window) = target, accounting for
    the Phase I length (spc/calibration.py). None keeps the classical 3-sigma limits."""
    series = extract_lot_series(observations, tool_id, chamber_id, metric)
    phase_i, phase_ii = split_phase_i_ii(series, phase_i_n_lots)
    cal = _calibrate("I-MR", len(phase_i), len(phase_ii), false_alarm_target)
    limits = imr_fit_phase_i(phase_i["value"].tolist(), k=cal.multiplier if cal else 3.0)
    limits = _with_calibration(limits, cal)
    points = imr_apply_phase_ii(phase_ii["value"].tolist(), limits)
    return SPCRunResult("I-MR", limits, phase_i, phase_ii, points, tool_id, chamber_id, (metric,))


def run_ewma(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
    lam: float = 0.3,
    l_factor: float = 3.0,
    false_alarm_target: float | None = None,
) -> SPCRunResult:
    """`false_alarm_target` replaces `l_factor` with a calibrated L (see run_imr)."""
    series = extract_lot_series(observations, tool_id, chamber_id, metric)
    phase_i, phase_ii = split_phase_i_ii(series, phase_i_n_lots)
    phase_i_values = phase_i["value"].tolist()
    target = sum(phase_i_values) / len(phase_i_values)
    sigma = sigma_within(phase_i_values)  # moving-range sigma estimator, shared with capability.py
    cal = _calibrate("EWMA", len(phase_i), len(phase_ii), false_alarm_target, lam=lam)
    if cal:
        l_factor = cal.multiplier
    limits = ewma_fit_phase_i(target=target, sigma=sigma, lam=lam, l_factor=l_factor)
    limits = _with_calibration(limits, cal)
    points = ewma_apply_phase_ii(phase_ii["value"].tolist(), limits)
    return SPCRunResult("EWMA", limits, phase_i, phase_ii, points, tool_id, chamber_id, (metric,))


def run_cusum(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
    k_sigma: float = 0.5,
    h_sigma: float = 5.0,
    false_alarm_target: float | None = None,
) -> SPCRunResult:
    """k and h are given in multiples of the Phase I moving-range sigma
    (the usual CUSUM convention) and frozen as absolute values in the
    result's limits.params. Each ChartPoint.value is the dominant one-sided
    statistic: +S_hi when it is the larger, otherwise -S_lo.
    """
    series = extract_lot_series(observations, tool_id, chamber_id, metric)
    phase_i, phase_ii = split_phase_i_ii(series, phase_i_n_lots)
    phase_i_values = phase_i["value"].tolist()
    target = sum(phase_i_values) / len(phase_i_values)
    sigma = sigma_within(phase_i_values)
    cal = _calibrate("CUSUM", len(phase_i), len(phase_ii), false_alarm_target, k_sigma=k_sigma)
    if cal:
        h_sigma = cal.multiplier
    limits = _with_calibration(
        cusum_fit_phase_i(target=target, k=k_sigma * sigma, h=h_sigma * sigma), cal
    )
    points = [
        ChartPoint(
            index=p.index,
            value=p.s_hi if p.s_hi >= p.s_lo else -p.s_lo,
            out_of_control=p.out_of_control,
        )
        for p in cusum_apply_phase_ii(phase_ii["value"].tolist(), limits)
    ]
    return SPCRunResult("CUSUM", limits, phase_i, phase_ii, points, tool_id, chamber_id, (metric,))


def run_pca_monitor(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metrics: list[Metric],
    phase_i_n_lots: int,
    alpha: float = 0.01,
    variance_threshold: float = 0.9,
    n_components: int | None = None,
    statistic: Literal["T2", "SPE", "either"] = "either",
    false_alarm_target: float | None = None,
) -> SPCRunResult:
    """Multivariate PCA / Hotelling T^2 / SPE over per-lot means of `metrics`.

    `statistic` picks what counts as an alarm, and names the method the way data
    dictionary section 7 does: "T2" -> method "PCA-T2" (ChartPoint.value = T^2/limit),
    "SPE" -> "PCA-SPE" (SPE/limit), "either" -> "PCA-T2-SPE" (the larger ratio; alarm
    if either exceeds its own limit). The frozen limit is 1.0 in every case.
    Do not include perfectly collinear metrics (etch_rate is a deterministic
    function of etch_depth): a degenerate Phase I covariance leaves no
    meaningful residual subspace.
    """
    if len(metrics) < 2:
        raise ValueError("PCA monitoring needs at least 2 metrics")
    if statistic not in ("T2", "SPE", "either"):
        raise ValueError(f"statistic must be 'T2', 'SPE' or 'either', got {statistic!r}")
    # false_alarm_target: the limit ratios are divided by a common factor c from a
    # parametric bootstrap (spc/calibration.pca_multiplier), so the frozen limit stays 1.0.
    series = [extract_lot_series(observations, tool_id, chamber_id, m) for m in metrics]
    base = series[0]
    for other in series[1:]:
        if not base["lot_id"].equals(other["lot_id"]):
            raise ValueError("metrics are not observed on the same lots")
    matrix = np.column_stack([s_["value"].to_numpy() for s_ in series])
    phase_i, phase_ii = split_phase_i_ii(base, phase_i_n_lots)
    model = pca_fit_phase_i(
        matrix[:phase_i_n_lots],
        alpha=alpha,
        variance_threshold=variance_threshold,
        n_components=n_components,
    )
    scores = pca_apply_phase_ii(matrix[phase_i_n_lots:], model)
    cal = None
    if false_alarm_target is not None:
        cal = pca_multiplier(
            matrix[:phase_i_n_lots],
            len(matrix) - phase_i_n_lots,
            false_alarm_target,
            statistic=statistic,
            alpha=alpha,
            variance_threshold=variance_threshold,
            n_components=n_components,
        )
    c = cal.multiplier if cal else 1.0
    t2_ratio, spe_ratio = scores.t2 / model.t2_limit / c, scores.spe / model.spe_limit / c
    if statistic == "T2":
        method, ratio = "PCA-T2", t2_ratio
    elif statistic == "SPE":
        method, ratio = "PCA-SPE", spe_ratio
    else:
        method, ratio = "PCA-T2-SPE", np.maximum(t2_ratio, spe_ratio)
    alarm = ratio > 1.0
    points = [
        ChartPoint(index=i, value=float(r), out_of_control=bool(a))
        for i, (r, a) in enumerate(zip(ratio, alarm, strict=True))
    ]
    limits = FrozenLimits(
        center_line=0.0,
        ucl=1.0,
        lcl=0.0,
        method=method,
        params={
            **model.params,
            "metrics": list(metrics),
            "statistic": statistic,
            **({"calibration": cal.as_params()} if cal else {}),
        },
    )
    return SPCRunResult(
        method, limits, phase_i, phase_ii, points, tool_id, chamber_id, tuple(metrics)
    )


def extract_lot_subgroups(
    observations: pd.DataFrame, tool_id: str, chamber_id: str, metric: Metric
) -> tuple[pd.DataFrame, list[list[float]]]:
    """Subgroups for Xbar charts: one subgroup per lot, whose observations are the
    per-wafer means of `metric` (site readings averaged within each wafer), so the
    subgroup size is the lot's wafer count. Returns (lot table with lot_id and
    timestamp in timestamp order, subgroup value lists aligned 1:1 with its rows)."""
    subset = observations[
        (observations["tool_id"] == tool_id)
        & (observations["chamber_id"] == chamber_id)
        & (observations["metric"] == metric)
    ]
    if subset.empty:
        raise ValueError(
            f"no observations for tool_id={tool_id!r} chamber_id={chamber_id!r} metric={metric!r}"
        )
    per_wafer = subset.groupby(["lot_id", "timestamp", "wafer_id"], as_index=False)["value"].mean()
    lots = (
        per_wafer[["lot_id", "timestamp"]]
        .drop_duplicates()
        .sort_values("timestamp")
        .reset_index(drop=True)
    )
    by_lot = {
        lot: g.sort_values("wafer_id")["value"].tolist() for lot, g in per_wafer.groupby("lot_id")
    }
    return lots, [by_lot[lot] for lot in lots["lot_id"]]


def _run_xbar(
    kind: Literal["R", "S"],
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
) -> SPCRunResult:
    lots, subgroups = extract_lot_subgroups(observations, tool_id, chamber_id, metric)
    phase_i, phase_ii = split_phase_i_ii(lots, phase_i_n_lots)
    fit_groups, apply_groups = subgroups[:phase_i_n_lots], subgroups[phase_i_n_lots:]
    if kind == "R":
        r_limits = xbar_r_fit_phase_i(fit_groups)
        xbar_pts, disp_pts = xbar_r_apply_phase_ii(apply_groups, r_limits)
        xbar_lim, disp_lim, n = r_limits.xbar_limits, r_limits.r_limits, r_limits.n
    else:
        s_limits = xbar_s_fit_phase_i(fit_groups)
        xbar_pts, disp_pts = xbar_s_apply_phase_ii(apply_groups, s_limits)
        xbar_lim, disp_lim, n = s_limits.xbar_limits, s_limits.s_limits, s_limits.n
    method = f"Xbar-{kind}"
    limits = FrozenLimits(
        center_line=xbar_lim.center_line,
        ucl=xbar_lim.ucl,
        lcl=xbar_lim.lcl,
        method=method,
        params={
            "n": n,
            "xbar": {
                "center_line": xbar_lim.center_line,
                "ucl": xbar_lim.ucl,
                "lcl": xbar_lim.lcl,
                **xbar_lim.params,
            },
            kind.lower(): {
                "center_line": disp_lim.center_line,
                "ucl": disp_lim.ucl,
                "lcl": disp_lim.lcl,
                **disp_lim.params,
            },
        },
    )
    points = [
        ChartPoint(
            index=x.index, value=x.value, out_of_control=x.out_of_control or d.out_of_control
        )
        for x, d in zip(xbar_pts, disp_pts, strict=True)
    ]
    return SPCRunResult(method, limits, phase_i, phase_ii, points, tool_id, chamber_id, (metric,))


def run_xbar_r(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
) -> SPCRunResult:
    """Xbar-R chart, subgroup = one lot.

    The subgroup observations are the per-wafer means of `metric` (for site-level metrics
    the sites of each wafer are averaged first), so the subgroup size is the lot's
    wafer count (`lot_size_wafers`, 2..10 for the NIST A2/D3/D4 table). Phase I is the
    first `phase_i_n_lots` lots; the rest are Phase II.

    One ChartPoint per Phase II lot (value = the lot's Xbar); out_of_control if either the
    Xbar point or the R point is outside its limits. `limits` carries the Xbar limits as
    center_line/ucl/lcl, and both limit sets (with their constants) under
    `limits.params["xbar"]` and `limits.params["r"]` for audit.
    No `false_alarm_target`: calibrating a joint two-chart rule is not a simple multiplier.
    """
    return _run_xbar("R", observations, tool_id, chamber_id, metric, phase_i_n_lots)


def run_xbar_s(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
) -> SPCRunResult:
    """Xbar-S chart, subgroup = one lot; same subgroup definition, Phase I/II split and
    alarm rule as `run_xbar_r` (per-wafer means as subgroup observations; alarm if the
    Xbar or the S point is outside its limits; both limit sets under `limits.params`
    keys "xbar" and "s"). Works for any lot size >= 2 (c4-derived constants).
    """
    return _run_xbar("S", observations, tool_id, chamber_id, metric, phase_i_n_lots)


def _calibrate(
    method: Literal["I-MR", "EWMA", "CUSUM"],
    n_phase_i: int,
    horizon: int,
    target: float | None,
    **kw: float,
) -> Calibration | None:
    if target is None:
        return None
    return univariate_multiplier(method, n_phase_i, horizon, target, **kw)  # type: ignore[arg-type]


def _with_calibration(limits: FrozenLimits, cal: Calibration | None) -> FrozenLimits:
    if cal is None:
        return limits
    return FrozenLimits(
        center_line=limits.center_line,
        ucl=limits.ucl,
        lcl=limits.lcl,
        method=limits.method,
        params={**limits.params, "calibration": cal.as_params()},
    )


def run_capability(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
    usl: float,
    lsl: float,
) -> CapabilityResult:
    """Capability is computed from the Phase I (known-healthy) window only
    - scoring capability on data that may include a fault would silently
    reintroduce the same mistake Phase I/II separation exists to prevent.
    """
    series = extract_lot_series(observations, tool_id, chamber_id, metric)
    phase_i, _ = split_phase_i_ii(series, phase_i_n_lots)
    values = phase_i["value"].tolist()
    mean = sum(values) / len(values)
    sigma = sigma_within(values)
    return cp_cpk(mean=mean, sigma_within=sigma, usl=usl, lsl=lsl, n=len(values))
