"""Cross-system baseline fingerprint of a FIXED small scenario.

Runs simulate -> run_imr / run_ewma / run_cusum (drifting chamber A and healthy sibling B)
-> score_detection (sibling_control=True for B) -> three-level yield and DPPM, and emits a
JSON summary: lot-mean head/tail per metric, frozen limits, alarm indices, detection scores,
yields, DPPM. Raw data hashes are deliberately NOT part of it: NumPy does not guarantee
identical random streams across versions/platforms, so the fingerprint compares derived
numbers within a tolerance (see tests/validation/test_fingerprint.py and
scripts/compare_fingerprints.py).

Usage:
    python scripts/fingerprint.py                    # print JSON to stdout
    python scripts/fingerprint.py --out PATH         # write JSON to PATH
    python scripts/fingerprint.py --write            # regenerate the golden file

Regenerating the golden file (--write) changes the project's numeric baseline: it requires a
CHANGELOG.md entry explaining why the numbers moved (dependency bump, intended model change,
...). Never regenerate just to make a failing test pass.
"""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from fabtwin.analysis import extract_lot_series, run_cusum, run_ewma, run_imr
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
from fabtwin.yields import DPPMConfig, SpecLimit, YieldConfig, compute_dppm, evaluate_yield

ROOT = Path(__file__).resolve().parent.parent
GOLDEN = ROOT / "tests" / "validation" / "golden" / "fingerprint.json"

START = datetime(2026, 1, 1)
SEED = 20260101
PHASE_I = 10
N_EDGE = 3
METRICS = ("etch_depth", "etch_rate", "cd_bias", "wiwnu", "defect_count")
RUNNERS = {"imr": run_imr, "ewma": run_ewma, "cusum": run_cusum}


def scenario() -> tuple[SimulationConfig, FaultEvent]:
    fault = FaultEvent(
        event_id="F1",
        fault_type="linear_drift",
        onset=START + timedelta(hours=10),
        tool_id="T1",
        chamber_id="A",
        metric="etch_depth",
        magnitude=5.0,
    )
    cfg = SimulationConfig(
        seed=SEED,
        start_time=START,
        recipe=RecipeConfig(
            recipe_id="R1", rf_power_w=200, pressure_mtorr=50, gas_flow_sccm=50, etch_time_s=60
        ),
        tool_chambers=[
            ToolChamberConfig(tool_id="T1", chamber_id="A"),
            ToolChamberConfig(tool_id="T1", chamber_id="B"),
        ],
        hierarchy=HierarchyConfig(
            lot_size_wafers=10, sites_per_wafer=5, n_lots=30, lot_interval_minutes=60
        ),
        random_effects=RandomEffectConfig(
            lot_sigma_nm=0.5, wafer_sigma_nm=0.5, site_noise_sigma_nm=0.5
        ),
        faults=[fault],
    )
    return cfg, fault


def _score(s: Any) -> dict[str, Any]:
    return {
        "event_detected": s.event_detected,
        "first_alarm_timestamp": (
            s.first_alarm_timestamp.isoformat() if s.first_alarm_timestamp else None
        ),
        "detection_delay_s": (s.detection_delay.total_seconds() if s.detection_delay else None),
        "pre_fault_false_alarms": s.pre_fault_false_alarms,
        "missed_event": s.missed_event,
        "post_fault_alarms": s.post_fault_alarms,
    }


def _limits(res: Any) -> dict[str, Any]:
    lim = res.limits
    params = {k: v for k, v in lim.params.items() if isinstance(v, (int, float, str, bool))}
    return {
        "center_line": lim.center_line,
        "ucl": lim.ucl,
        "lcl": lim.lcl,
        "method": lim.method,
        "params": params,
    }


def build_fingerprint() -> dict[str, Any]:
    cfg, fault = scenario()
    obs = simulate(cfg).observations

    lot_means: dict[str, Any] = {}
    for chamber in ("A", "B"):
        for metric in METRICS:
            values = extract_lot_series(obs, "T1", chamber, metric)["value"].tolist()
            lot_means[f"{chamber}/{metric}"] = {
                "n_lots": len(values),
                "first": values[:N_EDGE],
                "last": values[-N_EDGE:],
            }

    charts: dict[str, Any] = {}
    for name, runner in RUNNERS.items():
        for chamber, sibling in (("A", False), ("B", True)):
            res = runner(obs, "T1", chamber, "etch_depth", PHASE_I)
            alarms = [p.index for p in res.points if p.out_of_control]
            charts[f"{name}/{chamber}"] = {
                "limits": _limits(res),
                "n_points": len(res.points),
                "alarm_indices": alarms,
                "n_alarms": len(alarms),
                "first_alarm_index": res.first_alarm_index,
                "detection": _score(score_detection(res, fault, sibling_control=sibling)),
            }

    ycfg = YieldConfig(
        spec_limits={
            "etch_depth": SpecLimit(lsl=40.0, usl=100.0),
            "wiwnu": SpecLimit(usl=3.0),
        },
        required_metrics=["etch_depth", "wiwnu"],
        required_sites=["center", "N", "E", "S", "W"],
        lot_pass_threshold=0.9,
    )
    yields: dict[str, Any] = {}
    dppm: dict[str, Any] = {}
    for chamber in ("A", "B"):
        sub = obs[obs["chamber_id"] == chamber]
        y = evaluate_yield(sub, ycfg)
        d = compute_dppm(sub, DPPMConfig(opportunities_per_wafer=1000, defect_definition="fixed"))
        yields[chamber] = {
            "measurement_pass_rate": y.measurement_pass_rate,
            "n_measurements": y.n_measurements,
            "n_wafers": len(y.wafer_table),
            "n_wafers_pass": int(y.wafer_table["wafer_pass"].sum()),
            "n_lots": len(y.lot_table),
            "n_lots_pass": int(y.lot_table["lot_pass"].sum()),
        }
        dppm[chamber] = {
            "dppm": d.dppm,
            "total_defects": d.total_defects,
            "n_wafers": d.n_wafers,
            "opportunities": d.opportunities,
        }

    return {
        "schema": 1,
        "scenario": {"seed": SEED, "phase_i_n_lots": PHASE_I, "n_lots": 30},
        "lot_means": lot_means,
        "charts": charts,
        "yields": yields,
        "dppm": dppm,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, help="write the fingerprint JSON here")
    ap.add_argument("--write", action="store_true", help="regenerate the golden file")
    args = ap.parse_args()
    text = json.dumps(build_fingerprint(), indent=2, sort_keys=True) + "\n"
    if args.write:
        GOLDEN.parent.mkdir(parents=True, exist_ok=True)
        GOLDEN.write_text(text, encoding="utf-8", newline="\n")
        print(f"wrote {GOLDEN} (add a CHANGELOG entry explaining why)", file=sys.stderr)
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8", newline="\n")
    if not args.write and not args.out:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
