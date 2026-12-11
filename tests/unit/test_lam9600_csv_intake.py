from pathlib import Path

import numpy as np
import pytest

from fabtwin.external.lam9600 import Lam9600Config, load_data_dir, read_experiment_csv

HEADER = "wafer,label,t,sensor_01\n"


@pytest.mark.parametrize(
    ("body", "message"),
    [
        ("a,0,0,2\nb,0,0,7\na,1,0,10\n", "separate blocks"),
        ("a,0,0,2\na,1,1,10\n", "label changes"),
        ("a,0,0,2\na,0,0,10\n", "consecutive"),
        ("a,0,1,2\n", "start at zero"),
        ("a,0,0,2\na,0,2,10\n", "consecutive"),
        ("a,2,0,2\n", "0 or 1"),
        ("a,0,0,nan\n", "nonfinite sensor"),
        ("a,0,0,2,3\n", "row width"),
        ("a,0,0\n", "row width"),
        (",0,0,2\n", "missing wafer ID"),
        ("", "no wafer rows"),
    ],
)
def test_intake_never_silently_changes_wafer_features(tmp_path: Path, body: str, message: str):
    path = tmp_path / "fixture.csv"
    path.write_text(HEADER + body, encoding="ascii")
    with pytest.raises(ValueError, match=message):
        read_experiment_csv(path)


def test_good_blocks_keep_export_order_labels_and_means(tmp_path: Path):
    path = tmp_path / "fixture.csv"
    path.write_text(HEADER + "w3,0,0,2\nw3,0,1,10\nw1,1,0,7\n", encoding="ascii")
    actual = read_experiment_csv(path, experiment=29)
    assert actual.experiment == 29
    assert actual.wafer_ids == ["w3", "w1"]
    np.testing.assert_array_equal(actual.labels, [0, 1])
    np.testing.assert_array_equal(actual.features, [[6], [7]])


def test_duplicate_numeric_experiment_fails_with_both_export_names(tmp_path: Path):
    first = tmp_path / "lam9600_exp029.csv"
    second = tmp_path / "lam9600_exp29.csv"
    first.write_text(HEADER + "a,0,0,1\n", encoding="ascii")
    second.write_text(HEADER + "b,1,0,2\n", encoding="ascii")
    with pytest.raises(ValueError, match="duplicate experiment 29") as error:
        load_data_dir(tmp_path, Lam9600Config())
    assert first.name in str(error.value)
    assert second.name in str(error.value)


def test_different_numeric_experiments_are_separate(tmp_path: Path):
    (tmp_path / "lam9600_exp29.csv").write_text(HEADER + "a,0,0,1\n", encoding="ascii")
    (tmp_path / "lam9600_exp31.csv").write_text(HEADER + "a,0,0,2\n", encoding="ascii")
    got = load_data_dir(tmp_path, Lam9600Config())
    assert [group.experiment for group in got] == [29, 31]
    np.testing.assert_array_equal([group.features[0, 0] for group in got], [1, 2])
