"""FabTwin Streamlit dashboard.

This file only renders. All simulation, SPC and KPI computation happens in
src/fabtwin (cases.py, app_service.py, ...); no formulas or SPC maths here. See docs/adr/.
"""

from __future__ import annotations

from typing import Any

import streamlit as st

from fabtwin import app_service as svc

st.set_page_config(page_title="FabTwin", layout="wide")

BANNER = (
    "SYNTHETIC DATA - this is a simulator, not a real fab. Nothing shown here comes "
    "from a real process, tool or product."
)


def _show_manifest(manifest: dict[str, Any]) -> None:
    st.subheader("Provenance")
    cols = st.columns(4)
    cols[0].metric("Seed", str(manifest.get("random_seed", "-")))
    cols[1].metric("Git SHA", str(manifest.get("git_sha", "-"))[:10])
    cols[2].metric("Config hash", str(manifest.get("config_hash", "-"))[7:19])
    cols[3].metric("Wall time (s)", str(manifest.get("wall_time_s", "-")))
    for w in manifest.get("warnings", []):
        st.warning(w)
    with st.expander("Full manifest"):
        st.json(manifest)


def _frozen_view(options: list[svc.CaseOption]) -> None:
    st.header("Frozen case results")
    for opt in options:
        try:
            data = svc.load_frozen_summary(opt.name)
        except ValueError as exc:
            st.error(str(exc))
            continue
        with st.expander(f"{opt.title} ({opt.name})", expanded=len(options) == 1):
            if data is None:
                st.info(
                    f"No frozen results for '{opt.name}' yet. Run `make cases` to generate "
                    f"cases/{opt.name}/summary.json and its figures."
                )
                continue
            st.write(data.get("case", {}).get("question", ""))
            st.caption(f"Config {data.get('config_path')}  |  {data.get('config_hash')}")
            for title, rows in svc.frozen_tables(opt.kind, data):
                st.subheader(title)
                if rows:
                    st.dataframe(rows, width="stretch")
                else:
                    st.info("No rows.")
            for fig in svc.frozen_figures(opt.name):
                st.image(str(fig), caption=fig.name)
            if data.get("manifest"):
                _show_manifest(data["manifest"])


def _ts(series: Any) -> Any:
    """Timestamps as real datetimes so the x axis is a time axis, not categories."""
    import pandas as pd

    return pd.to_datetime(series["timestamp"])


def _plot(run: svc.InteractiveRun, method: str, limit_type: str) -> None:
    import matplotlib.pyplot as plt

    canonical = run.result.canonical
    assert canonical is not None
    assert canonical.faulted_series is not None and canonical.sibling_series is not None
    fig, ax = plt.subplots(figsize=(10, 3.6))
    for label, series in (
        ("faulted", canonical.faulted_series),
        ("sibling", canonical.sibling_series),
    ):
        ax.plot(_ts(series), series["value"], marker=".", label=f"lot mean ({label})")
    cf = canonical.extra.get("counterfactual_series")
    if cf is not None:
        ax.plot(
            _ts(cf),
            cf["value"],
            linestyle="--",
            color="tab:gray",
            label="counterfactual (no maintenance)",
        )
        pm = svc.maintenance_timestamp(run.config)
        if pm is not None:
            ax.axvline(pm, color="tab:green", linestyle=":", label="maintenance (fixed PM slot)")
    alarms = svc.alarm_table(run)
    sel = alarms[(alarms["method"] == method) & (alarms["limit_type"] == limit_type)]
    for role, color in (("faulted", "tab:red"), ("sibling", "tab:purple")):
        pts = sel[sel["role"] == role]
        series = canonical.faulted_series if role == "faulted" else canonical.sibling_series
        merged = series[series["lot_id"].isin(pts["lot_id"])]
        ax.scatter(
            _ts(merged),
            merged["value"],
            c=color,
            s=60,
            zorder=3,
            label=f"{method} alarm ({role})",
        )
    ax.set_ylabel("lot mean")
    ax.legend(loc="best", fontsize=8)
    ax.set_title("Lot-mean series per chamber (SYNTHETIC)")
    st.pyplot(fig)
    plt.close(fig)


