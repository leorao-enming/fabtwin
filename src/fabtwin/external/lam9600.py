"""LAM 9600 metal-etch benchmark (Wise et al.; Eigenvector Research): per-experiment SPC audit.

Data: 129 wafers (108 normal + 21 faulty) from three experiments (29, 31, 33) run weeks
apart; each wafer is a multi-sensor time series. The mean and covariance drift between
experiments, so every experiment is evaluated on its own and results are never pooled.

Evaluation protocol (frozen in configs/external/lam9600.toml):
- Features: one summary row per wafer (mean over the time series of every sensor; optionally
  also the std). This is the standard "wafer summary statistics" approach; it discards
  within-wafer dynamics, so it is a baseline, not a statement about what the sensors contain.
- Phase I = the first k normal wafers (run order) of the same experiment; Phase II = the
  remaining normals plus all faulty wafers. Phase I wafers are never scored.
- Detection rate = share of faulty wafers flagged; false-alarm rate = share of held-out
  normal wafers flagged. Reported per experiment, never only pooled.
- Univariate baseline: I-MR, EWMA and CUSUM per sensor (wafer order is the time axis). Rule
  for a wafer decision: flagged if ANY sensor's chart is out of control at that wafer.
  Multiple-testing caveat: with p sensors and independent charts the per-wafer false-alarm
  rate of the "any sensor" rule is about 1 - (1 - a)^p, so classical 3-sigma limits are far
  too tight for p ~ 15-20; calibrated limits therefore use a Bonferroni split of the target
  over sensors (target / p per sensor), which is conservative for correlated sensors.
  EWMA / CUSUM carry state across consecutive Phase II wafers, so a fault can inflate the
  alarms of neighbouring normal wafers; this is a property of the chart, not hidden.
- Multivariate: PCA T^2 and SPE on autoscaled summaries; component count from the
  cumulative-variance rule in the config.
- "Classical" = textbook limits; "calibrated" = ADR 0003 (false_alarm_target) multipliers
  from spc/calibration.py, whose target is the family-wise probability of at least one false
  alarm over the Phase II horizon (so the per-wafer rate is lower than the target).
"""

from __future__ import annotations

import csv
import hashlib
import json
import re
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import isfinite
from pathlib import Path
from typing import Any

import numpy as np

from fabtwin.spc import cusum as cusum_chart
from fabtwin.spc import ewma as ewma_chart
from fabtwin.spc import imr as imr_chart
from fabtwin.spc.calibration import Calibration, pca_multiplier, univariate_multiplier
from fabtwin.spc.capability import sigma_within
from fabtwin.spc.pca_monitor import apply_phase_ii as pca_apply
from fabtwin.spc.pca_monitor import fit_phase_i as pca_fit

DEFAULT_CONFIG = Path(__file__).resolve().parents[3] / "configs" / "external" / "lam9600.toml"
METHODS = ("I-MR", "EWMA", "CUSUM", "PCA-T2", "PCA-SPE")


class Lam9600LayoutError(ValueError):
    """The .mat file does not match the assumed layout; the message lists what was found."""


# ----------------------------------------------------------------------------- config


@dataclass(frozen=True)
class Lam9600Config:
    summary: str = "mean"
    phase_i_fraction: float = 0.5
    phase_i_min: int = 10
    phase_i_max: int = 30
    variance_threshold: float = 0.90
    alpha: float = 0.01
    ewma_lambda: float = 0.3
    ewma_l: float = 3.0
    cusum_k_sigma: float = 0.5
    cusum_h_sigma: float = 5.0
    imr_k: float = 3.0
    false_alarm_target: float = 0.05
    n_sim_univariate: int = 20000
    n_sim_pca: int = 2000
    seed: int = 20261122


def load_config(path: Path | str = DEFAULT_CONFIG) -> Lam9600Config:
    with open(path, "rb") as fh:
        raw = tomllib.load(fh)
    flat: dict[str, Any] = {}
    for section in ("features", "split", "pca", "univariate", "calibration"):
        flat.update(raw.get(section, {}))
    names = {f for f in Lam9600Config.__dataclass_fields__}
    unknown = set(flat) - names
    if unknown:
        raise ValueError(f"unknown keys in {path}: {sorted(unknown)}")
    return Lam9600Config(**flat)


