"""SECOM audit pipeline tests on a synthetic imbalanced fixture (no real data)."""

import importlib.util
import shutil
from pathlib import Path

import numpy as np
import pytest

pytest.importorskip("sklearn")

from fabtwin.external import secom  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]


def make_data(n: int = 600, p: int = 40, seed: int = 0):
    rng = np.random.default_rng(seed)
    y = np.zeros(n, dtype=int)
    y[rng.choice(n, size=n // 15, replace=False)] = 1  # ~1:14
    X = rng.normal(size=(n, p))
    X[:, :3] += 0.8 * y[:, None]  # weak signal
    X[rng.random((n, p)) < 0.05] = np.nan
    X[:, 5] = np.where(rng.random(n) < 0.6, np.nan, X[:, 5])  # > 40% missing
    X[:, 6] = 1.0  # constant
    return X, y


@pytest.fixture(scope="module")
def result():
    X, y = make_data()
    return secom.run_audit(X, y, n_splits=3, n_repeats=1, inner_splits=2, rf_estimators=20), y


def test_correct_pr_auc_reported_with_prevalence_baseline(result):
    res, y = result
    s = res["variants"]["correct"]["logreg"]["summary"]
    assert s["baseline"]["mean"] == pytest.approx(y.mean(), abs=0.01)
    assert 0.0 < s["pr_auc"]["mean"] <= 1.0
    assert s["pr_auc"]["mean"] > s["baseline"]["mean"]  # signal is injected
    assert res["protocol"]["conformant"] is False  # reduced config is flagged
    assert set(res["variants"]) == set(secom.VARIANTS)


def test_leakage_variants_computed(result):
    res, _ = result
    leak = res["variants"]["wrong_leak_select"]["logreg"]["summary"]["pr_auc"]["mean"]
    ok = res["variants"]["correct_select"]["logreg"]["summary"]["pr_auc"]["mean"]
    assert np.isfinite(leak) and np.isfinite(ok)
    assert "wrong_leak_preprocess" in res["variants"]
    assert "wrong_threshold_on_test" in res["variants"]


def test_leaky_selection_inflates_on_pure_noise():
    rng = np.random.default_rng(3)
    y = np.zeros(300, dtype=int)
    y[:20] = 1
    X = rng.normal(size=(300, 200))  # no signal at all
    res = secom.run_audit(
        X, y, n_splits=3, n_repeats=1, inner_splits=2, rf_estimators=10, models=("logreg",)
    )
    leak = res["variants"]["wrong_leak_select"]["logreg"]["summary"]["pr_auc"]["mean"]
    ok = res["variants"]["correct_select"]["logreg"]["summary"]["pr_auc"]["mean"]
    assert leak > ok


def test_trivial_all_pass_accuracy_misleads():
    _, y = make_data()
    t = secom.trivial_baselines(y)
    assert t["all_pass_accuracy"] == pytest.approx(1 - y.mean())
    assert t["all_pass_accuracy"] > 0.9
    m = secom.confusion_metrics(y, np.zeros(len(y), dtype=bool))
    assert m["accuracy"] == pytest.approx(1 - y.mean())
    assert m["recall"] == 0.0


def test_cost_threshold_beats_flag_nothing_with_signal():
    y = np.array([1, 1, 0, 0, 0, 0, 0, 0, 0, 0])
    s = np.array([0.9, 0.8, 0.3, 0.2, 0.1, 0.1, 0.05, 0.05, 0.0, 0.0])
    thr_cost, thr_f1 = secom.choose_thresholds(s, y)
    assert thr_cost == 0.8 and thr_f1 == 0.8


def test_preprocessor_drops_missing_and_constant():
    X, y = make_data()
    prep = secom.Preprocessor().fit(X, y)
    Z = prep.transform(X)
    assert Z.shape[1] == 38 and not np.isnan(Z).any()
    assert secom.Preprocessor(5).fit(X, y).transform(X).shape[1] == 5


def _copy_protocol(tmp_path):
    p = tmp_path / "protocol.md"
    h = tmp_path / "protocol.sha256"
    shutil.copy(secom.PROTOCOL_PATH, p)
    shutil.copy(secom.PROTOCOL_HASH_PATH, h)
    return p, h


def test_protocol_hash_matches_and_tamper_refused(tmp_path):
    assert secom.verify_protocol()  # the committed protocol matches its hash
    p, h = _copy_protocol(tmp_path)
    assert secom.verify_protocol(p, h)
    p.write_text(p.read_text() + "\nsneaky edit\n")
    with pytest.raises(secom.ProtocolHashError, match="mismatch"):
        secom.verify_protocol(p, h)
    X, y = make_data(200, 10)
    with pytest.raises(secom.ProtocolHashError):
        secom.run_audit(X, y, protocol_path=p, hash_path=h)


def test_loader_missing_files_message(tmp_path):
    with pytest.raises(FileNotFoundError) as ei:
        secom.load_secom(tmp_path)
    msg = str(ei.value)
    assert "UCI" in msg and "SECOM" in msg and "secom.data" in msg and "secom_labels.data" in msg


def test_loader_roundtrip(tmp_path):
    X, y = make_data(50, 8)
    (tmp_path / "secom.data").write_text(
        "\n".join(" ".join("NaN" if np.isnan(v) else repr(float(v)) for v in r) for r in X) + "\n"
    )
    (tmp_path / "secom_labels.data").write_text(
        "\n".join(f'{1 if v else -1} "19/07/2008 11:55:00"' for v in y) + "\n"
    )
    X2, y2, ts = secom.load_secom(tmp_path, strict_shape=False)
    np.testing.assert_array_equal(y, y2)
    np.testing.assert_allclose(X, X2, equal_nan=True)
    assert ts[0] == "19/07/2008 11:55:00"
    with pytest.raises(ValueError, match="expected"):
        secom.load_secom(tmp_path)


def test_script_exits_2_without_data(tmp_path, capsys):
    spec = importlib.util.spec_from_file_location(
        "secom_audit", ROOT / "scripts" / "secom_audit.py"
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    assert mod.main(["--data-dir", str(tmp_path)]) == 2
    assert "UCI" in capsys.readouterr().err


def test_report_explains_separate_operating_points():
    report = secom.format_markdown(
        {
            "protocol": {"sha256": "test-hash", "conformant": True},
            "trivial": {
                "prevalence": 0.1,
                "all_pass_accuracy": 0.9,
                "all_pass_cost": 1.0,
                "flag_all_cost": 0.9,
            },
            "variants": {},
        }
    )
    assert "accuracy and cost use the cost threshold" in report
    assert "recall, precision, and F1 use the separately selected F1 threshold" in report
    assert "wrong_accuracy row uses 0.5" in report
    assert "wrong_threshold_on_test selects thresholds on the test fold" in report
