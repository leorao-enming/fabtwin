"""Thin service helpers for the Streamlit dashboard (app/main.py).

Only orchestration lives here: list the frozen case configs, apply user overrides to a
validated `CaseConfig`, run the canonical seed through the case kind's own runner and
bundle the result with provenance. All simulation and SPC maths stays in
simulator/analysis/detection/cases; nothing is recomputed here.

Overrides are validated up front and reported as `ValueError` so the UI can show a message
instead of a traceback.
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pandas as pd

from fabtwin.cases import (
    CASE_KINDS,
    REPO_ROOT,
    CaseConfig,
    CaseResult,
    config_hash,
    list_case_configs,
    load_case_config,
    provenance,
)

CASES_OUTPUT_DIR = REPO_ROOT / "cases"


def cases_output_dir() -> Path:
    """Where frozen case outputs live; FABTWIN_CASES_DIR overrides (tests, other checkouts)."""
    override = os.environ.get("FABTWIN_CASES_DIR")
    return Path(override) if override else CASES_OUTPUT_DIR


@dataclass(frozen=True)
class CaseOption:
    name: str
    title: str
    kind: str
    path: Path


@dataclass
class InteractiveRun:
    """Canonical-seed-only run with overrides applied (a demo artifact, not citable)."""

    config: CaseConfig
    config_hash: str
    result: CaseResult
    manifest: dict[str, Any]
    warnings: list[str] = field(default_factory=list)
    overrides: dict[str, Any] = field(default_factory=dict)


def list_case_options() -> list[CaseOption]:
    """Every valid configs/cases/*.toml; invalid ones are skipped (not hidden: see
    `invalid_case_configs`)."""
    out: list[CaseOption] = []
    for path in list_case_configs():
        try:
            cfg = load_case_config(path)
        except Exception:
            continue
        out.append(CaseOption(cfg.case.name, cfg.case.title, cfg.case.kind, path))
    return out


def invalid_case_configs() -> list[str]:
    bad: list[str] = []
    for path in list_case_configs():
        try:
            load_case_config(path)
        except Exception as exc:
            bad.append(f"{path.name}: {str(exc).splitlines()[0]}")
    return bad


def supports_overrides(config: CaseConfig) -> dict[str, bool]:
    a = config.analysis
    return {
        "phase_i_n_lots": "phase_i_n_lots" in a,
        "limit_type": "limit_types" in a,
        "false_alarm_target": "false_alarm_target" in a,
    }


def n_lots_of(config: CaseConfig) -> int:
    return config.simulation.hierarchy.n_lots


def build_overridden_config(
    config: CaseConfig,
    *,
    seed: int | None = None,
    phase_i_n_lots: int | None = None,
    limit_type: str | None = None,
    false_alarm_target: float | None = None,
) -> CaseConfig:
    """A re-validated copy of `config` with the given overrides; ValueError if invalid."""
    data = config.model_dump(mode="json")
    data["simulation"].pop("seed", None)
    analysis = data["analysis"]
    if seed is not None:
        if not isinstance(seed, int) or isinstance(seed, bool) or seed < 0:
            raise ValueError("seed must be a non-negative integer")
        data["seeds"]["canonical"] = seed
        # keep the canonical seed disjoint from the summary block (not run here)
        if seed in config.seeds.summary:
            data["seeds"]["summary_start"] = seed + 1_000_000
    if phase_i_n_lots is not None:
        n_lots = n_lots_of(config)
        if phase_i_n_lots < 2:
            raise ValueError(f"Phase I length must be at least 2 lots (got {phase_i_n_lots})")
        if phase_i_n_lots >= n_lots:
            raise ValueError(
                f"Phase I length ({phase_i_n_lots} lots) must be smaller than the number of "
                f"lots per chamber ({n_lots}); Phase II needs at least one lot"
            )
        if "phase_i_n_lots" not in analysis:
            raise ValueError("this case kind has no Phase I length setting")
        analysis["phase_i_n_lots"] = phase_i_n_lots
    if limit_type is not None:
        if "limit_types" not in analysis:
            raise ValueError("this case kind has no limit type setting")
        analysis["limit_types"] = [limit_type]
    if false_alarm_target is not None:
        if not 0 < false_alarm_target < 1:
            raise ValueError("false-alarm target must be strictly between 0 and 1")
        if "false_alarm_target" not in analysis:
            raise ValueError("this case kind has no false-alarm target setting")
        analysis["false_alarm_target"] = false_alarm_target
    try:
        return CaseConfig.model_validate(data)
    except Exception as exc:  # pydantic ValidationError is a ValueError subclass anyway
        raise ValueError(f"invalid settings: {exc}") from exc


def run_interactive(
    config: CaseConfig,
    *,
    seed: int | None = None,
    phase_i_n_lots: int | None = None,
    limit_type: str | None = None,
    false_alarm_target: float | None = None,
) -> InteractiveRun:
    """Run only the canonical seed of `config` with overrides (fast: one simulation)."""
    cfg = build_overridden_config(
        config,
        seed=seed,
        phase_i_n_lots=phase_i_n_lots,
        limit_type=limit_type,
        false_alarm_target=false_alarm_target,
    )
    kind = CASE_KINDS[cfg.case.kind]
    prov, warnings = provenance()
    t0 = time.perf_counter()
    rows, summary, canonical, _ = kind.runner(cfg, [], cfg.seeds.canonical)
    wall = time.perf_counter() - t0
    assert canonical is not None
    warnings.append("single canonical seed: a demo artifact, not a citable result")
    cfg_hash = config_hash(cfg)
    manifest: dict[str, Any] = {
        "case_name": cfg.case.name,
        **prov,
        "config_hash": cfg_hash,
        "random_seed": canonical.seed,
        "wall_time_s": round(wall, 3),
        "warnings": warnings,
        "kpis": kind.canonical_kpis(canonical.rows),
    }
    result = CaseResult(
        name=cfg.case.name,
        config_path=Path(cfg.case.name),
        config=cfg,
        config_hash=cfg_hash,
        rows=rows,
        summary=summary,
        canonical=canonical,
        manifest=manifest,
        canonical_manifest=manifest,
        warnings=warnings,
    )
    return InteractiveRun(cfg, cfg_hash, result, manifest, warnings)


def alarm_table(run: InteractiveRun) -> pd.DataFrame:
    """Phase II alarms of the canonical run: one row per alarm (chamber, method, limits)."""
    canonical = run.result.canonical
    assert canonical is not None
    records: list[dict[str, Any]] = []
    for (method, limit_type), pair in canonical.charts.items():
        for role, chart in zip(("faulted", "sibling"), pair, strict=True):
            for point in chart.points:
                if point.out_of_control:
                    ph2 = chart.phase_ii.iloc[point.index]
                    records.append(
                        {
                            "chamber": chart.chamber_id,
                            "role": role,
                            "method": method,
                            "limit_type": limit_type,
                            "lot_id": ph2["lot_id"],
                            "timestamp": ph2["timestamp"],
                        }
                    )
    cols = ["chamber", "role", "method", "limit_type", "lot_id", "timestamp"]
    return pd.DataFrame.from_records(records, columns=cols)


def load_frozen_summary(case_name: str, root: Path | None = None) -> dict[str, Any] | None:
    """cases/<case>/summary.json as a dict, or None if `make cases` has not produced it."""
    path = (root or cases_output_dir()) / case_name / "summary.json"
    if not path.exists():
        return None
    try:
        data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ValueError(f"{path} is unreadable: {exc}") from exc
    return data


def frozen_figures(case_name: str, root: Path | None = None) -> list[Path]:
    fig_dir = (root or cases_output_dir()) / case_name / "figures"
    return sorted(fig_dir.glob("*.png")) if fig_dir.is_dir() else []


# --------------------------------------------------------------------------- table builders
# Pure restructuring of numbers already present in summary.json / the canonical run into
# row dicts for st.dataframe. Nothing is computed here beyond string formatting.

Table = tuple[str, list[dict[str, Any]]]


def _g(x: Any, nd: int = 3) -> Any:
    """Round floats for display; leave ints, strings, None as they are."""
    if isinstance(x, float):
        return round(x, nd)
    return x


def _s(x: Any) -> str:
    return "-" if x is None else str(_g(x))


def _band(d: Any) -> str:
    """'median [p2.5, p97.5]' for a seed-spread distribution block; '-' if absent."""
    if not isinstance(d, dict) or d.get("median") is None:
        return "-"
    lo, hi = d.get("p2_5"), d.get("p97_5")
    return f"{_g(d['median'])} [{_g(lo)}, {_g(hi)}]"


def _rate(r: Any) -> str:
    """'count/n = rate [lo, hi]' for a proportion block; '-' if absent."""
    if not isinstance(r, dict) or "rate" not in r:
        return "-"
    ci = r.get("ci95") or [None, None]
    return f"{r.get('count')}/{r.get('n')} = {_g(r['rate'])} [{_g(ci[0])}, {_g(ci[1])}]"


def _flatten_scalars(obj: Any, prefix: str = "") -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if isinstance(obj, dict):
        for k, v in obj.items():
            out += _flatten_scalars(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        out.append({"field": prefix, "value": json.dumps(obj)})
    else:
        out.append({"field": prefix, "value": "-" if obj is None else str(_g(obj))})
    return out


def _tables_detection(summary: dict[str, Any]) -> list[Table]:
    rows = []
    for method, by_limit in summary.items():
        for limit_type, s in by_limit.items():
            rows.append(
                {
                    "method": method,
                    "limits": limit_type,
                    "seeds": s["n_seeds"],
                    "detection rate": s["detection"]["rate"],
                    "median delay (h)": s["detection_delay_h"]["median"],
                    "sibling false-alarm rate": s["sibling_false_alarm"]["rate"],
                }
            )
    return [("Detection (multi-seed)", rows)]


def _tables_chamber_comparison(summary: dict[str, Any]) -> list[Table]:
    chambers = summary.get("chambers", {})
    rows = []
    for cid, c in chambers.items():
        rows.append(
            {
                "chamber": cid,
                "role": c.get("chamber_role"),
                "sigma multiplier": c.get("process_sigma_multiplier"),
                "mean": _band(c.get("mean")),
                "sigma within": _band(c.get("sigma_within")),
                "sigma overall": _band(c.get("sigma_overall")),
                "Cp": _band(c.get("cp")),
                "Cpk": _band(c.get("cpk")),
                "Pp": _band(c.get("pp")),
                "Ppk": _band(c.get("ppk")),
                "wafer yield": _band(c.get("wafer_yield")),
                "lot yield": _band(c.get("lot_yield")),
            }
        )
    tables: list[Table] = [
        (f"Per-chamber, median across {summary.get('n_seeds', '?')} seeds [2.5%, 97.5%]", rows)
    ]
    comp = summary.get("comparison")
    if isinstance(comp, dict):
        tables.append(("Chamber comparison", _flatten_scalars(comp)))
    return tables


def _tables_degradation(summary: dict[str, Any]) -> list[Table]:
    tables: list[Table] = []
    cf = summary.get("counterfactual", {})
    if cf:
        tables.append(
            (
                "Counterfactual (same seed, no maintenance): first breach vs maintenance",
                [
                    {
                        "quantity": "yield breach, hours after onset (median [2.5%, 97.5%])",
                        "value": _band(cf.get("breach_h_after_onset")),
                    },
                    {
                        "quantity": "lot-mean spec breach, hours after onset",
                        "value": _band(cf.get("mean_breach_h_after_onset")),
                    },
                    {
                        "quantity": "maintenance, hours after onset (fixed PM slot)",
                        "value": str(cf.get("maintenance_h_after_onset")),
                    },
                    {
                        "quantity": "breach before maintenance",
                        "value": _rate(cf.get("breach_before_maintenance")),
                    },
                    {"quantity": "breach censored", "value": _rate(cf.get("breach_censored"))},
                ],
            )
        )
    det_rows = []
    for method, by_limit in summary.get("detection", {}).items():
        for lt, s in by_limit.items():
            det_rows.append(
                {
                    "method": method,
                    "limits": lt,
                    "detected": _rate(s.get("detection")),
                    "alarm before breach": _rate(s.get("alarm_before_breach")),
                    "lead time to yield breach h": _band(s.get("lead_time_h")),
                    "lead time to mean breach h": _band(s.get("lead_time_to_mean_breach_h")),
                    "sibling false alarm": _rate(s.get("sibling_false_alarm")),
                    "alarms after maintenance (not credited)": _rate(s.get("post_fault_any_alarm")),
                }
            )
    if det_rows:
        tables.append(("Detection and lead time per method and limit type", det_rows))
    win_rows = []
    for window, kp in summary.get("windows", {}).items():
        win_rows.append(
            {
                "window": window,
                "mean": _band(kp.get("mean")),
                "Cpk": _band(kp.get("cpk")),
                "Ppk": _band(kp.get("ppk")),
                "wafer yield": _band(kp.get("wafer_yield")),
                "lot yield": _band(kp.get("lot_yield")),
                "DPPM": _band(kp.get("dppm")),
            }
        )
    if win_rows:
        tables.append(("Before / degraded / after maintenance (median [2.5%, 97.5%])", win_rows))
    ba = summary.get("before_after", {})
    if ba.get("post_ppk_above_degraded"):
        tables.append(
            (
                "Post-maintenance Ppk above degraded Ppk (share of seeds)",
                [{"share": _rate(ba["post_ppk_above_degraded"])}],
            )
        )
    return tables


def frozen_tables(kind: str, data: dict[str, Any]) -> list[Table]:
    """Tables for the frozen view of a case; unknown kinds get a generic scalar listing."""
    summary = data.get("summary", {})
    try:
        if kind == "detection_comparison":
            return _tables_detection(summary)
        if kind == "chamber_comparison":
            return _tables_chamber_comparison(summary)
        if kind == "degradation_recovery":
            return _tables_degradation(summary)
    except (KeyError, TypeError, AttributeError):
        pass  # malformed summary: fall through to the generic listing
    return [("Summary (generic view)", _flatten_scalars(summary))]


def maintenance_timestamp(config: CaseConfig) -> pd.Timestamp | None:
    """Timestamp of the fault's recovery action (the PM slot) for degradation_recovery."""
    event_id = config.analysis.get("fault_event_id")
    for fault in config.simulation.faults:
        if fault.event_id == event_id and fault.recovery_action is not None:
            return pd.Timestamp(fault.recovery_action.timestamp)
    return None


def canonical_tables(kind: str, run: InteractiveRun) -> list[Table]:
    """Per-kind KPI tables of the interactive canonical run."""
    canonical = run.result.canonical
    if canonical is None:
        return []
    rows = canonical.rows
    if kind == "chamber_comparison":
        cols = [
            "chamber_id",
            "chamber_role",
            "mean",
            "sigma_within",
            "sigma_overall",
            "cp",
            "cpk",
            "pp",
            "ppk",
            "wafer_yield",
            "wafer_yield_ci95_lo",
            "wafer_yield_ci95_hi",
            "wafer_yield_wilson_ci95_lo",
            "wafer_yield_wilson_ci95_hi",
            "wafer_yield_design_effect",
            "lot_yield",
            "lot_yield_ci95_lo",
            "lot_yield_ci95_hi",
        ]
        per = [{c: _g(r.get(c)) for c in cols} for r in rows]
        tables: list[Table] = [("Per-chamber KPIs (canonical seed)", per)]
        if rows:
            pair = {k: v for k, v in rows[0].items() if k.startswith("pair_")}
            tables.append(("Chamber comparison (canonical seed)", _flatten_scalars(pair)))
        return tables
    if kind == "degradation_recovery" and rows:
        first = rows[0]
        windows = []
        for w in ("baseline", "degraded", "post_maintenance"):
            windows.append(
                {
                    "window": w,
                    **{
                        k: _g(first.get(f"{w}_{k}"))
                        for k in ("mean", "cpk", "ppk", "wafer_yield", "lot_yield", "dppm")
                    },
                }
            )
        cf = [
            {
                "counterfactual yield breach (h after onset)": _s(
                    first.get("cf_breach_h_after_onset")
                ),
                "counterfactual mean breach (h after onset)": _s(
                    first.get("cf_mean_breach_h_after_onset")
                ),
                "breach before maintenance": _s(first.get("breach_before_maintenance")),
            }
        ]
        det = [
            {
                k: _s(r.get(k))
                for k in (
                    "method",
                    "limit_type",
                    "detected",
                    "detection_delay_h",
                    "lead_time_h",
                    "alarm_before_breach",
                    "post_fault_alarms",
                    "sibling_alarm_count",
                )
            }
            for r in rows
        ]
        return [
            ("Counterfactual (canonical seed)", cf),
            ("Detection and lead time (canonical seed)", det),
            ("Before / degraded / after maintenance (canonical seed)", windows),
        ]
    if rows:
        return [("KPIs (canonical seed)", [{k: _g(v) for k, v in r.items()} for r in rows])]
    return []