# ----------------------------------------------------------------------------- data model


@dataclass(frozen=True)
class ExperimentData:
    experiment: int
    wafer_ids: list[str]
    labels: np.ndarray  # 0 normal, 1 faulty; run order
    features: np.ndarray  # (n_wafers, n_features)


def wafer_features(series: Sequence[np.ndarray], summary: str = "mean") -> np.ndarray:
    """One row per wafer: per-sensor mean (and std for "mean_std") over its time series."""
    rows = []
    for s in series:
        a = np.asarray(s, dtype=float)
        if a.ndim != 2 or a.shape[0] < 1:
            raise ValueError("each wafer must be a 2-D (time x sensors) array")
        if summary == "mean":
            rows.append(a.mean(axis=0))
        elif summary == "mean_std":
            sd = a.std(axis=0, ddof=1) if a.shape[0] > 1 else np.zeros(a.shape[1])
            rows.append(np.concatenate([a.mean(axis=0), sd]))
        else:
            raise ValueError(f"unknown summary {summary!r} (use 'mean' or 'mean_std')")
    return np.vstack(rows)


def phase_i_size(n_normals: int, cfg: Lam9600Config) -> int:
    k = round(cfg.phase_i_fraction * n_normals)
    k = max(cfg.phase_i_min, min(cfg.phase_i_max, k))
    return min(k, n_normals)


def split_phase(labels: np.ndarray, cfg: Lam9600Config) -> tuple[np.ndarray, np.ndarray]:
    """Indices of Phase I (first k normals) and Phase II (rest of normals + all faults)."""
    labels = np.asarray(labels)
    normals = np.flatnonzero(labels == 0)
    k = phase_i_size(len(normals), cfg)
    phase_i = normals[:k]
    phase_ii = np.setdiff1d(np.arange(len(labels)), phase_i)
    return phase_i, phase_ii


# ----------------------------------------------------------------------------- evaluation


def _univariate_alarms(
    method: str, f_i: np.ndarray, f_ii: np.ndarray, cfg: Lam9600Config, calibrated: bool
) -> tuple[np.ndarray, dict[str, Any]]:
    n, p = f_i.shape
    h = f_ii.shape[0]
    info: dict[str, Any] = {}
    mult: float | None = None
    if calibrated:
        per_sensor = cfg.false_alarm_target / p
        cal: Calibration = univariate_multiplier(
            method,  # type: ignore[arg-type]
            n,
            h,
            per_sensor,
            lam=cfg.ewma_lambda,
            k_sigma=cfg.cusum_k_sigma,
            n_sim=cfg.n_sim_univariate,
            seed=cfg.seed,
        )
        mult = cal.multiplier
        info = {"multiplier": mult, "per_sensor_target": per_sensor}
    alarm = np.zeros(h, dtype=bool)
    for j in range(p):
        xi, xii = f_i[:, j].tolist(), f_ii[:, j].tolist()
        sigma = sigma_within(xi)
        if sigma <= 0:
            raise ValueError(f"sensor column {j} has zero moving-range sigma in Phase I")
        mean = float(np.mean(xi))
        if method == "I-MR":
            lim = imr_chart.fit_phase_i(xi, k=mult if mult is not None else cfg.imr_k)
            flags = [pt.out_of_control for pt in imr_chart.apply_phase_ii(xii, lim)]
        elif method == "EWMA":
            lim = ewma_chart.fit_phase_i(
                mean, sigma, cfg.ewma_lambda, mult if mult is not None else cfg.ewma_l
            )
            flags = [pt.out_of_control for pt in ewma_chart.apply_phase_ii(xii, lim)]
        else:
            hs = mult if mult is not None else cfg.cusum_h_sigma
            lim = cusum_chart.fit_phase_i(mean, cfg.cusum_k_sigma * sigma, hs * sigma)
            flags = [pt.out_of_control for pt in cusum_chart.apply_phase_ii(xii, lim)]
        alarm |= np.asarray(flags, dtype=bool)
    return alarm, info


