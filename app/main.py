"""FabTwin Streamlit dashboard.

This file only renders. All simulation, SPC and KPI computation happens in
src/fabtwin (cases.py, app_service.py, ...); no formulas or SPC maths here. See docs/adr/.

Styling: one small static stylesheet (no user data, no scripts, no external fonts). Colours
derive from the active Streamlit text colour, so the first paint and every later rerun look the
same in light and dark themes. Charts are native Vega-Lite: they re-lay out at the width of the
screen instead of shrinking or cropping an image.
"""

from __future__ import annotations

import html
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import streamlit as st

from fabtwin import app_service as svc

st.set_page_config(page_title="FabTwin", layout="wide")

BANNER = (
    "SYNTHETIC DATA - this is a simulator, not a real fab. Nothing shown here comes "
    "from a real process, tool or product."
)

# Human-readable context for each case kind (what its tables report; no numbers).
KIND_INFO: dict[str, tuple[str, str]] = {
    "detection_comparison": (
        "Detection comparison",
        "Compares SPC alarm methods on a faulted chamber against an unfaulted sibling: "
        "detection rate, delay and sibling false alarms.",
    ),
    "chamber_comparison": (
        "Chamber comparison",
        "Compares mean, spread, capability (Cp, Cpk, Pp, Ppk) and yield across chambers, "
        "with seed-spread bands.",
    ),
    "degradation_recovery": (
        "Degradation and recovery",
        "Follows a degrading chamber through a fixed maintenance (PM) slot and compares it "
        "with a no-maintenance counterfactual.",
    ),
}

# Units of the metrics charted here (the simulator config states both in nm).
METRIC_UNITS = {"etch_depth": "nm", "cd_bias": "nm"}

# Display labels only: the underlying column names stay as the service returns them.
COLUMN_LABELS: dict[str, Any] = {
    "method": "Method",
    "limits": "Limits",
    "seeds": "Seeds",
    "detection rate": st.column_config.NumberColumn("Detection rate", format="percent"),
    "median delay (h)": st.column_config.NumberColumn("Median delay (h)", format="%.1f"),
    "sibling false-alarm rate": st.column_config.NumberColumn(
        "Sibling false-alarm rate", format="percent"
    ),
    "chamber": "Chamber",
    "role": "Role",
    "limit_type": "Limits",
    "lot_id": "Lot",
    "timestamp": "Lot time (UTC)",
    "window": "Window",
    "quantity": "Quantity",
    "value": "Value",
}

Card = tuple[str, list[tuple[str, str]]]  # title, then (label, value) rows

# --------------------------------------------------------------------------- presentation

# Chart colours: mid-tones with at least 3:1 contrast on both the light and the dark page.
_FAULTED = "#3b82f6"
_SIBLING = "#c2650a"
_ALARM = "#dc2626"
_ONSET = "#a855f7"
_MAINTENANCE = "#15914a"
_BREACH = "#b4357a"
_NEUTRAL = "#7a8496"  # limits, centre lines, phase boundary, counterfactual

_CSS = """<style>
.stApp {
  --ws-muted:color-mix(in srgb,currentColor 82%,transparent);
  --ws-line:color-mix(in srgb,currentColor 22%,transparent);
  --ws-surface:color-mix(in srgb,currentColor 3%,transparent);
  --ws-accent:color-mix(in srgb,currentColor 45%,#3b6ff0);
  --ws-invalid:color-mix(in srgb,currentColor 35%,#dc2626);
  --ws-button:#1e40af;
  --ws-serif:"Iowan Old Style","Charter","Palatino Linotype","Book Antiqua",Georgia,serif;
}
[data-testid="stAppDeployButton"]{display:none;}
.stMainBlockContainer,.block-container{padding-top:4rem;padding-bottom:3rem;max-width:1380px;}
.stApp h1,.stApp h2,.stApp h3{font-family:var(--ws-serif);font-weight:600;}
.stApp h2{font-size:1.6rem;border-bottom:1px solid var(--ws-line);padding:0.25rem 0 0.35rem;}
.stApp h3{font-size:1.2rem;padding:0.2rem 0;scroll-margin-top:5rem;}
.ws-brand{display:flex;align-items:center;gap:0.8rem;margin:0 0 1.5rem;}
.ws-mark{display:inline-flex;flex:none;color:var(--ws-accent);}
.ws-title{font-family:var(--ws-serif);font-size:1.75rem;line-height:1.15;font-weight:600;}
.ws-sub{font-size:0.95rem;color:var(--ws-muted);margin-top:0.15rem;}
.ws-label {
  font-size:0.78rem;
  font-weight:700;
  letter-spacing:0.08em;
  text-transform:uppercase;
  color:var(--ws-accent);
}
/* Streamlit fades captions with opacity; that is what pushed them below 4.5:1. */
[data-testid="stCaptionContainer"],[data-testid="stImageCaption"] {
  color:var(--ws-muted) !important;
  opacity:1 !important;
  font-size:0.9rem;
}
[data-testid="stCaptionContainer"] p {
  color:inherit !important;
  opacity:1 !important;
  font-size:inherit;
}
.ws-invalid{color:var(--ws-invalid);font-size:0.9rem;font-weight:600;margin-bottom:1rem;}
/* The standing notice is not an error: amber outline, normal text colour. */
.st-key-synthetic_notice [data-testid="stAlertContainer"] {
  background:color-mix(in srgb,#d97706 12%,transparent);
  border:1px solid #d97706;
  color:inherit;
}
.st-key-synthetic_notice [data-testid="stAlertContainer"] *{color:inherit;}
.st-key-stale_result{border-left:4px solid #d97706;padding-left:1rem;}
.ws-cards {
  display:grid;
  grid-template-columns:repeat(auto-fit,minmax(min(100%,15rem),1fr));
  gap:0.75rem;
  margin:0.25rem 0 1.25rem;
}
.ws-card {
  background:var(--ws-surface);
  border:1px solid var(--ws-line);
  border-radius:8px;
  padding:0.6rem 0.85rem;
}
.ws-card-title{font-weight:600;margin-bottom:0.25rem;}
.ws-row{display:flex;justify-content:space-between;gap:1rem;font-size:0.92rem;padding:0.12rem 0;}
.ws-row span:first-child{color:var(--ws-muted);}
.ws-row span:last-child{text-align:right;font-variant-numeric:tabular-nums;font-weight:600;}
.ws-key{display:flex;flex-wrap:wrap;gap:0.3rem 1.2rem;font-size:0.95rem;margin:0 0 1rem;}
.ws-key > span{display:inline-flex;align-items:center;gap:0.4rem;}
.ws-glyph{display:inline-flex;flex:none;}
/* Short outcome above the form; the amber version belongs to earlier settings. */
.ws-summary {
  background:var(--ws-surface);
  border:1px solid var(--ws-line);
  border-left:4px solid var(--ws-accent);
  border-radius:8px;
  padding:0.7rem 0.9rem;
  margin-bottom:1rem;
}
.ws-summary.ws-old{border-color:#d97706;background:color-mix(in srgb,#d97706 12%,transparent);}
.ws-summary a{display:inline-block;padding:0.3rem 0;font-weight:600;}
.ws-figures{display:flex;flex-wrap:wrap;gap:0.25rem 1.5rem;margin:0.35rem 0;}
.ws-figures strong{font-variant-numeric:tabular-nums;}
/* One row per method on a desktop; on a phone the name sits above its three values. */
.ws-table{margin:0.25rem 0 0.75rem;font-size:0.95rem;}
.ws-tr {
  display:grid;
  grid-template-columns:repeat(4,minmax(0,1fr));
  gap:0.15rem 1rem;
  padding:0.45rem 0;
  border-bottom:1px solid var(--ws-line);
}
.ws-th{font-weight:600;color:var(--ws-muted);}
.ws-tr strong{font-variant-numeric:tabular-nums;}
.ws-cellnote,.ws-cellname{display:block;font-size:0.85rem;color:var(--ws-muted);}
.ws-cellname{display:none;}
[data-testid="stExpander"] details {
  background:var(--ws-surface);
  border:1px solid var(--ws-line);
  border-radius:10px;
}
[data-testid="stExpander"] summary p{font-weight:600;}
[data-testid="stMetric"] {
  background:var(--ws-surface);
  border:1px solid var(--ws-line);
  border-left:3px solid var(--ws-accent);
  border-radius:8px;
  padding:0.5rem 0.8rem;
}
[data-testid="stMetricLabel"]{color:inherit !important;opacity:1 !important;}
[data-testid="stMetricLabel"] *,[data-testid="stMetricValue"] * {
  white-space:normal !important;
  overflow:visible !important;
  text-overflow:clip !important;
  overflow-wrap:anywhere;
}
[data-testid="stMetricValue"]{font-size:1.35rem;font-variant-numeric:tabular-nums;}
.stApp button[kind="primary"] {
  background-color:var(--ws-button);
  border-color:var(--ws-button);
  color:#ffffff;
  font-weight:600;
}
.stApp button[kind="primary"]:hover{filter:brightness(1.15);}
.stApp button[kind="primary"]:focus-visible{outline:2px solid var(--ws-accent);outline-offset:2px;}
[data-testid="stRadioOption"][data-selected] > div > div:first-child {
  background-color:var(--ws-button) !important;
  border-color:var(--ws-accent) !important;
}
/* The default focus colour is red, which reads as an error on a valid field. */
[data-testid="stNumberInputContainer"]:focus-within{border-color:var(--ws-accent) !important;}
[data-testid="stImageContainer"] img{background:#ffffff;border-radius:6px;}
@media (max-width:640px) {
  .ws-title{font-size:1.5rem;}
  .stApp h2{font-size:1.4rem;}
  [data-testid="stHorizontalBlock"]:has([data-testid="stMetric"]) > [data-testid="stColumn"] {
    flex:1 1 calc(50% - 0.5rem);
    min-width:calc(50% - 0.5rem);
  }
  [data-testid="stMetricValue"]{font-size:1.15rem;}
  .st-key-stale_result{padding-left:0.6rem;}
  .ws-th{display:none;}
  .ws-tr{grid-template-columns:repeat(3,minmax(0,1fr));gap:0.15rem 0.6rem;}
  .ws-tr > span:first-child{grid-column:1 / -1;}
  .ws-cellname{display:block;}
}
</style>"""