def _plot_chambers(run: svc.InteractiveRun) -> None:
    import matplotlib.pyplot as plt

    canonical = run.result.canonical
    assert canonical is not None
    fig, ax = plt.subplots(figsize=(10, 3.6))
    for cid, series in canonical.series.items():
        ax.plot(_ts(series), series["value"], marker=".", label=f"lot mean ({cid})")
    ax.set_ylabel("lot mean")
    ax.legend(loc="best", fontsize=8)
    ax.set_title("Lot-mean series per chamber (SYNTHETIC)")
    st.pyplot(fig)
    plt.close(fig)


def _show_run(kind: str, run: svc.InteractiveRun) -> None:
    canonical = run.result.canonical
    if canonical is None or not canonical.rows:
        st.error("The run produced no data.")
        return
    has_charts = bool(canonical.charts) and canonical.faulted_series is not None
    if has_charts:
        assert canonical.faulted_series is not None
        if canonical.faulted_series.empty:
            st.error("The run produced no data.")
            return
        methods = sorted({m for m, _ in canonical.charts})
        limits = sorted({lt for _, lt in canonical.charts})
        m_sel = st.selectbox("Alarm method shown", methods, key="alarm_method")
        l_sel = st.selectbox("Alarm limit type shown", limits, key="alarm_limit")
        _plot(run, m_sel, l_sel)
    elif canonical.series:
        _plot_chambers(run)
    st.subheader("KPIs (canonical seed)")
    if kind == "detection_comparison":
        st.dataframe(canonical.rows, width="stretch")
    else:
        for title, rows in svc.canonical_tables(kind, run):
            st.markdown(f"**{title}**")
            st.dataframe(rows, width="stretch")
    if has_charts:
        alarms = svc.alarm_table(run)
        st.subheader("Alarms")
        if alarms.empty:
            st.info("No alarms were raised in Phase II for this run.")
        else:
            st.dataframe(alarms, width="stretch")
    _show_manifest(run.manifest)


def _interactive_view(options: list[svc.CaseOption]) -> None:
    st.header("Interactive run")
    st.caption("Runs the canonical seed only: a demo artifact, not a citable result.")
    if not options:
        st.error("No valid case configs found in configs/cases/.")
        return
    labels = {f"{o.title} ({o.name})": o for o in options}
    opt = labels[st.selectbox("Case", list(labels), key="case")]
    config = svc.load_case_config(opt.path)
    can = svc.supports_overrides(config)

    c1, c2, c3 = st.columns(3)
    seed = c1.number_input(
        "Canonical seed", min_value=0, value=config.seeds.canonical, step=1, key="seed"
    )
    phase_i: int | None = None
    if can["phase_i_n_lots"]:
        phase_i = int(
            c2.number_input(
                f"Phase I length (lots; {svc.n_lots_of(config)} lots per chamber)",
                min_value=0,
                value=int(config.analysis["phase_i_n_lots"]),
                step=1,
                key="phase_i",
            )
        )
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
        )
        if limit_type == "calibrated" and can["false_alarm_target"]:
            target = float(
                c3.number_input(
                    "Calibration target (false-alarm prob.)",
                    min_value=0.0,
                    max_value=1.0,
                    value=float(config.analysis["false_alarm_target"]),
                    step=0.01,
                    key="target",
                )
            )

    if st.button("Run", type="primary", key="run"):
        try:
            with st.spinner("Simulating and analysing..."):
                st.session_state["last_run"] = svc.run_interactive(
                    config,
                    seed=int(seed),
                    phase_i_n_lots=phase_i,
                    limit_type=limit_type,
                    false_alarm_target=target,
                )
        except ValueError as exc:
            st.session_state.pop("last_run", None)
            st.error(f"Cannot run: {exc}")
        except Exception as exc:  # keep the page usable; never show a traceback
            st.session_state.pop("last_run", None)
            st.error(f"Unexpected failure ({type(exc).__name__}): {exc}")

    run: svc.InteractiveRun | None = st.session_state.get("last_run")
    if run is None:
        st.info("No run yet. Choose settings and press Run.")
        return
    _show_run(opt.kind, run)


def main() -> None:
    st.title("FabTwin")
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
