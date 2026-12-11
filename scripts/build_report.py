"""Build the technical report from generated evidence only.

Inputs (and nothing else for numbers):
  evidence/validation-summary.json          (make validate)
  cases/*/summary.json                      (make cases; carries its own manifest)
  cases/*/figures/*.png                     (referenced in place)
  evidence/secom-audit.json                 (optional, external validation)
  evidence/lam9600-comparison.json          (optional, external validation)
ADRs under docs/adr/ are read for the assumptions appendix (prose, no numbers).

Output: docs/report/report.md and docs/report/report.html (stdlib-only converter).
Deterministic: no wall-clock timestamps; the only times shown are copied from evidence.
Exit code 1 with a clear message when no evidence exists.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent

SYNTHETIC_STATEMENT = (
    "All data in the case studies is **synthetic**, produced by the FabTwin simulator from "
    "version-controlled configs. It is a hierarchical random-effects model with injected, "
    "known faults; it is not calibrated to, and cannot represent, a real fab. Numbers "
    "describe how analysis methods behave on this simulator under stated assumptions, not "
    "how they would perform on production data."
)

ASSUMPTIONS = [
    "Normal, independent random effects at lot, wafer and site level (sigmas in the case config).",
    "Phase I data are in control and i.i.d. at the lot level; limits are estimated from "
    "a short Phase I (see ADR 0003).",
    "Faults are single, known, injected events; ground truth onset is exact.",
    "Multi-seed summaries use independent seeds; intervals are 95 % Wilson intervals for "
    "proportions and empirical quantiles for delays. Small seed counts give wide intervals.",
    "Detection counts alarms inside a scoring window (ADR 0002); alarms very soon after "
    "onset can be chance alarms and are reported separately.",
]

LIMITATIONS = [
    "Synthetic only: no real tool, recipe, sensor drift, metrology error model, "
    "or operational process is represented.",
    "Single metric per chart in the cases; the multivariate monitors are validated "
    "separately and not part of case 1.",
    "Conclusions about relative method performance hold only for the configured fault "
    "magnitude, noise levels and Phase I length.",
    "Seed counts are modest; rates near 0 or 1 have wide confidence intervals.",
    "The canonical single-seed run is a demonstration, not evidence of performance.",
    "Wafers of a lot share the lot effect, so a plain Wilson interval on wafer yield is too "
    "narrow. The wafer-yield interval is therefore design-effect-adjusted with lots as "
    "clusters (n_eff = n / DEFF, DEFF = 1 + (m - 1) ICC, ICC by one-way ANOVA on the lot "
    "pass fractions; about 94 % coverage in a clustered simulation where plain Wilson gives "
    "74 %, tests/unit/test_yields.py); the plain Wilson interval is still shown for "
    "comparison. The ICC is estimated from one run's lots, so it is itself noisy, and the "
    "spread across seeds stays the headline uncertainty.",
    "Control charts are not reset at maintenance (Case 3), so a chart can keep alarming "
    "after the process has recovered.",
    "Maintenance in Case 3 is a fixed PM slot, not triggered by an alarm; lead times are "
    "measured against that slot and the counterfactual breach.",
]


VS = "evidence/validation-summary.json"


class EvidenceError(Exception):
    """Raised when required evidence is missing or malformed."""


# ---------------------------------------------------------------- formatting
def _f(x: Any, nd: int = 2) -> str:
    if x is None:
        return "n/a"
    if isinstance(x, bool):
        return str(x)
    if isinstance(x, (int, float)):
        if not isinstance(x, float):
            return str(x)
        s = f"{x:.{nd}f}"
        # strip trailing zeros only after a decimal point ("10" with nd=0 must stay "10")
        return s.rstrip("0").rstrip(".") if "." in s else s
    return str(x)


def _rel(p: Path, root: Path) -> str:
    try:
        return p.relative_to(root).as_posix()
    except ValueError:
        return p.as_posix()


def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text())
    except (OSError, json.JSONDecodeError) as e:
        raise EvidenceError(f"cannot read evidence file {path}: {e}") from e
    if not isinstance(data, dict):
        raise EvidenceError(f"evidence file {path} is not a JSON object")
    return data


def _flatten_numeric(obj: Any, prefix: str = "") -> list[tuple[str, float]]:
    out: list[tuple[str, float]] = []
    if isinstance(obj, bool):
        return out
    if isinstance(obj, (int, float)):
        out.append((prefix, float(obj)))
    elif isinstance(obj, dict):
        for k, v in obj.items():
            out += _flatten_numeric(v, f"{prefix}.{k}" if prefix else str(k))
    elif isinstance(obj, list):
        for i, v in enumerate(obj):
            out += _flatten_numeric(v, f"{prefix}[{i}]")
    return out


# ---------------------------------------------------------------- case renderers
def render_detection_comparison(summary: dict[str, Any], src: str) -> list[str]:
    s = summary["summary"]
    lines = [
        "Detection of the injected drift on the faulted chamber; sibling false-alarm = share "
        "of runs in which the healthy sibling chart alarms at least once in Phase II "
        "(the event the calibration targets). Multi-seed summary, safe to cite.",
        "",
        "| method / limits | detected | detection rate [95% CI] | median delay h (IQR) "
        "| sibling false-alarm rate [95% CI] | limit multiplier | source (JSON path) |",
        "|---|---|---|---|---|---|---|",
    ]
    for method, by_limit in s.items():
        for limit, r in by_limit.items():
            det, dl, sib = r["detection"], r["detection_delay_h"], r["sibling_false_alarm"]
            path = f"`{src}` `summary.{method}.{limit}`"
            lines.append(
                f"| {method} {limit} | {det['count']}/{det['n']} "
                f"| {_f(det['rate'])} [{_f(det['ci95'][0])}, {_f(det['ci95'][1])}] "
                f"| {_f(dl['median'])} ({_f(dl['q25'])}-{_f(dl['q75'])}) "
                f"| {_f(sib['rate'])} [{_f(sib['ci95'][0])}, {_f(sib['ci95'][1])}] "
                f"| {_f(r.get('limit_multiplier'))} | {path} |"
            )
    lines += [
        "",
        "Field paths within each row's source: `detection.count|n|rate|ci95`, "
        "`detection_delay_h.median|q25|q75`, `sibling_false_alarm.rate|ci95`, "
        "`limit_multiplier`.",
        "",
        "Detections within the chance window after onset (credited as detections, reported "
        "separately):",
        "",
        "| method / limits | detections within chance window | window h | source |",
        "|---|---|---|---|",
    ]
    for method, by_limit in s.items():
        for limit, r in by_limit.items():
            lines.append(
                f"| {method} {limit} | {r['detections_within_chance_window']} "
                f"| {_f(r['chance_window_h'])} "
                f"| `{src}` `summary.{method}.{limit}.detections_within_chance_window` |"
            )
    checks = [
        (m, lim, r["calibration_check"])
        for m, bl in s.items()
        for lim, r in bl.items()
        if "calibration_check" in r
    ]
    if checks:
        lines += ["", "Calibration check (target inside the 95% interval of the sibling rate):", ""]
        lines += ["| method | target | inside CI | source |", "|---|---|---|---|"]
        for m, lim, c in checks:
            lines.append(
                f"| {m} {lim} | {_f(c['target'])} | {c['target_inside_sibling_ci95']} "
                f"| `{src}` `summary.{m}.{lim}.calibration_check` |"
            )
    canon = summary.get("canonical", {})
    rows = canon.get("kpis") or []
    if rows:
        lines += [
            "",
            f"**DEMO ONLY - single canonical seed {canon.get('seed')}.** Not multi-seed; "
            "never quote these as results.",
            "",
            "| method / limits | detected | delay h | source |",
            "|---|---|---|---|",
        ]
        for i, k in enumerate(rows):
            lines.append(
                f"| {k['method']} {k['limit_type']} | {k['detected']} "
                f"| {_f(k['detection_delay_h'])} | `{src}` `canonical.kpis[{i}]` |"
            )
    return lines


def render_generic(summary: dict[str, Any], src: str) -> list[str]:
    """Fallback KPI table from the numeric fields of summary['summary'] (or the file)."""
    body = summary.get("summary", {k: v for k, v in summary.items() if k != "config"})
    base = "summary" if "summary" in summary else ""
    rows = _flatten_numeric(body, base)
    lines = [
        "Generic rendering (no specific renderer for this case kind): numeric fields of the "
        "summary, each with its JSON path.",
        "",
        "| field | value | source |",
        "|---|---|---|",
    ]
    for path, v in rows:
        lines.append(f"| `{path}` | {_f(v, 6)} | `{src}` `{path}` |")
    if not rows:
        lines.append("| (no numeric fields) | | |")
    return lines


def _band(d: dict[str, Any]) -> str:
    return f"{_f(d['median'])} [{_f(d['p2_5'])}, {_f(d['p97_5'])}]"


def _prop(r: dict[str, Any]) -> str:
    return f"{r['count']}/{r['n']} = {_f(r['rate'])} [{_f(r['ci95'][0])}, {_f(r['ci95'][1])}]"


def render_chamber_comparison(summary: dict[str, Any], src: str) -> list[str]:
    s = summary["summary"]
    lines = [
        f"Two chambers of one tool on `{s['metric']}` (spec {_f(s['spec']['lsl'])}-"
        f"{_f(s['spec']['usl'])}), {s['n_seeds']} independent seeds. Cells show the median "
        "across seeds with the 2.5%-97.5% seed spread in brackets (spread across seeds, not a "
        "confidence interval). Cp/Cpk use within-lot sigma; Pp/Ppk overall sigma; capability is "
        f"at site level ({s['capability_level']}).",
        "",
        "| chamber | role | sigma mult. | mean | sigma within | sigma overall | Cp | Cpk | Pp "
        "| Ppk "
        "| wafer yield | lot yield | source (JSON path) |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for cid, c in s["chambers"].items():
        lines.append(
            f"| {cid} | {c['chamber_role']} | {_f(c['process_sigma_multiplier'])} "
            f"| {_band(c['mean'])} | {_band(c['sigma_within'])} | {_band(c['sigma_overall'])} "
            f"| {_band(c['cp'])} | {_band(c['cpk'])} | {_band(c['pp'])} | {_band(c['ppk'])} "
            f"| {_band(c['wafer_yield'])} | {_band(c['lot_yield'])} "
            f"| `{src}` `summary.chambers.{cid}` |"
        )
    cmp_ = s["comparison"]
    lines += [
        "",
        "Chamber comparison (comparison chamber minus reference chamber):",
        "",
        "| quantity | value | source (JSON path) |",
        "|---|---|---|",
        f"| mean difference, median [seed spread] | {_band(cmp_['mean_diff'])} "
        f"| `{src}` `summary.comparison.mean_diff` |",
        f"| means within tolerance ({_f(cmp_['mean_match_tolerance'])}) "
        f"| {_prop(cmp_['means_within_tolerance'])} "
        f"| `{src}` `summary.comparison.means_within_tolerance` |",
        f"| Welch test not significant (alpha {_f(cmp_['welch_alpha'])}) "
        f"| {_prop(cmp_['welch_not_significant'])} "
        f"| `{src}` `summary.comparison.welch_not_significant` |",
        f"| overall sigma ratio | {_band(cmp_['sigma_ratio_overall'])} "
        f"| `{src}` `summary.comparison.sigma_ratio_overall` |",
        f"| within sigma ratio | {_band(cmp_['sigma_ratio_within'])} "
        f"| `{src}` `summary.comparison.sigma_ratio_within` |",
    ]
    for key, label in (
        ("cpk_diff", "Cpk difference"),
        ("ppk_diff", "Ppk difference"),
        ("wafer_yield_diff", "wafer yield difference"),
        ("lot_yield_diff", "lot yield difference"),
    ):
        if isinstance(cmp_.get(key), dict) and "median" in cmp_[key]:
            lines.append(f"| {label} | {_band(cmp_[key])} | `{src}` `summary.comparison.{key}` |")
    for key, label in (
        ("comparison_lower_ppk", "comparison chamber has the lower Ppk"),
        ("comparison_lower_cpk", "comparison chamber has the lower Cpk"),
        ("means_matched_and_ppk_lower", "means matched but Ppk lower"),
    ):
        if isinstance(cmp_.get(key), dict) and "rate" in cmp_[key]:
            lines.append(f"| {label} | {_prop(cmp_[key])} | `{src}` `summary.comparison.{key}` |")
    lines += [
        "",
        "Reading: in this simulator the comparison chamber has a larger process sigma by "
        "construction, so a similar mean can hide lower capability and lower yield; the "
        "mean-match row counts seeds within the stated tolerance. The Welch row counts "
        "seeds without a significant mean difference; that does not establish "
        "equivalence. The capability and empirical yield rows are reported separately.",
    ]
    canon = summary.get("canonical", {})
    rows = canon.get("kpis") or []
    if rows:
        lines += [
            "",
            f"**DEMO ONLY - single canonical seed {canon.get('seed')}.** The wafer-yield "
            "interval treats lots as clusters (design-effect-adjusted Wilson, DEFF shown); "
            "the plain Wilson interval, which treats wafers as independent and is too "
            "narrow, is shown for comparison. Lots are the independent units, so lot yield "
            "keeps a plain Wilson interval. Never quote these as results.",
            "",
            "| chamber | mean | sigma within | sigma overall | Cpk | Ppk "
            "| wafer yield [95% CI, lots as clusters] | DEFF | plain Wilson (too narrow) "
            "| lot yield [95% CI] | source |",
            "|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for i, k in enumerate(rows):
            lines.append(
                f"| {k['chamber_id']} | {_f(k['mean'])} | {_f(k['sigma_within'])} "
                f"| {_f(k['sigma_overall'])} | {_f(k['cpk'])} | {_f(k['ppk'])} "
                f"| {_f(k['wafer_yield'], 4)} [{_f(k['wafer_yield_ci95_lo'], 4)}, "
                f"{_f(k['wafer_yield_ci95_hi'], 4)}] "
                f"| {_f(k.get('wafer_yield_design_effect'))} "
                f"| [{_f(k.get('wafer_yield_wilson_ci95_lo'), 4)}, "
                f"{_f(k.get('wafer_yield_wilson_ci95_hi'), 4)}] "
                f"| {_f(k['lot_yield'])} [{_f(k['lot_yield_ci95_lo'])}, "
                f"{_f(k['lot_yield_ci95_hi'])}] | `{src}` `canonical.kpis[{i}]` |"
            )
    return lines


def render_degradation_recovery(summary: dict[str, Any], src: str) -> list[str]:
    s = summary["summary"]
    cf = s["counterfactual"]
    lines = [
        f"A degrading chamber (`{s['metric']}`, spec {_f(s['spec']['lsl'])}-"
        f"{_f(s['spec']['usl'])}) with a fixed preventive-maintenance slot "
        f"{_f(cf['maintenance_h_after_onset'])} h after onset; {s['n_seeds']} independent seeds. "
        "The counterfactual is the same seed without the maintenance. Spreads are seed "
        "quantiles (2.5%-97.5%), not confidence intervals. Maintenance is a fixed slot, not "
        "triggered by an alarm.",
        "",
        "Counterfactual breach versus maintenance:",
        "",
        "| quantity | value | source (JSON path) |",
        "|---|---|---|",
        f"| first yield breach, h after onset (median [seed spread]) "
        f"| {_band(cf['breach_h_after_onset'])} "
        f"| `{src}` `summary.counterfactual.breach_h_after_onset` |",
        f"| first lot-mean spec breach, h after onset | {_band(cf['mean_breach_h_after_onset'])} "
        f"| `{src}` `summary.counterfactual.mean_breach_h_after_onset` |",
        f"| maintenance, h after onset | {_f(cf['maintenance_h_after_onset'])} "
        f"| `{src}` `summary.counterfactual.maintenance_h_after_onset` |",
        f"| breach would have happened before the maintenance slot "
        f"| {_prop(cf['breach_before_maintenance'])} "
        f"| `{src}` `summary.counterfactual.breach_before_maintenance` |",
        f"| breach not reached within the run (censored) | {_prop(cf['breach_censored'])} "
        f"| `{src}` `summary.counterfactual.breach_censored` |",
        "",
        "Detection and lead time to the counterfactual yield breach. An alarm counts only if "
        "it comes before the breach; alarms after maintenance are not credited:",
        "",
        "| method / limits | detected | alarm before breach | lead time h (median [seed spread]) "
        "| lead time to mean breach h | sibling false-alarm | alarm after maintenance "
        "| source (JSON path) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for method, by_limit in s["detection"].items():
        for lim, r in by_limit.items():
            lt = r["lead_time_h"]
            lead = _band(lt) if lt.get("median") is not None else "n/a"
            ltm = r["lead_time_to_mean_breach_h"]
            lead_m = _band(ltm) if ltm.get("median") is not None else "n/a"
            lines.append(
                f"| {method} {lim} | {_prop(r['detection'])} | {_prop(r['alarm_before_breach'])} "
                f"| {lead} | {lead_m} | {_prop(r['sibling_false_alarm'])} "
                f"| {_prop(r['post_fault_any_alarm'])} "
                f"| `{src}` `summary.detection.{method}.{lim}` |"
            )
    lines += [
        "",
        "Unfavourable results are reported as they are: where the detected or "
        "alarm-before-breach share is low, the chart would often not have warned before the "
        "breach; read the detection and sibling false-alarm columns together for each limit "
        "type, since a higher detection share can come with more false alarms on the healthy "
        "sibling chamber.",
        "",
        f"Windows (baseline = before onset; degraded = onset to maintenance; post = after "
        f"maintenance). DPPM uses {s['dppm']['opportunities_per_wafer']} opportunities per "
        "wafer. Median across seeds [2.5%, 97.5%]:",
        "",
        "| window | mean | Cpk | Ppk | wafer yield | lot yield | DPPM | source (JSON path) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for w, k in s["windows"].items():
        lines.append(
            f"| {w} | {_band(k['mean'])} | {_band(k['cpk'])} | {_band(k['ppk'])} "
            f"| {_band(k['wafer_yield'])} | {_band(k['lot_yield'])} | {_band(k['dppm'])} "
            f"| `{src}` `summary.windows.{w}` |"
        )
    ba = s["before_after"]
    lines += [
        "",
        "Post-maintenance Ppk above the degraded-window Ppk in "
        f"{_prop(ba['post_ppk_above_degraded'])} "
        f"of seeds (`{src}` `summary.before_after.post_ppk_above_degraded`).",
        "",
        "| change | mean | Cpk | Ppk | wafer yield | lot yield | DPPM | source (JSON path) |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for name in ("post_minus_degraded", "post_minus_baseline"):
        k = ba[name]
        lines.append(
            f"| {name} | {_band(k['mean'])} | {_band(k['cpk'])} | {_band(k['ppk'])} "
            f"| {_band(k['wafer_yield'])} | {_band(k['lot_yield'])} | {_band(k['dppm'])} "
            f"| `{src}` `summary.before_after.{name}` |"
        )
    canon = summary.get("canonical", {})
    ck = canon.get("kpis") or []
    if ck:
        lines += [
            "",
            f"**DEMO ONLY - single canonical seed {canon.get('seed')}.** Not multi-seed; "
            "never quote these as results.",
            "",
            "| method / limits | detected | delay h | lead time h | alarm before breach | source |",
            "|---|---|---|---|---|---|",
        ]
        for i, k in enumerate(ck):
            lines.append(
                f"| {k['method']} {k['limit_type']} | {k['detected']} "
                f"| {_f(k['detection_delay_h'])} | {_f(k['lead_time_h'])} "
                f"| {k['alarm_before_breach']} | `{src}` `canonical.kpis[{i}]` |"
            )
    return lines


RENDERERS = {
    "detection_comparison": render_detection_comparison,
    "chamber_comparison": render_chamber_comparison,
    "degradation_recovery": render_degradation_recovery,
}


# ---------------------------------------------------------------- ADR digest
def adr_digest(root: Path) -> list[str]:
    lines: list[str] = []
    for p in sorted((root / "docs" / "adr").glob("[0-9]*.md")):
        if p.name.startswith("0000"):
            continue
        text = p.read_text()
        title = text.splitlines()[0].lstrip("# ").strip() if text else p.name
        status = re.search(r"\*\*Status:\*\*\s*(.+)", text)
        dec = re.search(r"## Decision\s*\n+(.+?)(?:\n\s*\n|\Z)", text, re.S)
        lines.append(
            f"- `{_rel(p, root)}` - **{title}** (status: {status.group(1) if status else '?'})"
        )
        if dec:
            lines.append(f"  - Decision: {' '.join(dec.group(1).split())}")
    return lines


# ---------------------------------------------------------------- external chapter
SECOM_METRICS = ("pr_auc", "lift", "roc_auc", "accuracy", "recall", "f1", "cost")


def _has(data: Any, *keys: str) -> bool:
    """True if the evidence has the structure a dedicated renderer expects; otherwise the
    generic field table is used rather than failing the whole report."""
    return isinstance(data, dict) and all(k in data for k in keys)


def render_secom(data: dict[str, Any], rel: str) -> list[str]:
    """SECOM audit: one row per variant x model (mean +/- sd over the CV folds), then the
    side-by-side contrasts the protocol asks for. Every number is read from `data`."""
    proto, d, triv, var = data["protocol"], data["data"], data["trivial"], data["variants"]
    cfg = proto["config"]
    lines = [
        f"Protocol `{proto['path']}` sha256 `{proto['sha256']}` "
        f"(conformant: {proto['conformant']}); data {d['n_rows']} runs x {d['n_features']} "
        f"features, {d['n_fail']} fails, prevalence {_f(d['prevalence'], 4)} "
        f"(`{rel}` `data`). Input file hashes: `evidence/secom-data.sha256`.",
        "",
        f"Repeated stratified {cfg['n_splits']}-fold x {cfg['n_repeats']}; "
        f"cost ratio FN:FP = {_f(cfg['cost_fn'], 0)}:{_f(cfg['cost_fp'], 0)}. "
        f"No-skill references: PR-AUC = prevalence {_f(triv['prevalence'], 4)}, "
        f"all-pass accuracy {_f(triv['all_pass_accuracy'], 4)}, all-pass cost "
        f"{_f(triv['all_pass_cost'], 4)} (`{rel}` `trivial`).",
        "",
        "Mean (sd) over folds; source of each row: "
        f"`{rel}` `variants.<variant>.<model>.summary.<metric>`.",
        "",
        "Thresholds: accuracy and cost use the cost threshold; recall and F1 use the "
        "separately selected F1 threshold. The wrong_accuracy row uses 0.5 for all "
        "threshold metrics; wrong_threshold_on_test selects thresholds on the test fold.",
        "",
        "| variant | model | " + " | ".join(SECOM_METRICS) + " |",
        "|---|---|" + "---|" * len(SECOM_METRICS),
    ]
    for vname, models in var.items():
        for mname, res in models.items():
            s = res["summary"]
            cells = [f"{_f(s[m]['mean'], 3)} ({_f(s[m]['std'], 3)})" for m in SECOM_METRICS]
            lines.append(f"| {vname} | {mname} | " + " | ".join(cells) + " |")

    def mean(v: str, m: str, metric: str) -> float:
        return float(var[v][m]["summary"][metric]["mean"])

    lines += ["", "What the wrong evaluations show (all numbers from the table above):", ""]
    if "wrong_accuracy" in var and "rf" in var["wrong_accuracy"]:
        lines.append(
            f"- **Accuracy:** the random forest at a 0.5 threshold scores accuracy "
            f"{_f(mean('wrong_accuracy', 'rf', 'accuracy'), 3)} and recall "
            f"{_f(mean('wrong_accuracy', 'rf', 'recall'), 3)}. "
            f"The separate all-pass baseline has accuracy {_f(triv['all_pass_accuracy'], 3)}."
        )
    if "correct" in var and "rf" in var["correct"]:
        lines.append(
            f"- **ROC-AUC vs PR-AUC:** the same honest random forest has ROC-AUC "
            f"{_f(mean('correct', 'rf', 'roc_auc'), 3)} but PR-AUC "
            f"{_f(mean('correct', 'rf', 'pr_auc'), 3)} against a no-skill "
            f"{_f(triv['prevalence'], 3)}; at the separately chosen F1 threshold recall is "
            f"{_f(mean('correct', 'rf', 'recall'), 3)}, precision "
            f"{_f(mean('correct', 'rf', 'precision'), 3)}."
        )
    if "wrong_leak_select" in var and "correct_select" in var:
        for m in var["wrong_leak_select"]:
            if m in var["correct_select"]:
                lines.append(
                    f"- **Supervised feature selection before CV ({m}):** PR-AUC "
                    f"{_f(mean('wrong_leak_select', m, 'pr_auc'), 3)} vs "
                    f"{_f(mean('correct_select', m, 'pr_auc'), 3)} with selection inside "
                    "each training fold."
                )
    if "wrong_leak_preprocess" in var and "correct" in var:
        for m in var["wrong_leak_preprocess"]:
            if m in var["correct"]:
                lines.append(
                    f"- **Unsupervised preprocessing before CV ({m}):** PR-AUC "
                    f"{_f(mean('wrong_leak_preprocess', m, 'pr_auc'), 3)} vs "
                    f"{_f(mean('correct', m, 'pr_auc'), 3)} (small effect, as expected for "
                    "label-free steps)."
                )
    if "wrong_threshold_on_test" in var and "correct" in var:
        for m in var["wrong_threshold_on_test"]:
            if m in var["correct"]:
                lines.append(
                    f"- **Threshold tuned on the test fold ({m}):** F1 "
                    f"{_f(mean('wrong_threshold_on_test', m, 'f1'), 3)} vs "
                    f"{_f(mean('correct', m, 'f1'), 3)} with the threshold chosen inside "
                    "the training fold."
                )
    return lines


LAM_METHODS = ("I-MR", "EWMA", "CUSUM", "PCA-T2", "PCA-SPE")


def render_lam9600(data: dict[str, Any], rel: str, root: Path) -> list[str]:
    """LAM 9600: one table per experiment (never pooled), classical vs calibrated limits,
    then the cross-experiment drift table. Every number is read from `data`."""
    lines = [
        f"Dataset: {data['dataset']}. Protocol: {data['protocol']}. Frozen config "
        "`configs/external/lam9600.toml` (hash in `evidence/lam9600-config.sha256`); input "
        "file hash in `evidence/lam9600-data.sha256`.",
        "",
        "Detection = share of faulty wafers flagged; false alarm (FA) = share of held-out normal "
        "wafers flagged (a per-wafer rate, not the family-wise rate the calibrated limits "
        f"target). Source of each row: `{rel}` "
        "`experiments[i].<limits>.methods.<method>`.",
        "",
    ]
    for exp in data["experiments"]:
        e = exp["experiment"]
        cl, ca = exp["classical"], exp["calibrated"]
        n_f = cl["methods"]["I-MR"]["n_faulty_scored"]
        n_n = cl["methods"]["I-MR"]["n_normal_scored"]
        lines += [
            f"**Experiment {e}** - {exp['n_normal']} normal + {exp['n_faulty']} faulty wafers; "
            f"Phase I = {cl['n_phase_i']} normal wafers; scored: {n_f} faulty, {n_n} normal "
            f"(one faulty wafer = {_f(1 / n_f, 2)} of the detection rate).",
            "",
            "| method | detection (classical) | FA (classical) | detection (calibrated) | "
            "FA (calibrated) |",
            "|---|---|---|---|---|",
        ]
        for m in LAM_METHODS:
            a, b = cl["methods"][m], ca["methods"][m]
            lines.append(
                f"| {m} | {_f(a['detection_rate'], 2)} | {_f(a['false_alarm_rate'], 2)} | "
                f"{_f(b['detection_rate'], 2)} | {_f(b['false_alarm_rate'], 2)} |"
            )
        st = exp.get("stationarity")
        if st:
            lines.append("")
            lines.append(
                f"Stationarity of the normal wafers (`{rel}` `experiments[i].stationarity`): "
                f"{st['sensors_shift_over_2_sigma']} of {st['n_sensors']} sensors have Phase II "
                f"normal means more than 2 Phase I sigmas from Phase I (median shift "
                f"{_f(st['phase_ii_normal_shift_sigma_median'], 2)} sigma); "
                f"{st['sensors_abs_time_corr_over_0_5']} sensors trend with run order "
                f"(|corr| > 0.5); median lag-1 autocorrelation "
                f"{_f(st['lag1_autocorr_median'], 2)} (white-noise bound about "
                f"{_f(st['white_noise_bound_95'], 2)}); "
                f"{st['phase_ii_normals_right_after_fault']} of "
                f"{st['n_phase_ii_normals']} scored normal wafers follow a faulty wafer."
            )
        pca = cl["methods"]["PCA-SPE"]
        if "n_components" in pca:
            lines.append("")
            lines.append(
                f"PCA: {pca['n_components']} components retained "
                f"({_f(pca.get('cumulative_variance_retained'), 3)} of the variance) from "
                f"{cl['n_phase_i']} Phase I wafers."
            )
        lines.append("")
    d = data["drift"]
    lines += [
        f"**Cross-experiment drift** (`{rel}` `drift`): {d['note']}",
        "",
        "| from -> to | mean shift (sigma) | PCA-T2 FA | PCA-SPE FA |",
        "|---|---|---|---|",
    ]
    for key, shift in d["mean_shift_in_sigma"].items():
        fa = d["cross_false_alarm_rate"][key]
        lines.append(f"| {key} | {_f(shift, 2)} | {_f(fa['PCA-T2'], 2)} | {_f(fa['PCA-SPE'], 2)} |")
    lines += [
        "",
        "Reading the tables (caveats, not results):",
        "",
        "- Univariate charts flag a wafer if any of its sensors alarms, on wafers in run order. "
        "The stationarity lines above show sustained offsets in one or two sensors between "
        "Phase I and the later normal wafers of each experiment (and trends in some sensors in "
        "experiment 29): the i.i.d. assumption behind the univariate limits and their "
        "calibration does not hold, and EWMA/CUSUM, which accumulate a sustained offset, flag "
        "most normal wafers as well as the faulty ones. Carry-over from an interleaved faulty "
        "wafer is not the explanation (about one scored normal wafer per experiment follows a "
        "fault).",
        "- With fewer Phase I wafers than sensors, the residual covariance used by the classical "
        "SPE limit is rank-deficient and the limit is far too tight; the calibrated (bootstrap) "
        "SPE limit is the one to read.",
        "- 6-9 faulty wafers per experiment: each rate moves in steps of 0.11-0.17, so "
        "differences of one step are not evidence of a difference between methods.",
    ]
    return lines


def external_chapter(root: Path) -> list[str]:
    lines = [
        "SECOM is a methodology audit (frozen protocol `docs/secom-protocol.md`); LAM9600 is a "
        "comparison against a public etch dataset. Neither is a claim about the synthetic cases.",
        "",
    ]
    for label, rel in (
        ("SECOM methodology audit", "evidence/secom-audit.json"),
        ("LAM9600 comparison", "evidence/lam9600-comparison.json"),
    ):
        lines.append(f"### {label}")
        lines.append("")
        p = root / rel
        if not p.exists():
            lines.append(f"**Not run yet - data not obtained.** (`{rel}` absent.)")
        elif rel.endswith("secom-audit.json") and _has(_load(p), "variants", "trivial"):
            lines += render_secom(_load(p), rel)
        elif rel.endswith("lam9600-comparison.json") and _has(_load(p), "experiments", "drift"):
            lines += render_lam9600(_load(p), rel, root)
        else:
            data = _load(p)
            lines.append(f"Evidence file `{rel}` is present. Numeric fields:")
            lines += ["", "| field | value | source |", "|---|---|---|"]
            for path, v in _flatten_numeric(data):
                lines.append(f"| `{path}` | {_f(v, 6)} | `{rel}` `{path}` |")
        lines.append("")
    return lines


# ---------------------------------------------------------------- build
def build_markdown(root: Path) -> str:
    vs_path = root / "evidence" / "validation-summary.json"
    case_paths = sorted((root / "cases").glob("*/summary.json"))
    if not vs_path.exists() and not case_paths:
        raise EvidenceError(
            "no evidence found: expected evidence/validation-summary.json "
            "(run `make validate`) and/or cases/*/summary.json (run `make cases`) under "
            f"{root}"
        )
    vs = _load(vs_path) if vs_path.exists() else None
    cases = [(p, _load(p)) for p in case_paths]

    out: list[str] = ["# FabTwin technical report", ""]
    out += ["## 1. Summary", "", SYNTHETIC_STATEMENT, ""]
    out.append(
        f"This report was generated by `scripts/build_report.py` from {len(cases)} case "
        "summary file(s) and the validation summary; every number below carries the file and "
        "JSON path it was copied from."
    )
    out.append("")
    if vs:
        n_pass = sum(1 for c in vs["checks"] if c["passed"])
        out.append(
            f"- Engineering validation: {n_pass}/{len(vs['checks'])} checks passed "
            f"(`evidence/validation-summary.json` `checks[*].passed`)."
        )
    else:
        out.append(
            "- Engineering validation: `evidence/validation-summary.json` absent "
            "(run `make validate`)."
        )
    for p, c in cases:
        meta = c.get("case", {})
        out.append(
            f"- {meta.get('title', p.parent.name)} (`{_rel(p, root)}`): {meta.get('question', '')}"
        )
    out += [
        "- Resume-grade numbers come only from multi-seed summaries; anything marked DEMO "
        "is a single canonical seed.",
        "",
        "## 2. Simulator and data contract",
        "",
        "The simulator is hierarchical: tool > chamber > lot > wafer > site, with a fixed "
        "recipe effect, per-chamber offsets, random effects at each level, optional injected "
        "faults (linear drift, step, variance inflation, ...) and five output metrics. "
        "Observations and fault-event ground truth follow the schemas in `docs/schemas/` and "
        "the definitions in `docs/data-dictionary.md`. Configs are TOML under `configs/` and "
        "hashed into each case manifest, so a result is tied to its exact config.",
        "",
        "## 3. Methods",
        "",
        "- **Charts:** I-MR, Xbar-R/S, EWMA, CUSUM; capability indices Cp/Cpk (within) vs "
        "Pp/Ppk (overall); PCA Hotelling T2 / SPE for multivariate monitoring.",
        "- **Phase I / Phase II:** limits and baselines are estimated on an initial in-control "
        "Phase I segment and then frozen; Phase II data are only scored against them.",
        "- **Calibrated limits (ADR 0003):** classical limits are too tight when estimated "
        "from a short Phase I, so a healthy chamber alarms often. Calibrated limits choose "
        "the multiplier so that the probability of at least one false alarm over the Phase II "
        "window equals a target (here 0.05), by Monte Carlo. Classical limits stay the "
        "default; both are reported side by side.",
        "- **Detection window (ADR 0002):** a detection is an alarm on the faulted metric "
        "and scope within the scored window after onset; delay is measured from true onset. "
        "Alarms before onset are false alarms; very early post-onset alarms are flagged as "
        "possible chance alarms.",
        "",
        "## 4. Case results",
        "",
    ]
    if not cases:
        out += ["No `cases/*/summary.json` found; run `make cases`.", ""]
    for i, (p, c) in enumerate(cases, 1):
        meta = c.get("case", {})
        kind = meta.get("kind", "unknown")
        src = _rel(p, root)
        out += [f"### 4.{i} {meta.get('title', p.parent.name)}", ""]
        if meta.get("question"):
            out += [f"Question: {meta['question']}", ""]
        out += [f"Kind: `{kind}`. Source: `{src}`.", ""]
        renderer = RENDERERS.get(kind, render_generic)
        out += renderer(c, src)
        out.append("")
        figs = sorted((p.parent / "figures").glob("*.png"))
        if figs:
            out += ["Figures (referenced in place; generated by `make cases`):", ""]
            for f in figs:
                rel = _rel(f, root)
                out += [f"![{f.stem}](../../{rel})", ""]
                out += [f"Source: `{rel}`.", ""]
    out += [
        "## 5. External Validation & Methodology Audit",
        "",
        *external_chapter(root),
        "## 6. Limitations and statistical assumptions",
        "",
        "Assumptions:",
        "",
        *[f"- {a}" for a in ASSUMPTIONS],
        "",
        "Limitations:",
        "",
        *[f"- {x}" for x in LIMITATIONS],
        "",
        "## 7. Provenance",
        "",
        "| item | value | source |",
        "|---|---|---|",
    ]
    if vs:
        out.append(f"| validation git SHA | `{vs['git_sha']}` | `{VS}` `git_sha` |")
        out.append(f"| validation run id | `{vs['run_id']}` | `{VS}` `run_id` |")
        out.append(
            f"| validation timestamp (copied) | {vs['timestamp_utc']} "
            "| `evidence/validation-summary.json` `timestamp_utc` |"
        )
        status = "PASS" if all(c["passed"] for c in vs["checks"] if c["mandatory"]) else "FAIL"
        out.append(f"| validation mandatory checks | {status} | `{VS}` `checks` |")
    for p, c in cases:
        m = c.get("manifest", {})
        src = _rel(p, root)
        seeds = m.get("seeds", {})
        sm = seeds.get("summary", [])
        seed_txt = f"canonical {seeds.get('canonical')}; summary {len(sm)} seeds"
        if sm:
            seed_txt += f" ({sm[0]}-{sm[-1]})"
        name = p.parent.name
        out.append(f"| {name} git SHA | `{m.get('git_sha')}` | `{src}` `manifest.git_sha` |")
        out.append(f"| {name} config hash | `{c.get('config_hash')}` | `{src}` `config_hash` |")
        out.append(
            f"| {name} dependency lock hash | `{m.get('dependency_lock_hash')}` "
            f"| `{src}` `manifest.dependency_lock_hash` |"
        )
        out.append(f"| {name} seeds | {seed_txt} | `{src}` `manifest.seeds` |")
        out.append(f"| {name} run id | `{m.get('run_id')}` | `{src}` `manifest.run_id` |")
        out.append(
            f"| {name} run timestamp (copied) | {m.get('timestamp_utc')} |"
            f" `{src}` `manifest.timestamp_utc` |"
        )
        for w in m.get("warnings", []):
            out.append(f"| {name} warning | {w} | `{src}` `manifest.warnings` |")
    out += ["", "## Appendix A. Assumptions and decisions (ADRs)", "", *adr_digest(root), ""]
    return "\n".join(out)


# ---------------------------------------------------------------- tiny markdown -> html
def _inline(s: str) -> str:
    s = html.escape(s, quote=False)
    s = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)", r'<img alt="\1" src="\2">', s)
    s = re.sub(r"`([^`]+)`", r"<code>\1</code>", s)
    s = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", s)
    return s


def markdown_to_html(md: str, title: str = "FabTwin technical report") -> str:
    out: list[str] = []
    lines = md.split("\n")
    i = 0
    while i < len(lines):
        ln = lines[i]
        if not ln.strip():
            i += 1
        elif ln.startswith("#"):
            n = len(ln) - len(ln.lstrip("#"))
            out.append(f"<h{n}>{_inline(ln[n:].strip())}</h{n}>")
            i += 1
        elif ln.startswith("|"):
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            out.append("<table>")
            for ri, r in enumerate(rows):
                if ri == 1 and all(set(c) <= set("-: ") for c in r):
                    continue
                tag = "th" if ri == 0 else "td"
                out.append("<tr>" + "".join(f"<{tag}>{_inline(c)}</{tag}>" for c in r) + "</tr>")
            out.append("</table>")
        elif ln.startswith("- "):
            out.append("<ul>")
            while i < len(lines) and (lines[i].startswith("- ") or lines[i].startswith("  - ")):
                out.append(f"<li>{_inline(lines[i].strip()[2:])}</li>")
                i += 1
            out.append("</ul>")
        else:
            para = []
            while i < len(lines) and lines[i].strip() and not lines[i].startswith(("#", "|", "- ")):
                para.append(lines[i])
                i += 1
            out.append(f"<p>{_inline(' '.join(para))}</p>")
    body = "\n".join(out)
    return (
        '<!doctype html>\n<html><head><meta charset="utf-8">'
        f"<title>{html.escape(title)}</title>"
        "<style>body{font-family:sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}"
        "table{border-collapse:collapse;font-size:.85rem}td,th{border:1px solid #ccc;"
        "padding:.2rem .4rem}img{max-width:100%}code{font-size:.8rem}</style></head>"
        f"<body>\n{body}\n</body></html>\n"
    )


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--root", type=Path, default=ROOT, help="project root (default: repo)")
    ap.add_argument(
        "--out", type=Path, default=None, help="output dir (default: <root>/docs/report)"
    )
    args = ap.parse_args(argv)
    root: Path = args.root
    out_dir: Path = args.out or root / "docs" / "report"
    try:
        md = build_markdown(root)
    except EvidenceError as e:
        print(f"build_report: ERROR: {e}", file=sys.stderr)
        return 1
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.md").write_text(md + "\n")
    (out_dir / "report.html").write_text(markdown_to_html(md))
    print(f"wrote {out_dir / 'report.md'} and report.html")
    return 0


if __name__ == "__main__":
    sys.exit(main())
