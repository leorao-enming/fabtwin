"""Rebuild all frozen case-study tables/figures from configs/cases/*.toml (`make cases`).

For each config, calls the service layer (fabtwin.cases.run_case) and writes into
cases/<case-name>/ - never hand-edited:

- summary.json   multi-seed summary + canonical-seed KPIs + manifests + validated config
- manifest.json  the multi-seed run manifest alone (evidence/case-manifest.schema.json)
- results.csv    one row per seed x method x limit type (canonical seed included, role column)
- figures/*.png  canonical-run chart overview and the multi-seed delay distribution
- README.md      a short conclusion generated from the numbers in summary.json

Re-running gives an identical summary.json except run_id, timestamp_utc and wall_time_s
(and git_sha / warnings if the checkout changed in between).

Usage: PYTHONPATH=src python scripts/reproduce_cases.py [case-name-or-path ...]
"""

from __future__ import annotations

import csv
import json
import sys
import time
from pathlib import Path
from typing import Any

import jsonschema
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from fabtwin.cases import (  # noqa: E402
    REPO_ROOT,
    CaseResult,
    DetectionAnalysis,
    hours_since,
    list_case_configs,
    run_case,
)

CASES_DIR = REPO_ROOT / "cases"
SCHEMA = REPO_ROOT / "evidence" / "case-manifest.schema.json"
PNG_META = {"Software": None}  # no matplotlib version stamp: figures stay byte-stable

METHOD_COLORS = {"I-MR": "#4C72B0", "EWMA": "#DD8452", "CUSUM": "#55A868"}
LIMIT_MARKERS = {"classical": "o", "calibrated": "D"}


def _fmt(x: Any, nd: int = 1) -> str:
    if x is None:
        return "n/a"
    if isinstance(x, float):
        return f"{x:.{nd}f}"
    return str(x)


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{100 * x:.0f} %"


# --------------------------------------------------------------------------- writers


def write_json(path: Path, data: Any) -> None:
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    with path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0]), lineterminator="\n")
        writer.writeheader()
        writer.writerows(rows)


def figure_canonical(result: CaseResult, path: Path) -> None:
    canon = result.canonical
    assert canon is not None
    analysis = DetectionAnalysis.model_validate(result.config.analysis)
    start = result.config.simulation.start_time
    fault = next(
        f for f in result.config.simulation.faults if f.chamber_id == analysis.faulted_chamber_id
    )
    onset_h = hours_since(start, fault.onset)
    combos = [(m, lt) for m in analysis.methods for lt in analysis.limit_types]

    fig, axes = plt.subplots(
        4,
        1,
        figsize=(10, 9),
        sharex=True,
        gridspec_kw={"height_ratios": [3, 1.4, 3, 1.4]},
    )
    panels = [
        (analysis.faulted_chamber_id, canon.faulted_series, 0, "drifting"),
        (analysis.sibling_chamber_id, canon.sibling_series, 1, "healthy sibling"),
    ]
    for chamber, series, which, label in panels:
        ax, raster = axes[2 * which], axes[2 * which + 1]
        x = [hours_since(start, t) for t in series["timestamp"]]
        ax.plot(x, series["value"], color="0.25", lw=1.2, marker=".", ms=4)
        n1 = analysis.phase_i_n_lots
        centre = float(series["value"].iloc[:n1].mean())
        ax.axhline(centre, color="0.6", lw=0.8, ls=":", label="Phase I mean")
        for a in (ax, raster):
            a.axvline(x[n1] - 0.5, color="0.4", lw=1, ls="--")
            a.axvline(onset_h, color="#C44E52", lw=1, ls="-" if which == 0 else ":")
        ax.text(
            x[n1] - 0.5,
            1.02,
            " Phase I | Phase II",
            transform=ax.get_xaxis_transform(),
            ha="center",
            va="bottom",
            fontsize=8,
            color="0.3",
        )
        ax.text(
            onset_h,
            1.02,
            " fault onset (CH-A)" if which else " fault onset",
            transform=ax.get_xaxis_transform(),
            ha="left",
            va="bottom",
            fontsize=8,
            color="#C44E52",
        )
        ax.set_ylabel(f"{analysis.metric} lot mean (nm)")
        ax.set_title(f"{chamber} ({label})", loc="left", fontsize=10, pad=14)
        ax.legend(loc="upper left", fontsize=8, frameon=False)
        for row, (method, lt) in enumerate(combos):
            res = canon.charts[(method, lt)][which]
            alarm_x = [
                hours_since(start, ts)
                for ts, p in zip(res.phase_ii["timestamp"], res.points, strict=True)
                if p.out_of_control
            ]
            raster.scatter(
                alarm_x,
                [row] * len(alarm_x),
                color=METHOD_COLORS[method],
                marker=LIMIT_MARKERS[lt],
                s=18,
            )
        raster.set_yticks(range(len(combos)))
        raster.set_yticklabels([f"{m} {lt}" for m, lt in combos], fontsize=7)
        raster.set_ylim(len(combos) - 0.5, -0.5)
        raster.set_ylabel("alarms", fontsize=8)
        raster.grid(axis="y", color="0.92")
    axes[-1].set_xlabel("hours since start")
    fig.suptitle(
        f"{result.config.case.title} - canonical seed {canon.seed} (demo run, not a statistic)",
        fontsize=11,
    )
    fig.tight_layout()
    fig.savefig(path, dpi=110, metadata=PNG_META)
    plt.close(fig)


