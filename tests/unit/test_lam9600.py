"""LAM 9600 pipeline on synthetic fixtures. No real data is used or downloaded."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from scipy.io import savemat

from fabtwin.external.lam9600 import (
    METHODS,
    ExperimentData,
    Lam9600Config,
    Lam9600LayoutError,
    convert_mat,
    evaluate_all,
    evaluate_experiment,
    load_config,
    load_data_dir,
    markdown_table,
    split_phase,
    wafer_features,
)

P = 15
CFG = replace(load_config(), n_sim_univariate=400, n_sim_pca=100)


def make_experiment(exp: int, seed: int, n_normal: int = 36, n_fault: int = 7) -> ExperimentData:
    """15 sensors driven by 3 latent factors (strong correlation); each experiment has its
    own mean offset and loading scale (drift). Faults decorrelate the sensors but keep each
    marginal variance, so univariate charts see little and PCA-SPE sees a lot."""
    rng = np.random.default_rng(seed)
    loadings = rng.normal(size=(3, P)) * (1.0 + 0.1 * (exp % 7))
    mean = rng.normal(scale=2.0, size=P) + exp * 0.2
    n = n_normal + n_fault
    latent = rng.normal(size=(n, 3))
    noise = 0.3 * rng.normal(size=(n, P))
    x = latent @ loadings + noise
    sd = x[:n_normal].std(axis=0)
    labels = np.zeros(n, dtype=int)
    fault_pos = np.linspace(n_normal // 2 + 2, n - 1, n_fault).astype(int)
    labels[fault_pos] = 1
    for i in fault_pos:
        x[i] = rng.normal(size=P) * sd  # independent sensors, same marginal scale
    return ExperimentData(exp, [f"e{exp}_w{i}" for i in range(n)], labels, x + mean)


@pytest.fixture(scope="module")
def experiments() -> list[ExperimentData]:
    return [make_experiment(29, 1), make_experiment(31, 2), make_experiment(33, 3)]


def test_split_uses_first_normals_and_excludes_them_from_phase_ii(experiments):
    e = experiments[0]
    pi, pii = split_phase(e.labels, CFG)
    assert len(pi) == 18  # round(0.5 * 36)
    assert (e.labels[pi] == 0).all()
    assert set(pi).isdisjoint(pii)
    assert len(pi) + len(pii) == len(e.labels)
    normals = np.flatnonzero(e.labels == 0)
    assert list(pi) == list(normals[:18])


def test_no_phase_i_wafer_is_scored(experiments):
    for e in experiments:
        r = evaluate_experiment(e, CFG, calibrated=False)
        assert set(r["phase_i_wafers"]).isdisjoint(r["scored_wafers"])
        assert r["n_phase_ii"] == 18 + 7
        for m in METHODS:
            assert r["methods"][m]["n_normal_scored"] == 18
            assert r["methods"][m]["n_faulty_scored"] == 7


def test_results_are_per_experiment_and_rates_valid(experiments):
    res = evaluate_all(experiments, CFG)
    assert [x["experiment"] for x in res["experiments"]] == [29, 31, 33]
    for ex in res["experiments"]:
        for kind in ("classical", "calibrated"):
            assert ex[kind]["experiment"] == ex["experiment"]
            for m in METHODS:
                r = ex[kind]["methods"][m]
                assert 0.0 <= r["detection_rate"] <= 1.0
                assert 0.0 <= r["false_alarm_rate"] <= 1.0
    assert "pooled" not in " ".join(res["experiments"][0].keys())
    md = markdown_table(res)
    assert md.count("| 29 |") == md.count("| 31 |") == md.count("| 33 |") == 10


def test_pca_spe_catches_correlation_breaking_faults(experiments):
    for e in experiments:
        r = evaluate_experiment(e, CFG, calibrated=False)["methods"]
        assert r["PCA-SPE"]["detection_rate"] >= 0.7
        assert r["PCA-SPE"]["detection_rate"] > r["I-MR"]["detection_rate"]


def test_calibrated_limits_do_not_raise_false_alarms(experiments):
    e = experiments[0]
    cl = evaluate_experiment(e, CFG, calibrated=False)["methods"]
    ca = evaluate_experiment(e, CFG, calibrated=True)["methods"]
    for m in ("I-MR", "EWMA", "CUSUM"):
        assert ca[m]["false_alarm_rate"] <= cl[m]["false_alarm_rate"] + 1e-12
        assert "multiplier" in ca[m]
    assert "limit_factor_SPE" in ca["PCA-SPE"]


def test_drift_summary_and_determinism(experiments):
    a = evaluate_all(experiments, CFG)
    b = evaluate_all(experiments, CFG)
    assert a == b
    d = a["drift"]
    assert set(d["mean_shift_in_sigma"]) >= {"29->31", "31->33", "29->33"}
    assert all(v > 0 for v in d["mean_shift_in_sigma"].values())


def test_config_rules_loaded():
    cfg = load_config()
    assert isinstance(cfg, Lam9600Config)
    assert cfg.variance_threshold == 0.90 and cfg.false_alarm_target == 0.05
    assert cfg.phase_i_fraction == 0.5


def test_wafer_features_mean_and_mean_std():
    s = [np.array([[1.0, 10.0], [3.0, 14.0]]), np.array([[2.0, 0.0], [2.0, 2.0]])]
    assert np.allclose(wafer_features(s), [[2.0, 12.0], [2.0, 1.0]])
    assert wafer_features(s, "mean_std").shape == (2, 4)
    with pytest.raises(ValueError):
        wafer_features(s, "median")


# ------------------------------------------------------------------ converter


def _cell(arrays: list[np.ndarray]) -> np.ndarray:
    out = np.empty(len(arrays), dtype=object)
    for i, a in enumerate(arrays):
        out[i] = a
    return out


def _synthetic_mat(path: Path) -> None:
    rng = np.random.default_rng(0)
    wafers = [rng.normal(size=(5 + i % 3, 4)) for i in range(9)]
    savemat(
        path,
        {
            "WAFERS": _cell(wafers),
            "isfault": np.array([0, 0, 1, 0, 0, 0, 1, 0, 0]),
            "expno": np.array([29, 29, 29, 31, 31, 31, 33, 33, 33]),
        },
    )


def test_convert_mat_roundtrip(tmp_path):
    mat = tmp_path / "m.mat"
    _synthetic_mat(mat)
    written = convert_mat(mat, tmp_path / "out")
    assert sorted(written) == [29, 31, 33]
    data = load_data_dir(tmp_path / "out", CFG)
    assert [d.experiment for d in data] == [29, 31, 33]
    assert [len(d.labels) for d in data] == [3, 3, 3]
    assert data[0].labels.tolist() == [0, 0, 1]
    assert data[0].features.shape == (3, 4)
    rng = np.random.default_rng(0)
    first = rng.normal(size=(5, 4))
    assert np.allclose(data[0].features[0], first.mean(axis=0))


def test_convert_mat_explicit_paths_with_struct(tmp_path):
    rng = np.random.default_rng(1)
    wafers = [rng.normal(size=(4, 3)) for _ in range(4)]
    mat = tmp_path / "s.mat"
    savemat(
        mat,
        {
            "D": {
                "w": _cell(wafers),
                "f": np.array([0, 1, 0, 1]),
                "e": np.array([29, 29, 31, 31]),
            }
        },
    )
    written = convert_mat(mat, tmp_path / "o", wafers=["D.w"], labels=["D.f"], experiments=["D.e"])
    assert sorted(written) == [29, 31]


def test_unexpected_layout_lists_variables(tmp_path):
    mat = tmp_path / "bad.mat"
    savemat(mat, {"weird_matrix": np.ones((6, 3)), "notes": "hello"})
    with pytest.raises(Lam9600LayoutError) as ei:
        convert_mat(mat, tmp_path / "o")
    msg = str(ei.value)
    assert "weird_matrix" in msg and "shape=(6, 3)" in msg and "Assumed layout" in msg


def test_bad_explicit_path_lists_variables(tmp_path):
    mat = tmp_path / "m.mat"
    _synthetic_mat(mat)
    with pytest.raises(Lam9600LayoutError, match="WAFERS"):
        convert_mat(mat, tmp_path / "o", wafers=["nope"])


# ------------------------------------------------------------------ verified LAMDATA layout


def _lamdata_mat(path: Path, rng: np.random.Generator) -> None:
    """A small file with the structure of Eigenvector's MACHINE_Data.mat (verified 2026-12-03):
    LAMDATA.calibration / .test cell arrays of time x 21 matrices, wafer names that carry the
    experiment and wafer number, fault names and variable names (Time and Step Number first)."""
    variables = ["Time", "Step Number"] + [f"S{j}" for j in range(19)]

    def wafer(n: int) -> np.ndarray:
        t = np.arange(n, dtype=float)
        step = np.where(t < n // 2, 4.0, 5.0)
        return np.column_stack([t, step, rng.normal(size=(n, 19)) + 100])

    calib_names = ["l2902.txm", "l2901.txm", "l3101.txm", "l3103.txm"]  # out of run order
    test_names = ["l2903.txm", "l3102.txm"]
    cal = np.empty(len(calib_names), dtype=object)
    for i in range(len(cal)):
        cal[i] = wafer(10 + i)
    tst = np.empty(len(test_names), dtype=object)
    for i in range(len(tst)):
        tst[i] = wafer(8 + i)
    savemat(
        path,
        {
            "LAMDATA": {
                "INFORMATION": "test",
                "calibration": cal,
                "calib_names": np.array(calib_names),
                "test": tst,
                "test_names": np.array(test_names),
                "fault_names": np.array(["TCP +50  ", "RF -12   "]),
                "variables": np.array([v.ljust(14) for v in variables]),
            }
        },
    )


def test_lamdata_layout_converts_in_run_order(tmp_path):
    import json

    from fabtwin.external.lam9600 import convert_mat

    mat = tmp_path / "MACHINE_Data.mat"
    _lamdata_mat(mat, np.random.default_rng(0))
    written = convert_mat(mat, tmp_path / "out")
    assert sorted(written) == [29, 31]
    meta = json.loads((tmp_path / "out" / "lam9600_meta.json").read_text())
    assert meta["dropped_columns"] == ["Time", "Step Number"]
    assert len(meta["sensors"]) == 19 and "Time" not in meta["sensors"].values()
    ids = [w["id"] for w in meta["wafers"]]
    assert ids == ["l2901", "l2902", "l2903", "l3101", "l3102", "l3103"]  # sorted by run order
    faults = {w["id"]: w["fault"] for w in meta["wafers"]}
    assert faults["l2903"] == "TCP +50" and faults["l3102"] == "RF -12" and faults["l2901"] is None
    header = (tmp_path / "out" / "lam9600_exp29.csv").read_text().splitlines()[0].split(",")
    assert len(header) == 3 + 19


def test_lamdata_bad_wafer_name_rejected(tmp_path):
    from scipy.io import loadmat

    from fabtwin.external.lam9600 import Lam9600LayoutError, extract_lamdata

    mat = tmp_path / "m.mat"
    _lamdata_mat(mat, np.random.default_rng(1))
    m = loadmat(str(mat), squeeze_me=True, struct_as_record=False)
    m["LAMDATA"].calib_names = np.array(["bad.txm", "l2901.txm", "l3101.txm", "l3103.txm"])
    with pytest.raises(Lam9600LayoutError, match="unexpected wafer name"):
        extract_lamdata(m)


def test_stationarity_diagnostics_flag_a_level_shift(experiments):
    from fabtwin.external.lam9600 import split_phase, stationarity_diagnostics

    e = experiments[0]
    cfg = load_config()
    base = stationarity_diagnostics(e, cfg)
    p1, p2 = split_phase(e.labels, cfg)
    shifted = e.features.copy()
    for i in p2:
        if e.labels[i] == 0:
            shifted[i, 0] += 10 * e.features[p1, 0].std(ddof=1)
    moved = stationarity_diagnostics(replace(e, features=shifted), cfg)
    assert moved["sensors_shift_over_2_sigma"] == base["sensors_shift_over_2_sigma"] + 1
    assert 0 <= base["phase_ii_normals_right_after_fault"] <= base["n_phase_ii_normals"]
