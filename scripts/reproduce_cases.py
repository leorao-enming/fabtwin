"""Rebuild all frozen case-study tables/figures from configs/cases/*.toml (`make cases`).

For each config, calls the service layer (fabtwin.cases.run_case) and writes into
cases/<case-name>/ - never hand-edited:

- summary.json   multi-seed summary + canonical-seed KPIs + manifests + validated config
- manifest.json  the multi-seed run manifest alone (evidence/case-manifest.schema.json)
- results.csv    one row per seed x (method x limit type | chamber), canonical seed included
                 (role column)
- figures/*.png  canonical-run overview and multi-seed distributions (per case kind)
- README.md      a short conclusion generated from the numbers in summary.json

What gets drawn and written per case kind is in KIND_OUTPUTS at the bottom.

Re-running gives an identical summary.json except run_id, timestamp_utc and wall_time_s
(and git_sha / warnings if the checkout changed in between).

Usage: PYTHONPATH=src python scripts/reproduce_cases.py [case-name-or-path ...]
"""

from __future__ import annotations

import csv
import json
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import jsonschema
import matplotlib
import numpy as np

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

from fabtwin.cases import (  # noqa: E402
    REPO_ROOT,
    CaseResult,
    ChamberComparisonAnalysis,
    DegradationRecoveryAnalysis,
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


def write_detection_outputs(result: CaseResult, out: Path) -> None:
    if result.canonical is not None:
        figure_canonical(result, out / "figures" / "canonical_run.png")
    figure_delays(result, out / "figures" / "delay_distribution.png")
    (out / "README.md").write_text(readme(result), encoding="utf-8")


# --------------------------------------------------------------------------- shared helpers

CHAMBER_COLORS = ("#4C72B0", "#C44E52")
WINDOW_COLORS = {"baseline": "#4C72B0", "degraded": "#C44E52", "post_maintenance": "#55A868"}
SPEC_STYLE = {"color": "#C44E52", "lw": 1.0, "ls": "--"}


def _jitter(i: float, k: int, width: float = 0.24) -> float:
    return i + width * (((k * 7919) % 11) / 10 - 0.5)


def _interval_strip(
    ax: Any, position: float, values: list[float], color: str, label: str | None = None
) -> None:
    """Seed values as dots, median as a bar, IQR as a thick line, 2.5-97.5 % as a thin one."""
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return
    ax.scatter(
        [_jitter(position, k) for k in range(len(vals))],
        vals,
        s=9,
        color=color,
        alpha=0.45,
        zorder=2,
        label=label,
    )
    q = np.percentile(vals, [2.5, 25, 50, 75, 97.5])
    ax.vlines(position + 0.22, q[0], q[4], color="0.2", lw=0.8, zorder=3)
    ax.vlines(position + 0.22, q[1], q[3], color="0.2", lw=3.0, zorder=3)
    ax.scatter([position + 0.22], [q[2]], color="white", edgecolor="0.1", s=22, zorder=4)


def _med(d: dict[str, Any], nd: int = 2) -> str:
    return f"{_fmt(d['median'], nd)} (IQR {_fmt(d['q25'], nd)} to {_fmt(d['q75'], nd)})"


def _med_pct(d: dict[str, Any], nd: int = 2) -> str:
    return (
        f"{_yield_pct(d['median'], nd)} (IQR {_yield_pct(d['q25'], nd)} to "
        f"{_yield_pct(d['q75'], nd)})"
    )


def _yield_pct(x: float | None, nd: int = 1) -> str:
    return "n/a" if x is None else f"{100 * x:.{nd}f} %"


def _sites(observations: Any, tool_id: str, chamber_id: str, metric: str) -> Any:
    sel = observations[
        (observations["tool_id"] == tool_id)
        & (observations["chamber_id"] == chamber_id)
        & (observations["metric"] == metric)
    ]
    return sel


# --------------------------------------------------------------------------- case 2 outputs


def figure_comparison_canonical(result: CaseResult, path: Path) -> None:
    canon = result.canonical
    assert canon is not None
    a = ChamberComparisonAnalysis.model_validate(result.config.analysis)
    start = result.config.simulation.start_time
    kpis = {r["chamber_id"]: r for r in canon.rows}
    chambers = (a.reference_chamber_id, a.comparison_chamber_id)
    fig, axes = plt.subplots(
        2, 2, figsize=(11, 7), sharey=True, gridspec_kw={"width_ratios": [3.2, 1]}
    )
    for row, (chamber, color) in enumerate(zip(chambers, CHAMBER_COLORS, strict=True)):
        ax, hax = axes[row]
        site = _sites(canon.observations, a.tool_id, chamber, a.metric)
        x = [hours_since(start, t) for t in site["timestamp"]]
        ax.scatter(x, site["value"], s=2, color=color, alpha=0.12, lw=0, label="site readings")
        series = canon.series[chamber]
        sx = [hours_since(start, t) for t in series["timestamp"]]
        ax.plot(sx, series["value"], color="0.15", lw=1.2, marker=".", ms=4, label="lot mean")
        for lim in (a.spec.lsl, a.spec.usl):
            ax.axhline(lim, **SPEC_STYLE)
            hax.axhline(lim, **SPEC_STYLE)
        ax.text(sx[-1], a.spec.usl, " USL", color="#C44E52", fontsize=8, va="bottom", ha="right")
        ax.text(sx[-1], a.spec.lsl, " LSL", color="#C44E52", fontsize=8, va="top", ha="right")
        k = kpis[chamber]
        ax.set_title(
            f"{chamber} ({k['chamber_role']}, process sigma x{k['process_sigma_multiplier']}): "
            f"mean {k['mean']:.1f} nm, Cpk {k['cpk']:.2f}, Ppk {k['ppk']:.2f}, wafer yield "
            f"{_yield_pct(k['wafer_yield'])}, lot yield {_yield_pct(k['lot_yield'], 0)}",
            loc="left",
            fontsize=9,
        )
        ax.set_ylabel(f"{a.metric} (nm)")
        ax.legend(loc="upper left", fontsize=7.5, frameon=False, markerscale=3)
        hax.hist(site["value"], bins=60, orientation="horizontal", color=color, alpha=0.7)
        hax.set_xlabel("site readings", fontsize=8)
        out = int((~site["value"].between(a.spec.lsl, a.spec.usl)).sum())
        hax.set_title(f"{out} of {len(site)} sites out of spec", fontsize=8.5)
    axes[1][0].set_xlabel("hours since start")
    lo = a.spec.lsl - 0.25 * (a.spec.usl - a.spec.lsl)
    hi = a.spec.usl + 0.25 * (a.spec.usl - a.spec.lsl)
    axes[0][0].set_ylim(lo, hi)
    fig.suptitle(
        f"{result.config.case.title} - canonical seed {canon.seed} (demo run, not a statistic)"
        + (
            "\nlot means stay inside the per-site spec in both chambers; the site spread does not"
            if all(canon.series[c]["value"].between(a.spec.lsl, a.spec.usl).all() for c in chambers)
            else ""
        ),
        fontsize=10.5,
    )
    fig.tight_layout()
    fig.savefig(path, dpi=110, metadata=PNG_META)
    plt.close(fig)


def figure_comparison_summary(result: CaseResult, path: Path) -> None:
    a = ChamberComparisonAnalysis.model_validate(result.config.analysis)
    rows = [r for r in result.rows if r["role"] == "summary"]
    chambers = (a.reference_chamber_id, a.comparison_chamber_id)
    target = (a.spec.lsl + a.spec.usl) / 2
    panels = [
        ("mean", "mean - target (nm)", lambda v: v - target),
        ("cpk", "Cpk (site, within-lot sigma)", None),
        ("ppk", "Ppk (site, overall sigma)", None),
        ("lot_mean_cpk", "Cpk on lot means (naive)", None),
        ("wafer_yield", "wafer yield", None),
        ("lot_yield", "lot yield", None),
    ]
    fig, axes = plt.subplots(1, len(panels), figsize=(13, 4.2))
    for ax, (key, title, tf) in zip(axes, panels, strict=True):
        for i, (chamber, color) in enumerate(zip(chambers, CHAMBER_COLORS, strict=True)):
            vals = [r[key] for r in rows if r["chamber_id"] == chamber and r[key] is not None]
            if tf is not None:
                vals = [tf(v) for v in vals]
            _interval_strip(ax, i, vals, color)
        ax.set_xticks(range(len(chambers)))
        ax.set_xticklabels(chambers)
        ax.set_xlim(-0.6, len(chambers) - 0.2)
        ax.set_title(title, fontsize=9)
        ax.grid(axis="y", color="0.92")
        if key in ("cpk", "ppk", "lot_mean_cpk"):
            ax.axhline(1.33, color="0.5", lw=0.8, ls=":")
            ax.axhline(1.0, color="#C44E52", lw=0.8, ls=":")
        if key == "mean":
            tol = a.mean_match_tolerance
            ax.axhspan(-tol, tol, color="0.9", zorder=0)
    n = len({r["seed"] for r in rows})
    fig.suptitle(
        f"{result.config.case.title} - {n} seeds (dots: seeds; bar: IQR; line: 2.5-97.5 %; "
        "white: median). Grey band: mean-match tolerance; dotted: Cpk/Ppk 1.33 and 1.0",
        fontsize=9.5,
    )
    fig.tight_layout()
    fig.savefig(path, dpi=110, metadata=PNG_META)
    plt.close(fig)


def _canonical_yield_ci_sentence(result: CaseResult) -> str:
    if result.canonical is None:
        return ""
    parts = []
    for k in result.canonical.rows:
        parts.append(
            f"{k['chamber_id']} {_yield_pct(k['wafer_yield'], 2)}: cluster-aware "
            f"[{_yield_pct(k['wafer_yield_ci95_lo'], 2)}, "
            f"{_yield_pct(k['wafer_yield_ci95_hi'], 2)}]"
            f" (DEFF {_fmt(k['wafer_yield_design_effect'], 2)}) vs Wilson "
            f"[{_yield_pct(k['wafer_yield_wilson_ci95_lo'], 2)}, "
            f"{_yield_pct(k['wafer_yield_wilson_ci95_hi'], 2)}]"
        )
    return f" Canonical seed {result.canonical.seed}: " + "; ".join(parts) + "."


def readme_comparison(result: CaseResult) -> str:
    cfg = result.config
    a = ChamberComparisonAnalysis.model_validate(cfg.analysis)
    s = result.summary
    ch = s["chambers"]
    c = s["comparison"]
    ref, comp = a.reference_chamber_id, a.comparison_chamber_id
    n_seeds = s["n_seeds"]
    h = cfg.simulation.hierarchy
    lines = [
        f"# {cfg.case.title}",
        "",
        "Generated by `make cases` (scripts/reproduce_cases.py) from "
        f"`{result.summary_document()['config_path']}` - do not edit by hand.",
        "",
        f"**Question.** {cfg.case.question}",
        "",
        f"**Scenario.** No fault events. {a.tool_id}/{ref} (process sigma x"
        f"{ch[ref]['process_sigma_multiplier']}) vs {a.tool_id}/{comp} (x"
        f"{ch[comp]['process_sigma_multiplier']}, ADR 0004 `process_sigma_multiplier`: lot and "
        f"wafer sigma scaled, site noise not), {h.n_lots} lots x {h.lot_size_wafers} wafers x "
        f"{h.sites_per_wafer} sites per chamber. Spec on {a.metric}: {a.spec.lsl:g}-"
        f"{a.spec.usl:g} nm per site reading; a wafer passes when all its sites pass, a lot "
        f"when >= {_pct(a.lot_pass_threshold)} of its wafers pass.",
        "",
        "**Capability level.** The spec limits apply to individual site readings, so "
        "capability is computed on site readings: Cp/Cpk with the within-lot sigma (pooled "
        "standard deviation of the readings around their lot mean - wafer and site variation, "
        "no lot-to-lot), Pp/Ppk with the overall standard deviation of all readings. Indices "
        "on lot means against the same per-site limits (shown as `lot_mean_cpk`) mix levels: "
        "a lot mean averages away the wafer and site spread that the per-site spec sees "
        "(the 2026-11-05 review caveat), which is why this case does not use lot means. Cpk "
        "is above Ppk because the within-lot sigma leaves out the lot-to-lot component, a "
        "modeled source of overall variation. Ppk summarizes site-level capability; the "
        "wafer and lot yields below are counted from simulated readings and pass rules, "
        "not predicted from Ppk alone.",
        "",
        f"## Multi-seed results ({n_seeds} seeds {cfg.seeds.summary[0]}-"
        f"{cfg.seeds.summary[-1]}; citable)",
        "",
        "Median (IQR) [2.5 to 97.5 %] over seeds.",
        "",
        f"| KPI | {ref} | {comp} |",
        "|---|---|---|",
    ]

    def cell(d: dict[str, Any], nd: int = 2, pct: bool = False) -> str:
        if pct:
            return (
                f"{_med_pct(d, nd)} [{_yield_pct(d['p2_5'], nd)} to {_yield_pct(d['p97_5'], nd)}]"
            )
        return f"{_med(d, nd)} [{_fmt(d['p2_5'], nd)} to {_fmt(d['p97_5'], nd)}]"

    for key, label, nd, pct in (
        ("mean", "mean (nm)", 1, False),
        ("sigma_within", "sigma within-lot (nm)", 2, False),
        ("sigma_overall", "sigma overall (nm)", 2, False),
        ("cp", "Cp", 2, False),
        ("cpk", "Cpk", 2, False),
        ("pp", "Pp", 2, False),
        ("ppk", "Ppk", 2, False),
        ("lot_mean_cpk", "Cpk on lot means (naive, not valid vs per-site spec)", 2, False),
        ("wafer_yield", "wafer yield", 2, True),
        ("lot_yield", "lot yield", 2, True),
    ):
        lines.append(
            f"| {label} | {cell(ch[ref][key], nd, pct)} | {cell(ch[comp][key], nd, pct)} |"
        )
    lines += [
        "",
        f"| comparison ({comp} vs {ref}) | value |",
        "|---|---|",
        f"| mean difference (nm) | {cell(c['mean_diff'], 2)} |",
        f"| sigma ratio, overall | {cell(c['sigma_ratio_overall'], 2)} |",
        f"| sigma ratio, within-lot | {cell(c['sigma_ratio_within'], 2)} |",
        f"| Ppk difference | {cell(c['ppk_diff'], 2)} |",
        f"| Cpk difference | {cell(c['cpk_diff'], 2)} |",
        f"| wafer yield difference | {cell(c['wafer_yield_diff'], 2, True)} |",
        f"| lot yield difference | {cell(c['lot_yield_diff'], 2, True)} |",
        f"| seeds with means within +/-{_fmt(c['mean_match_tolerance'])} nm | "
        f"{c['means_within_tolerance']['count']}/{n_seeds} |",
        f"| seeds where Welch's t test on lot means is not significant (alpha "
        f"{c['welch_alpha']}) | {c['welch_not_significant']['count']}/{n_seeds} |",
        f"| seeds where {comp} has the lower Ppk | "
        f"{c['comparison_lower_ppk']['count']}/{n_seeds} |",
        f"| seeds where {comp} has the lower wafer yield | "
        f"{c['comparison_lower_wafer_yield']['count']}/{n_seeds} |",
        f"| seeds with matched means AND lower {comp} Ppk | "
        f"{c['means_matched_and_ppk_lower']['count']}/{n_seeds} |",
        "",
        "## Conclusion",
        "",
    ]
    matched = c["means_within_tolerance"]["rate"] or 0.0
    lower = c["comparison_lower_ppk"]["rate"] or 0.0
    if matched >= 0.5 and lower >= 0.5:
        verdict = (
            f"- **Means similar, capability and yield differ.** In "
            f"{c['means_within_tolerance']['count']}/{n_seeds} seeds the chamber means are "
            f"within {_fmt(c['mean_match_tolerance'])} nm (median difference "
            f"{_fmt(c['mean_diff']['median'], 2)} nm). Welch's test on lot means is not "
            f"significant in {c['welch_not_significant']['count']}/{n_seeds} seeds; this "
            f"is not evidence of equivalence. {comp} has "
            f"the lower Ppk in {c['comparison_lower_ppk']['count']}/{n_seeds} seeds (median "
            f"{_fmt(ch[comp]['ppk']['median'], 2)} vs {_fmt(ch[ref]['ppk']['median'], 2)}, "
            f"overall sigma ratio {_fmt(c['sigma_ratio_overall']['median'], 2)})."
        )
    else:
        verdict = (
            "- **The design intent is not reproduced cleanly:** means within tolerance in "
            f"{_pct(matched)} of seeds, {comp} with the lower Ppk in {_pct(lower)}."
        )
    lines += [
        verdict,
        "- Empirical yields in this simulation: median wafer yield "
        f"{_yield_pct(ch[ref]['wafer_yield']['median'], 2)}"
        f" vs {_yield_pct(ch[comp]['wafer_yield']['median'], 2)}, lot yield "
        f"{_yield_pct(ch[ref]['lot_yield']['median'], 0)} vs "
        f"{_yield_pct(ch[comp]['lot_yield']['median'], 0)}. The configured lot rule "
        f"requires at least {_pct(a.lot_pass_threshold)} of its wafers to pass. "
        "How failures cluster within lots also affects the lot yield.",
        f"- Lot-mean indices against the per-site spec read differently: Cpk on lot means "
        f"{_fmt(ch[ref]['lot_mean_cpk']['median'], 2)} vs "
        f"{_fmt(ch[comp]['lot_mean_cpk']['median'], 2)}, against site-level Ppk "
        f"{_fmt(ch[ref]['ppk']['median'], 2)} vs {_fmt(ch[comp]['ppk']['median'], 2)}. "
        "Here the multiplier also scales the lot-to-lot sigma, so lot means still show the "
        "difference; a chamber whose extra variance were only within-lot would look the same "
        "as its sibling on lot means. Only the site-level numbers match the spec's level.",
        "- The per-seed wafer-yield intervals (results.csv, canonical KPIs) treat lots as "
        "clusters: wafers of a lot share the lot effect, so `wafer_yield_ci95_lo/hi` is the "
        "design-effect-adjusted Wilson interval (n_eff = n / DEFF, DEFF = 1 + (m - 1) ICC, ICC "
        "from the lot pass fractions). The naive Wilson interval that treats wafers as "
        "independent is kept as `wafer_yield_wilson_ci95_lo/hi` for comparison."
        + _canonical_yield_ci_sentence(result)
        + " The seed-to-seed spread above remains the headline uncertainty.",
    ]
    if result.manifest["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in result.manifest["warnings"]]
    lines += [
        "",
        "## Files",
        "",
        "- `summary.json` - multi-seed statistics, canonical-seed KPIs, manifests, config",
        "- `manifest.json` - run manifest (evidence/case-manifest.schema.json)",
        "- `results.csv` - one row per seed x chamber (comparison columns `pair_*` repeated "
        "on both rows of a seed)",
        "- `figures/canonical_run.png` - canonical seed "
        f"{result.canonical.seed if result.canonical else 'n/a'}: site readings, lot means "
        "and spec limits per chamber, with histograms (demo only)",
        "- `figures/capability_comparison.png` - mean, Cpk, Ppk, lot-mean Cpk, wafer and lot "
        "yield over the summary seeds",
        "",
    ]
    return "\n".join(lines)


def write_comparison_outputs(result: CaseResult, out: Path) -> None:
    if result.canonical is not None:
        figure_comparison_canonical(result, out / "figures" / "canonical_run.png")
    figure_comparison_summary(result, out / "figures" / "capability_comparison.png")
    (out / "README.md").write_text(readme_comparison(result), encoding="utf-8")


# --------------------------------------------------------------------------- case 3 outputs


def _the_degradation(result: CaseResult) -> Any:
    a = DegradationRecoveryAnalysis.model_validate(result.config.analysis)
    return a, next(f for f in result.config.simulation.faults if f.event_id == a.fault_event_id)


def figure_degradation_canonical(result: CaseResult, path: Path) -> None:
    canon = result.canonical
    assert canon is not None and canon.faulted_series is not None
    assert canon.sibling_series is not None
    a, fault = _the_degradation(result)
    start = result.config.simulation.start_time
    onset_h = hours_since(start, fault.onset)
    maint_h = hours_since(start, fault.recovery_action.timestamp)
    breach = canon.extra["breach_timestamp"]
    combos = [(m, lt) for m in a.methods for lt in a.limit_types]
    n1 = a.phase_i_n_lots

    fig, axes = plt.subplots(
        4, 1, figsize=(11, 9.5), sharex=True, gridspec_kw={"height_ratios": [3.2, 1.4, 2.2, 1.4]}
    )
    panels = [
        (a.faulted_chamber_id, canon.faulted_series, 0, "degrading, maintained"),
        (a.sibling_chamber_id, canon.sibling_series, 1, "healthy sibling"),
    ]
    for chamber, series, which, label in panels:
        ax, raster = axes[2 * which], axes[2 * which + 1]
        x = [hours_since(start, t) for t in series["timestamp"]]
        if which == 0:
            site = _sites(canon.observations, a.tool_id, chamber, a.metric)
            ax.scatter(
                [hours_since(start, t) for t in site["timestamp"]],
                site["value"],
                s=2,
                color="#4C72B0",
                alpha=0.08,
                lw=0,
                label="site readings",
            )
            cf = canon.extra["counterfactual_series"]
            cx = [hours_since(start, t) for t in cf["timestamp"]]
            keep = [i for i, h in enumerate(cx) if h >= maint_h - 1]
            ax.plot(
                [cx[i] for i in keep],
                cf["value"].iloc[keep],
                color="#C44E52",
                lw=1.0,
                ls="--",
                label="lot mean without maintenance (same seed)",
            )
            if breach is not None:
                bh = hours_since(start, breach)
                ax.axvline(bh, color="#8C1C13", lw=1.0, ls="-.")
                ax.text(
                    bh,
                    0.02,
                    " counterfactual yield breach",
                    transform=ax.get_xaxis_transform(),
                    fontsize=8,
                    color="#8C1C13",
                    va="bottom",
                )
        ax.plot(x, series["value"], color="0.15", lw=1.2, marker=".", ms=4, label="lot mean")
        for lim in (a.spec.lsl, a.spec.usl):
            ax.axhline(lim, **SPEC_STYLE)
        for axx in (ax, raster):
            axx.axvline(x[n1] - 0.5, color="0.4", lw=1, ls="--")
            axx.axvline(onset_h, color="#DD8452", lw=1, ls="-" if which == 0 else ":")
            axx.axvline(maint_h, color="#55A868", lw=1.6)
        for xpos, text, color in (
            (x[n1] - 0.5, " Phase I | Phase II", "0.3"),
            (onset_h, " degradation onset", "#DD8452"),
            (maint_h, " maintenance", "#2E7D32"),
        ):
            ax.text(
                xpos,
                1.02,
                text,
                transform=ax.get_xaxis_transform(),
                ha="left" if "Phase" not in text else "center",
                va="bottom",
                fontsize=8,
                color=color,
            )
        ax.set_ylabel(f"{a.metric} (nm)")
        ax.set_title(f"{chamber} ({label})", loc="left", fontsize=10, pad=14)
        ax.legend(loc="upper left", fontsize=7.5, frameon=False, markerscale=3)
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
                s=16,
            )
        raster.set_yticks(range(len(combos)))
        raster.set_yticklabels([f"{m} {lt}" for m, lt in combos], fontsize=7)
        raster.set_ylim(len(combos) - 0.5, -0.5)
        raster.set_ylabel("alarms", fontsize=8)
        raster.grid(axis="y", color="0.92")
    span = a.spec.usl - a.spec.lsl
    axes[0].set_ylim(a.spec.lsl - 0.3 * span, a.spec.usl + 0.3 * span)
    axes[-1].set_xlabel("hours since start (one lot per hour)")
    fig.suptitle(
        f"{result.config.case.title} - canonical seed {canon.seed} (demo run, not a statistic)",
        fontsize=11,
    )
    fig.tight_layout()
    fig.savefig(path, dpi=110, metadata=PNG_META)
    plt.close(fig)


def figure_degradation_before_after(result: CaseResult, path: Path) -> None:
    a, _ = _the_degradation(result)
    per_seed = {r["seed"]: r for r in result.rows if r["role"] == "summary"}
    rows = list(per_seed.values())
    windows = ("baseline", "degraded", "post_maintenance")
    panels = [
        ("ppk", "Ppk (site, overall sigma)"),
        ("cpk", "Cpk (site, within-lot sigma)"),
        ("wafer_yield", "wafer yield"),
        ("lot_yield", "lot yield"),
        ("dppm", "DPPM (defect_count)"),
    ]
    fig, axes = plt.subplots(1, len(panels), figsize=(13, 4.2))
    for ax, (key, title) in zip(axes, panels, strict=True):
        for i, w in enumerate(windows):
            _interval_strip(ax, i, [r[f"{w}_{key}"] for r in rows], WINDOW_COLORS[w])
        ax.set_xticks(range(len(windows)))
        ax.set_xticklabels(["baseline", "degraded", "after PM"], fontsize=8)
        ax.set_xlim(-0.6, len(windows) - 0.2)
        ax.set_title(title, fontsize=9)
        ax.grid(axis="y", color="0.92")
        if key in ("ppk", "cpk"):
            ax.axhline(1.33, color="0.5", lw=0.8, ls=":")
            ax.axhline(1.0, color="#C44E52", lw=0.8, ls=":")
    fig.suptitle(
        f"{result.config.case.title} - {a.faulted_chamber_id} before vs after maintenance, "
        f"{len(rows)} seeds (dots: seeds; bar: IQR; line: 2.5-97.5 %; white: median)",
        fontsize=9.5,
    )
    fig.tight_layout()
    fig.savefig(path, dpi=110, metadata=PNG_META)
    plt.close(fig)


def figure_lead_time(result: CaseResult, path: Path) -> None:
    a, _ = _the_degradation(result)
    combos = [(m, lt) for m in a.methods for lt in a.limit_types]
    rows = [r for r in result.rows if r["role"] == "summary"]
    fig, ax = plt.subplots(figsize=(9.5, 4.6))
    labels = []
    for i, (method, lt) in enumerate(combos):
        sel = [r for r in rows if r["method"] == method and r["limit_type"] == lt]
        vals = [r["lead_time_h"] for r in sel if r["lead_time_h"] is not None]
        _interval_strip(ax, i, vals, METHOD_COLORS[method])
        s = result.summary["detection"][method][lt]
        labels.append(
            f"{method}\n{lt}\ndet {s['detection']['count']}/{s['n_seeds']}\n"
            f"before breach {s['alarm_before_breach']['count']}/{s['n_seeds']}"
        )
    ax.axhline(0, color="#C44E52", lw=1)
    ax.set_xticks(range(len(combos)))
    ax.set_xticklabels(labels, fontsize=7.5)
    ax.set_xlim(-0.6, len(combos) - 0.2)
    ax.set_ylabel("lead time (h): counterfactual breach - first alarm")
    ax.set_title(
        f"{result.config.case.title} - alarm lead time over {len({r['seed'] for r in rows})} "
        "seeds\n(detected runs with a counterfactual breach; 0: alarm at the breach lot, "
        "< 0: after it)",
        fontsize=9.5,
    )
    ax.grid(axis="y", color="0.92")
    fig.tight_layout()
    fig.savefig(path, dpi=110, metadata=PNG_META)
    plt.close(fig)


def _rollback_line(det: dict[str, Any], a: Any) -> str:
    """ADR 0002 rollback check: missed runs whose first post-maintenance alarm came just
    after the maintenance (the detection window ends at the recovery action)."""
    window = det[next(iter(det))][a.limit_types[0]]["late_alarm_window_h"]
    counts = {
        f"{k} {lt}": det[k][lt]["missed_but_alarmed_just_after_maintenance"]
        for k in det
        for lt in det[k]
    }
    head = (
        "- **ADR 0002 rollback check:** missed runs whose first post-maintenance alarm came "
        f"within {_fmt(window)} h of the maintenance - "
    )
    if not any(counts.values()):
        return (
            head + "none for any method. No run is scored as missed only because its alarm "
            "landed just after the recovery action, so the strict detection window does not "
            "cost this case a detection a process engineer would call timely."
        )
    return (
        head
        + ", ".join(f"{k} {v}" for k, v in counts.items())
        + ". These runs are scored as missed although the chart alarmed right after the "
        "maintenance (for EWMA/CUSUM: the degradation seen too late; for I-MR: possibly "
        "chance) - the ADR 0002 rollback trigger asks for review."
    )


def readme_degradation(result: CaseResult) -> str:
    cfg = result.config
    a, fault = _the_degradation(result)
    s = result.summary
    cf = s["counterfactual"]
    win = s["windows"]
    ba = s["before_after"]
    n_seeds = s["n_seeds"]
    start = cfg.simulation.start_time
    onset_h = hours_since(start, fault.onset)
    maint_h = hours_since(start, fault.recovery_action.timestamp)
    others = [f for f in cfg.simulation.faults if f.event_id != fault.event_id]
    other_txt = "".join(
        f" A second degradation, {f.magnitude} per lot on {f.metric}, has the same onset "
        "and maintenance (it is what moves DPPM)."
        for f in others
    )
    lines = [
        f"# {cfg.case.title}",
        "",
        "Generated by `make cases` (scripts/reproduce_cases.py) from "
        f"`{result.summary_document()['config_path']}` - do not edit by hand.",
        "",
        f"**Question.** {cfg.case.question}",
        "",
        f"**Scenario.** {fault.fault_type} of {fault.magnitude} nm per lot processed on "
        f"{fault.metric} of {fault.tool_id}/{fault.chamber_id} from {onset_h:.0f} h, ended by "
        f"a `{fault.recovery_action.action_type}` recovery action at {maint_h:.0f} h "
        f"({maint_h - onset_h:.0f} lots later).{other_txt} Sibling {a.sibling_chamber_id} is "
        f"fault-free. {cfg.simulation.hierarchy.n_lots} lots per chamber, one per hour; "
        f"Phase I = first {a.phase_i_n_lots} lots. Spec {a.spec.lsl:g}-{a.spec.usl:g} nm per "
        f"site reading; a lot passes when >= {_pct(a.lot_pass_threshold)} of its wafers pass.",
        "",
        "**Lead time.** Alarm lead time = counterfactual breach time - first alarm time. The "
        "counterfactual is the same seed run without the recovery action (and "
        f"{a.counterfactual_extra_lots} extra lots): each chamber has its own random stream "
        "and every draw consumes a fixed number of variates (ADR 0002), so the two runs are "
        "identical up to the maintenance (checked on every seed) and afterwards differ only by "
        "the degradation the maintenance removed. The breach is the first lot at or after "
        "onset that fails the lot-pass rule in the counterfactual (secondary: the first lot "
        "whose lot mean leaves the spec). Only alarms while the fault is active count as "
        "detections (ADR 0002); alarms after the maintenance are `post_fault_alarms`.",
        "",
        f"## Multi-seed results ({n_seeds} seeds {cfg.seeds.summary[0]}-"
        f"{cfg.seeds.summary[-1]}; citable)",
        "",
        f"Counterfactual yield breach: median {_med(cf['breach_h_after_onset'], 1)} h after "
        f"onset [2.5 to 97.5 %: {_fmt(cf['breach_h_after_onset']['p2_5'])} to "
        f"{_fmt(cf['breach_h_after_onset']['p97_5'])}]; maintenance is at "
        f"{_fmt(cf['maintenance_h_after_onset'])} h, so the breach would have come before the "
        f"maintenance in {cf['breach_before_maintenance']['count']}/{n_seeds} seeds (those "
        f"seeds lose yield in the real run too). Censored (no breach in the horizon): "
        f"{cf['breach_censored']['count']}/{n_seeds}. Lot mean outside spec: median "
        f"{_fmt(cf['mean_breach_h_after_onset']['median'])} h after onset "
        f"({cf['mean_breach_censored']['count']} censored).",
        "",
        "| method | limits | detected before PM | delay median (h) | lead time median (IQR) "
        "(h) | alarm before breach | sibling any-alarm | post-PM alarms (mean) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for method, by_lt in s["detection"].items():
        for lt, e in by_lt.items():
            lines.append(
                f"| {method} | {lt} | {e['detection']['count']}/{e['n_seeds']} | "
                f"{_fmt(e['detection_delay_h']['median'])} | {_med(e['lead_time_h'], 1)} | "
                f"{e['alarm_before_breach']['count']}/{e['n_seeds']} | "
                f"{_pct(e['sibling_false_alarm']['rate'])} | "
                f"{_fmt(e['post_fault_alarms_mean'], 2)} |"
            )
    lines += [
        "",
        f"{a.faulted_chamber_id} per window, median (IQR):",
        "",
        "| KPI | baseline (before onset) | degraded (onset to PM) | after PM | after PM - "
        "degraded |",
        "|---|---|---|---|---|",
    ]
    for key, label, nd in (
        ("mean", "mean (nm)", 1),
        ("ppk", "Ppk", 2),
        ("cpk", "Cpk", 2),
        ("wafer_yield", "wafer yield", 2),
        ("lot_yield", "lot yield", 1),
        ("dppm", "DPPM", 0),
    ):
        fmt = _med_pct if "yield" in key else _med
        lines.append(
            f"| {label} | {fmt(win['baseline'][key], nd)} | {fmt(win['degraded'][key], nd)} | "
            f"{fmt(win['post_maintenance'][key], nd)} | "
            f"{fmt(ba['post_minus_degraded'][key], nd)} |"
        )
    det = s["detection"]

    def best(lt: str) -> tuple[str, dict[str, Any]]:
        return max(
            ((m, det[m][lt]) for m in det if lt in det[m]),
            key=lambda c: c[1]["alarm_before_breach"]["rate"] or 0.0,
        )

    lines += ["", "## Conclusion", ""]
    for lt in a.limit_types:
        m, e = best(lt)
        worst = min(det, key=lambda k: det[k][lt]["alarm_before_breach"]["rate"] or 0.0)
        we = det[worst][lt]
        lines.append(
            f"- **{lt.capitalize()} limits:** {m} alarms before the counterfactual breach most "
            f"often ({e['alarm_before_breach']['count']}/{n_seeds} seeds, median lead time "
            f"{_fmt(e['lead_time_h']['median'])} h); {worst} least often "
            f"({we['alarm_before_breach']['count']}/{n_seeds}, detected before maintenance in "
            f"{we['detection']['count']}/{n_seeds}). Sibling any-alarm rates: "
            + ", ".join(f"{k} {_pct(det[k][lt]['sibling_false_alarm']['rate'])}" for k in det)
            + "."
        )
    lines += [
        f"- **Recovery shows in capability, not only in the alarm:** Ppk "
        f"{_fmt(win['degraded']['ppk']['median'], 2)} while degraded vs "
        f"{_fmt(win['post_maintenance']['ppk']['median'], 2)} after maintenance (baseline "
        f"{_fmt(win['baseline']['ppk']['median'], 2)}); higher after maintenance in "
        f"{ba['post_ppk_above_degraded']['count']}/{n_seeds} seeds. DPPM "
        f"{_fmt(win['degraded']['dppm']['median'], 0)} -> "
        f"{_fmt(win['post_maintenance']['dppm']['median'], 0)}. Cpk (within-lot sigma) "
        f"stays at {_fmt(win['degraded']['cpk']['median'], 2)} while degraded: the drift is "
        "a between-lot effect the within-lot sigma does not see, so Cpk drops only through "
        "the mean shift - another reason to read Ppk here.",
        f"- **Yield barely moves at the window level** (median wafer yield "
        f"{_yield_pct(win['degraded']['wafer_yield']['median'], 2)} degraded vs "
        f"{_yield_pct(win['post_maintenance']['wafer_yield']['median'], 2)} after PM, lot "
        f"yield {_yield_pct(win['degraded']['lot_yield']['median'], 0)} vs "
        f"{_yield_pct(win['post_maintenance']['lot_yield']['median'], 0)}): in most seeds the "
        "maintenance comes before the counterfactual breach, so the yield loss it prevents "
        "is not in the real run at all; that is what the lead time measures.",
        "- **After maintenance the charts do not clear at once.** Mean post-PM alarms per "
        "run: "
        + ", ".join(
            f"{k} {lt} {_fmt(det[k][lt]['post_fault_alarms_mean'], 1)}"
            for k in det
            for lt in det[k]
        )
        + f" (of {cfg.simulation.hierarchy.n_lots - int(maint_h)} post-PM lots). EWMA and "
        "CUSUM carry memory, and the CUSUM is not reset after an alarm, so it keeps alarming "
        "until its sum decays; an engineer would reset the chart at the maintenance. These "
        "alarms are not credited as detections (ADR 0002).",
        _rollback_line(det, a),
        f"- Rates over {n_seeds} seeds carry wide intervals (95 % Wilson intervals in "
        "summary.json); differences of a few seeds are not meaningful.",
    ]
    if result.manifest["warnings"]:
        lines += ["", "## Warnings", ""] + [f"- {w}" for w in result.manifest["warnings"]]
    lines += [
        "",
        "## Files",
        "",
        "- `summary.json` - multi-seed statistics, canonical-seed KPIs, manifests, config",
        "- `manifest.json` - run manifest (evidence/case-manifest.schema.json)",
        "- `results.csv` - one row per seed x method x limit type; seed-level columns "
        "(counterfactual breach, per-window capability/yield/DPPM) repeated on each row",
        "- `figures/canonical_run.png` - canonical seed "
        f"{result.canonical.seed if result.canonical else 'n/a'}: site readings, lot means, "
        "the no-maintenance counterfactual, spec limits, Phase I/II boundary, onset, "
        "maintenance, breach and every chart's alarms (demo only)",
        "- `figures/before_after.png` - Ppk, Cpk, wafer/lot yield and DPPM per window over "
        "the summary seeds",
        "- `figures/lead_time_distribution.png` - alarm lead time per method and limit type",
        "",
    ]
    return "\n".join(lines)


def write_degradation_outputs(result: CaseResult, out: Path) -> None:
    if result.canonical is not None:
        figure_degradation_canonical(result, out / "figures" / "canonical_run.png")
    figure_degradation_before_after(result, out / "figures" / "before_after.png")
    figure_lead_time(result, out / "figures" / "lead_time_distribution.png")
    (out / "README.md").write_text(readme_degradation(result), encoding="utf-8")


KIND_OUTPUTS: dict[str, Callable[[CaseResult, Path], None]] = {
    "detection_comparison": write_detection_outputs,
    "chamber_comparison": write_comparison_outputs,
    "degradation_recovery": write_degradation_outputs,
}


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
    KIND_OUTPUTS[result.config.case.kind](result, out)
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