def figure_delays(result: CaseResult, path: Path) -> None:
    analysis = DetectionAnalysis.model_validate(result.config.analysis)
    combos = [(m, lt) for m in analysis.methods for lt in analysis.limit_types]
    summary_rows = [r for r in result.rows if r["role"] == "summary"]
    fig, ax = plt.subplots(figsize=(9, 4.6))
    data, labels = [], []
    for i, (method, lt) in enumerate(combos):
        sel = [r for r in summary_rows if r["method"] == method and r["limit_type"] == lt]
        delays = [r["detection_delay_h"] for r in sel if r["detected"]]
        data.append(delays)
        s = result.summary[method][lt]
        labels.append(
            f"{method}\n{lt}\ndet {s['detection']['count']}/{s['n_seeds']}\n"
            f"sib FA {_pct(s['sibling_false_alarm']['rate'])}"
        )
        jitter = [(i + 1) + 0.12 * (((k * 7919) % 11) / 10 - 0.5) for k in range(len(delays))]
        ax.scatter(
            jitter,
            delays,
            s=10,
            color=METHOD_COLORS[method],
            alpha=0.6,
            marker=LIMIT_MARKERS[lt],
            zorder=3,
        )
    ax.boxplot(
        data,
        positions=range(1, len(combos) + 1),
        widths=0.5,
        showfliers=False,
        medianprops={"color": "black"},
    )
    ax.set_xticks(range(1, len(combos) + 1))
    ax.set_xticklabels(labels, fontsize=7.5)
    ax.set_ylabel("detection delay (h), detected runs only")
    n = len({r["seed"] for r in summary_rows})
    ax.set_title(
        f"{result.config.case.title} - detection delay over {n} seeds "
        "(box: median/IQR; sib FA: healthy-chamber any-alarm rate)",
        fontsize=9.5,
    )
    ax.grid(axis="y", color="0.92")
    fig.tight_layout()
    fig.savefig(path, dpi=110, metadata=PNG_META)
    plt.close(fig)