# Original mark: two offset wafer outlines (a "twin") with a measurement tick.
_MARK = (
    '<svg viewBox="0 0 34 34" width="34" height="34" aria-hidden="true" focusable="false">'
    '<circle cx="13" cy="17" r="9.5" fill="none" stroke="currentColor" stroke-width="2.2"/>'
    '<circle cx="21" cy="17" r="9.5" fill="none" stroke="currentColor" stroke-width="2.2" '
    'opacity="0.45"/>'
    '<path d="M8.5 17h9M13 12.5v9" stroke="currentColor" stroke-width="1.8" '
    'stroke-linecap="round"/></svg>'
)


def _html(markup: str, where: Any = st) -> None:
    """Render markup built here; every dynamic part must already be escaped."""
    where.markdown(markup, unsafe_allow_html=True)


def _brand() -> None:
    """Page header. Static strings only."""
    _html(
        '<div class="ws-brand">'
        f'<span class="ws-mark">{_MARK}</span>'
        "<div>"
        '<div class="ws-title" role="heading" aria-level="1">FabTwin</div>'
        '<div class="ws-sub">Synthetic fab simulator: control charts, chamber matching and '
        "maintenance case studies.</div>"
        "</div></div>"
    )


def _label(text: str, where: Any = st) -> None:
    """Small uppercase section label in the accent colour (text is escaped)."""
    _html(f'<div class="ws-label">{html.escape(text)}</div>', where)


def _cards(cards: list[Card]) -> None:
    """Label/value cards: side by side on a desktop, stacked on a phone, never cut off."""
    if not cards:
        return
    body = "".join(
        f'<div class="ws-card" role="listitem"><div class="ws-card-title">{html.escape(title)}'
        "</div>"
        + "".join(
            f'<div class="ws-row"><span>{html.escape(name)}</span>'
            f"<span>{html.escape(value)}</span></div>"
            for name, value in rows
        )
        + "</div>"
        for title, rows in cards
    )
    _html(f'<div class="ws-cards" role="list">{body}</div>')


def _summary(
    where: Any, outcome: list[tuple[str, str]], settings: str, old: str | None = None
) -> None:
    """Short outcome with a link to the full results. `old`: why it is out of date, if it is."""
    figures = "".join(
        f'<span role="listitem">{html.escape(name)}: <strong>{html.escape(value)}</strong></span>'
        for name, value in outcome
    )
    title = "Current result" if old is None else f"Out of date. {old} Previous valid result"
    _html(
        f'<div class="ws-summary{"" if old is None else " ws-old"}" role="region" '
        'aria-label="Result summary">'
        f"<div><strong>{html.escape(title)}:</strong> {html.escape(settings)}</div>"
        f'<div class="ws-figures" role="list">{figures}</div>'
        '<div class="ws-sub">One simulated seed of synthetic data. It does not show which method '
        "or chamber is better in general.</div>"
        '<a href="#full-results">Go to full results</a></div>',
        where,
    )


def _field_note(where: Any, valid: bool, text: str) -> None:
    """Allowed range under an input; spelled out as a problem when the value is outside it."""
    if valid:
        where.caption(text)
    else:
        _html(f'<div class="ws-invalid">Out of range. {html.escape(text)}</div>', where)


def _kind(kind: str) -> tuple[str, str]:
    return KIND_INFO.get(kind, (kind.replace("_", " ").capitalize(), ""))


def _table(title: str, rows: Any) -> None:
    st.markdown(f"**{title}**")
    if len(rows):
        st.dataframe(rows, width="stretch", column_config=COLUMN_LABELS)
    else:
        st.info("No rows.")


def _fmt(value: Any, spec: str) -> str:
    """One displayed value: a dash for None and NaN."""
    return "–" if value is None or value != value else spec.format(value)


def _basis(analysis: Any) -> list[str]:
    """Limits, pass rules and units behind capability, yield and DPPM ([] without a spec).

    `analysis` is a case's [analysis] block or its frozen summary: both hold the same keys. The
    definitions follow cases.site_capability, yields.evaluate_yield and yields.compute_dppm.
    """
    try:
        lsl, usl = analysis["spec"]["lsl"], analysis["spec"]["usl"]
        metric, share = str(analysis["metric"]), analysis["lot_pass_threshold"]
        rule = "all" if share == 1 else f"at least {share:.0%}"
        unit = METRIC_UNITS.get(metric, "")
        lines = [
            f"**Spec limits:** LSL {lsl:,g} {unit}, USL {usl:,g} {unit}, for each single "
            f"{metric.replace('_', ' ')} site reading, not for lot means.",
            "**Cp, Cpk, Pp, Ppk (no unit):** Cp and Cpk use the within-lot spread of the site "
            "readings; Pp and Ppk use their overall spread, including lot-to-lot changes.",
            "**Yield (share of wafers or lots):** counted pass/fail on the simulated readings, not "
            "estimated from Cpk or a normal distribution. A wafer passes if all its measured "
            f"sites are within the limits. A lot passes if {rule} of its wafers pass.",
        ]
        if dppm := analysis.get("dppm"):
            lines.append(
                "**DPPM (defects per million opportunities):** counted simulated defects divided "
                f"by wafers × {dppm['opportunities_per_wafer']:,} opportunities per wafer. It is "
                "not a normal-distribution estimate and does not count spec-limit failures, so it "
                f"can be above zero at 100% yield. Defect: {dppm['defect_definition']}."
            )
    except (AttributeError, KeyError, TypeError, ValueError):
        return []
    return lines