def _pca_alarms(
    f_i: np.ndarray, f_ii: np.ndarray, cfg: Lam9600Config, calibrated: bool
) -> tuple[dict[str, np.ndarray], dict[str, Any]]:
    model = pca_fit(f_i, alpha=cfg.alpha, variance_threshold=cfg.variance_threshold)
    sc = pca_apply(f_ii, model)
    t2r, sper = sc.t2 / model.t2_limit, sc.spe / model.spe_limit
    info: dict[str, Any] = {
        "n_components": model.n_components,
        "cumulative_variance_retained": model.params["cumulative_variance_retained"],
    }
    c_t2 = c_spe = 1.0
    if calibrated:
        for stat in ("T2", "SPE"):
            cal = pca_multiplier(
                f_i,
                f_ii.shape[0],
                cfg.false_alarm_target,
                statistic=stat,
                alpha=cfg.alpha,
                variance_threshold=cfg.variance_threshold,
                n_sim=cfg.n_sim_pca,
                seed=cfg.seed,
            )
            if stat == "T2":
                c_t2 = cal.multiplier
            else:
                c_spe = cal.multiplier
        info["limit_factor_T2"] = c_t2
        info["limit_factor_SPE"] = c_spe
    return {"PCA-T2": t2r > c_t2, "PCA-SPE": sper > c_spe}, info


def _rates(alarm: np.ndarray, is_fault: np.ndarray) -> dict[str, Any]:
    n_f, n_n = int(is_fault.sum()), int((~is_fault).sum())
    det = float(alarm[is_fault].mean()) if n_f else float("nan")
    fa = float(alarm[~is_fault].mean()) if n_n else float("nan")
    return {
        "detection_rate": det,
        "false_alarm_rate": fa,
        "n_faulty_scored": n_f,
        "n_normal_scored": n_n,
    }


def evaluate_experiment(
    data: ExperimentData, cfg: Lam9600Config, *, calibrated: bool
) -> dict[str, Any]:
    """All methods on one experiment with either classical or calibrated limits."""
    phase_i, phase_ii = split_phase(data.labels, cfg)
    f_i, f_ii = data.features[phase_i], data.features[phase_ii]
    is_fault = data.labels[phase_ii] == 1
    if f_i.shape[0] < 3:
        raise ValueError(f"experiment {data.experiment}: Phase I has {f_i.shape[0]} wafers")
    methods: dict[str, Any] = {}
    for m in ("I-MR", "EWMA", "CUSUM"):
        alarm, info = _univariate_alarms(m, f_i, f_ii, cfg, calibrated)
        methods[m] = {**_rates(alarm, is_fault), **info}
    pca_alarms, pca_info = _pca_alarms(f_i, f_ii, cfg, calibrated)
    for m, alarm in pca_alarms.items():
        methods[m] = {**_rates(alarm, is_fault), **pca_info}
    return {
        "experiment": data.experiment,
        "limits": "calibrated" if calibrated else "classical",
        "n_phase_i": int(len(phase_i)),
        "n_phase_ii": int(len(phase_ii)),
        "phase_i_wafers": [data.wafer_ids[i] for i in phase_i],
        "scored_wafers": [data.wafer_ids[i] for i in phase_ii],
        "methods": methods,
    }


