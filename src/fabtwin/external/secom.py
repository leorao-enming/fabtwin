"""SECOM methodology audit: loader, correct evaluation, and reproduced wrong evaluations.

The evaluation protocol is frozen in ``docs/secom-protocol.md`` (sha256 recorded in
``evidence/secom-protocol.sha256``); :func:`run_audit` refuses to run if they disagree.
The real SECOM data is not shipped or downloaded by this project. scikit-learn
(optional dependency group ``external``) is imported lazily inside functions.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import numpy.typing as npt

FloatArray = npt.NDArray[np.float64]

REPO_ROOT = Path(__file__).resolve().parents[3]
PROTOCOL_PATH = REPO_ROOT / "docs" / "secom-protocol.md"
PROTOCOL_HASH_PATH = REPO_ROOT / "evidence" / "secom-protocol.sha256"

DATA_FILE = "secom.data"
LABELS_FILE = "secom_labels.data"
EXPECTED_SHAPE = (1567, 590)

# Frozen protocol constants (docs/secom-protocol.md sections 2-5).
MAX_MISSING_FRACTION = 0.40
VARIANCE_EPS = 1e-12
SELECT_K = 20
N_SPLITS = 5
N_REPEATS = 5
BASE_SEED = 20261122
INNER_SPLITS = 3
INNER_SEED_OFFSET = 1000
COST_FN = 10.0
COST_FP = 1.0
RF_ESTIMATORS = 300
MODEL_NAMES = ("logreg", "rf")
VARIANTS = (
    "correct",
    "correct_select",
    "wrong_accuracy",
    "wrong_roc_auc",
    "wrong_leak_preprocess",
    "wrong_leak_select",
    "wrong_threshold_on_test",
)

DOWNLOAD_HELP = (
    "SECOM data files not found. Download the 'SECOM' data set from the UCI Machine Learning "
    "Repository (search 'UCI SECOM' / archive.ics.uci.edu, data set 'SECOM') and place the "
    f"two files '{DATA_FILE}' (1567 x 590 features, 'NaN' for missing) and "
    f"'{LABELS_FILE}' (label -1/1 plus timestamp) in one directory, then pass it as "
    "--data-dir. FabTwin never downloads this data itself."
)


class ProtocolHashError(RuntimeError):
    """The protocol file does not match its frozen sha256."""


# ----------------------------------------------------------------------------- protocol hash


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def verify_protocol(protocol_path: Path | None = None, hash_path: Path | None = None) -> str:
    """Return the protocol sha256 if it matches the recorded hash, else raise."""
    p = Path(protocol_path) if protocol_path is not None else PROTOCOL_PATH
    h = Path(hash_path) if hash_path is not None else PROTOCOL_HASH_PATH
    if not p.is_file():
        raise ProtocolHashError(f"protocol file missing: {p}")
    if not h.is_file():
        raise ProtocolHashError(f"protocol hash file missing: {h}")
    tokens = h.read_text().split()
    recorded = tokens[0].lower() if tokens else ""
    actual = _sha256(p)
    if recorded != actual:
        raise ProtocolHashError(
            f"protocol hash mismatch for {p}: recorded {recorded or '<empty>'}, actual {actual}. "
            "The frozen protocol was modified; refusing to run."
        )
    return actual


# ----------------------------------------------------------------------------- loader


def load_secom(
    data_dir: str | Path, *, strict_shape: bool = True
) -> tuple[FloatArray, npt.NDArray[np.int_], list[str]]:
    """Load SECOM from ``data_dir``. Returns (X, y, timestamps) with y=1 for fail, 0 for pass."""
    d = Path(data_dir)
    data_p, labels_p = d / DATA_FILE, d / LABELS_FILE
    missing = [p.name for p in (data_p, labels_p) if not p.is_file()]
    if missing:
        raise FileNotFoundError(f"{', '.join(missing)} not found in '{d}'. {DOWNLOAD_HELP}")
    rows = []
    for line in data_p.read_text().splitlines():
        if line.strip():
            rows.append([float(tok) for tok in line.split()])
    X = np.asarray(rows, dtype=float)
    labels: list[int] = []
    stamps: list[str] = []
    for line in labels_p.read_text().splitlines():
        if not line.strip():
            continue
        first, _, rest = line.strip().partition(" ")
        lab = int(first)
        if lab not in (-1, 1):
            raise ValueError(f"unexpected label {lab} in {LABELS_FILE}; expected -1 or 1")
        labels.append(1 if lab == 1 else 0)
        stamps.append(rest.strip().strip('"'))
    y = np.asarray(labels, dtype=int)
    if X.shape[0] != y.shape[0]:
        raise ValueError(f"row mismatch: {DATA_FILE} has {X.shape[0]}, {LABELS_FILE} has {len(y)}")
    if strict_shape and X.shape != EXPECTED_SHAPE:
        raise ValueError(f"{DATA_FILE} shape {X.shape}, expected {EXPECTED_SHAPE}")
    return X, y, stamps


# ----------------------------------------------------------------------------- preprocessing


class Preprocessor:
    """Protocol section 2: missing-drop, median impute, variance filter, standardize, top-k."""

    def __init__(self, select_k: int | None = None) -> None:
        self.select_k = select_k
        self.keep_: npt.NDArray[np.intp] | None = None
        self.median_: FloatArray | None = None
        self.mean_: FloatArray | None = None
        self.std_: FloatArray | None = None
        self.sel_: npt.NDArray[np.intp] | None = None

    def fit(self, X: FloatArray, y: npt.NDArray[np.int_]) -> Preprocessor:
        keep = np.where(np.isnan(X).mean(axis=0) <= MAX_MISSING_FRACTION)[0]
        Xk = X[:, keep]
        med = np.nanmedian(Xk, axis=0)
        Xi = np.where(np.isnan(Xk), med, Xk)
        var_ok = Xi.var(axis=0) > VARIANCE_EPS
        keep, med, Xi = keep[var_ok], med[var_ok], Xi[:, var_ok]
        self.keep_, self.median_ = keep, med
        self.mean_ = Xi.mean(axis=0)
        self.std_ = Xi.std(axis=0)
        Z = (Xi - self.mean_) / self.std_
        if self.select_k is not None and Z.shape[1] > self.select_k:
            yc = y - y.mean()
            denom = np.sqrt((yc**2).sum()) or 1.0
            score = np.abs(Z.T @ yc) / (np.sqrt((Z**2).sum(axis=0)) * denom)
            self.sel_ = np.argsort(-score, kind="stable")[: self.select_k]
        else:
            self.sel_ = None
        return self

    def transform(self, X: FloatArray) -> FloatArray:
        assert self.keep_ is not None and self.median_ is not None
        assert self.mean_ is not None and self.std_ is not None
        Xk = X[:, self.keep_]
        Xi = np.where(np.isnan(Xk), self.median_, Xk)
        Z = (Xi - self.mean_) / self.std_
        return Z[:, self.sel_] if self.sel_ is not None else Z


# ----------------------------------------------------------------------------- models


def make_model(name: str, seed: int, rf_estimators: int = RF_ESTIMATORS) -> Any:
    """Fixed-hyper-parameter models of protocol section 3 (scikit-learn imported lazily)."""
    try:
        from sklearn.ensemble import RandomForestClassifier
        from sklearn.linear_model import LogisticRegression
    except ImportError as exc:  # pragma: no cover
        raise ImportError(
            "scikit-learn is required for the SECOM audit: pip install 'fabtwin[external]'"
        ) from exc
    if name == "logreg":
        # L2 is the default penalty; spelled out in the protocol, omitted here because the
        # `penalty` argument is deprecated in recent scikit-learn.
        return LogisticRegression(C=0.01, class_weight="balanced", solver="lbfgs", max_iter=2000)
    if name == "rf":
        return RandomForestClassifier(
            n_estimators=rf_estimators,
            min_samples_leaf=3,
            max_features="sqrt",
            class_weight="balanced_subsample",
            n_jobs=1,
            random_state=seed,
        )
    raise ValueError(f"unknown model {name!r}")


# ----------------------------------------------------------------------------- metrics


def prevalence(y: npt.NDArray[np.int_]) -> float:
    return float(np.mean(y))


def confusion_metrics(y: npt.NDArray[np.int_], flagged: npt.NDArray[np.bool_]) -> dict[str, float]:
    """Recall/precision/F1/accuracy/expected cost per wafer (C_FN:C_FP = 10:1)."""
    tp = float(np.sum(flagged & (y == 1)))
    fp = float(np.sum(flagged & (y == 0)))
    fn = float(np.sum(~flagged & (y == 1)))
    n = float(len(y))
    recall = tp / (tp + fn) if tp + fn else 0.0
    precision = tp / (tp + fp) if tp + fp else 0.0
    f1 = 2 * precision * recall / (precision + recall) if precision + recall else 0.0
    return {
        "recall": recall,
        "precision": precision,
        "f1": f1,
        "accuracy": (n - fp - fn) / n,
        "cost": (COST_FN * fn + COST_FP * fp) / n,
    }


def trivial_baselines(y: npt.NDArray[np.int_]) -> dict[str, float]:
    """All-pass and flag-everything classifiers: why accuracy misleads, and cost references."""
    prev = prevalence(y)
    return {
        "prevalence": prev,
        "all_pass_accuracy": 1.0 - prev,
        "all_pass_cost": COST_FN * prev,
        "flag_all_cost": COST_FP * (1.0 - prev),
    }


def choose_thresholds(scores: FloatArray, y: npt.NDArray[np.int_]) -> tuple[float, float]:
    """Return (cost-minimising threshold, F1-maximising threshold); flag if score >= thr.

    Candidates are the unique scores plus 'flag nothing' (inf, cost only). Ties go to the
    higher threshold.
    """
    order = np.argsort(-scores, kind="stable")
    s, yy = scores[order], y[order]
    tp = np.cumsum(yy)
    fp = np.cumsum(1 - yy)
    last = np.r_[s[:-1] != s[1:], True]
    s_c, tp_c, fp_c = s[last], tp[last], fp[last]
    pos = float(yy.sum())
    n = float(len(yy))
    cost = (COST_FN * (pos - tp_c) + COST_FP * fp_c) / n
    cost_none = COST_FN * pos / n
    i = int(np.argmin(cost))
    thr_cost = float(s_c[i]) if cost[i] < cost_none else float("inf")
    denom = 2 * tp_c + fp_c + (pos - tp_c)
    f1 = np.where(denom > 0, 2 * tp_c / np.where(denom > 0, denom, 1), 0.0)
    thr_f1 = float(s_c[int(np.argmax(f1))])
    return thr_cost, thr_f1


# ----------------------------------------------------------------------------- fold evaluation


def _fit_scores(
    model_name: str,
    seed: int,
    Xtr: FloatArray,
    ytr: npt.NDArray[np.int_],
    Xte: FloatArray,
    select_k: int | None,
    preprocess: bool,
    rf_estimators: int,
) -> tuple[FloatArray, int]:
    if preprocess:
        prep = Preprocessor(select_k).fit(Xtr, ytr)
        Xtr, Xte = prep.transform(Xtr), prep.transform(Xte)
    model = make_model(model_name, seed, rf_estimators)
    model.fit(Xtr, ytr)
    return np.asarray(model.predict_proba(Xte)[:, 1], dtype=float), int(Xtr.shape[1])


def _inner_oof_scores(
    model_name: str,
    seed: int,
    X: FloatArray,
    y: npt.NDArray[np.int_],
    select_k: int | None,
    preprocess: bool,
    inner_splits: int,
    rf_estimators: int,
) -> FloatArray:
    from sklearn.model_selection import StratifiedKFold

    oof = np.zeros(len(y))
    skf = StratifiedKFold(inner_splits, shuffle=True, random_state=seed + INNER_SEED_OFFSET)
    for tr, te in skf.split(X, y):
        oof[te], _ = _fit_scores(
            model_name, seed, X[tr], y[tr], X[te], select_k, preprocess, rf_estimators
        )
    return oof


def evaluate_fold(
    model_name: str,
    seed: int,
    Xtr: FloatArray,
    ytr: npt.NDArray[np.int_],
    Xte: FloatArray,
    yte: npt.NDArray[np.int_],
    *,
    select_k: int | None = None,
    preprocess: bool = True,
    inner_splits: int = INNER_SPLITS,
    rf_estimators: int = RF_ESTIMATORS,
) -> dict[str, Any]:
    """One outer fold. Thresholds come from inner CV on the training fold only.

    The record also carries the metrics at the naive 0.5 threshold and at thresholds picked
    on the test fold itself (the ``wrong_*`` views).
    """
    from sklearn.metrics import average_precision_score, roc_auc_score

    scores, n_feat = _fit_scores(
        model_name, seed, Xtr, ytr, Xte, select_k, preprocess, rf_estimators
    )
    oof = _inner_oof_scores(
        model_name, seed, Xtr, ytr, select_k, preprocess, inner_splits, rf_estimators
    )
    thr_cost, thr_f1 = choose_thresholds(oof, ytr)
    m_cost = confusion_metrics(yte, scores >= thr_cost)
    m_f1 = confusion_metrics(yte, scores >= thr_f1)
    m_half = confusion_metrics(yte, scores >= 0.5)
    t_cost, t_f1 = choose_thresholds(scores, yte)  # WRONG: thresholds picked on the test fold
    mt_cost = confusion_metrics(yte, scores >= t_cost)
    mt_f1 = confusion_metrics(yte, scores >= t_f1)
    prev = prevalence(yte)
    pr_auc = float(average_precision_score(yte, scores))
    return {
        "pr_auc": pr_auc,
        "baseline": prev,
        "lift": pr_auc / prev if prev else float("nan"),
        "roc_auc": float(roc_auc_score(yte, scores)),
        "accuracy": m_cost["accuracy"],
        "cost": m_cost["cost"],
        "recall": m_f1["recall"],
        "precision": m_f1["precision"],
        "f1": m_f1["f1"],
        "threshold_cost": thr_cost,
        "threshold_f1": thr_f1,
        "n_features": n_feat,
        "at_half": m_half,
        "on_test": {
            "accuracy": mt_cost["accuracy"],
            "cost": mt_cost["cost"],
            "recall": mt_f1["recall"],
            "precision": mt_f1["precision"],
            "f1": mt_f1["f1"],
        },
    }


# ----------------------------------------------------------------------------- summaries


def summarize(folds: list[dict[str, float]]) -> dict[str, dict[str, float]]:
    out: dict[str, dict[str, float]] = {}
    for key in folds[0]:
        v = np.asarray([f[key] for f in folds], dtype=float)
        out[key] = {
            "mean": float(np.mean(v)),
            "std": float(np.std(v, ddof=1)) if len(v) > 1 else 0.0,
            "p05": float(np.percentile(v, 5)),
            "p95": float(np.percentile(v, 95)),
        }
    return out


_HEADLINE_KEYS = (
    "pr_auc",
    "baseline",
    "lift",
    "roc_auc",
    "accuracy",
    "cost",
    "recall",
    "precision",
    "f1",
)


def _core(rec: dict[str, Any]) -> dict[str, float]:
    return {k: float(rec[k]) for k in _HEADLINE_KEYS}


def _view_half(rec: dict[str, Any]) -> dict[str, float]:
    out = _core(rec)
    out.update(
        {k: float(rec["at_half"][k]) for k in ("accuracy", "cost", "recall", "precision", "f1")}
    )
    return out


def _view_on_test(rec: dict[str, Any]) -> dict[str, float]:
    out = _core(rec)
    out.update({k: float(v) for k, v in rec["on_test"].items()})
    return out


# ----------------------------------------------------------------------------- audit


def run_audit(
    X: FloatArray,
    y: npt.NDArray[np.int_],
    *,
    protocol_path: Path | None = None,
    hash_path: Path | None = None,
    n_splits: int = N_SPLITS,
    n_repeats: int = N_REPEATS,
    inner_splits: int = INNER_SPLITS,
    rf_estimators: int = RF_ESTIMATORS,
    models: tuple[str, ...] = MODEL_NAMES,
    progress: Callable[[str], None] | None = None,
) -> dict[str, Any]:
    """Run all protocol variants. Refuses to run if the protocol hash does not match.

    Defaults are the frozen protocol; any deviation is flagged ``protocol_conformant=False``.
    """
    from sklearn.model_selection import StratifiedKFold

    digest = verify_protocol(protocol_path, hash_path)
    X = np.asarray(X, dtype=float)
    y = np.asarray(y, dtype=int)
    conformant = (
        n_splits == N_SPLITS
        and n_repeats == N_REPEATS
        and inner_splits == INNER_SPLITS
        and rf_estimators == RF_ESTIMATORS
        and tuple(models) == MODEL_NAMES
    )

    # Leaky data sets: preprocessing fitted on ALL rows (and labels, for selection).
    X_leak_pre = Preprocessor(None).fit(X, y).transform(X)
    X_leak_sel = Preprocessor(SELECT_K).fit(X, y).transform(X)

    raw: dict[str, dict[str, list[dict[str, Any]]]] = {
        v: {m: [] for m in models} for v in ("correct", "correct_select", "leak_pre", "leak_sel")
    }
    plans: list[tuple[str, FloatArray, bool, int | None]] = [
        ("correct", X, True, None),
        ("correct_select", X, True, SELECT_K),
        ("leak_pre", X_leak_pre, False, None),
        ("leak_sel", X_leak_sel, False, None),
    ]
    for r in range(n_repeats):
        seed = BASE_SEED + r
        skf = StratifiedKFold(n_splits, shuffle=True, random_state=seed)
        for k, (tr, te) in enumerate(skf.split(X, y)):
            for name, Xv, prep, sel in plans:
                for m in models:
                    rec = evaluate_fold(
                        m,
                        seed,
                        Xv[tr],
                        y[tr],
                        Xv[te],
                        y[te],
                        select_k=sel,
                        preprocess=prep,
                        inner_splits=inner_splits,
                        rf_estimators=rf_estimators,
                    )
                    rec["repeat"], rec["fold"] = r, k
                    raw[name][m].append(rec)
            if progress:
                progress(f"repeat {r + 1}/{n_repeats} fold {k + 1}/{n_splits} done")

    def pack(per_model: dict[str, list[dict[str, float]]]) -> dict[str, Any]:
        return {m: {"folds": f, "summary": summarize(f)} for m, f in per_model.items()}

    variants: dict[str, Any] = {
        "correct": pack({m: [_core(f) for f in raw["correct"][m]] for m in models}),
        "correct_select": pack({m: [_core(f) for f in raw["correct_select"][m]] for m in models}),
        "wrong_accuracy": pack({m: [_view_half(f) for f in raw["correct"][m]] for m in models}),
        "wrong_roc_auc": pack({m: [_core(f) for f in raw["correct"][m]] for m in models}),
        "wrong_leak_preprocess": pack({m: [_core(f) for f in raw["leak_pre"][m]] for m in models}),
        "wrong_leak_select": pack({m: [_core(f) for f in raw["leak_sel"][m]] for m in models}),
        "wrong_threshold_on_test": pack(
            {m: [_view_on_test(f) for f in raw["correct"][m]] for m in models}
        ),
    }
    return {
        "protocol": {
            "path": "docs/secom-protocol.md",
            "sha256": digest,
            "conformant": conformant,
            "config": {
                "n_splits": n_splits,
                "n_repeats": n_repeats,
                "inner_splits": inner_splits,
                "rf_estimators": rf_estimators,
                "models": list(models),
                "base_seed": BASE_SEED,
                "cost_fn": COST_FN,
                "cost_fp": COST_FP,
                "max_missing_fraction": MAX_MISSING_FRACTION,
                "select_k": SELECT_K,
            },
        },
        "data": {
            "n_rows": int(X.shape[0]),
            "n_features": int(X.shape[1]),
            "n_fail": int(y.sum()),
            "prevalence": prevalence(y),
        },
        "trivial": trivial_baselines(y),
        "variants": variants,
    }


def format_markdown(result: dict[str, Any]) -> str:
    """Short markdown table: mean over folds per variant and model, protocol hash in header."""
    t = result["trivial"]
    lines = [
        f"SECOM audit, protocol sha256 `{result['protocol']['sha256']}`"
        + ("" if result["protocol"]["conformant"] else " (NON-CONFORMANT configuration)"),
        "",
        f"Prevalence (no-skill PR-AUC) = {t['prevalence']:.4f}; all-pass accuracy = "
        f"{t['all_pass_accuracy']:.4f}; all-pass cost = {t['all_pass_cost']:.4f}; "
        f"flag-all cost = {t['flag_all_cost']:.4f} (C_FN:C_FP = 10:1).",
        "",
        "Thresholds: accuracy and cost use the cost threshold; recall, precision, and F1 "
        "use the separately selected F1 threshold. The wrong_accuracy row uses 0.5 for "
        "all threshold metrics; wrong_threshold_on_test selects thresholds on the test fold.",
        "",
        "| variant | model | PR-AUC | lift | ROC-AUC | accuracy | recall | precision | F1 | cost |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for vname, per_model in result["variants"].items():
        for m, blk in per_model.items():
            s = blk["summary"]
            lines.append(
                f"| {vname} | {m} | "
                + " | ".join(
                    f"{s[k]['mean']:.3f}"
                    for k in (
                        "pr_auc",
                        "lift",
                        "roc_auc",
                        "accuracy",
                        "recall",
                        "precision",
                        "f1",
                        "cost",
                    )
                )
                + " |"
            )
    return "\n".join(lines) + "\n"