def _show_basis(analysis: Any) -> None:
    if lines := _basis(analysis):
        st.markdown("\n".join("- " + line for line in lines))


# --------------------------------------------------------------------------- provenance


def _show_manifest(manifest: dict[str, Any]) -> None:
    st.subheader("Provenance")
    seed = manifest.get("random_seed")
    if seed is None:
        seed = f"{len(manifest.get('seeds', {}).get('summary', []))} summary seeds"
    cols = st.columns(4)
    cols[0].metric("Seed", str(seed))
    cols[1].metric("Git SHA", str(manifest.get("git_sha", "-"))[:10])
    cols[2].metric("Config hash", str(manifest.get("config_hash", "-"))[7:19])
    cols[3].metric("Wall time (s)", str(manifest.get("wall_time_s", "-")))
    notes = manifest.get("warnings", [])
    with st.expander(f"Full manifest and run notes ({len(notes)})"):
        for w in notes:
            st.caption(f"Run note: {w}")
        st.json(manifest)


# --------------------------------------------------------------------------- frozen view


@dataclass
class _Frozen:
    """One frozen case as loaded from disk (data None = not generated yet)."""

    opt: svc.CaseOption
    data: dict[str, Any] | None = None
    error: str | None = None
    tables: list[svc.Table] = field(default_factory=list)
    figures: list[Any] = field(default_factory=list)


def _load_frozen(opt: svc.CaseOption) -> _Frozen:
    try:
        data = svc.load_frozen_summary(opt.name)
    except ValueError as exc:
        return _Frozen(opt, error=str(exc))
    if data is None:
        return _Frozen(opt)
    return _Frozen(opt, data, None, svc.frozen_tables(opt.kind, data), svc.frozen_figures(opt.name))


def _rows_with(tables: list[svc.Table], *columns: str) -> list[dict[str, Any]]:
    """Rows of the first table that has all these columns ([] for generic or missing tables)."""
    return next((rows for _, rows in tables if rows and all(c in rows[0] for c in columns)), [])


def _n_seeds(data: dict[str, Any] | None) -> int | None:
    """Number of simulated seeds behind a frozen case, from its own manifest."""
    seeds = ((data or {}).get("manifest") or {}).get("seeds") or {}
    return len(seeds["summary"]) if seeds.get("summary") else None


def _share(block: dict[str, Any]) -> tuple[str, str]:
    """A stored share of seeds and its stored 95% interval; nothing is estimated here."""
    low, high = block["ci95"]
    return (
        f"{block['count']} of {block['n']} ({block['rate']:.0%})",
        f"95% interval {low:.0%} to {high:.0%}",
    )


def _detection_rows(data: dict[str, Any]) -> list[tuple[str, list[tuple[str, str]]]]:
    """Method and limits, then (value, uncertainty) cells ([] for a malformed summary)."""
    rows = []
    try:
        for method, by_limit in data["summary"].items():
            for limit_type, s in by_limit.items():
                delay = s["detection_delay_h"]
                middle = f"{_fmt(delay['q25'], '{:.1f}')} to {_fmt(delay['q75'], '{:.1f} h')}"
                cells = [
                    _share(s["detection"]),
                    (_fmt(delay["median"], "{:.1f} h"), f"middle half {middle}"),
                    _share(s["sibling_false_alarm"]),
                ]
                rows.append((f"{method}, {limit_type} limits", cells))
    except (AttributeError, KeyError, TypeError, ValueError):
        return []
    return rows


def _detection_table(data: dict[str, Any]) -> None:
    """All methods in one table, each share with the interval stored in summary.json."""
    rows = _detection_rows(data)
    if not rows:
        return
    headers = ["Seeds detected", "Median delay if detected", "Seeds with a healthy-chamber alarm"]
    head = "".join(f'<span role="columnheader">{h}</span>' for h in ["Method", *headers])
    body = ""
    for name, cells in rows:
        body += f'<div class="ws-tr" role="row"><span role="rowheader">{html.escape(name)}</span>'
        body += "".join(
            f'<span role="cell"><span class="ws-cellname">{h}</span>'
            f"<strong>{html.escape(value)}</strong>"
            f'<span class="ws-cellnote">{html.escape(note)}</span></span>'
            for h, (value, note) in zip(headers, cells, strict=True)
        )
        body += "</div>"
    _html(
        '<div class="ws-table" role="table" aria-label="Detection by method and limits">'
        f'<div class="ws-tr ws-th" role="row">{head}</div>{body}</div>'
    )
    st.caption(
        "Every method ran on the same seeds. The intervals are Wilson intervals for one share of "
        "seeds; where they overlap, this table does not show that two methods differ. The delay "
        "range is the middle half of the detected seeds, not a confidence interval; missed seeds "
        "have no delay. An alarm on the healthy chamber is a false alarm."
    )


def _insights(kind: str, tables: list[svc.Table]) -> list[str]:
    """Plain-language findings; every number is read from the case's own frozen tables."""
    out = []
    if kind == "detection_comparison":
        delay, false_alarm, rate = "median delay (h)", "sibling false-alarm rate", "detection rate"
        rows = _rows_with(tables, "method", "limits", "seeds", delay, false_alarm, rate)
        for key, title in (
            (delay, "Shortest median delay observed"),
            (false_alarm, "Fewest false alarms observed"),
        ):
            valid = [r for r in rows if r[key] is not None]
            best = min((r[key] for r in valid), default=None)
            out += [
                f"**{title}:** {r['method']} ({r['limits']} limits), "
                f"{_fmt(r[delay], '{:.1f} h')} median delay, {r[rate]:.0%} of {r['seeds']} seeds "
                f"detected, {r[false_alarm]:.0%} with a false alarm on the healthy chamber."
                for r in valid
                if r[key] == best
            ]
    elif kind == "degradation_recovery":
        times = {r["quantity"]: r["value"] for r in _rows_with(tables, "quantity", "value")}
        breach = next((v for q, v in times.items() if q.startswith("yield breach")), None)
        planned = next((v for q, v in times.items() if q.startswith("maintenance")), None)
        if breach and planned:
            out.append(
                f"**Yield breach without maintenance:** {breach} h after fault onset, median "
                f"[2.5% to 97.5% of seeds]. The maintenance slot is {planned} h after onset."
            )
        out += [
            f"**Seeds with a yield breach before maintenance:** {r['value']}."
            for r in _rows_with(tables, "quantity", "value")
            if r["quantity"] == "breach before maintenance"
        ]
        out += [
            f"**Seeds where Ppk after maintenance beats degraded Ppk:** {r['share']}."
            for r in _rows_with(tables, "share")
        ]
    return out


def _case_cards(kind: str, tables: list[svc.Table]) -> list[Card]:
    """The main table of cases 2 and 3 as cards, with the values the service formatted."""
    names = {
        "mean": "Mean (nm)",
        "Cp": "Cp",
        "Cpk": "Cpk",
        "Pp": "Pp",
        "Ppk": "Ppk",
        "wafer yield": "Wafer yield (fraction)",
        "lot yield": "Lot yield (fraction)",
        "DPPM": "DPPM",
    }
    title = {"chamber_comparison": "chamber", "degradation_recovery": "window"}.get(kind)
    if title is None:
        return []
    return [
        (
            str(r[title]).replace("_", " ") + (f" ({r['role']})" if r.get("role") else ""),
            [(name, str(r[key])) for key, name in names.items() if key in r],
        )
        for r in _rows_with(tables, title, "Ppk")
    ]


