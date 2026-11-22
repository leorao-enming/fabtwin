"""Three-level yield and DPPM - Overview section 4.3 / data-dictionary.md
section 8.

Yield is three explicit, non-interchangeable levels (measurement_pass,
wafer_pass, lot_pass), each driven by config. DPPM is computed from the
`defect_count` metric against an explicit opportunity count; it is never
derived from spec-limit failures, and there is no default denominator.

Reads only the observation table. Hidden truth is never needed here, which
keeps this layer honest in the same way analysis.py is.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import pandas as pd
from pydantic import BaseModel, Field, model_validator

from fabtwin.config import SITE_LEVEL_METRICS, Metric

_WAFER_KEYS = ["tool_id", "chamber_id", "lot_id", "wafer_id"]


class SpecLimit(BaseModel):
    lsl: float | None = None
    usl: float | None = None

    @model_validator(mode="after")
    def _at_least_one_ordered(self) -> SpecLimit:
        if self.lsl is None and self.usl is None:
            raise ValueError("a spec limit needs at least one of lsl / usl")
        if self.lsl is not None and self.usl is not None and self.lsl >= self.usl:
            raise ValueError(f"lsl ({self.lsl}) must be below usl ({self.usl})")
        return self

    def passes(self, values: pd.Series) -> pd.Series:
        ok = pd.Series(True, index=values.index)
        if self.lsl is not None:
            ok &= values >= self.lsl
        if self.usl is not None:
            ok &= values <= self.usl
        return ok


class YieldConfig(BaseModel):
    """data-dictionary.md section 8 - every pass rule is config-driven."""

    spec_limits: dict[Metric, SpecLimit]
    required_metrics: list[Metric] = Field(min_length=1)
    required_sites: list[str] = Field(default_factory=list)
    lot_pass_threshold: float = Field(default=1.0, gt=0, le=1.0)

    @model_validator(mode="after")
    def _consistent(self) -> YieldConfig:
        missing = [m for m in self.required_metrics if m not in self.spec_limits]
        if missing:
            raise ValueError(f"required metrics without a spec limit: {missing}")
        if any(m in SITE_LEVEL_METRICS for m in self.required_metrics) and not self.required_sites:
            raise ValueError("a site-level metric is required but required_sites is empty")
        return self


class DPPMConfig(BaseModel):
    """Explicit denominator and defect definition; no implicit defaults."""

    opportunities_per_wafer: int = Field(gt=0)
    defect_definition: str = Field(min_length=1)


@dataclass(frozen=True)
class YieldResult:
    wafer_table: pd.DataFrame
    lot_table: pd.DataFrame
    measurement_pass_rate: float
    n_measurements: int


@dataclass(frozen=True)
class DPPMResult:
    dppm: float
    total_defects: float
    n_wafers: int
    opportunities: int
    defect_definition: str


def wilson_interval(passes: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n <= 0:
        raise ValueError("n must be positive")
    if not 0 <= passes <= n:
        raise ValueError("passes must be within [0, n]")
    p = passes / n
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z**2 / (4 * n**2)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


@dataclass(frozen=True)
class ClusteredInterval:
    """A cluster-aware interval for a proportion, with its ingredients and the naive
    Wilson interval kept alongside for comparison."""

    lo: float
    hi: float
    passes: int
    n: int
    n_clusters: int
    mean_cluster_size: float
    icc: float
    design_effect: float
    n_effective: float
    wilson_lo: float
    wilson_hi: float


def anova_icc(passes: Sequence[int], sizes: Sequence[int]) -> float:
    """One-way ANOVA estimate of the intra-cluster correlation of a binary outcome
    (Fleiss 1981; Donner 1986), clipped to [0, 1].

    `passes[i]` of `sizes[i]` units in cluster i pass. With n0 the ANOVA average cluster
    size, ICC = (MSB - MSW) / (MSB + (n0 - 1) MSW). Degenerate cases return 0: a single
    unit per cluster (no within-cluster variation to compare against), or no variation at
    all (p = 0 or 1). A negative estimate (less between-cluster spread than binomial
    sampling alone gives) is clipped to 0, i.e. no inflation. Fewer than two clusters
    cannot separate the two variance components and returns 1 (fully clustered: the
    conservative choice)."""
    y = [int(v) for v in passes]
    m = [int(v) for v in sizes]
    if len(y) != len(m):
        raise ValueError("passes and sizes must have the same length")
    if any(mi <= 0 for mi in m) or any(not 0 <= yi <= mi for yi, mi in zip(y, m, strict=True)):
        raise ValueError("each cluster needs size > 0 and 0 <= passes <= size")
    k = len(m)
    n = sum(m)
    if k < 2:
        return 1.0
    if n == k:
        return 0.0
    total = sum(y)
    ss_y2 = sum(yi * yi / mi for yi, mi in zip(y, m, strict=True))
    msb = (ss_y2 - total * total / n) / (k - 1)
    msw = (total - ss_y2) / (n - k)
    n0 = (n - sum(mi * mi for mi in m) / n) / (k - 1)
    denom = msb + (n0 - 1) * msw
    if denom <= 0:
        return 0.0
    return min(1.0, max(0.0, (msb - msw) / denom))


def _wilson_real_n(p: float, n: float, z: float) -> tuple[float, float]:
    denom = 1 + z**2 / n
    centre = (p + z**2 / (2 * n)) / denom
    half = z * math.sqrt(max(0.0, p * (1 - p) / n + z**2 / (4 * n**2))) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def cluster_wilson_interval(
    passes: Sequence[int], sizes: Sequence[int], z: float = 1.96
) -> ClusteredInterval:
    """Design-effect-adjusted Wilson interval for a proportion of units grouped in clusters
    (wafers in lots): the Wilson score interval evaluated at the pooled proportion with
    the effective sample size n_eff = n / DEFF, DEFF = 1 + (m_bar - 1) * ICC (Kish 1965;
    Donner & Klar 2000).

    ICC is the clipped one-way ANOVA estimate (`anova_icc`) from the per-cluster pass
    fractions; m_bar is the size-weighted mean cluster size sum(m_i^2) / n, which equals
    the common cluster size when all clusters are equal and gives the right DEFF for
    unequal ones. Consequences that the tests pin down:

    - ICC = 0 (independent units): DEFF = 1 and the interval *is* the Wilson interval.
    - ICC = 1 (all-or-nothing clusters, equal sizes): n_eff = number of clusters, and the
      interval is the Wilson interval on the cluster-level proportion.
    - In between, it keeps the Wilson behaviour near 0 and 1 (never degenerate, never
      outside [0, 1]) while widening by roughly sqrt(DEFF).

    Why this and not a cluster bootstrap over lots as the primary method: it is closed
    form and deterministic (no seed, no resampling noise in frozen tables), it reduces to
    Wilson exactly when there is no clustering, and it stays informative at p = 0 or 1,
    where a percentile bootstrap collapses to a zero-width interval. Its coverage was
    checked by simulation on clustered beta-binomial data (tests/unit/test_yields.py).
    The plain `wilson_interval` remains available and is returned here for comparison."""
    y = [int(v) for v in passes]
    m = [int(v) for v in sizes]
    if not m:
        raise ValueError("at least one cluster is required")
    icc = anova_icc(y, m)
    n = sum(m)
    k_pass = sum(y)
    m_bar = sum(mi * mi for mi in m) / n
    deff = 1.0 + (m_bar - 1.0) * icc
    n_eff = n / deff
    lo, hi = _wilson_real_n(k_pass / n, n_eff, z)
    w_lo, w_hi = wilson_interval(k_pass, n, z)
    return ClusteredInterval(
        lo=lo,
        hi=hi,
        passes=k_pass,
        n=n,
        n_clusters=len(m),
        mean_cluster_size=m_bar,
        icc=icc,
        design_effect=deff,
        n_effective=n_eff,
        wilson_lo=w_lo,
        wilson_hi=w_hi,
    )


def _required_rows(observations: pd.DataFrame, cfg: YieldConfig) -> pd.DataFrame:
    site_level = observations["metric"].isin(SITE_LEVEL_METRICS)
    wanted = observations["metric"].isin(cfg.required_metrics) & (
        ~site_level | observations["site_id"].isin(cfg.required_sites)
    )
    return observations.loc[wanted].copy()


def _check_complete(required: pd.DataFrame, observations: pd.DataFrame, cfg: YieldConfig) -> None:
    per_wafer = sum(
        len(cfg.required_sites) if m in SITE_LEVEL_METRICS else 1 for m in cfg.required_metrics
    )
    n_wafers = observations.drop_duplicates(_WAFER_KEYS).shape[0]
    counts = required.groupby(_WAFER_KEYS).size()
    short = int(((counts != per_wafer).sum()) + (n_wafers - len(counts)))
    if short:
        raise ValueError(
            f"{short} wafer(s) lack the {per_wafer} required measurements; "
            "refusing to score yield on incomplete wafers"
        )


def evaluate_yield(observations: pd.DataFrame, cfg: YieldConfig) -> YieldResult:
    required = _required_rows(observations, cfg)
    _check_complete(required, observations, cfg)

    required["measurement_pass"] = False
    for metric in cfg.required_metrics:
        mask = required["metric"] == metric
        required.loc[mask, "measurement_pass"] = cfg.spec_limits[metric].passes(
            required.loc[mask, "value"]
        )

    wafer = (
        required.groupby(_WAFER_KEYS, sort=True)["measurement_pass"]
        .all()
        .rename("wafer_pass")
        .reset_index()
    )
    lot = (
        wafer.groupby(["tool_id", "chamber_id", "lot_id"], sort=True)["wafer_pass"]
        .agg(n_wafers="size", n_wafers_pass="sum")
        .reset_index()
    )
    lot["n_wafers_pass"] = lot["n_wafers_pass"].astype(int)
    lot["wafer_pass_fraction"] = lot["n_wafers_pass"] / lot["n_wafers"]
    lot["lot_pass"] = lot["wafer_pass_fraction"] >= cfg.lot_pass_threshold

    return YieldResult(
        wafer_table=wafer,
        lot_table=lot,
        measurement_pass_rate=float(required["measurement_pass"].mean()),
        n_measurements=len(required),
    )


def compute_dppm(observations: pd.DataFrame, cfg: DPPMConfig) -> DPPMResult:
    defects = observations.loc[observations["metric"] == "defect_count"]
    n_wafers = defects.drop_duplicates(_WAFER_KEYS).shape[0]
    if n_wafers == 0:
        raise ValueError("no defect_count observations to compute DPPM from")
    if len(defects) != n_wafers:
        raise ValueError("expected exactly one defect_count observation per wafer")
    total = float(defects["value"].sum())
    opportunities = n_wafers * cfg.opportunities_per_wafer
    return DPPMResult(
        dppm=total / opportunities * 1e6,
        total_defects=total,
        n_wafers=n_wafers,
        opportunities=opportunities,
        defect_definition=cfg.defect_definition,
    )