def drift_summary(experiments: Sequence[ExperimentData], cfg: Lam9600Config) -> dict[str, Any]:
    """Cross-experiment drift: how far each experiment's normal-wafer mean sits from the
    others (in units of the pooled-within std), and how a model fitted in experiment A
    behaves on the normals of experiment B (classical PCA limits, no calibration)."""
    out: dict[str, Any] = {"mean_shift_in_sigma": {}, "cross_false_alarm_rate": {}}
    fitted: dict[int, Any] = {}
    for e in experiments:
        pi, _ = split_phase(e.labels, cfg)
        fitted[e.experiment] = (
            pca_fit(e.features[pi], alpha=cfg.alpha, variance_threshold=cfg.variance_threshold),
            e.features[pi],
        )
    for a in experiments:
        for b in experiments:
            if a.experiment == b.experiment:
                continue
            fa_i, fb_i = fitted[a.experiment][1], fitted[b.experiment][1]
            sd = np.sqrt((fa_i.var(axis=0, ddof=1) + fb_i.var(axis=0, ddof=1)) / 2)
            shift = np.abs(fa_i.mean(axis=0) - fb_i.mean(axis=0)) / sd
            key = f"{a.experiment}->{b.experiment}"
            out["mean_shift_in_sigma"][key] = float(shift.mean())
            normals_b = b.features[b.labels == 0]
            sc = pca_apply(normals_b, fitted[a.experiment][0])
            out["cross_false_alarm_rate"][key] = {
                "PCA-T2": float(sc.t2_alarm.mean()),
                "PCA-SPE": float(sc.spe_alarm.mean()),
            }
    out["note"] = (
        "mean_shift_in_sigma: mean over sensors of |difference of Phase I means| / pooled "
        "within-experiment std. cross_false_alarm_rate: fraction of ALL normal wafers of the "
        "second experiment flagged by a classical-limit PCA model fitted on the first "
        "experiment's Phase I; values far above alpha show the drift makes a frozen model stale."
    )
    return out


def stationarity_diagnostics(e: ExperimentData, cfg: Lam9600Config) -> dict[str, Any]:
    """Checks of the i.i.d. assumption the univariate limits rest on, from NORMAL wafers only
    (no fault labels beyond excluding faulty wafers, no detection results). Added 2026-12-03
    after the first real run to explain the univariate false-alarm rates; they describe the
    data and change no result."""
    p1, p2 = split_phase(e.labels, cfg)
    x1 = e.features[p1]
    normal_ii = [i for i in p2 if e.labels[i] == 0]
    x2 = e.features[normal_ii]
    sd = x1.std(axis=0, ddof=1)
    ok = sd > 0
    shift = np.abs(x2.mean(axis=0) - x1.mean(axis=0))[ok] / sd[ok]
    normals = e.features[e.labels == 0][:, ok]
    t = np.arange(len(normals))
    lag1 = [float(np.corrcoef(normals[:-1, j], normals[1:, j])[0, 1]) for j in range(ok.sum())]
    trend = [abs(float(np.corrcoef(t, normals[:, j])[0, 1])) for j in range(ok.sum())]
    return {
        "n_sensors": int(ok.sum()),
        "phase_ii_normal_shift_sigma_median": float(np.median(shift)),
        "sensors_shift_over_2_sigma": int((shift > 2).sum()),
        "lag1_autocorr_median": float(np.median(lag1)),
        "sensors_abs_time_corr_over_0_5": int(sum(c > 0.5 for c in trend)),
        "white_noise_bound_95": float(2 / np.sqrt(len(normals))),
        "phase_ii_normals_right_after_fault": int(
            sum(1 for i in normal_ii if i > 0 and e.labels[i - 1] == 1)
        ),
        "n_phase_ii_normals": len(normal_ii),
    }


def evaluate_all(
    experiments: Sequence[ExperimentData], cfg: Lam9600Config | None = None
) -> dict[str, Any]:
    cfg = cfg or load_config()
    per_exp = []
    for e in sorted(experiments, key=lambda x: x.experiment):
        per_exp.append(
            {
                "experiment": e.experiment,
                "n_wafers": len(e.labels),
                "n_normal": int((e.labels == 0).sum()),
                "n_faulty": int((e.labels == 1).sum()),
                "classical": evaluate_experiment(e, cfg, calibrated=False),
                "calibrated": evaluate_experiment(e, cfg, calibrated=True),
                "stationarity": stationarity_diagnostics(e, cfg),
            }
        )
    return {
        "dataset": "LAM 9600 metal etch (Wise et al.; Eigenvector Research)",
        "config": cfg.__dict__,
        "protocol": (
            "per experiment: Phase I = first k normal wafers; Phase II = remaining normals + "
            "faults; wafer flagged by univariate method if any sensor alarms; rates reported "
            "per experiment, never pooled"
        ),
        "experiments": per_exp,
        "drift": drift_summary(experiments, cfg),
    }