def readme(result: CaseResult) -> str:
    """Short conclusion; every number is read from the summary."""
    cfg = result.config
    analysis = DetectionAnalysis.model_validate(cfg.analysis)
    fault = next(f for f in cfg.simulation.faults if f.chamber_id == analysis.faulted_chamber_id)
    n_seeds = len(cfg.seeds.summary)
    s = result.summary
    lines = [
        f"# {cfg.case.title}",
        "",
        "Generated by `make cases` (scripts/reproduce_cases.py) from "
        f"`{result.summary_document()['config_path']}` - do not edit by hand.",
        "",
        f"**Question.** {cfg.case.question}",
        "",
        f"**Scenario.** {fault.fault_type} of {fault.magnitude} nm/h on {fault.metric} of "
        f"{fault.tool_id}/{fault.chamber_id} from "
        f"{hours_since(cfg.simulation.start_time, fault.onset):.0f} h; sibling "
        f"{analysis.sibling_chamber_id} fault-free. {cfg.simulation.hierarchy.n_lots} lots per "
        f"chamber, one every {cfg.simulation.hierarchy.lot_interval_minutes:.0f} min; Phase I = "
        f"first {analysis.phase_i_n_lots} lots. Classical limits and limits calibrated to a "
        f"{_pct(analysis.false_alarm_target)} family-wise false-alarm target (ADR 0003).",
        "",
        f"## Multi-seed results ({n_seeds} seeds {cfg.seeds.summary[0]}-"
        f"{cfg.seeds.summary[-1]}; citable)",
        "",
        "| method | limits | detected | delay median (h) | delay IQR (h) | delay 2.5-97.5 % (h) "
        "| sibling any-alarm rate | drifting-chamber pre-fault alarm rate |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for method, by_lt in s.items():
        for lt, e in by_lt.items():
            d = e["detection_delay_h"]
            lines.append(
                f"| {method} | {lt} | {e['detection']['count']}/{e['n_seeds']} | "
                f"{_fmt(d['median'])} | {_fmt(d['q25'])}-{_fmt(d['q75'])} | "
                f"{_fmt(d['p2_5'])}-{_fmt(d['p97_5'])} | "
                f"{_pct(e['sibling_false_alarm']['rate'])} | "
                f"{_pct(e['faulted_pre_fault_false_alarm']['rate'])} |"
            )

    def best(lt: str) -> tuple[str, dict[str, Any]]:
        cands = [(m, s[m][lt]) for m in s if lt in s[m]]
        return min(
            cands,
            key=lambda c: (
                -c[1]["detection"]["rate"],
                c[1]["detection_delay_h"]["median"]
                if c[1]["detection_delay_h"]["median"] is not None
                else float("inf"),
            ),
        )

    lines += ["", "## Conclusion", ""]
    for lt in analysis.limit_types:
        m, e = best(lt)
        worst = min(s, key=lambda k: s[k][lt]["detection"]["rate"])
        we = s[worst][lt]
        fa_rates = ", ".join(f"{k} {_pct(s[k][lt]['sibling_false_alarm']['rate'])}" for k in s)
        if we["detection"]["rate"] < e["detection"]["rate"]:
            weakest = (
                f"{worst} detects {_pct(we['detection']['rate'])} of runs (median delay "
                f"{_fmt(we['detection_delay_h']['median'])} h)"
            )
        else:
            weakest = "every method detects the same share of runs"
        lines.append(
            f"- **{lt.capitalize()} limits:** {m} is fastest among the methods with the "
            f"highest detection rate ({_pct(e['detection']['rate'])} detected, median delay "
            f"{_fmt(e['detection_delay_h']['median'])} h); {weakest}. Healthy-sibling "
            f"any-alarm rate: {fa_rates}."
        )
    if "classical" in analysis.limit_types and "calibrated" in analysis.limit_types:
        parts = []
        for k in s:
            c, k_cal = s[k]["classical"], s[k]["calibrated"]
            parts.append(
                f"{k} {_pct(c['sibling_false_alarm']['rate'])} -> "
                f"{_pct(k_cal['sibling_false_alarm']['rate'])} sibling false alarms, "
                f"{_pct(c['detection']['rate'])} -> {_pct(k_cal['detection']['rate'])} detected, "
                f"median delay {_fmt(c['detection_delay_h']['median'])} -> "
                f"{_fmt(k_cal['detection_delay_h']['median'])} h"
            )
        lines.append(
            "- **Classical -> calibrated:** " + "; ".join(parts) + ". Fewer false alarms are "
            "bought with later detection; how much differs by method."
        )
    chance = [
        f"{k} {lt} {s[k][lt]['detections_within_chance_window']}"
        for k in s
        for lt in s[k]
        if s[k][lt]["detections_within_chance_window"]
    ]
    if chance:
        lines.append(
            f"- Detections within {_fmt(analysis.chance_window_h)} h of onset (drift still "
            f"<= {_fmt(fault.magnitude * analysis.chance_window_h)} nm, most likely chance "
            "alarms that the detection window credits): " + ", ".join(chance) + "."
        )
    lines.append(
        f"- Rates over {n_seeds} seeds carry wide intervals (95 % Wilson intervals in "
        "summary.json); differences of a few seeds are not meaningful."
    )
    if result.manifest["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in result.manifest["warnings"]]
    lines += [
        "",
        "## Files",
        "",
        "- `summary.json` - multi-seed statistics, canonical-seed KPIs, manifests, config",
        "- `manifest.json` - run manifest (evidence/case-manifest.schema.json)",
        "- `results.csv` - one row per seed x method x limit type",
        "- `figures/canonical_run.png` - canonical seed "
        f"{result.canonical.seed if result.canonical else 'n/a'}: lot means, Phase I/II "
        "boundary, fault onset, every chart's alarms (demo only)",
        "- `figures/delay_distribution.png` - detection delay over the summary seeds",
        "",
    ]
    return "\n".join(lines)


def build(name_or_path: str | Path, schema: dict[str, Any]) -> CaseResult:
    result = run_case(name_or_path)
    jsonschema.validate(result.manifest, schema)
    if result.canonical_manifest is not None:
        jsonschema.validate(result.canonical_manifest, schema)
    out = CASES_DIR / result.name
    (out / "figures").mkdir(parents=True, exist_ok=True)
    write_json(out / "summary.json", result.summary_document())
    write_json(out / "manifest.json", result.manifest)
    write_csv(out / "results.csv", result.rows)
    if result.canonical is not None:
        figure_canonical(result, out / "figures" / "canonical_run.png")
    figure_delays(result, out / "figures" / "delay_distribution.png")
    (out / "README.md").write_text(readme(result), encoding="utf-8")
    return result


def main(argv: list[str]) -> int:
    targets: list[str | Path] = list(argv) if argv else list(list_case_configs())
    if not targets:
        print("no case configs found in configs/cases/")
        return 0
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    for target in targets:
        t0 = time.perf_counter()
        result = build(target, schema)
        print(
            f"{result.name}: {len(result.rows)} rows, case wall time "
            f"{result.manifest['wall_time_s']:.1f} s, total {time.perf_counter() - t0:.1f} s "
            f"-> cases/{result.name}/"
        )
        for w in result.manifest["warnings"]:
            print(f"  warning: {w}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