def _figure(case: _Frozen, path: Any) -> None:
    name = path.stem.replace("_", " ").replace("-", " ")
    note = ""
    if path.stem == "canonical_run":
        note = (
            " One demo seed, not a multi-seed statistic. Its colours follow the labels in the "
            "figure and differ from the interactive charts."
        )
    st.image(
        str(path),
        caption=f"{case.opt.title}: {name}. Synthetic data.{note} Static image; open it full "
        "screen to read small labels.",
    )


def _case_section(case: _Frozen, expanded: bool) -> None:
    """One case: question, findings and key numbers first, then the lead figure and details."""
    kind_label, blurb = _kind(case.opt.kind)
    with st.container(border=True):
        _label(kind_label)
        st.subheader(case.opt.title, anchor=case.opt.name)
        if case.error:
            st.error(case.error)
            return
        question = (case.data or {}).get("case", {}).get("question", "")
        if question:
            st.markdown(question)
        if blurb:
            st.caption(blurb)
        insights = _insights(case.opt.kind, case.tables)
        cards = _case_cards(case.opt.kind, case.tables)
        if insights or cards:
            seeds = _n_seeds(case.data)
            _label("What the results show" + (f": {seeds} simulated seeds" if seeds else ""))
        if insights:
            st.markdown("\n".join("- " + line for line in insights))
        if case.opt.kind == "detection_comparison" and case.data:
            _detection_table(case.data)
        _cards(cards)
        if cards:
            st.caption(
                "Cards: median over seeds [2.5% to 97.5% of seeds]. That range is the spread "
                "between seeds, not a confidence interval."
                + (" Bullets with a count: count = share [95% interval]." if insights else "")
            )
            _show_basis((case.data or {}).get("summary"))
        if case.figures:
            _figure(case, case.figures[0])
        _case_details(case, expanded)


def _case_details(case: _Frozen, expanded: bool) -> None:
    """Complete tables, remaining figures and provenance."""
    opt, data = case.opt, case.data
    with st.expander(f"Full tables, figures and provenance ({opt.name})", expanded=expanded):
        if data is None:
            st.info(
                f"No frozen results for '{opt.name}' yet. Run `make cases` to generate "
                f"cases/{opt.name}/summary.json and its figures."
            )
            return
        st.caption(f"Config {data.get('config_path')}  |  {data.get('config_hash')}")
        for title, rows in case.tables:
            _table(title, rows)
        for fig in case.figures[1:]:
            _figure(case, fig)
        if data.get("manifest"):
            _show_manifest(data["manifest"])


def _frozen_view(options: list[svc.CaseOption]) -> None:
    st.header("Frozen case results")
    st.caption(
        "Precomputed over many simulated seeds. They describe this simulator under each case's "
        "own settings, not a real process. Quote a number only with its case, seed count and "
        "interval or spread."
    )
    st.markdown("Jump to: " + " · ".join(f"[{opt.title}](#{opt.name})" for opt in options))
    for opt in options:
        _case_section(_load_frozen(opt), expanded=len(options) == 1)


# --------------------------------------------------------------------------- charts


def _iso(value: Any) -> str:
    """UTC wall-clock time without an offset, so the browser does not shift it to local time."""
    import pandas as pd

    ts = pd.Timestamp(value)
    if ts.tzinfo is not None:
        ts = ts.tz_convert("UTC").tz_localize(None)
    return str(ts.isoformat())


def _clock(value: Any) -> str:
    import pandas as pd

    return str(pd.Timestamp(_iso(value)).strftime("%d %b %H:%M"))


def _unit(run: svc.InteractiveRun) -> str:
    return METRIC_UNITS.get(str(run.config.analysis.get("metric")), "")


def _with_unit(text: str, unit: str) -> str:
    return f"{text} ({unit})" if unit else text


def _metric_label(run: svc.InteractiveRun) -> str:
    """'Etch depth, lot mean (nm)'."""
    metric = str(run.config.analysis.get("metric") or "metric")
    return _with_unit(f"{metric.replace('_', ' ').capitalize()}, lot mean", _unit(run))


_X: dict[str, Any] = {
    "field": "t",
    "type": "temporal",
    "title": "Lot time (UTC)",
    "axis": {
        "tickCount": 5,
        "labelOverlap": True,
        "labelExpr": "[timeFormat(datum.value, '%d %b'), timeFormat(datum.value, '%H:%M')]",
    },
}


def _y(title: str) -> dict[str, Any]:
    return {"field": "v", "type": "quantitative", "title": title, "scale": {"zero": False}}


def _points(times: Any, values: Any, lots: Any) -> list[dict[str, Any]]:
    return [
        {"t": _iso(t), "v": float(v), "lot": str(lot)}
        for t, v, lot in zip(times, values, lots, strict=True)
    ]


def _series_points(series: Any) -> list[dict[str, Any]]:
    lots = series["lot_id"] if "lot_id" in series else series["timestamp"]
    return _points(series["timestamp"], series["value"], lots)


def _lot_layer(points: list[dict[str, Any]], mark: dict[str, Any], y: dict[str, Any]) -> Any:
    tooltip = [
        {"field": "lot", "type": "nominal", "title": "Lot"},
        {"field": "t", "type": "temporal", "title": "Time (UTC)", "format": "%d %b %H:%M"},
        {"field": "v", "type": "quantitative", "title": y["title"], "format": ",.2f"},
    ]
    return {
        "data": {"values": points},
        "mark": mark,
        "encoding": {"x": _X, "y": y, "tooltip": tooltip},
    }


def _line(points: Any, color: str, y: dict[str, Any], dash: list[int] | None = None) -> Any:
    mark: dict[str, Any] = {"type": "line", "color": color, "strokeWidth": 1.6}
    mark["point"] = {"color": color, "filled": True, "size": 16}
    if dash:
        mark["strokeDash"] = dash
    return _lot_layer(points, mark, y)


def _alarm_dots(points: Any, y: dict[str, Any], shape: str) -> Any:
    mark = {"type": "point", "filled": True, "color": _ALARM, "shape": shape, "size": 80}
    return _lot_layer(points, {**mark, "opacity": 1}, y)


def _hline(value: float, color: str, y: dict[str, Any], dash: list[int] | None = None) -> Any:
    mark = {"type": "rule", "color": color, "strokeWidth": 1.4, "strokeDash": dash or [1, 0]}
    return {"data": {"values": [{"v": float(value)}]}, "mark": mark, "encoding": {"y": y}}


def _vline(time: str, color: str, dash: list[int]) -> Any:
    mark = {"type": "rule", "color": color, "strokeWidth": 2, "strokeDash": dash}
    return {"data": {"values": [{"t": time}]}, "mark": mark, "encoding": {"x": _X}}


# Key symbols, drawn large enough to compare: SVG path, line width, dashes as in the charts.
_KEY_LINES = {
    "━": ("M1 7h30", 2.5, "none"),
    "─": ("M1 7h30", 1.5, "none"),
    "╍": ("M1 7h30", 2.5, "6 3"),
    "╌": ("M1 7h30", 2, "6 4"),
    "┄": ("M1 7h30", 2.5, "2 2"),
    "┋": ("M16 0v14", 2.5, "2 3"),
    "┇": ("M16 0v14", 2.5, "6 4"),
}