def markdown_table(result: Mapping[str, Any]) -> str:
    lines = [
        "# LAM 9600 comparison (per experiment, never pooled)",
        "",
        "Detection = share of faulty wafers flagged; FA = share of held-out normal wafers flagged.",
        "",
        "| experiment | limits | method | detection | false alarm | faults | normals scored |",
        "|---|---|---|---|---|---|---|",
    ]
    for e in result["experiments"]:
        for kind in ("classical", "calibrated"):
            for m in METHODS:
                r = e[kind]["methods"][m]
                lines.append(
                    f"| {e['experiment']} | {kind} | {m} | {r['detection_rate']:.2f} | "
                    f"{r['false_alarm_rate']:.2f} | {r['n_faulty_scored']} | "
                    f"{r['n_normal_scored']} |"
                )
    d = result["drift"]
    lines += ["", "## Cross-experiment drift", "", d["note"], ""]
    lines += ["| from -> to | mean shift (sigma) | PCA-T2 FA | PCA-SPE FA |", "|---|---|---|---|"]
    for key, shift in d["mean_shift_in_sigma"].items():
        fa = d["cross_false_alarm_rate"][key]
        lines.append(f"| {key} | {shift:.2f} | {fa['PCA-T2']:.2f} | {fa['PCA-SPE']:.2f} |")
    return "\n".join(lines) + "\n"


# ----------------------------------------------------------------------------- CSV I/O


