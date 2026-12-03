"""Case-study service layer (Gate T4): frozen config -> multi-seed run -> KPIs + manifest.

`run_case(name_or_path)` is the single entry point used by scripts/reproduce_cases.py
(`make cases`) and, later, by the dashboard. It reads a frozen TOML config from
configs/cases/, validates it, runs the canonical seed and the summary seeds, scores each
run and returns a `CaseResult` holding per-seed rows, the multi-seed summary and
manifests that conform to evidence/case-manifest.schema.json (Overview 3.3).

Case kinds plug in through `CASE_KINDS`: each kind has its own analysis model and runner.
Only `detection_comparison` (Case 1, chamber drift) exists so far; cases 2 and 3 add a
kind each without changing `run_case`.

Seed policy (docs/case-studies.md): the canonical seed is a demo artifact; only the
multi-seed summary (>= 30 seeds) is citable. A run with fewer summary seeds (tests, quick
checks) is still produced but carries a warning and no `seeds_summary` block.

Case 1 false-alarm measures, both reported:
- `pre_fault_false_alarms`: alarms on the drifting chamber's chart in Phase II before the
  fault onset (detection.score_detection).
- `sibling_any_alarm` / `sibling_alarm_count`: any alarm, and the number of alarms, on the
  healthy sibling chamber's chart over its whole Phase II window
  (`SPCRunResult.any_out_of_control`). This is chosen over
  `score_detection(..., sibling_control=True)` because it is exactly the family-wise event
  the calibrated limits target (P(>= 1 false alarm over the Phase II window), ADR 0003), so
  the measured sibling rate can be compared with `false_alarm_target` directly.
"""

from __future__ import annotations

import hashlib
import json
import math
import subprocess
import time
import tomllib
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from scipy import stats

