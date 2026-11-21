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