def _swatch(glyph: str) -> str:
    """Static SVG for one key symbol; it takes the colour of the text around it."""
    if glyph == "●":
        shape = '<circle cx="16" cy="7" r="5" fill="currentColor"/>'
    elif glyph == "◆":
        shape = '<path d="M16 1l6 6l-6 6l-6-6z" fill="currentColor"/>'
    else:
        path, width, dash = _KEY_LINES[glyph]
        shape = (
            f'<path d="{path}" fill="none" stroke="currentColor" stroke-width="{width}" '
            f'stroke-dasharray="{dash}"/>'
        )
    return f'<svg viewBox="0 0 32 14" width="32" height="14" focusable="false">{shape}</svg>'


def _chart(layers: list[Any], key: list[tuple[str, str, str]], height: int, text: str) -> None:
    """A width-following chart with a wrapping HTML key (glyph, colour, text) above it."""
    items = "".join(
        f'<span role="listitem"><span class="ws-glyph" style="color:{color}" aria-hidden="true">'
        f"{_swatch(glyph)}</span>{html.escape(name)}</span>"
        for glyph, color, name in key
    )
    _html(f'<div class="ws-key" role="list" aria-label="Chart key">{items}</div>')
    spec = {"height": height, "background": "transparent", "description": text, "layer": layers}
    st.vega_lite_chart(data=None, spec=spec)


def _events(run: svc.InteractiveRun, chart: Any) -> list[tuple[str, str, str]]:
    """(name, time, colour) of fault onset and maintenance on this chart's own chamber."""
    out = []
    for fault in run.config.simulation.faults:
        if (
            fault.tool_id == chart.tool_id
            and fault.chamber_id in (None, chart.chamber_id)
            and fault.metric == run.config.analysis.get("metric")
        ):
            out.append(("fault onset", _iso(fault.onset), _ONSET))
            if fault.recovery_action is not None:
                done = _iso(fault.recovery_action.timestamp)
                out.append(("maintenance", done, _MAINTENANCE))
    return out


def _add_events(layers: list[Any], key: list[tuple[str, str, str]], events: Any) -> None:
    for name, time, color in events:
        layers.append(_vline(time, color, [2, 3]))
        key.append(("┋", color, f"{name}, {_clock(time)}"))


def _alarm_lots(chart: Any) -> list[str]:
    return [str(chart.phase_ii["lot_id"].iloc[p.index]) for p in chart.points if p.out_of_control]


def _plot(run: svc.InteractiveRun, method: str, limit_type: str) -> None:
    """Raw lot means of both chambers, with the alarmed lots marked."""
    canonical = run.result.canonical
    assert canonical is not None
    pair = canonical.charts.get((method, limit_type))
    if pair is None:
        return
    st.subheader(_metric_label(run))
    y = _y(_metric_label(run))
    layers: list[Any] = []
    alarms: list[Any] = []
    key: list[tuple[str, str, str]] = []
    counts = []
    for role, series, chart, color, dash, shape, glyphs in (
        ("faulted", canonical.faulted_series, pair[0], _FAULTED, None, "circle", "━●"),
        ("sibling", canonical.sibling_series, pair[1], _SIBLING, [6, 3], "diamond", "╍◆"),
    ):
        assert series is not None
        layers.append(_line(_series_points(series), color, y, dash))
        key.append((glyphs[0], color, f"{chart.chamber_id} ({role})"))
        phase_i = series[series["lot_id"].isin(chart.phase_i["lot_id"])]
        if len(phase_i):
            layers.append(_hline(phase_i["value"].mean(), color, y, [2, 2]))
            key.append(("┄", color, f"{chart.chamber_id} Phase I mean"))
        flagged = series[series["lot_id"].astype(str).isin(_alarm_lots(chart))]
        counts.append(f"{len(flagged)} alarm lots on {chart.chamber_id}")
        if len(flagged):
            alarms.append(_alarm_dots(_series_points(flagged), y, shape))
            key.append((glyphs[1], _ALARM, f"{method} alarm, {chart.chamber_id}"))
    cf = canonical.extra.get("counterfactual_series")
    if cf is not None:
        # drawn first: before maintenance it coincides with the faulted chamber
        layers.insert(0, _line(_series_points(cf), _NEUTRAL, y, [4, 4]))
        key.append(("╍", _NEUTRAL, "counterfactual without maintenance"))
    if len(pair[0].phase_ii):
        start = _iso(pair[0].phase_ii["timestamp"].iloc[0])
        layers.append(_vline(start, _NEUTRAL, [6, 4]))
        key.append(("┇", _NEUTRAL, f"Phase II starts, {_clock(start)}"))
    events = _events(run, pair[0])
    breach = canonical.extra.get("breach_timestamp")
    if breach is not None:
        events.append(("yield breach without maintenance", _iso(breach), _BREACH))
    _add_events(layers, key, events)
    text = f"Lot means over time, synthetic data. {'; '.join(counts)}."
    _chart(layers + alarms, key, 320, text)
    st.caption(
        f"{'; '.join(counts)}. Alarms are decided on the monitoring statistic below, so control "
        "limits are drawn there and not on this chart."
    )
    extra = run.config.analysis.get("counterfactual_extra_lots")
    if cf is not None and len(cf) and extra:
        assert canonical.faulted_series is not None
        st.caption(
            "The counterfactual is the same seed simulated without maintenance. It equals the main "
            f"run until the maintenance, then keeps degrading. It runs {extra} lots longer, to "
            f"{_clock(cf['timestamp'].iloc[-1])} instead of "
            f"{_clock(canonical.faulted_series['timestamp'].iloc[-1])} UTC, only to find when "
            "yield would fail. The main run has no lots in that extra period."
        )


def _levels(method: str, limits: Any) -> tuple[float | None, list[float]]:
    """(centre line, limits) on the scale of the plotted statistic.

    The signed CUSUM is centred on zero and alarms beyond +/- h, the frozen decision interval.
    Its fitted center_line is the target of the raw lot means and does not belong here. PCA
    charts plot a ratio with an upper limit only.
    """
    if method == "CUSUM":
        h = float(limits.params.get("h", limits.ucl))
        return 0.0, [h, -h]
    if method.startswith("PCA"):
        return None, [limits.ucl]
    return limits.center_line, [limits.ucl, limits.lcl]


def _plot_chamber_statistic(run: svc.InteractiveRun, method: str, role: str, chart: Any) -> None:
    unit = "" if method.startswith("PCA") else _unit(run)
    name = {"I-MR": "Lot mean", "EWMA": "EWMA of lot means", "CUSUM": "Signed CUSUM"}.get(
        method, f"{method} statistic"
    )
    y = _y(_with_unit(name, unit))
    order = [p.index for p in chart.points]
    points = _points(
        chart.phase_ii["timestamp"].iloc[order],
        [p.value for p in chart.points],
        chart.phase_ii["lot_id"].iloc[order],
    )
    flagged = [pt for pt, p in zip(points, chart.points, strict=True) if p.out_of_control]
    color, dash = (_FAULTED, None) if role == "faulted" else (_SIBLING, [6, 3])
    center, limits = _levels(method, chart.limits)
    layers = [_line(points, color, y, dash)]
    key = [("━" if role == "faulted" else "╍", color, name)]
    if center is not None:
        layers.append(_hline(center, _NEUTRAL, y))
        zero = method == "CUSUM"
        text = "zero centre line" if zero else f"Phase I centre line {center:,.1f} {unit}"
        key.append(("─", _NEUTRAL, text))
    layers += [_hline(v, _NEUTRAL, y, [6, 4]) for v in limits]
    if method == "CUSUM":
        limit_text = f"decision limits ±{limits[0]:,.1f} {unit}"
    else:
        limit_text = "limits " + " and ".join(f"{v:,.1f}" for v in sorted(limits)) + f" {unit}"
    key.append(("╌", _NEUTRAL, limit_text))
    _add_events(layers, key, _events(run, chart))
    if flagged:
        layers.append(_alarm_dots(flagged, y, "circle" if role == "faulted" else "diamond"))
        key.append(("●" if role == "faulted" else "◆", _ALARM, "alarm"))
        summary = f"{len(flagged)} alarm lots, the first at {_clock(flagged[0]['t'])} UTC."
    else:
        summary = "no alarms."
    st.markdown(f"**{chart.chamber_id} ({role}):** {summary}")
    _chart(layers, key, 280, f"{name}, {chart.chamber_id}, Phase II, synthetic data. {summary}")