def write_experiment_csv(
    path: Path, wafer_ids: Sequence[str], labels: Sequence[int], series: Sequence[np.ndarray]
) -> None:
    """Tidy long CSV: wafer, label (0 normal / 1 faulty), t, sensor_01.. ; wafers in run order."""
    n_sensors = np.asarray(series[0]).shape[1]
    with open(path, "w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["wafer", "label", "t"] + [f"sensor_{j + 1:02d}" for j in range(n_sensors)])
        for wid, lab, s in zip(wafer_ids, labels, series, strict=True):
            for t, row in enumerate(np.asarray(s, dtype=float)):
                w.writerow([wid, int(lab), t, *[repr(float(v)) for v in row]])


def read_experiment_csv(path: Path, summary: str = "mean", experiment: int = 0) -> ExperimentData:
    """Read the converter format without silently merging distinct wafer blocks."""
    ids: list[str] = []
    labels: dict[str, int] = {}
    rows: dict[str, list[list[float]]] = {}
    previous: str | None = None
    with open(path, newline="") as fh:
        reader = csv.reader(fh)
        header = next(reader, [])
        if len(header) < 4 or header[:3] != ["wafer", "label", "t"]:
            raise ValueError(f"{path}: expected header wafer,label,t,sensor_*; got {header[:4]}")
        if len(set(header)) != len(header) or any(not name.strip() for name in header):
            raise ValueError(f"{path}: empty or duplicate header")
        for rec in reader:
            where = f"{path}:{reader.line_num}"
            if len(rec) != len(header):
                raise ValueError(f"{where}: row width does not match the header")
            wid = rec[0]
            if not wid.strip():
                raise ValueError(f"{where}: missing wafer ID")
            try:
                label, t = int(rec[1]), int(rec[2])
                values = [float(v) for v in rec[3:]]
            except ValueError as exc:
                raise ValueError(f"{where}: invalid label, sample index or sensor reading") from exc
            if label not in (0, 1):
                raise ValueError(f"{where}: label must be 0 or 1")
            if not all(isfinite(v) for v in values):
                raise ValueError(f"{where}: nonfinite sensor reading")
            if wid != previous:
                if wid in rows:
                    raise ValueError(f"{where}: wafer appears in separate blocks")
                ids.append(wid)
                rows[wid] = []
                labels[wid] = label
                previous = wid
            elif labels[wid] != label:
                raise ValueError(f"{where}: label changes within a wafer")
            if t != len(rows[wid]):
                raise ValueError(f"{where}: sample indices must start at zero and be consecutive")
            rows[wid].append(values)
    if not ids:
        raise ValueError(f"{path}: no wafer rows")
    feats = wafer_features([np.asarray(rows[i]) for i in ids], summary)
    return ExperimentData(experiment, ids, np.array([labels[i] for i in ids]), feats)


def load_data_dir(data_dir: Path, cfg: Lam9600Config) -> list[ExperimentData]:
    """Reads lam9600_exp<N>.csv files written by scripts/lam9600_convert.py."""
    paths: dict[int, Path] = {}
    for path in sorted(Path(data_dir).glob("lam9600_exp*.csv")):
        num = int(path.stem.removeprefix("lam9600_exp"))
        if num in paths:
            raise ValueError(f"duplicate experiment {num}: {paths[num]} and {path}")
        paths[num] = path
    return [read_experiment_csv(path, cfg.summary, num) for num, path in paths.items()]


# ----------------------------------------------------------------------------- .mat converter

_ASSUMED_LAYOUT = (
    "Assumed layout (NOT verified against the real file): one or more MATLAB variables/struct "
    "fields holding wafers as a cell array of 2-D numeric matrices (time x sensors), a numeric "
    "label vector with one entry per wafer (0 normal / non-zero faulty), and a numeric "
    "experiment vector with one entry per wafer (29, 31, 33). Wafer collections concatenate in "
    "the order given. Use the explicit paths (--wafers, --labels, --experiments; dotted names "
    "such as LAMDATA.calibration) when auto-detection is ambiguous."
)


def _walk(obj: Any, path: str, out: dict[str, Any]) -> None:
    if hasattr(obj, "_fieldnames"):  # scipy mat_struct
        for name in obj._fieldnames:
            _walk(getattr(obj, name), f"{path}.{name}" if path else name, out)
        return
    if isinstance(obj, np.ndarray) and obj.dtype.names:  # structured array
        if obj.size == 1:
            for name in obj.dtype.names:
                _walk(obj[name].item(), f"{path}.{name}" if path else name, out)
            return
    out[path] = obj


def _describe(found: Mapping[str, Any]) -> str:
    lines = []
    for p, v in found.items():
        if isinstance(v, np.ndarray):
            lines.append(f"  {p}: ndarray dtype={v.dtype} shape={v.shape}")
        else:
            lines.append(f"  {p}: {type(v).__name__}")
    return "\n".join(lines) or "  (no variables)"


def _is_wafer_collection(v: Any) -> bool:
    if not (isinstance(v, np.ndarray) and v.dtype == object and v.size >= 2):
        return False
    return all(
        isinstance(e, np.ndarray) and e.ndim == 2 and np.issubdtype(e.dtype, np.number)
        for e in v.ravel()
    )


def _numeric_vector(v: Any) -> np.ndarray | None:
    if isinstance(v, np.ndarray) and np.issubdtype(v.dtype, np.number) and v.size >= 2:
        if v.ndim == 1 or (v.ndim == 2 and 1 in v.shape):
            return v.ravel()
    return None


def extract_wafers_from_mat(
    mat: Mapping[str, Any],
    *,
    wafers: Sequence[str] | None = None,
    labels: Sequence[str] | None = None,
    experiments: Sequence[str] | None = None,
) -> tuple[list[np.ndarray], np.ndarray, np.ndarray]:
    """Return (wafer series, labels, experiment ids) from a loadmat() dict, or raise
    Lam9600LayoutError listing the variables actually found."""
    found: dict[str, Any] = {}
    for k, v in mat.items():
        if not k.startswith("__"):
            _walk(v, k, found)

    def fail(why: str) -> Lam9600LayoutError:
        return Lam9600LayoutError(
            f"{why}\n{_ASSUMED_LAYOUT}\nVariables found in the file:\n{_describe(found)}"
        )

    def pick(paths: Sequence[str] | None, what: str) -> list[Any]:
        got = []
        for p in paths or []:
            if p not in found:
                raise fail(f"{what} path {p!r} not found")
            got.append(found[p])
        return got

    if wafers:
        wafer_sets = pick(wafers, "wafers")
        for p, v in zip(wafers, wafer_sets, strict=True):
            if not _is_wafer_collection(v):
                raise fail(f"{p!r} is not a collection of 2-D numeric matrices")
    else:
        wafer_sets = [v for v in found.values() if _is_wafer_collection(v)]
        if len(wafer_sets) != 1:
            raise fail(f"found {len(wafer_sets)} wafer collections, need exactly 1 (or --wafers)")
    series = [np.asarray(e, dtype=float) for ws in wafer_sets for e in ws.ravel()]
    n = len(series)
    if len({s.shape[1] for s in series}) != 1:
        raise fail("wafers have differing sensor counts")

    def explicit(paths: Sequence[str], what: str) -> np.ndarray:
        parts = []
        for v in pick(paths, what):
            vec = _numeric_vector(v)
            if vec is None:
                raise fail(f"{what} entry is not a numeric vector")
            parts.append(vec)
        out = np.concatenate(parts)
        if len(out) != n:
            raise fail(f"{what} has {len(out)} entries but there are {n} wafers")
        return out

    cands = [v for v in (_numeric_vector(x) for x in found.values()) if v is not None]
    cands = [v for v in cands if len(v) == n]
    if labels:
        lab = explicit(labels, "labels")
    if experiments:
        exp = explicit(experiments, "experiments")
    if not (labels and experiments):
        # Auto mode: exactly two length-n vectors; the one with <=2 distinct values is the label.
        if len(cands) != 2:
            raise fail(f"auto-detection needs exactly 2 length-{n} vectors, found {len(cands)}")
        few = [v for v in cands if len(np.unique(v)) <= 2]
        many = [v for v in cands if len(np.unique(v)) > 2]
        if len(few) != 1 or len(many) != 1:
            raise fail("cannot tell the label vector from the experiment vector")
        if not labels:
            lab = few[0]
        if not experiments:
            exp = many[0]
    return series, (lab != 0).astype(int), exp.astype(int)


# Columns of the Eigenvector file that are not sensor readings: the time stamp and the recipe
# step number. They are dropped before any feature is computed (decided before the first real
# run; see configs/external/lam9600.toml).
NON_SENSOR_COLUMNS = ("Time", "Step Number")
_WAFER_NAME = re.compile(r"^l(\d{2})(\d{2,})\.txm$")


@dataclass(frozen=True)
class LamDataWafer:
    name: str  # e.g. "l2915.txm"
    experiment: int  # 29 / 31 / 33, from the name
    number: int  # wafer number within the experiment, from the name (run order)
    label: int  # 0 = calibration (normal), 1 = test (faulty)
    fault: str | None  # fault description for test wafers
    series: np.ndarray  # time x sensors, non-sensor columns removed


def extract_lamdata(mat: Mapping[str, Any]) -> tuple[list[LamDataWafer], list[str]]:
    """The layout of Eigenvector's MACHINE_Data.mat, verified against the real file on
    2026-12-03: a struct `LAMDATA` with `calibration` (108 normal wafers) and `test` (21
    faulty wafers) cell arrays of time x 21 matrices, `calib_names` / `test_names` such as
    "l2915.txm" (experiment 29, wafer 15), `fault_names` and `variables`.

    Returns wafers sorted by (experiment, wafer number) - the run order - and the names of
    the sensor columns kept."""
    if "LAMDATA" not in mat:
        raise Lam9600LayoutError("no LAMDATA struct in the file")
    d = mat["LAMDATA"]
    need = ("calibration", "calib_names", "test", "test_names", "fault_names", "variables")
    missing = [f for f in need if not hasattr(d, f)]
    if missing:
        raise Lam9600LayoutError(f"LAMDATA lacks fields {missing}")
    variables = [str(v).strip() for v in np.atleast_1d(d.variables)]
    drop = [variables.index(c) for c in NON_SENSOR_COLUMNS if c in variables]
    keep = [j for j in range(len(variables)) if j not in drop]

    def parse(name: str) -> tuple[int, int]:
        m = _WAFER_NAME.match(name.strip())
        if not m:
            raise Lam9600LayoutError(f"unexpected wafer name {name!r}")
        return int(m.group(1)), int(m.group(2))

    out: list[LamDataWafer] = []
    groups = (
        (d.calibration, d.calib_names, None, 0),
        (d.test, d.test_names, d.fault_names, 1),
    )
    for cells, names, faults, label in groups:
        cells, names = list(np.atleast_1d(cells)), [str(n) for n in np.atleast_1d(names)]
        if len(cells) != len(names):
            raise Lam9600LayoutError("wafer and name counts differ")
        fl = [str(f).strip() for f in np.atleast_1d(faults)] if faults is not None else None
        for i, (cell, name) in enumerate(zip(cells, names, strict=True)):
            arr = np.asarray(cell, dtype=float)
            if arr.ndim != 2 or arr.shape[1] != len(variables):
                raise Lam9600LayoutError(f"{name.strip()}: shape {arr.shape}")
            exp, num = parse(name)
            out.append(
                LamDataWafer(name.strip(), exp, num, label, fl[i] if fl else None, arr[:, keep])
            )
    names_seen = [(w.experiment, w.number) for w in out]
    if len(set(names_seen)) != len(names_seen):
        raise Lam9600LayoutError("duplicate wafer names")
    out.sort(key=lambda w: (w.experiment, w.number))
    return out, [variables[j] for j in keep]


def convert_mat(
    mat_path: Path,
    out_dir: Path,
    *,
    wafers: Sequence[str] | None = None,
    labels: Sequence[str] | None = None,
    experiments: Sequence[str] | None = None,
) -> dict[int, Path]:
    """Convert a LAM 9600 .mat file to one tidy CSV per experiment in `out_dir`.

    Eigenvector's LAMDATA layout is read by `extract_lamdata` (wafer ids keep the original
    names, wafers are in run order, `lam9600_meta.json` records sensors, faults and the source
    file hash). Any other layout falls back to the introspecting `extract_wafers_from_mat`."""
    from scipy.io import loadmat

    mat = loadmat(str(mat_path), squeeze_me=True, struct_as_record=False)
    out_dir.mkdir(parents=True, exist_ok=True)
    written: dict[int, Path] = {}
    if "LAMDATA" in mat and not (wafers or labels or experiments):
        lam, sensors = extract_lamdata(mat)
        for e in sorted({w.experiment for w in lam}):
            ws = [w for w in lam if w.experiment == e]
            path = out_dir / f"lam9600_exp{e}.csv"
            write_experiment_csv(
                path,
                [w.name.removesuffix(".txm") for w in ws],
                [w.label for w in ws],
                [w.series for w in ws],
            )
            written[e] = path
        meta = {
            "source": mat_path.name,
            "source_sha256": hashlib.sha256(mat_path.read_bytes()).hexdigest(),
            "layout": "LAMDATA (Eigenvector MACHINE_Data.mat)",
            "dropped_columns": list(NON_SENSOR_COLUMNS),
            "sensors": {f"sensor_{j + 1:02d}": s for j, s in enumerate(sensors)},
            "wafers": [
                {
                    "id": w.name.removesuffix(".txm"),
                    "experiment": w.experiment,
                    "label": w.label,
                    "fault": w.fault,
                    "n_samples": int(w.series.shape[0]),
                }
                for w in lam
            ],
        }
        (out_dir / "lam9600_meta.json").write_text(json.dumps(meta, indent=2))
        return written
    series, lab, exp = extract_wafers_from_mat(
        mat, wafers=wafers, labels=labels, experiments=experiments
    )
    for e in sorted({int(x) for x in exp}):
        idx = [i for i in range(len(series)) if exp[i] == e]
        path = out_dir / f"lam9600_exp{e}.csv"
        write_experiment_csv(
            path,
            [f"e{e}_w{i + 1:03d}" for i in range(len(idx))],
            [lab[i] for i in idx],
            [series[i] for i in idx],
        )
        written[e] = path
    return written