from fabtwin import __version__
from fabtwin.analysis import SPCRunResult, extract_lot_series, run_cusum, run_ewma, run_imr
from fabtwin.config import SITE_LEVEL_METRICS, FaultEvent, Metric, SimulationConfig
from fabtwin.detection import score_detection
from fabtwin.simulator import SITE_IDS, simulate
from fabtwin.spc.capability import cp_cpk, pp_ppk, sigma_overall, sigma_within
from fabtwin.yields import (
    DPPMConfig,
    SpecLimit,
    YieldConfig,
    cluster_wilson_interval,
    compute_dppm,
    evaluate_yield,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
CASES_CONFIG_DIR = REPO_ROOT / "configs" / "cases"
LOCK_FILE = REPO_ROOT / "requirements.lock"
MIN_CITABLE_SEEDS = 30

CaseName = Literal[
    "chamber-drift",
    "tool-chamber-comparison",
    "degradation-maintenance-recovery",
    "secom-methodology-audit",
    "lam9600-cross-validation",
]
LimitType = Literal["classical", "calibrated"]
MethodName = Literal["I-MR", "EWMA", "CUSUM"]


# --------------------------------------------------------------------------- config models


class CaseInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: CaseName
    kind: str
    title: str
    question: str


class SeedPlan(BaseModel):
    """Canonical demo seed + a contiguous block of summary seeds."""

    model_config = ConfigDict(extra="forbid")

    canonical: int
    summary_start: int
    summary_count: int = Field(ge=1)

    @property
    def summary(self) -> list[int]:
        return list(range(self.summary_start, self.summary_start + self.summary_count))

    @model_validator(mode="after")
    def _canonical_not_in_summary(self) -> SeedPlan:
        if self.canonical in self.summary:
            raise ValueError("the canonical seed must not be one of the summary seeds")
        return self


class MethodParams(BaseModel):
    model_config = ConfigDict(extra="forbid")

    lam: float | None = Field(default=None, gt=0, le=1)
    l_factor: float | None = Field(default=None, gt=0)
    k_sigma: float | None = Field(default=None, ge=0)
    h_sigma: float | None = Field(default=None, gt=0)


_ALLOWED_PARAMS: dict[str, set[str]] = {
    "I-MR": set(),
    "EWMA": {"lam", "l_factor"},
    "CUSUM": {"k_sigma", "h_sigma"},
}


def _check_method_params(v: dict[str, MethodParams]) -> dict[str, MethodParams]:
    for name, params in v.items():
        given = {k for k, val in params.model_dump().items() if val is not None}
        extra = given - _ALLOWED_PARAMS[name]
        if extra:
            raise ValueError(f"method {name}: unsupported parameters {sorted(extra)}")
    return v


class DetectionAnalysis(BaseModel):
    """Analysis settings of a `detection_comparison` case (Case 1)."""

    model_config = ConfigDict(extra="forbid")

    metric: Metric
    faulted_tool_id: str
    faulted_chamber_id: str
    sibling_chamber_id: str
    phase_i_n_lots: int = Field(ge=2)
    false_alarm_target: float = Field(gt=0, lt=1)
    limit_types: list[LimitType] = Field(min_length=1)
    # detections this soon after onset happen while the fault has barely moved the metric;
    # they are counted as detections (detection.py's window) but reported separately
    chance_window_h: float = Field(default=0.0, ge=0)
    methods: dict[MethodName, MethodParams] = Field(min_length=1)

    @field_validator("methods")
    @classmethod
    def _params_fit_method(cls, v: dict[str, MethodParams]) -> dict[str, MethodParams]:
        return _check_method_params(v)

    @model_validator(mode="after")
    def _distinct_chambers(self) -> DetectionAnalysis:
        if self.faulted_chamber_id == self.sibling_chamber_id:
            raise ValueError("sibling_chamber_id must differ from faulted_chamber_id")
        return self


class CaseConfig(BaseModel):
    """A frozen case config (configs/cases/*.toml). `simulation` is validated as a full
    SimulationConfig with the canonical seed; each run swaps only the seed."""

    model_config = ConfigDict(extra="forbid")

    case: CaseInfo
    seeds: SeedPlan
    simulation: SimulationConfig
    analysis: dict[str, Any]

    @model_validator(mode="before")
    @classmethod
    def _inject_canonical_seed(cls, data: Any) -> Any:
        if isinstance(data, dict) and isinstance(data.get("simulation"), dict):
            sim = dict(data["simulation"])
            if "seed" in sim:
                raise ValueError("simulation.seed is set by [seeds]; do not give it here")
            seeds = data.get("seeds") or {}
            sim["seed"] = seeds.get("canonical") if isinstance(seeds, dict) else None
            data = {**data, "simulation": sim}
        return data

    @model_validator(mode="after")
    def _kind_is_known(self) -> CaseConfig:
        if self.case.kind not in CASE_KINDS:
            raise ValueError(f"unknown case kind {self.case.kind!r}; known: {sorted(CASE_KINDS)}")
        CASE_KINDS[self.case.kind].analysis_model.model_validate(self.analysis)
        return self

    def simulation_for(self, seed: int) -> SimulationConfig:
        return self.simulation.model_copy(update={"seed": seed})

    def canonical_dict(self) -> dict[str, Any]:
        """The validated config as plain JSON-able data, independent of TOML formatting.
        The simulation seed is dropped (it is always [seeds].canonical)."""
        data = self.model_dump(mode="json")
        data["simulation"].pop("seed", None)
        return data


def _sha256(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def canonical_json(data: Any) -> str:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def config_hash(config: CaseConfig) -> str:
    """sha256 of the canonical JSON of the validated config (comments/formatting/key order
    in the TOML file do not change it; any value change does)."""
    return _sha256(canonical_json(config.canonical_dict()).encode("utf-8"))


def seed_list_hash(seeds: list[int]) -> str:
    return _sha256(canonical_json(seeds).encode("utf-8"))


def resolve_config_path(name_or_path: str | Path) -> Path:
    """A path to a TOML file, or a case name / file stem looked up in configs/cases/."""
    candidate = Path(name_or_path)
    if candidate.suffix == ".toml" and candidate.exists():
        return candidate
    for path in sorted(CASES_CONFIG_DIR.glob("*.toml")):
        if path.stem == str(name_or_path):
            return path
        with path.open("rb") as fh:
            if tomllib.load(fh).get("case", {}).get("name") == str(name_or_path):
                return path
    raise FileNotFoundError(f"no case config for {name_or_path!r} in {CASES_CONFIG_DIR}")


def load_case_config(name_or_path: str | Path) -> CaseConfig:
    path = resolve_config_path(name_or_path)
    with path.open("rb") as fh:
        return CaseConfig.model_validate(tomllib.load(fh))


def list_case_configs() -> list[Path]:
    return sorted(CASES_CONFIG_DIR.glob("*.toml"))


# --------------------------------------------------------------------------- provenance


def _git(*args: str) -> str | None:
    try:
        return subprocess.check_output(
            ["git", *args], cwd=REPO_ROOT, text=True, stderr=subprocess.DEVNULL
        ).strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def provenance() -> tuple[dict[str, Any], list[str]]:
    """git SHA, app version and dependency lock hash, plus warnings about gaps."""
    warnings: list[str] = []
    sha = _git("rev-parse", "HEAD")
    if sha is None:
        warnings.append("git SHA unavailable (not a git checkout?)")
        sha = "unknown"
    else:
        # generated case outputs are excluded: `make cases` itself rewrites them
        dirty = _git("status", "--porcelain", "--", ".", ":(exclude)cases")
        if dirty:
            warnings.append("working tree has uncommitted changes outside cases/")
    if LOCK_FILE.exists():
        lock_hash: str | None = _sha256(LOCK_FILE.read_bytes())
    else:
        lock_hash = None
        warnings.append(
            "requirements.lock not found: dependency_lock_hash is null, dependency "
            "versions are not pinned for this run"
        )
    return {"git_sha": sha, "app_version": __version__, "dependency_lock_hash": lock_hash}, warnings


# --------------------------------------------------------------------------- results


@dataclass
class CanonicalRun:
    """Everything needed to draw the canonical-seed figures (and for the dashboard).

    `faulted_series` / `sibling_series` / `charts` are filled by the kinds that run control
    charts (detection_comparison, degradation_recovery); `series` holds per-chamber lot-mean
    series keyed by chamber id, and `extra` any kind-specific data (e.g. the counterfactual
    series of degradation_recovery)."""

    seed: int
    observations: pd.DataFrame
    rows: list[dict[str, Any]]
    faulted_series: pd.DataFrame | None = None
    sibling_series: pd.DataFrame | None = None
    charts: dict[tuple[str, str], tuple[SPCRunResult, SPCRunResult]] = field(default_factory=dict)
    series: dict[str, pd.DataFrame] = field(default_factory=dict)
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass
class CaseResult:
    name: str
    config_path: Path
    config: CaseConfig
    config_hash: str
    rows: list[dict[str, Any]]  # one per seed x method x limit type (canonical included)
    summary: dict[str, Any]  # multi-seed statistics, per method x limit type
    canonical: CanonicalRun | None
    manifest: dict[str, Any]  # multi-seed run
    canonical_manifest: dict[str, Any] | None
    warnings: list[str] = field(default_factory=list)

    def summary_document(self) -> dict[str, Any]:
        """What scripts/reproduce_cases.py writes to cases/<case>/summary.json."""
        return {
            "case": self.config.case.model_dump(mode="json"),
            "config_path": _relative(self.config_path),
            "config_hash": self.config_hash,
            "config": self.config.canonical_dict(),
            "summary": self.summary,
            "canonical": {
                "seed": self.canonical.seed if self.canonical else None,
                "kpis": self.canonical.rows if self.canonical else None,
            },
            "manifest": self.manifest,
            "canonical_manifest": self.canonical_manifest,
        }


def _relative(path: Path) -> str:
    try:
        return path.resolve().relative_to(REPO_ROOT).as_posix()
    except ValueError:
        return path.as_posix()


# --------------------------------------------------------------------------- statistics


def wilson_interval(k: int, n: int, z: float = 1.959963984540054) -> tuple[float, float]:
    """95 % Wilson score interval for a binomial proportion k/n."""
    if n == 0:
        return (math.nan, math.nan)
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return (max(0.0, centre - half), min(1.0, centre + half))


def _r(x: float | None, nd: int = 6) -> float | None:
    if x is None or (isinstance(x, float) and math.isnan(x)):
        return None
    return round(float(x), nd)


def _distribution(values: list[float]) -> dict[str, float | None]:
    if not values:
        keys = ("median", "q25", "q75", "iqr", "p2_5", "p97_5", "min", "max", "mean")
        return dict.fromkeys(keys)
    a = np.asarray(values, dtype=float)
    q = np.percentile(a, [2.5, 25, 50, 75, 97.5])
    return {
        "median": _r(q[2]),
        "q25": _r(q[1]),
        "q75": _r(q[3]),
        "iqr": _r(q[3] - q[1]),
        "p2_5": _r(q[0]),
        "p97_5": _r(q[4]),
        "min": _r(a.min()),
        "max": _r(a.max()),
        "mean": _r(a.mean()),
    }


def _rate(k: int, n: int) -> dict[str, Any]:
    lo, hi = wilson_interval(k, n)
    return {"count": k, "n": n, "rate": _r(k / n if n else math.nan), "ci95": [_r(lo), _r(hi)]}


# --------------------------------------------------------------------------- Case kind: detection


_RUNNERS: dict[str, Callable[..., SPCRunResult]] = {
    "I-MR": run_imr,
    "EWMA": run_ewma,
    "CUSUM": run_cusum,
}


def _the_fault(config: CaseConfig, analysis: DetectionAnalysis) -> FaultEvent:
    faults = [
        f
        for f in config.simulation.faults
        if f.tool_id == analysis.faulted_tool_id and f.chamber_id == analysis.faulted_chamber_id
    ]
    if len(faults) != 1:
        raise ValueError(
            f"detection_comparison expects exactly one fault on {analysis.faulted_tool_id}/"
            f"{analysis.faulted_chamber_id}, found {len(faults)}"
        )
    return faults[0]


def _run_chart(
    observations: pd.DataFrame,
    tool_id: str,
    chamber_id: str,
    metric: Metric,
    phase_i_n_lots: int,
    method: MethodName,
    params: MethodParams,
    limit_type: str,
    false_alarm_target: float,
) -> SPCRunResult:
    kw = {k: v for k, v in params.model_dump().items() if v is not None}
    target = false_alarm_target if limit_type == "calibrated" else None
    return _RUNNERS[method](
        observations,
        tool_id,
        chamber_id,
        metric,
        phase_i_n_lots,
        false_alarm_target=target,
        **kw,
    )


def _chart(
    observations: pd.DataFrame,
    analysis: DetectionAnalysis,
    chamber_id: str,
    method: MethodName,
    limit_type: str,
) -> SPCRunResult:
    return _run_chart(
        observations,
        analysis.faulted_tool_id,
        chamber_id,
        analysis.metric,
        analysis.phase_i_n_lots,
        method,
        analysis.methods[method],
        limit_type,
        analysis.false_alarm_target,
    )


def _multiplier(result: SPCRunResult) -> float | None:
    cal = result.limits.params.get("calibration")
    return float(cal["multiplier"]) if cal else None


def _score_seed(
    config: CaseConfig, analysis: DetectionAnalysis, seed: int, role: str
) -> tuple[list[dict[str, Any]], pd.DataFrame, dict[tuple[str, str], tuple[Any, Any]]]:
    fault = _the_fault(config, analysis)
    observations = simulate(config.simulation_for(seed)).observations
    rows: list[dict[str, Any]] = []
    charts: dict[tuple[str, str], tuple[Any, Any]] = {}
    for method in analysis.methods:
        for limit_type in analysis.limit_types:
            faulted = _chart(
                observations, analysis, analysis.faulted_chamber_id, method, limit_type
            )
            sibling = _chart(
                observations, analysis, analysis.sibling_chamber_id, method, limit_type
            )
            charts[(method, limit_type)] = (faulted, sibling)
            score = score_detection(faulted, fault)
            delay_h = (
                score.detection_delay.total_seconds() / 3600.0
                if score.detection_delay is not None
                else None
            )
            sibling_alarms = sum(p.out_of_control for p in sibling.points)
            rows.append(
                {
                    "role": role,
                    "seed": seed,
                    "method": method,
                    "limit_type": limit_type,
                    "detected": score.event_detected,
                    "detection_delay_h": _r(delay_h),
                    "first_alarm_timestamp": (
                        score.first_alarm_timestamp.isoformat()
                        if score.first_alarm_timestamp
                        else None
                    ),
                    "pre_fault_false_alarms": score.pre_fault_false_alarms,
                    "post_fault_alarms": score.post_fault_alarms,
                    "faulted_alarm_count": sum(p.out_of_control for p in faulted.points),
                    "sibling_any_alarm": sibling.any_out_of_control,
                    "sibling_alarm_count": sibling_alarms,
                    "limit_multiplier": _r(_multiplier(faulted)),
                    "n_phase_i": len(faulted.phase_i),
                    "n_phase_ii": len(faulted.phase_ii),
                }
            )
    return rows, observations, charts


def _summarize_detection(
    rows: list[dict[str, Any]], analysis: DetectionAnalysis
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    out: dict[str, Any] = {}
    for method in analysis.methods:
        out[method] = {}
        for limit_type in analysis.limit_types:
            sel = [r for r in rows if r["method"] == method and r["limit_type"] == limit_type]
            n = len(sel)
            delays = [r["detection_delay_h"] for r in sel if r["detected"]]
            n_det = len(delays)
            pre_fa = sum(r["pre_fault_false_alarms"] > 0 for r in sel)
            sib = sum(bool(r["sibling_any_alarm"]) for r in sel)
            entry = {
                "n_seeds": n,
                "detection": _rate(n_det, n),
                "detection_delay_h": _distribution(delays),
                "detections_within_chance_window": sum(
                    d <= analysis.chance_window_h for d in delays
                ),
                "chance_window_h": analysis.chance_window_h,
                "faulted_pre_fault_false_alarm": _rate(pre_fa, n),
                "faulted_pre_fault_false_alarms_mean": _r(
                    float(np.mean([r["pre_fault_false_alarms"] for r in sel])) if sel else None
                ),
                "sibling_false_alarm": _rate(sib, n),
                "sibling_alarm_count_mean": _r(
                    float(np.mean([r["sibling_alarm_count"] for r in sel])) if sel else None
                ),
                "limit_multiplier": sel[0]["limit_multiplier"] if sel else None,
            }
            if limit_type == "calibrated":
                lo, hi = entry["sibling_false_alarm"]["ci95"]
                inside = (
                    lo is not None and hi is not None and lo <= analysis.false_alarm_target <= hi
                )
                entry["calibration_check"] = {
                    "target": analysis.false_alarm_target,
                    "target_inside_sibling_ci95": inside,
                }
                if not inside:
                    warnings.append(
                        f"{method}/calibrated: sibling false-alarm rate "
                        f"{entry['sibling_false_alarm']['rate']} has a 95 % interval "
                        f"[{lo}, {hi}] that excludes the {analysis.false_alarm_target} target "
                        "(ADR 0003 rollback trigger: review)"
                    )
            out[method][limit_type] = entry
    return out, warnings


def _headline_kpis(summary: dict[str, Any]) -> dict[str, Any]:
    return {
        f"{method}/{limit_type}": {
            "detection_rate": s["detection"]["rate"],
            "detection_delay_median_h": s["detection_delay_h"]["median"],
            "detection_delay_iqr_h": [s["detection_delay_h"]["q25"], s["detection_delay_h"]["q75"]],
            "sibling_false_alarm_rate": s["sibling_false_alarm"]["rate"],
            "faulted_pre_fault_false_alarm_rate": s["faulted_pre_fault_false_alarm"]["rate"],
        }
        for method, by_limit in summary.items()
        for limit_type, s in by_limit.items()
    }


def _canonical_kpis(rows: list[dict[str, Any]]) -> dict[str, Any]:
    return {
        f"{r['method']}/{r['limit_type']}": {
            "detected": r["detected"],
            "detection_delay_h": r["detection_delay_h"],
            "pre_fault_false_alarms": r["pre_fault_false_alarms"],
            "sibling_alarm_count": r["sibling_alarm_count"],
        }
        for r in rows
    }


def run_detection_comparison(
    config: CaseConfig, seeds: list[int], canonical_seed: int | None
) -> tuple[list[dict[str, Any]], dict[str, Any], CanonicalRun | None, list[str]]:
    analysis = DetectionAnalysis.model_validate(config.analysis)
    canonical: CanonicalRun | None = None
    rows: list[dict[str, Any]] = []
    if canonical_seed is not None:
        c_rows, obs, charts = _score_seed(config, analysis, canonical_seed, "canonical")
        canonical = CanonicalRun(
            seed=canonical_seed,
            observations=obs,
            faulted_series=extract_lot_series(
                obs, analysis.faulted_tool_id, analysis.faulted_chamber_id, analysis.metric
            ),
            sibling_series=extract_lot_series(
                obs, analysis.faulted_tool_id, analysis.sibling_chamber_id, analysis.metric
            ),
            charts=charts,
            rows=c_rows,
        )
        rows.extend(c_rows)
    summary_rows: list[dict[str, Any]] = []
    for seed in seeds:
        s_rows, _, _ = _score_seed(config, analysis, seed, "summary")
        summary_rows.extend(s_rows)
    rows.extend(summary_rows)
    summary, warnings = _summarize_detection(summary_rows, analysis)
    return rows, summary, canonical, warnings


# --------------------------------------------------------------------------- shared: spec, yield


class TwoSidedSpec(BaseModel):
    """Two-sided spec limits of a site-level metric. They apply to every individual site
    reading (data-dictionary.md section 8: `measurement_pass` is one reading vs its spec)."""

    model_config = ConfigDict(extra="forbid")

    lsl: float
    usl: float

    @model_validator(mode="after")
    def _ordered(self) -> TwoSidedSpec:
        if self.lsl >= self.usl:
            raise ValueError(f"lsl ({self.lsl}) must be below usl ({self.usl})")
        return self


def _site_level(metric: Metric) -> Metric:
    if metric not in SITE_LEVEL_METRICS:
        raise ValueError(f"metric {metric!r} is not site-level; spec limits here are per site")
    return metric


def _timestamps(series: pd.DataFrame) -> list[datetime]:
    return [ts.to_pydatetime() for ts in pd.to_datetime(series["timestamp"])]


def site_capability(site: pd.DataFrame, spec: TwoSidedSpec) -> dict[str, Any]:
    """Capability at the level the spec limits apply to: individual site readings.

    - Cp/Cpk: within-lot sigma = pooled standard deviation of the site readings around their
      own lot mean (the lot is the rational subgroup; wafer + site variation, no lot-to-lot).
    - Pp/Ppk: overall sample standard deviation of all site readings.

    `lot_mean_cpk` / `lot_mean_ppk` are the same indices computed on the lot-mean series
    (moving-range / overall sigma of lot means) against the same site-level limits. They are
    reported only to show the 2026-11-05 review caveat: averaging 125 readings per lot shrinks
    sigma, so lot-mean indices against per-site limits overstate capability and hide
    within-lot variance differences. They are not a capability statement.
    """
    x = site["value"].to_numpy(dtype=float)
    n = len(x)
    grouped = site.groupby("lot_id", sort=True)["value"]
    k = grouped.ngroups
    if n - k < 1:
        raise ValueError("need more than one reading per lot to estimate a within-lot sigma")
    resid = x - grouped.transform("mean").to_numpy(dtype=float)
    s_within = math.sqrt(float(np.sum(resid**2)) / (n - k))
    s_overall = float(np.std(x, ddof=1))
    mean = float(x.mean())
    cp = cp_cpk(mean, s_within, spec.usl, spec.lsl, n=n)
    pp = pp_ppk(mean, s_overall, spec.usl, spec.lsl, n=n)
    lot_means = site.groupby(["timestamp", "lot_id"], sort=True)["value"].mean().tolist()
    lm_cp = cp_cpk(mean, sigma_within(lot_means), spec.usl, spec.lsl, n=len(lot_means))
    lm_pp = pp_ppk(mean, sigma_overall(lot_means), spec.usl, spec.lsl, n=len(lot_means))
    return {
        "mean": _r(mean),
        "sigma_within": _r(s_within),
        "sigma_overall": _r(s_overall),
        "cp": _r(cp.cp_or_pp),
        "cpk": _r(cp.cpk_or_ppk),
        "pp": _r(pp.cp_or_pp),
        "ppk": _r(pp.cpk_or_ppk),
        "lot_mean_cpk": _r(lm_cp.cpk_or_ppk),
        "lot_mean_ppk": _r(lm_pp.cpk_or_ppk),
        "n_measurements": n,
        "n_lots": k,
    }


def _yield_config(
    metric: Metric, spec: TwoSidedSpec, threshold: float, n_sites: int
) -> YieldConfig:
    return YieldConfig(
        spec_limits={metric: SpecLimit(lsl=spec.lsl, usl=spec.usl)},
        required_metrics=[metric],
        required_sites=list(SITE_IDS[:n_sites]),
        lot_pass_threshold=threshold,
    )


def yield_kpis(chamber_obs: pd.DataFrame, cfg: YieldConfig) -> dict[str, Any]:
    """Wafer and lot yield (data-dictionary.md section 8) with 95 % intervals.

    Wafers of one lot share the lot random effect, so they are clustered: the primary
    wafer-yield interval (`wafer_yield_ci95_lo/hi`) is the design-effect-adjusted Wilson
    interval with lots as clusters (`fabtwin.yields.cluster_wilson_interval`); the naive
    Wilson interval that treats wafers as independent is kept as
    `wafer_yield_wilson_ci95_lo/hi` for comparison, with the ingredients (`wafer_yield_icc`,
    `wafer_yield_design_effect`, `wafer_yield_n_effective`). Lots are the independent
    units, so the lot-yield interval stays a plain Wilson interval. The multi-seed spread
    remains the headline uncertainty."""
    res = evaluate_yield(chamber_obs, cfg)
    n_w = len(res.wafer_table)
    k_w = int(res.wafer_table["wafer_pass"].sum())
    n_l = len(res.lot_table)
    k_l = int(res.lot_table["lot_pass"].sum())
    nan2 = (math.nan, math.nan)
    if n_l:
        ci = cluster_wilson_interval(
            res.lot_table["n_wafers_pass"].astype(int).tolist(),
            res.lot_table["n_wafers"].astype(int).tolist(),
        )
        w_lo, w_hi = ci.lo, ci.hi
        naive_lo, naive_hi = ci.wilson_lo, ci.wilson_hi
        icc, deff, n_eff = ci.icc, ci.design_effect, ci.n_effective
    else:
        (w_lo, w_hi), (naive_lo, naive_hi) = nan2, nan2
        icc = deff = n_eff = math.nan
    l_lo, l_hi = wilson_interval(k_l, n_l)
    return {
        "measurement_pass_rate": _r(res.measurement_pass_rate),
        "n_wafers": n_w,
        "wafers_pass": k_w,
        "wafer_yield": _r(k_w / n_w if n_w else math.nan),
        "wafer_yield_ci95_lo": _r(w_lo),
        "wafer_yield_ci95_hi": _r(w_hi),
        "wafer_yield_wilson_ci95_lo": _r(naive_lo),
        "wafer_yield_wilson_ci95_hi": _r(naive_hi),
        "wafer_yield_icc": _r(icc),
        "wafer_yield_design_effect": _r(deff),
        "wafer_yield_n_effective": _r(n_eff),
        "lots_pass": k_l,
        "lot_yield": _r(k_l / n_l if n_l else math.nan),
        "lot_yield_ci95_lo": _r(l_lo),
        "lot_yield_ci95_hi": _r(l_hi),
    }


def _chamber_obs(observations: pd.DataFrame, tool_id: str, chamber_id: str) -> pd.DataFrame:
    return observations[
        (observations["tool_id"] == tool_id) & (observations["chamber_id"] == chamber_id)
    ]


def _dist_of(rows: list[dict[str, Any]], key: str) -> dict[str, float | None]:
    return _distribution([r[key] for r in rows if r.get(key) is not None])


def _calibration_entry(
    entry: dict[str, Any], target: float, label: str, warnings: list[str]
) -> dict[str, Any]:
    lo, hi = entry["sibling_false_alarm"]["ci95"]
    inside = lo is not None and hi is not None and lo <= target <= hi
    if not inside:
        warnings.append(
            f"{label}/calibrated: sibling false-alarm rate {entry['sibling_false_alarm']['rate']}"
            f" has a 95 % interval [{lo}, {hi}] that excludes the {target} target "
            "(ADR 0003 rollback trigger: review)"
        )
    return {"target": target, "target_inside_sibling_ci95": inside}


# --------------------------------------------------------------------------- Case kind: comparison


CAPABILITY_LEVEL_NOTE = (
    "site readings: the spec limits are per-site limits, so Cp/Cpk (within-lot pooled sigma) "
    "and Pp/Ppk (overall sigma) are computed on individual site readings, not on lot means; "
    "lot_mean_cpk/lot_mean_ppk are shown only to illustrate how lot means against per-site "
    "limits overstate capability"
)


class ChamberComparisonAnalysis(BaseModel):
    """Analysis settings of a `chamber_comparison` case (Case 2): a steady-state, fault-free
    comparison of a reference chamber and a comparison chamber on one tool."""

    model_config = ConfigDict(extra="forbid")

    metric: Metric
    tool_id: str
    reference_chamber_id: str
    comparison_chamber_id: str
    spec: TwoSidedSpec
    lot_pass_threshold: float = Field(gt=0, le=1)
    # |mean difference| at or below which the two chambers count as "matched" on the mean
    mean_match_tolerance: float = Field(gt=0)
    welch_alpha: float = Field(default=0.05, gt=0, lt=1)

    @field_validator("metric")
    @classmethod
    def _metric_is_site_level(cls, v: Metric) -> Metric:
        return _site_level(v)

    @model_validator(mode="after")
    def _distinct_chambers(self) -> ChamberComparisonAnalysis:
        if self.reference_chamber_id == self.comparison_chamber_id:
            raise ValueError("comparison_chamber_id must differ from reference_chamber_id")
        return self


def _comparison_seed(
    config: CaseConfig, analysis: ChamberComparisonAnalysis, seed: int, role: str
) -> tuple[list[dict[str, Any]], pd.DataFrame, dict[str, pd.DataFrame]]:
    if config.simulation.faults:
        raise ValueError("chamber_comparison is a steady-state case: the config has faults")
    observations = simulate(config.simulation_for(seed)).observations
    ycfg = _yield_config(
        analysis.metric,
        analysis.spec,
        analysis.lot_pass_threshold,
        config.simulation.hierarchy.sites_per_wafer,
    )
    multipliers = {
        tc.chamber_id: tc.process_sigma_multiplier
        for tc in config.simulation.tool_chambers
        if tc.tool_id == analysis.tool_id
    }
    per: dict[str, dict[str, Any]] = {}
    series: dict[str, pd.DataFrame] = {}
    for chamber in (analysis.reference_chamber_id, analysis.comparison_chamber_id):
        ch_obs = _chamber_obs(observations, analysis.tool_id, chamber)
        site = ch_obs[ch_obs["metric"] == analysis.metric]
        series[chamber] = extract_lot_series(
            observations, analysis.tool_id, chamber, analysis.metric
        )
        per[chamber] = {**site_capability(site, analysis.spec), **yield_kpis(ch_obs, ycfg)}
    a = per[analysis.reference_chamber_id]
    b = per[analysis.comparison_chamber_id]
    welch = stats.ttest_ind(
        series[analysis.comparison_chamber_id]["value"].to_numpy(dtype=float),
        series[analysis.reference_chamber_id]["value"].to_numpy(dtype=float),
        equal_var=False,
    )
    diff = b["mean"] - a["mean"]
    p_value = float(welch.pvalue)
    pair = {
        "pair_mean_diff": _r(diff),
        "pair_sigma_ratio_overall": _r(b["sigma_overall"] / a["sigma_overall"]),
        "pair_sigma_ratio_within": _r(b["sigma_within"] / a["sigma_within"]),
        "pair_welch_p": _r(p_value),
        "pair_means_within_tolerance": abs(diff) <= analysis.mean_match_tolerance,
        "pair_welch_not_significant": p_value >= analysis.welch_alpha,
    }
    rows = []
    for chamber, chamber_role in (
        (analysis.reference_chamber_id, "reference"),
        (analysis.comparison_chamber_id, "comparison"),
    ):
        rows.append(
            {
                "role": role,
                "seed": seed,
                "chamber_id": chamber,
                "chamber_role": chamber_role,
                "process_sigma_multiplier": multipliers.get(chamber),
                **per[chamber],
                **pair,
            }
        )
    return rows, observations, series


COMPARISON_KPIS = (
    "mean",
    "sigma_within",
    "sigma_overall",
    "cp",
    "cpk",
    "pp",
    "ppk",
    "lot_mean_cpk",
    "lot_mean_ppk",
    "wafer_yield",
    "lot_yield",
)


def _summarize_comparison(
    rows: list[dict[str, Any]], analysis: ChamberComparisonAnalysis
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    ref = sorted((r for r in rows if r["chamber_role"] == "reference"), key=lambda r: r["seed"])
    comp = sorted((r for r in rows if r["chamber_role"] == "comparison"), key=lambda r: r["seed"])
    n = len(ref)
    chambers: dict[str, Any] = {}
    for sel in (ref, comp):
        chamber = sel[0]["chamber_id"]
        chambers[chamber] = {
            "chamber_role": sel[0]["chamber_role"],
            "process_sigma_multiplier": sel[0]["process_sigma_multiplier"],
            **{k: _dist_of(sel, k) for k in COMPARISON_KPIS},
        }

    def paired(key: str) -> list[float]:
        return [b[key] - a[key] for a, b in zip(ref, comp, strict=True)]

    def lower(key: str) -> dict[str, Any]:
        return _rate(sum(b[key] < a[key] for a, b in zip(ref, comp, strict=True)), n)

    comparison: dict[str, Any] = {
        "mean_diff": _dist_of(ref, "pair_mean_diff"),
        "abs_mean_diff": _distribution([abs(r["pair_mean_diff"]) for r in ref]),
        "mean_match_tolerance": analysis.mean_match_tolerance,
        "means_within_tolerance": _rate(sum(r["pair_means_within_tolerance"] for r in ref), n),
        "welch_alpha": analysis.welch_alpha,
        "welch_not_significant": _rate(sum(r["pair_welch_not_significant"] for r in ref), n),
        "sigma_ratio_overall": _dist_of(ref, "pair_sigma_ratio_overall"),
        "sigma_ratio_within": _dist_of(ref, "pair_sigma_ratio_within"),
        **{
            f"{k}_diff": _distribution(paired(k))
            for k in ("cpk", "ppk", "wafer_yield", "lot_yield")
        },
        **{f"comparison_lower_{k}": lower(k) for k in ("cpk", "ppk", "wafer_yield", "lot_yield")},
        "means_matched_and_ppk_lower": _rate(
            sum(
                a["pair_means_within_tolerance"] and b["ppk"] < a["ppk"]
                for a, b in zip(ref, comp, strict=True)
            ),
            n,
        ),
    }
    if comparison["ppk_diff"]["median"] is not None and comparison["ppk_diff"]["median"] >= 0:
        warnings.append(
            "design intent not reproduced: the comparison chamber's median Ppk is not lower "
            "than the reference chamber's"
        )
    rate = comparison["means_within_tolerance"]["rate"]
    if rate is not None and rate < 0.5:
        warnings.append(
            f"means are within the {analysis.mean_match_tolerance} tolerance in only "
            f"{_pct_str(rate)} of seeds: 'similar means' does not hold for most runs"
        )
    summary = {
        "n_seeds": n,
        "metric": analysis.metric,
        "spec": analysis.spec.model_dump(),
        "lot_pass_threshold": analysis.lot_pass_threshold,
        "capability_level": CAPABILITY_LEVEL_NOTE,
        "chambers": chambers,
        "comparison": comparison,
    }
    return summary, warnings


def _pct_str(x: float) -> str:
    return f"{100 * x:.0f} %"


def run_chamber_comparison(
    config: CaseConfig, seeds: list[int], canonical_seed: int | None
) -> tuple[list[dict[str, Any]], dict[str, Any], CanonicalRun | None, list[str]]:
    analysis = ChamberComparisonAnalysis.model_validate(config.analysis)
    rows: list[dict[str, Any]] = []
    canonical: CanonicalRun | None = None
    if canonical_seed is not None:
        c_rows, obs, series = _comparison_seed(config, analysis, canonical_seed, "canonical")
        canonical = CanonicalRun(seed=canonical_seed, observations=obs, rows=c_rows, series=series)
        rows.extend(c_rows)
    summary_rows: list[dict[str, Any]] = []
    for seed in seeds:
        s_rows, _, _ = _comparison_seed(config, analysis, seed, "summary")
        summary_rows.extend(s_rows)
    rows.extend(summary_rows)
    if not summary_rows:  # canonical-only run (interactive dashboard): nothing to summarise
        return rows, {}, canonical, []
    summary, warnings = _summarize_comparison(summary_rows, analysis)
    return rows, summary, canonical, warnings


def _comparison_headline(summary: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for chamber, s in summary["chambers"].items():
        out[chamber] = {
            "process_sigma_multiplier": s["process_sigma_multiplier"],
            "mean_median": s["mean"]["median"],
            "cpk_median": s["cpk"]["median"],
            "ppk_median": s["ppk"]["median"],
            "ppk_iqr": [s["ppk"]["q25"], s["ppk"]["q75"]],
            "wafer_yield_median": s["wafer_yield"]["median"],
            "lot_yield_median": s["lot_yield"]["median"],
        }
    c = summary["comparison"]
    out["comparison"] = {
        "mean_diff_median": c["mean_diff"]["median"],
        "mean_diff_iqr": [c["mean_diff"]["q25"], c["mean_diff"]["q75"]],
        "means_within_tolerance_rate": c["means_within_tolerance"]["rate"],
        "welch_not_significant_rate": c["welch_not_significant"]["rate"],
        "sigma_ratio_overall_median": c["sigma_ratio_overall"]["median"],
        "ppk_diff_median": c["ppk_diff"]["median"],
        "wafer_yield_diff_median": c["wafer_yield_diff"]["median"],
        "comparison_lower_ppk_rate": c["comparison_lower_ppk"]["rate"],
    }
    return out


def _comparison_canonical_kpis(rows: list[dict[str, Any]]) -> dict[str, Any]:
    keys = (
        "mean",
        "cpk",
        "ppk",
        "wafer_yield",
        "wafer_yield_ci95_lo",
        "wafer_yield_ci95_hi",
        "wafer_yield_wilson_ci95_lo",
        "wafer_yield_wilson_ci95_hi",
        "wafer_yield_icc",
        "wafer_yield_design_effect",
        "wafer_yield_n_effective",
        "lot_yield",
        "lot_yield_ci95_lo",
        "lot_yield_ci95_hi",
    )
    out: dict[str, Any] = {r["chamber_id"]: {k: r[k] for k in keys} for r in rows}
    first = rows[0]
    out["comparison"] = {k.removeprefix("pair_"): first[k] for k in first if k.startswith("pair_")}
    return out


# --------------------------------------------------------------------------- Case kind: degradation


WINDOWS = ("baseline", "degraded", "post_maintenance")
WINDOW_KPIS = ("mean", "cpk", "ppk", "wafer_yield", "lot_yield", "dppm")
# per-seed (not summarised over seeds) wafer-yield interval of each window: the
# cluster-aware interval first, the naive Wilson one for comparison
WINDOW_YIELD_CI_KEYS = (
    "wafer_yield_ci95_lo",
    "wafer_yield_ci95_hi",
    "wafer_yield_wilson_ci95_lo",
    "wafer_yield_wilson_ci95_hi",
    "wafer_yield_design_effect",
)


class DegradationRecoveryAnalysis(BaseModel):
    """Analysis settings of a `degradation_recovery` case (Case 3)."""

    model_config = ConfigDict(extra="forbid")

    metric: Metric
    tool_id: str
    faulted_chamber_id: str
    sibling_chamber_id: str
    # the degradation event that is scored; it must carry the recovery_action
    fault_event_id: str
    phase_i_n_lots: int = Field(ge=2)
    false_alarm_target: float = Field(gt=0, lt=1)
    limit_types: list[LimitType] = Field(min_length=1)
    methods: dict[MethodName, MethodParams] = Field(min_length=1)
    spec: TwoSidedSpec
    lot_pass_threshold: float = Field(gt=0, le=1)
    dppm: DPPMConfig
    # the counterfactual (no-maintenance) run continues this many lots past the real run
    counterfactual_extra_lots: int = Field(ge=0)
    # a missed run whose first post-maintenance alarm comes within this many hours is
    # counted separately (ADR 0002 rollback trigger: "alarm lands just after recovery")
    late_alarm_window_h: float = Field(default=3.0, ge=0)

    @field_validator("metric")
    @classmethod
    def _metric_is_site_level(cls, v: Metric) -> Metric:
        return _site_level(v)

    @field_validator("methods")
    @classmethod
    def _params_fit_method(cls, v: dict[str, MethodParams]) -> dict[str, MethodParams]:
        return _check_method_params(v)

    @model_validator(mode="after")
    def _distinct_chambers(self) -> DegradationRecoveryAnalysis:
        if self.faulted_chamber_id == self.sibling_chamber_id:
            raise ValueError("sibling_chamber_id must differ from faulted_chamber_id")
        return self


def _degradation_fault(config: CaseConfig, analysis: DegradationRecoveryAnalysis) -> FaultEvent:
    found = [f for f in config.simulation.faults if f.event_id == analysis.fault_event_id]
    if len(found) != 1:
        raise ValueError(f"fault_event_id {analysis.fault_event_id!r} matches {len(found)} faults")
    fault = found[0]
    problems = []
    if fault.fault_type != "monotonic_equipment_degradation":
        problems.append(f"fault_type is {fault.fault_type!r}")
    if (fault.tool_id, fault.chamber_id) != (analysis.tool_id, analysis.faulted_chamber_id):
        problems.append("scope is not the faulted chamber")
    if fault.metric != analysis.metric:
        problems.append(f"metric is {fault.metric!r}, not {analysis.metric!r}")
    if fault.recovery_action is None:
        problems.append("no recovery_action (the maintenance event)")
    if fault.duration_s is not None:
        problems.append("duration_s must be null (ongoing until maintenance)")
    if problems:
        raise ValueError(f"degradation_recovery fault {fault.event_id}: " + "; ".join(problems))
    return fault


def counterfactual_config(
    config: CaseConfig, analysis: DegradationRecoveryAnalysis, seed: int
) -> SimulationConfig:
    """The same-seed run without maintenance: the faulted chamber only, every fault on it
    without its recovery_action, and `counterfactual_extra_lots` more lots.

    Comparable lot by lot with the real run: each chamber has its own random stream and
    every draw consumes a fixed number of variates (ADR 0002), so dropping the sibling
    chamber, removing the recovery and appending lots leave every draw of the faulted
    chamber unchanged. Up to the maintenance timestamp the two runs are identical (checked
    at run time); after it they differ only by the degradation offset that maintenance
    removed."""
    sim = config.simulation_for(seed)
    scope = (analysis.tool_id, analysis.faulted_chamber_id)
    faults = [
        f.model_copy(update={"recovery_action": None})
        for f in sim.faults
        if (f.tool_id, f.chamber_id) == scope
    ]
    return sim.model_copy(
        update={
            "faults": faults,
            "tool_chambers": [
                tc for tc in sim.tool_chambers if (tc.tool_id, tc.chamber_id) == scope
            ],
            "hierarchy": sim.hierarchy.model_copy(
                update={"n_lots": sim.hierarchy.n_lots + analysis.counterfactual_extra_lots}
            ),
        }
    )


def _first(series: pd.DataFrame, mask: pd.Series) -> datetime | None:
    hit = series.loc[mask, "timestamp"]
    return None if hit.empty else pd.Timestamp(hit.iloc[0]).to_pydatetime()


def _breaches(
    cf_obs: pd.DataFrame, analysis: DegradationRecoveryAnalysis, ycfg: YieldConfig, onset: datetime
) -> tuple[pd.DataFrame, datetime | None, datetime | None]:
    """Counterfactual spec breaches at or after onset: the first lot that fails the lot-pass
    rule (the yield breach, primary) and the first lot whose lot mean is outside the spec
    limits (secondary)."""
    ch_obs = _chamber_obs(cf_obs, analysis.tool_id, analysis.faulted_chamber_id)
    lots = evaluate_yield(ch_obs, ycfg).lot_table[["lot_id", "lot_pass", "wafer_pass_fraction"]]
    series = extract_lot_series(
        cf_obs, analysis.tool_id, analysis.faulted_chamber_id, analysis.metric
    ).merge(lots, on="lot_id", how="left")
    after = pd.Series([ts >= onset for ts in _timestamps(series)], index=series.index)
    yield_breach = _first(series, after & ~series["lot_pass"].astype(bool))
    outside = (series["value"] < analysis.spec.lsl) | (series["value"] > analysis.spec.usl)
    mean_breach = _first(series, after & outside)
    return series, yield_breach, mean_breach


def _h(delta_from: datetime | None, delta_to: datetime | None) -> float | None:
    if delta_from is None or delta_to is None:
        return None
    return (delta_to - delta_from).total_seconds() / 3600.0


def _window_kpis(
    ch_obs: pd.DataFrame,
    analysis: DegradationRecoveryAnalysis,
    ycfg: YieldConfig,
    onset: datetime,
    recovery: datetime,
) -> dict[str, dict[str, Any]]:
    ts = pd.to_datetime(ch_obs["timestamp"])
    masks = {
        "baseline": ts < pd.Timestamp(onset),
        "degraded": (ts >= pd.Timestamp(onset)) & (ts < pd.Timestamp(recovery)),
        "post_maintenance": ts >= pd.Timestamp(recovery),
    }
    out: dict[str, dict[str, Any]] = {}
    for window, mask in masks.items():
        sub = ch_obs.loc[mask]
        site = sub[sub["metric"] == analysis.metric]
        cap = site_capability(site, analysis.spec)
        yk = yield_kpis(sub, ycfg)
        dppm = compute_dppm(sub, analysis.dppm)
        out[window] = {**cap, **yk, "dppm": _r(dppm.dppm)}
    return out


def _degradation_seed(
    config: CaseConfig, analysis: DegradationRecoveryAnalysis, seed: int, role: str
) -> tuple[list[dict[str, Any]], CanonicalRun]:
    fault = _degradation_fault(config, analysis)
    assert fault.recovery_action is not None
    onset, recovery = fault.onset, fault.recovery_action.timestamp
    ycfg = _yield_config(
        analysis.metric,
        analysis.spec,
        analysis.lot_pass_threshold,
        config.simulation.hierarchy.sites_per_wafer,
    )
    observations = simulate(config.simulation_for(seed)).observations
    cf_obs = simulate(counterfactual_config(config, analysis, seed)).observations
    faulted_series = extract_lot_series(
        observations, analysis.tool_id, analysis.faulted_chamber_id, analysis.metric
    )
    sibling_series = extract_lot_series(
        observations, analysis.tool_id, analysis.sibling_chamber_id, analysis.metric
    )
    cf_series, breach, mean_breach = _breaches(cf_obs, analysis, ycfg, onset)
    pre = [ts < recovery for ts in _timestamps(faulted_series)]
    real_pre = faulted_series.loc[pre, "value"].to_numpy()
    if not np.array_equal(real_pre, cf_series["value"].to_numpy()[: len(real_pre)]):
        raise RuntimeError(
            f"seed {seed}: the counterfactual run differs from the real run before maintenance; "
            "same-seed runs are not comparable (random-stream contract broken)"
        )
    windows = _window_kpis(
        _chamber_obs(observations, analysis.tool_id, analysis.faulted_chamber_id),
        analysis,
        ycfg,
        onset,
        recovery,
    )
    seed_cols: dict[str, Any] = {
        "cf_breach_timestamp": breach.isoformat() if breach else None,
        "cf_breach_h_after_onset": _r(_h(onset, breach)),
        "cf_breach_censored": breach is None,
        "cf_mean_breach_h_after_onset": _r(_h(onset, mean_breach)),
        "breach_before_maintenance": breach is not None and breach < recovery,
    }
    for w in WINDOWS:
        for k in (*WINDOW_KPIS, *WINDOW_YIELD_CI_KEYS):
            seed_cols[f"{w}_{k}"] = windows[w][k]

    rows: list[dict[str, Any]] = []
    charts: dict[tuple[str, str], tuple[SPCRunResult, SPCRunResult]] = {}
    for method in analysis.methods:
        for limit_type in analysis.limit_types:
            args = (
                analysis.tool_id,
                analysis.faulted_chamber_id,
                analysis.metric,
                analysis.phase_i_n_lots,
                method,
                analysis.methods[method],
                limit_type,
                analysis.false_alarm_target,
            )
            faulted = _run_chart(observations, *args)
            sibling = _run_chart(
                observations,
                analysis.tool_id,
                analysis.sibling_chamber_id,
                *args[2:],
            )
            charts[(method, limit_type)] = (faulted, sibling)
            score = score_detection(faulted, fault)
            first = score.first_alarm_timestamp
            lead = _h(first, breach)
            post_alarms = [
                ts
                for ts, p in zip(_timestamps(faulted.phase_ii), faulted.points, strict=True)
                if p.out_of_control and ts >= recovery
            ]
            last_post = post_alarms[-1] if post_alarms else None
            rows.append(
                {
                    "role": role,
                    "seed": seed,
                    "method": method,
                    "limit_type": limit_type,
                    "detected": score.event_detected,
                    "detection_delay_h": _r(_h(onset, first)),
                    "first_alarm_timestamp": first.isoformat() if first else None,
                    "lead_time_h": _r(lead),
                    "lead_time_censored": score.event_detected and breach is None,
                    "alarm_before_breach": score.event_detected
                    and (breach is None or (first is not None and first < breach)),
                    "lead_time_to_mean_breach_h": _r(_h(first, mean_breach)),
                    "pre_fault_false_alarms": score.pre_fault_false_alarms,
                    "post_fault_alarms": score.post_fault_alarms,
                    # alarms after maintenance (not credited, ADR 0002): first and last, in
                    # hours after the maintenance timestamp
                    "first_post_maintenance_alarm_h": _r(
                        _h(recovery, post_alarms[0] if post_alarms else None)
                    ),
                    "last_post_maintenance_alarm_h": _r(_h(recovery, last_post)),
                    "sibling_any_alarm": sibling.any_out_of_control,
                    "sibling_alarm_count": sum(p.out_of_control for p in sibling.points),
                    "limit_multiplier": _r(_multiplier(faulted)),
                    "n_phase_i": len(faulted.phase_i),
                    "n_phase_ii": len(faulted.phase_ii),
                    **seed_cols,
                }
            )
    run = CanonicalRun(
        seed=seed,
        observations=observations,
        rows=rows,
        faulted_series=faulted_series,
        sibling_series=sibling_series,
        charts=charts,
        series={
            analysis.faulted_chamber_id: faulted_series,
            analysis.sibling_chamber_id: sibling_series,
        },
        extra={
            "counterfactual_series": cf_series,
            "breach_timestamp": breach,
            "mean_breach_timestamp": mean_breach,
            "windows": windows,
        },
    )
    return rows, run


def _summarize_degradation(
    rows: list[dict[str, Any]], analysis: DegradationRecoveryAnalysis, recovery_h: float
) -> tuple[dict[str, Any], list[str]]:
    warnings: list[str] = []
    per_seed = {r["seed"]: r for r in rows}  # seed-level columns are repeated on every row
    seed_rows = [per_seed[s] for s in sorted(per_seed)]
    n = len(seed_rows)
    censored = sum(r["cf_breach_censored"] for r in seed_rows)
    counterfactual = {
        "definition": (
            "first lot at or after onset, in the same-seed run without the recovery_action, "
            f"whose wafer pass fraction is below the lot-pass threshold "
            f"({analysis.lot_pass_threshold}); secondary: first lot whose lot mean is outside "
            "the spec limits"
        ),
        "breach_h_after_onset": _dist_of(seed_rows, "cf_breach_h_after_onset"),
        "breach_censored": _rate(censored, n),
        "breach_before_maintenance": _rate(
            sum(r["breach_before_maintenance"] for r in seed_rows), n
        ),
        "maintenance_h_after_onset": _r(recovery_h),
        "mean_breach_h_after_onset": _dist_of(seed_rows, "cf_mean_breach_h_after_onset"),
        "mean_breach_censored": _rate(
            sum(r["cf_mean_breach_h_after_onset"] is None for r in seed_rows), n
        ),
    }
    if censored:
        warnings.append(
            f"{censored}/{n} seeds never breach in the counterfactual horizon; their lead times "
            "are censored (lower bounds) and left out of the lead-time distribution"
        )
    detection: dict[str, Any] = {}
    for method in analysis.methods:
        detection[method] = {}
        for lt in analysis.limit_types:
            sel = [r for r in rows if r["method"] == method and r["limit_type"] == lt]
            m = len(sel)
            entry: dict[str, Any] = {
                "n_seeds": m,
                "detection": _rate(sum(r["detected"] for r in sel), m),
                "detection_delay_h": _dist_of(
                    [r for r in sel if r["detected"]], "detection_delay_h"
                ),
                "lead_time_h": _dist_of(
                    [r for r in sel if r["detected"] and not r["lead_time_censored"]], "lead_time_h"
                ),
                "lead_time_censored": sum(r["lead_time_censored"] for r in sel),
                "alarm_before_breach": _rate(sum(r["alarm_before_breach"] for r in sel), m),
                "lead_time_to_mean_breach_h": _dist_of(
                    [r for r in sel if r["detected"]], "lead_time_to_mean_breach_h"
                ),
                "faulted_pre_fault_false_alarm": _rate(
                    sum(r["pre_fault_false_alarms"] > 0 for r in sel), m
                ),
                "post_fault_any_alarm": _rate(sum(r["post_fault_alarms"] > 0 for r in sel), m),
                "post_fault_alarms_mean": _r(
                    float(np.mean([r["post_fault_alarms"] for r in sel])) if sel else None
                ),
                "last_post_maintenance_alarm_h": _dist_of(
                    [r for r in sel if r["post_fault_alarms"]], "last_post_maintenance_alarm_h"
                ),
                # ADR 0002 rollback trigger: a run the window scores as missed although the
                # chart alarmed within `late_alarm_window_h` after maintenance
                "missed_but_alarmed_just_after_maintenance": sum(
                    (not r["detected"])
                    and r["first_post_maintenance_alarm_h"] is not None
                    and r["first_post_maintenance_alarm_h"] <= analysis.late_alarm_window_h
                    for r in sel
                ),
                "late_alarm_window_h": analysis.late_alarm_window_h,
                "sibling_false_alarm": _rate(sum(bool(r["sibling_any_alarm"]) for r in sel), m),
                "limit_multiplier": sel[0]["limit_multiplier"] if sel else None,
            }
            if lt == "calibrated":
                entry["calibration_check"] = _calibration_entry(
                    entry, analysis.false_alarm_target, method, warnings
                )
            detection[method][lt] = entry
    windows = {w: {k: _dist_of(seed_rows, f"{w}_{k}") for k in WINDOW_KPIS} for w in WINDOWS}

    def diff(a: str, b: str, k: str) -> dict[str, float | None]:
        return _distribution(
            [
                r[f"{b}_{k}"] - r[f"{a}_{k}"]
                for r in seed_rows
                if r[f"{a}_{k}"] is not None and r[f"{b}_{k}"] is not None
            ]
        )

    before_after = {
        "post_minus_degraded": {k: diff("degraded", "post_maintenance", k) for k in WINDOW_KPIS},
        "post_minus_baseline": {k: diff("baseline", "post_maintenance", k) for k in WINDOW_KPIS},
        "post_ppk_above_degraded": _rate(
            sum(r["post_maintenance_ppk"] > r["degraded_ppk"] for r in seed_rows), n
        ),
    }
    summary = {
        "n_seeds": n,
        "metric": analysis.metric,
        "spec": analysis.spec.model_dump(),
        "lot_pass_threshold": analysis.lot_pass_threshold,
        "dppm": analysis.dppm.model_dump(),
        "capability_level": CAPABILITY_LEVEL_NOTE,
        "windows_definition": {
            "baseline": "lots before the degradation onset",
            "degraded": "lots from onset up to (not including) the maintenance timestamp",
            "post_maintenance": "lots at or after the maintenance timestamp",
        },
        "counterfactual": counterfactual,
        "detection": detection,
        "windows": windows,
        "before_after": before_after,
    }
    return summary, warnings


def run_degradation_recovery(
    config: CaseConfig, seeds: list[int], canonical_seed: int | None
) -> tuple[list[dict[str, Any]], dict[str, Any], CanonicalRun | None, list[str]]:
    analysis = DegradationRecoveryAnalysis.model_validate(config.analysis)
    fault = _degradation_fault(config, analysis)
    assert fault.recovery_action is not None
    rows: list[dict[str, Any]] = []
    canonical: CanonicalRun | None = None
    if canonical_seed is not None:
        c_rows, canonical = _degradation_seed(config, analysis, canonical_seed, "canonical")
        rows.extend(c_rows)
    summary_rows: list[dict[str, Any]] = []
    for seed in seeds:
        s_rows, _ = _degradation_seed(config, analysis, seed, "summary")
        summary_rows.extend(s_rows)
    rows.extend(summary_rows)
    recovery_h = _h(fault.onset, fault.recovery_action.timestamp)
    summary, warnings = _summarize_degradation(summary_rows, analysis, recovery_h or 0.0)
    return rows, summary, canonical, warnings


def _degradation_headline(summary: dict[str, Any]) -> dict[str, Any]:
    cf = summary["counterfactual"]
    out: dict[str, Any] = {
        "counterfactual_breach_h_after_onset_median": cf["breach_h_after_onset"]["median"],
        "counterfactual_breach_h_after_onset_iqr": [
            cf["breach_h_after_onset"]["q25"],
            cf["breach_h_after_onset"]["q75"],
        ],
        "maintenance_h_after_onset": cf["maintenance_h_after_onset"],
        "breach_before_maintenance_rate": cf["breach_before_maintenance"]["rate"],
    }
    for method, by_lt in summary["detection"].items():
        for lt, s in by_lt.items():
            out[f"{method}/{lt}"] = {
                "detection_rate": s["detection"]["rate"],
                "detection_delay_median_h": s["detection_delay_h"]["median"],
                "lead_time_median_h": s["lead_time_h"]["median"],
                "lead_time_iqr_h": [s["lead_time_h"]["q25"], s["lead_time_h"]["q75"]],
                "alarm_before_breach_rate": s["alarm_before_breach"]["rate"],
                "sibling_false_alarm_rate": s["sibling_false_alarm"]["rate"],
                "post_maintenance_alarms_mean": s["post_fault_alarms_mean"],
            }
    for w, by_k in summary["windows"].items():
        out[w] = {
            f"{k}_median": by_k[k]["median"]
            for k in ("ppk", "cpk", "wafer_yield", "lot_yield", "dppm")
        }
    return out


def _degradation_canonical_kpis(rows: list[dict[str, Any]]) -> dict[str, Any]:
    first = rows[0]
    out: dict[str, Any] = {
        k: first[k]
        for k in first
        if k.startswith(("cf_", "breach_")) or k.split("_")[0] in ("baseline", "degraded", "post")
    }
    for r in rows:
        out[f"{r['method']}/{r['limit_type']}"] = {
            "detected": r["detected"],
            "detection_delay_h": r["detection_delay_h"],
            "lead_time_h": r["lead_time_h"],
            "alarm_before_breach": r["alarm_before_breach"],
            "post_fault_alarms": r["post_fault_alarms"],
            "sibling_alarm_count": r["sibling_alarm_count"],
        }
    return out


@dataclass(frozen=True)
class CaseKind:
    analysis_model: type[BaseModel]
    runner: Callable[
        [CaseConfig, list[int], int | None],
        tuple[list[dict[str, Any]], dict[str, Any], CanonicalRun | None, list[str]],
    ]
    headline: Callable[[dict[str, Any]], dict[str, Any]]
    canonical_kpis: Callable[[list[dict[str, Any]]], dict[str, Any]]


CASE_KINDS: dict[str, CaseKind] = {
    "detection_comparison": CaseKind(
        DetectionAnalysis, run_detection_comparison, _headline_kpis, _canonical_kpis
    ),
    "chamber_comparison": CaseKind(
        ChamberComparisonAnalysis,
        run_chamber_comparison,
        _comparison_headline,
        _comparison_canonical_kpis,
    ),
    "degradation_recovery": CaseKind(
        DegradationRecoveryAnalysis,
        run_degradation_recovery,
        _degradation_headline,
        _degradation_canonical_kpis,
    ),
}


# --------------------------------------------------------------------------- entry point


def _manifest(
    *,
    case_name: str,
    started: datetime,
    prov: dict[str, Any],
    cfg_hash: str,
    random_seed: int | None,
    seeds: dict[str, Any],
    seeds_summary: dict[str, Any] | None,
    wall_time_s: float,
    warnings: list[str],
    kpis: dict[str, Any],
    suffix: str,
) -> dict[str, Any]:
    manifest: dict[str, Any] = {
        "run_id": f"{case_name}-{started.strftime('%Y%m%dT%H%M%SZ')}-{suffix}-"
        f"{uuid.uuid4().hex[:8]}",
        "case_name": case_name,
        "timestamp_utc": started.isoformat(),
        **prov,
        "config_hash": cfg_hash,
        "random_seed": random_seed,
        "seeds": seeds,
        "wall_time_s": round(wall_time_s, 3),
        "warnings": list(warnings),
        "kpis": kpis,
    }
    if seeds_summary is not None:
        manifest["seeds_summary"] = seeds_summary
    return manifest


def run_case(
    name_or_path: str | Path,
    *,
    seeds: list[int] | None = None,
    include_canonical: bool = True,
) -> CaseResult:
    """Run one frozen case: the canonical seed (if `include_canonical`) and the summary
    seeds (`seeds` overrides the config's list - for tests/quick checks only; fewer than 30
    seeds makes the summary non-citable and says so in the warnings)."""
    path = resolve_config_path(name_or_path)
    config = load_case_config(path)
    cfg_hash = config_hash(config)
    summary_seeds = list(seeds) if seeds is not None else config.seeds.summary
    canonical_seed = config.seeds.canonical if include_canonical else None
    kind = CASE_KINDS[config.case.kind]

    started = datetime.now(UTC).replace(microsecond=0)
    t0 = time.perf_counter()
    prov, prov_warnings = provenance()
    warnings = list(prov_warnings)
    if seeds is not None:
        warnings.append("summary seeds overridden by the caller, not taken from the config")
    if len(summary_seeds) < MIN_CITABLE_SEEDS:
        warnings.append(
            f"only {len(summary_seeds)} summary seeds (< {MIN_CITABLE_SEEDS}): the summary is "
            "not citable (docs/case-studies.md seed policy)"
        )
    rows, summary, canonical, run_warnings = kind.runner(config, summary_seeds, canonical_seed)
    warnings.extend(run_warnings)
    wall = time.perf_counter() - t0

    seeds_block = {"canonical": canonical_seed, "summary": summary_seeds}
    seeds_summary = (
        {"n_seeds": len(summary_seeds), "seed_list_hash": seed_list_hash(summary_seeds)}
        if len(summary_seeds) >= MIN_CITABLE_SEEDS
        else None
    )
    manifest = _manifest(
        case_name=config.case.name,
        started=started,
        prov=prov,
        cfg_hash=cfg_hash,
        random_seed=None,
        seeds=seeds_block,
        seeds_summary=seeds_summary,
        wall_time_s=wall,
        warnings=warnings,
        kpis=kind.headline(summary),
        suffix="summary",
    )
    canonical_manifest = None
    if canonical is not None:
        canonical_manifest = _manifest(
            case_name=config.case.name,
            started=started,
            prov=prov,
            cfg_hash=cfg_hash,
            random_seed=canonical.seed,
            seeds={"canonical": canonical.seed, "summary": []},
            seeds_summary=None,
            wall_time_s=wall,
            warnings=[
                *prov_warnings,
                "single canonical seed: a demo artifact, not a citable result",
            ],
            kpis=kind.canonical_kpis(canonical.rows),
            suffix="canonical",
        )
    return CaseResult(
        name=config.case.name,
        config_path=path,
        config=config,
        config_hash=cfg_hash,
        rows=rows,
        summary=summary,
        canonical=canonical,
        manifest=manifest,
        canonical_manifest=canonical_manifest,
        warnings=warnings,
    )


def hours_since(start: datetime, ts: Any) -> float:
    """Hours from `start` to a timestamp (pandas or datetime) - figure/x-axis helper."""
    return (pd.Timestamp(ts).to_pydatetime() - start) / timedelta(hours=1)