def _plot_statistic(run: svc.InteractiveRun, method: str, limit_type: str) -> None:
    """The Phase II monitoring statistic of each chamber against its own frozen limits."""
    canonical = run.result.canonical
    assert canonical is not None
    pair = canonical.charts.get((method, limit_type))
    if pair is None or not any(chart.points for chart in pair):
        return
    st.subheader(f"Monitoring statistic: {method}, {limit_type} limits")
    for column, role, chart in zip(
        st.columns(2, gap="medium"), ("faulted", "sibling"), pair, strict=True
    ):
        with column:
            _plot_chamber_statistic(run, method, role, chart)
    st.caption(
        "Phase I limits stay fixed in Phase II. The vertical ranges of the two charts differ: "
        "compare each line with its own limits, not across charts."
    )
    if method == "CUSUM":
        st.caption(
            "Signed CUSUM shows the larger of the upward (+) and downward (−) accumulated "
            "deviations at each lot. An alarm occurs when its magnitude exceeds the decision "
            "limit. It is not reset after an alarm or maintenance, so it can keep alarming until "
            "it decays."
        )


def _plot_chambers(run: svc.InteractiveRun) -> None:
    canonical = run.result.canonical
    assert canonical is not None
    st.subheader(_metric_label(run))
    y = _y(_metric_label(run))
    styles = (
        (_FAULTED, None, "━"),
        (_SIBLING, [6, 3], "╍"),
        (_MAINTENANCE, [2, 2], "┄"),
        (_ONSET, [8, 2, 2, 2], "╌"),
    )
    layers: list[Any] = []
    key: list[tuple[str, str, str]] = []
    for i, (cid, series) in enumerate(canonical.series.items()):
        color, dash, glyph = styles[i % len(styles)]
        layers.append(_line(_series_points(series), color, y, dash))
        key.append((glyph, color, str(cid)))
    _chart(layers, key, 320, "Lot means per chamber over time, synthetic data.")
    if _basis(run.config.analysis):
        st.caption(
            "Spec limits are not drawn here: they apply to single site readings, and lot means "
            "vary less than those."
        )


# --------------------------------------------------------------------------- interactive view


def _capability(row: dict[str, Any], unit: str) -> list[tuple[str, str]]:
    """Card rows; yields come with the counts and 95% interval the case runner stored."""
    fields = [
        ("mean", _with_unit("Mean", unit), "{:,.1f}"),
        ("cp", "Cp", "{:.2f}"),
        ("cpk", "Cpk", "{:.2f}"),
        ("pp", "Pp", "{:.2f}"),
        ("ppk", "Ppk", "{:.2f}"),
    ]
    out = [(name, _fmt(row[k], spec)) for k, name, spec in fields if k in row]
    for k, name, passed, total in (
        ("wafer_yield", "Wafer yield", "wafers_pass", "n_wafers"),
        ("lot_yield", "Lot yield", "lots_pass", "n_lots"),
    ):
        if k not in row:
            continue
        counts = f" ({row[passed]:,} of {row[total]:,})" if passed in row and total in row else ""
        out.append((name, _fmt(row[k], "{:.1%}") + counts))
        low, high = row.get(f"{k}_ci95_lo"), row.get(f"{k}_ci95_hi")
        if low is not None and high is not None:
            out.append((f"{name}, 95% interval", f"{low:.1%} to {high:.1%}"))
    if "dppm" in row:
        out.append(("DPPM", _fmt(row["dppm"], "{:,.0f}")))
    return out


def _capability_notes(run: svc.InteractiveRun, rows: list[dict[str, Any]]) -> None:
    """What the capability cards above are based on."""
    _show_basis(run.config.analysis)
    if any(r.get("wafer_yield_ci95_lo") is not None for r in rows):
        st.caption(
            "The 95% intervals cover this one seed only. The wafer interval is a Wilson "
            "interval whose effective sample size is reduced when the estimated within-lot "
            "correlation (ICC) is positive. If every wafer passes or every wafer fails across two "
            "or more lots, there is no variation to estimate ICC from, so it falls back to 0 and "
            "the interval is not adjusted for within-lot clustering. That does not show that "
            "wafers are independent; check the lot-level results too. The lot interval is a "
            "plain Wilson interval. The spread between seeds is under Frozen case results."
        )


def _monitored_before_onset(run: svc.InteractiveRun, n_phase_i: int) -> int | None:
    """Healthy Phase II lots on the faulted chamber (None if the case has no scored fault)."""
    healthy = _healthy_lots(run.config)
    return None if healthy is None else max(0, healthy - n_phase_i)


def _delay(row: dict[str, Any]) -> str:
    return _fmt(row.get("detection_delay_h"), "{:.1f} h") if row.get("detected") else "Not detected"


def _lead_time(row: dict[str, Any]) -> str:
    """Lead time, or which of its two events is missing."""
    if row.get("lead_time_h") is not None:
        return _fmt(row["lead_time_h"], "{:+.1f} h")
    return "Undefined: no breach" if row.get("detected") else "Undefined: no alarm"


def _lead_time_note(row: dict[str, Any], chamber: str) -> str:
    """Case 3 in words: what the lead time measures, or why this run has none."""
    text = (
        "Yield breach: the first lot from fault onset on that fails the lot-pass rule in the "
        "counterfactual, the same seed without maintenance. Lead time: breach time minus first "
        "credited alarm time. "
    )
    if row.get("lead_time_h") is None:
        if row.get("detected"):
            text += (
                "It is undefined here because the counterfactual never breached in its simulated "
                "lots; any breach would come later than those lots. "
            )
        else:
            text += (
                f"It is undefined here because no alarm fired on {chamber} while the fault was "
                "active. That is a missed fault, not a lead time of zero. "
            )
    if row.get("breach_before_maintenance"):
        text += "The breach falls before the maintenance, so the main run has it too."
    elif row.get("cf_breach_h_after_onset") is not None:
        text += "The breach falls at or after the maintenance, so it is in the counterfactual only."
    return text.strip()


