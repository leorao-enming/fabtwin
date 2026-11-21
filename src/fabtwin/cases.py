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

from fabtwin import __version__
from fabtwin.analysis import SPCRunResult, extract_lot_series, run_cusum, run_ewma, run_imr
from fabtwin.config import FaultEvent, Metric, SimulationConfig
from fabtwin.detection import score_detection
from fabtwin.simulator import simulate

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
        for name, params in v.items():
            given = {k for k, val in params.model_dump().items() if val is not None}
            extra = given - _ALLOWED_PARAMS[name]
            if extra:
                raise ValueError(f"method {name}: unsupported parameters {sorted(extra)}")
        return v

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
    """Everything needed to draw the canonical-seed figures (and for the dashboard)."""

    seed: int
    observations: pd.DataFrame
    faulted_series: pd.DataFrame
    sibling_series: pd.DataFrame
    charts: dict[tuple[str, str], tuple[SPCRunResult, SPCRunResult]]
    rows: list[dict[str, Any]]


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


def _chart(
    observations: pd.DataFrame,
    analysis: DetectionAnalysis,
    chamber_id: str,
    method: MethodName,
    limit_type: str,
) -> SPCRunResult:
    params = {k: v for k, v in analysis.methods[method].model_dump().items() if v is not None}
    target = analysis.false_alarm_target if limit_type == "calibrated" else None
    return _RUNNERS[method](
        observations,
        analysis.faulted_tool_id,
        chamber_id,
        analysis.metric,
        analysis.phase_i_n_lots,
        false_alarm_target=target,
        **params,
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