def _headline(run: svc.InteractiveRun, method: str, limit_type: str) -> list[tuple[str, str]]:
    """Outcome for the selected method and limits, before any chart; also returned as text."""
    canonical = run.result.canonical
    assert canonical is not None
    wanted = (method, limit_type)
    row = next(
        (r for r in canonical.rows if (r.get("method"), r.get("limit_type")) == wanted), None
    )
    pair = canonical.charts.get(wanted)
    if row is None or pair is None:
        st.info("This run has no scored result for the selected method and limits.")
        return []
    selected = f"{method}, {limit_type} limits"
    st.markdown(f"**{selected}**")
    # with the longest Phase I no healthy lot is left to monitor, so there is no rate
    monitored = _monitored_before_onset(run, len(pair[0].phase_i))
    before = "" if monitored is None else f" of {monitored}"
    items = [
        (
            "Fault detected",
            "Yes" if row.get("detected") else "No",
            "Yes if at least one alarm fired on the faulted chamber while the fault was active.",
        ),
        (
            "Delay after fault onset",
            _delay(row),
            "Hours from fault onset to the first alarm while the fault was active.",
        ),
        (
            f"False-alarm lots before onset, {pair[0].chamber_id}",
            "Undefined: 0 healthy lots monitored"
            if monitored == 0
            else _fmt(row.get("pre_fault_false_alarms"), "{:,.0f}" + before),
            "Phase II lots that alarmed before the fault started, out of all such lots. Undefined "
            "if Phase I uses every healthy lot.",
        ),
        (
            f"False-alarm lots, {pair[1].chamber_id} (no fault)",
            _fmt(row.get("sibling_alarm_count"), "{:,.0f}" + f" of {len(pair[1].phase_ii)}"),
            "Phase II lots that alarmed on the healthy sibling chamber, out of all its Phase II "
            "lots.",
        ),
    ]
    if "lead_time_h" in row:
        breach_h = row.get("cf_breach_h_after_onset")
        items += [
            (
                "Yield breach without maintenance",
                "Not reached" if breach_h is None else f"{breach_h:.1f} h after onset",
                "First lot that fails the lot-pass rule in the same seed simulated without "
                "maintenance (the counterfactual).",
            ),
            (
                "Lead time to yield breach",
                _lead_time(row),
                "Counterfactual breach time minus first alarm time. Negative: the alarm came "
                "after the breach.",
            ),
        ]
    per_row = 3 if len(items) > 4 else 4
    for start in range(0, len(items), per_row):
        shown = items[start : start + per_row]
        for column, (name, value, tip) in zip(st.columns(per_row), shown, strict=False):
            column.metric(name, value, help=tip)
    notes = [f"{name} at {_clock(time)} UTC" for name, time, _ in _events(run, pair[0])]
    first = row.get("first_alarm_timestamp")
    if first is not None and first == first:
        notes.append(f"first credited alarm at {_clock(first)} UTC")
    breach = canonical.extra.get("breach_timestamp")
    if breach is not None:
        notes.append(f"yield breach without maintenance at {_clock(breach)} UTC")
    if notes:
        line = ", ".join(notes)
        st.caption(line[0].upper() + line[1:] + ".")
    if "lead_time_h" in row:
        st.caption(_lead_time_note(row, pair[0].chamber_id))
    if not row.get("detected"):
        others = [str(r["method"]) for r in canonical.rows if r.get("detected")]
        st.caption(
            f"Methods that detected the fault in this run: {', '.join(others) or 'none'}. One seed "
            "does not rank the methods."
        )
    return [("Method", selected)] + [(name, value) for name, value, _ in items]


def _method_cards(run: svc.InteractiveRun) -> list[Card]:
    canonical = run.result.canonical
    assert canonical is not None
    fields = [
        ("faulted_alarm_count", "Alarm lots, faulted chamber"),
        ("pre_fault_false_alarms", "of these, before onset"),
        ("post_fault_alarms", "of these, after the fault ended"),
        ("sibling_alarm_count", "Alarm lots, sibling"),
    ]
    cards: list[Card] = []
    for r in canonical.rows:
        lines = [
            ("Fault detected", "Yes" if r.get("detected") else "No"),
            ("Delay after onset", _delay(r)),
        ]
        if "lead_time_h" in r:
            lines.append(("Lead time to yield breach", _lead_time(r)))
        unmonitored = _monitored_before_onset(run, r.get("n_phase_i") or 0) == 0
        for k, name in fields:
            if k == "pre_fault_false_alarms" and unmonitored:
                lines.append((name, "No healthy lots monitored"))
            elif k in r:
                lines.append((name, _fmt(r[k], "{:,.0f}")))
        cards.append((f"{r.get('method', '–')}, {r.get('limit_type', '–')} limits", lines))
    return cards


def _show_run(kind: str, run: svc.InteractiveRun, stale: bool) -> list[tuple[str, str]]:
    """Full results; returns the main outcome as (name, value) for the summary above the form."""
    canonical = run.result.canonical
    if canonical is None or not canonical.rows:
        st.error("The run produced no data.")
        return []
    faulted = canonical.faulted_series
    has_charts = bool(canonical.charts) and faulted is not None
    if has_charts and faulted is not None and faulted.empty:
        st.error("The run produced no data.")
        return []
    unit = _unit(run)
    outcome: list[tuple[str, str]] = []
    title = "Key results (one seed, out of date)" if stale else "Key results (one seed)"
    st.subheader(title, anchor="full-results")
    if has_charts:
        # the numbers come first on the page; the selectors that choose them follow
        head = st.container()
        methods = sorted({m for m, _ in canonical.charts})
        limits = sorted({lt for _, lt in canonical.charts})
        c1, c2, _ = st.columns([1, 1, 2])
        m_sel = c1.selectbox(
            "Alarm method shown",
            methods,
            key="alarm_method",
            help="Changes the key results above and the charts below. No new run is needed.",
        )
        if len(limits) > 1:
            l_sel = c2.selectbox("Alarm limit type shown", limits, key="alarm_limit")
        else:
            # an interactive run holds one limit type, so there is nothing to select
            l_sel = limits[0]
            c2.markdown(f"**Limit type in this run:** {l_sel}")
            c2.caption("For the other type, change Limit type in Run settings and run again.")
        with head:
            outcome = _headline(run, m_sel, l_sel)
    if kind == "chamber_comparison":
        outcome = [
            (f"{name}, {r.get('chamber_id', '–')}", _fmt(r.get(field_name), spec))
            for name, field_name, spec in (
                ("Ppk", "ppk", "{:.2f}"),
                ("Wafer yield", "wafer_yield", "{:.1%}"),
            )
            for r in canonical.rows
        ]
        analysis = run.config.analysis
        spec, share = analysis["spec"], analysis["lot_pass_threshold"]
        outcome += [
            ("Site spec limits", f"LSL {spec['lsl']:,g}, USL {spec['usl']:,g} {unit}".rstrip()),
            ("Wafers that must pass per lot", "all" if share == 1 else f"at least {share:.0%}"),
        ]
        _cards(
            [
                (
                    f"{r.get('chamber_id', '–')} ({r.get('chamber_role', '–')})",
                    _capability(r, unit),
                )
                for r in canonical.rows
            ]
        )
        _capability_notes(run, canonical.rows)
    elif kind == "degradation_recovery":
        # the runner's own windows also hold Cp, Pp, counts and intervals; the table does not
        windows = canonical.extra.get("windows") or {
            r["window"]: r for r in _rows_with(svc.canonical_tables(kind, run), "window")
        }
        _cards(
            [
                (str(window).replace("_", " ").capitalize(), _capability(r, unit))
                for window, r in windows.items()
            ]
        )
        st.caption(
            "Baseline: lots before fault onset. Degraded: from onset up to the maintenance. Post "
            "maintenance: from the maintenance on. All three come from the main run, not the "
            "counterfactual."
        )
        _capability_notes(run, list(windows.values()))
    if has_charts:
        _plot(run, m_sel, l_sel)
        _plot_statistic(run, m_sel, l_sel)
        st.subheader("All methods in this run")
        _cards(_method_cards(run))
        st.caption(
            "Only alarms while the fault is active count as a detection. Alarms after the fault "
            "ended or was repaired are reported but not credited."
        )
    elif canonical.series:
        _plot_chambers(run)
    if has_charts:
        alarms = svc.alarm_table(run)
        with st.expander(f"Alarm list, all methods ({len(alarms)})"):
            if alarms.empty:
                st.info("No alarms were raised in Phase II for this run.")
            else:
                st.dataframe(alarms, width="stretch", column_config=COLUMN_LABELS)
    with st.expander("Full raw KPIs"):
        if kind != "detection_comparison":
            for title, rows in svc.canonical_tables(kind, run):
                _table(title, rows)
            st.markdown("**All raw fields**")
        st.dataframe(canonical.rows, width="stretch")
    _show_manifest(run.manifest)
    return outcome


def _healthy_lots(config: Any) -> int | None:
    """Lots before the scored fault becomes active, or None if there is no such fault.

    detection.score_detection refuses a Phase I that contains a lot with the fault active, so
    this is also the longest Phase I that can run. The fault is chosen as in cases.py, and lot
    times are start time plus whole lot intervals, as in simulator.py.
    """
    analysis, simulation = config.analysis, config.simulation
    event = analysis.get("fault_event_id")
    chamber = (analysis.get("faulted_tool_id"), analysis.get("faulted_chamber_id"))
    faults = [
        f
        for f in simulation.faults
        if (f.event_id == event if event else (f.tool_id, f.chamber_id) == chamber)
    ]
    interval = timedelta(minutes=simulation.hierarchy.lot_interval_minutes)
    for lot in range(svc.n_lots_of(config)):
        if any(f.active_at(simulation.start_time + lot * interval) for f in faults):
            return lot
    return None


def _describe(settings: tuple[Any, ...]) -> str:
    """The settings a stored result was computed with."""
    name, seed, phase_i, limit_type, target = settings
    parts = [f"case {name}", f"seed {seed}"]
    if phase_i is not None:
        parts.append(f"Phase I {phase_i} lots")
    if limit_type is not None:
        parts.append(f"{limit_type} limits")
    if target is not None:
        parts.append(f"false-alarm target {target:g}")
    return ", ".join(parts)


def _interactive_view(options: list[svc.CaseOption]) -> None:
    st.header("Interactive run")
    st.caption(
        "Simulates one seed: a demonstration, not a citable result. Multi-seed statistics are "
        "under Frozen case results."
    )
    top = st.container()  # filled after a run, so the outcome is visible above the form
    if not options:
        st.error("No valid case configs found in configs/cases/.")
        return

    with st.container(border=True):
        _label("Run settings")
        labels = {f"{o.title} ({o.name})": o for o in options}
        opt = labels[st.selectbox("Case", list(labels), key="case")]
        config = svc.load_case_config(opt.path)
        can = svc.supports_overrides(config)
        n_lots = svc.n_lots_of(config)
        kind_label, blurb = _kind(opt.kind)
        st.caption(f"**{kind_label}** · {n_lots} lots per chamber. {blurb}")

        c1, c2, c3, c4 = st.columns(4)
        seed = c1.number_input(
            "Random seed",
            min_value=0,
            value=config.seeds.canonical,
            step=1,
            key="seed",
            help="Selects the simulated random draws. Any other seed is an exploratory run.",
        )
        c1.caption(f"The case's canonical demo seed is {config.seeds.canonical}.")
        phase_i: int | None = None
        healthy = _healthy_lots(config)
        longest = n_lots - 1 if healthy is None else healthy
        allowed = f"Allowed: 2 to {longest} lots."
        if healthy is not None:
            allowed += f" The fault starts after {healthy} lots; Phase I must be fault-free."
        if can["phase_i_n_lots"]:
            phase_i = int(
                c2.number_input(
                    "Phase I length (lots)",
                    min_value=0,
                    value=int(config.analysis["phase_i_n_lots"]),
                    step=1,
                    key="phase_i",
                    help="The first lots of each chamber, assumed healthy. They set the control "
                    "limits; all later lots are monitored as Phase II.",
                )
            )
            _field_note(c2, 2 <= phase_i <= longest, allowed)
            if phase_i == healthy:
                c2.caption(
                    f"With {phase_i} lots, 0 healthy lots are left to monitor before the fault, so "
                    "the false-alarm rate before onset is undefined."
                )
        else:
            c2.caption("This case kind has no Phase I length setting.")
        limit_type: str | None = None
        target: float | None = None
        if can["limit_type"]:
            choices = ["classical", "calibrated"]
            default = config.analysis["limit_types"][-1]
            limit_type = c3.selectbox(
                "Limit type",
                choices,
                index=choices.index(default) if default in choices else 0,
                key="limit_type",
                help="Classical: the case's standard chart multipliers. Calibrated: multipliers "
                "chosen to meet the false-alarm target, given the Phase I length.",
            )
            if limit_type == "calibrated" and can["false_alarm_target"]:
                target = float(
                    c4.number_input(
                        "False-alarm target (probability)",
                        min_value=0.0,
                        max_value=1.0,
                        value=float(config.analysis["false_alarm_target"]),
                        step=0.01,
                        key="target",
                        help="Probability of at least one false alarm on one healthy chamber over "
                        "the whole Phase II window, for each method. It is not a per-lot rate.",
                    )
                )
                _field_note(c4, 0 < target < 1, "Between 0 and 1, exclusive; over all of Phase II.")
        else:
            c3.caption("This case kind has no limit type setting.")

        clicked = st.button("Run", type="primary", key="run")
        st.caption("Simulates one seed and runs the case analysis; usually a few seconds.")

    settings = (opt.name, seed, phase_i, limit_type, target)
    if clicked:
        try:
            if phase_i is not None and not 2 <= phase_i <= longest:
                # service and scoring refuse these too, but each names a different limit
                raise ValueError(f"Phase I length is {phase_i} lots. {allowed}")
            with st.spinner("Simulating and analysing..."):
                result = svc.run_interactive(
                    config,
                    seed=int(seed),
                    phase_i_n_lots=phase_i,
                    limit_type=limit_type,
                    false_alarm_target=target,
                )
            st.session_state["last_run"] = result
            st.session_state["last_settings"] = settings
            st.session_state.pop("run_error", None)
        except ValueError as exc:
            st.session_state["run_error"] = (settings, f"Cannot run: {exc}")
        except Exception as exc:  # keep the page usable; never show a traceback
            message = f"Unexpected failure ({type(exc).__name__}): {exc}"
            st.session_state["run_error"] = (settings, message)

    # the message stays until the settings change or a run succeeds
    error = st.session_state.get("run_error")
    failed = error is not None and error[0] == settings
    if failed:
        st.error(error[1])

    run: svc.InteractiveRun | None = st.session_state.get("last_run")
    if run is None:
        if failed:
            st.info("No valid result to show yet. Correct the settings above and press Run.")
        else:
            st.info("No run yet. Choose settings and press Run.")
        return
    last = st.session_state["last_settings"]
    stale = settings != last
    reason = "The latest run failed." if failed else "The settings have changed."
    if stale:
        st.warning(
            f"**Out of date: previous valid result.** {reason} Everything below still belongs to: "
            f"{_describe(last)}. " + ("" if failed else "Press Run to update.")
        )
    else:
        wall = run.manifest.get("wall_time_s", "-")
        st.caption(f"Current result: {_describe(last)}. Computed in {wall} s.")
    # render with the kind of the case that was run, not the one now selected
    shown = run.manifest.get("case_name", "-")
    with st.container(key="stale_result" if stale else "current_result"):
        kind = next((o.kind for o in options if o.name == shown), opt.kind)
        outcome = _show_run(kind, run, stale)
    if outcome:
        _summary(top, outcome, _describe(last), reason if stale else None)


# --------------------------------------------------------------------------- page


def main() -> None:
    _html(_CSS)
    _brand()
    with st.container(key="synthetic_notice"):
        st.error(BANNER, icon=None)
    options = svc.list_case_options()
    for msg in svc.invalid_case_configs():
        st.warning(f"Skipped invalid case config - {msg}")
    view = st.radio("View", ["Frozen case results", "Interactive run"], horizontal=True, key="view")
    if view == "Frozen case results":
        if not options:
            st.error("No case configs found in configs/cases/.")
        else:
            _frozen_view(options)
    else:
        _interactive_view(options)


main()
