"""Check how the SECOM report maps frozen evidence to table cells and claims."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
EVIDENCE = "evidence/secom-audit.json"
METRICS = ("pr_auc", "lift", "roc_auc", "accuracy", "recall", "f1", "cost")
MODELS = ("logreg", "rf")
THRESHOLD_VARIANTS = ("wrong_threshold_on_test", "correct")
ROC_PR_PREFIX = "- **ROC-AUC vs PR-AUC:** "

_spec = importlib.util.spec_from_file_location(
    "build_report", ROOT / "scripts" / "build_report.py"
)
assert _spec is not None and _spec.loader is not None
br = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(br)


@pytest.fixture(scope="module")
def secom_evidence() -> dict[str, Any]:
    try:
        return json.loads((ROOT / EVIDENCE).read_text(encoding="utf-8"))
    except FileNotFoundError:
        pytest.skip(f"Frozen SECOM evidence is absent ({EVIDENCE})")


@pytest.fixture(scope="module")
def secom_lines(secom_evidence: dict[str, Any]) -> list[str]:
    return br.render_secom(secom_evidence, EVIDENCE)


def _number(value: int | float, places: int = 3) -> str:
    rendered = f"{value:.{places}f}"
    whole, dot, fraction = rendered.partition(".")
    fraction = fraction.rstrip("0")
    return whole + dot + fraction if fraction else whole


def _mean(data: dict[str, Any], variant: str, model: str, metric: str) -> str:
    return _number(data["variants"][variant][model]["summary"][metric]["mean"])


def _line(lines: list[str], prefix: str) -> str:
    matches = [line for line in lines if line.startswith(prefix)]
    assert len(matches) == 1, (prefix, matches)
    return matches[0]


def test_secom_protocol_and_baselines(
    secom_evidence: dict[str, Any], secom_lines: list[str]
) -> None:
    protocol = secom_evidence["protocol"]
    data = secom_evidence["data"]
    trivial = secom_evidence["trivial"]

    assert _line(secom_lines, "Protocol ") == (
        f"Protocol `docs/secom-protocol.md` sha256 `{protocol['sha256']}` "
        f"(conformant: {protocol['conformant']}); data {data['n_rows']} runs x "
        f"{data['n_features']} features, {data['n_fail']} fails, "
        f"prevalence {_number(data['prevalence'], 4)} (`{EVIDENCE}` `data`). "
        "Input file hashes: `evidence/secom-data.sha256`."
    )
    assert _line(secom_lines, "Repeated stratified ") == (
        "Repeated stratified 5-fold x 5; cost ratio FN:FP = 10:1. "
        f"No-skill references: PR-AUC = prevalence {_number(trivial['prevalence'], 4)}, "
        f"all-pass accuracy {_number(trivial['all_pass_accuracy'], 4)}, "
        f"all-pass cost {_number(trivial['all_pass_cost'], 4)} (`{EVIDENCE}` `trivial`)."
    )


def test_secom_table_cells_match_their_summary_fields(
    secom_evidence: dict[str, Any], secom_lines: list[str]
) -> None:
    header = _line(secom_lines, "| variant | model |")
    assert header == "| " + " | ".join(("variant", "model", *METRICS)) + " |"
    assert _line(secom_lines, "Mean (sd) over folds;") == (
        f"Mean (sd) over folds; source of each row: `{EVIDENCE}` "
        "`variants.<variant>.<model>.summary.<metric>`."
    )

    variants = secom_evidence["variants"]
    seen: set[tuple[str, str]] = set()
    for line in secom_lines:
        if line == header or not line.startswith("| "):
            continue
        variant, model, *cells = (cell.strip() for cell in line.strip("|").split("|"))
        assert (variant, model) not in seen, line
        seen.add((variant, model))
        assert len(cells) == len(METRICS), line

        summary = variants[variant][model]["summary"]
        for metric, cell in zip(METRICS, cells):
            stats = summary[metric]
            expected = f"{_number(stats['mean'])} ({_number(stats['std'])})"
            assert cell == expected, f"variants.{variant}.{model}.summary.{metric}"

    assert seen == {(variant, model) for variant, models in variants.items() for model in models}


def test_secom_random_forest_claims_use_the_named_metrics(
    secom_evidence: dict[str, Any], secom_lines: list[str]
) -> None:
    data = secom_evidence
    trivial = data["trivial"]
    accuracy = _mean(data, "wrong_accuracy", "rf", "accuracy")
    recall_at_half = _mean(data, "wrong_accuracy", "rf", "recall")
    assert _line(secom_lines, "- **Accuracy:** ") == (
        "- **Accuracy:** the random forest at a 0.5 threshold scores accuracy "
        f"{accuracy} and recall {recall_at_half}. "
        f"The separate all-pass baseline has accuracy {_number(trivial['all_pass_accuracy'])}."
    )

    roc_auc = _mean(data, "correct", "rf", "roc_auc")
    pr_auc = _mean(data, "correct", "rf", "pr_auc")
    recall = _mean(data, "correct", "rf", "recall")
    precision = _mean(data, "correct", "rf", "precision")
    claim = _line(secom_lines, ROC_PR_PREFIX)
    assert claim.startswith(
        f"{ROC_PR_PREFIX}the same honest random forest has ROC-AUC "
        f"{roc_auc} but PR-AUC {pr_auc} against a no-skill "
        f"{_number(trivial['prevalence'])}; "
    )
    assert claim.endswith(f"recall is {recall}, precision {precision}.")


def test_secom_roc_pr_claim_identifies_the_f1_threshold(secom_lines: list[str]) -> None:
    claim = _line(secom_lines, ROC_PR_PREFIX)
    attribution = claim.partition("; ")[2].partition("recall is ")[0]
    assert "F1" in attribution
    assert "cost-chosen" not in attribution


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize(
    ("title", "leaky", "honest", "suffix"),
    [
        (
            "Supervised feature selection before CV",
            "wrong_leak_select",
            "correct_select",
            " with selection inside each training fold.",
        ),
        (
            "Unsupervised preprocessing before CV",
            "wrong_leak_preprocess",
            "correct",
            " (small effect, as expected for label-free steps).",
        ),
    ],
)
def test_secom_leakage_claim_uses_the_matched_pr_auc(
    secom_evidence: dict[str, Any],
    secom_lines: list[str],
    model: str,
    title: str,
    leaky: str,
    honest: str,
    suffix: str,
) -> None:
    prefix = f"- **{title} ({model}):** "
    leaky_mean = _mean(secom_evidence, leaky, model, "pr_auc")
    honest_mean = _mean(secom_evidence, honest, model, "pr_auc")
    assert _line(secom_lines, prefix) == (
        f"{prefix}PR-AUC {leaky_mean} vs {honest_mean}{suffix}"
    )


def _threshold_prefix(model: str) -> str:
    return f"- **Threshold tuned on the test fold ({model}):** "


def _threshold_claim(model: str, test_mean: str, training_mean: str) -> str:
    return (
        f"{_threshold_prefix(model)}F1 {test_mean} vs {training_mean} "
        "with the threshold chosen inside the training fold."
    )


def _assert_threshold_f1(claim: str, data: dict[str, Any], model: str) -> None:
    test_mean, training_mean = (
        _mean(data, variant, model, "f1") for variant in THRESHOLD_VARIANTS
    )
    assert claim == _threshold_claim(model, test_mean, training_mean), (
        f"{model} threshold claim must use the F1 means"
    )


@pytest.mark.parametrize("model", MODELS)
def test_secom_threshold_claim_uses_f1(
    secom_evidence: dict[str, Any], secom_lines: list[str], model: str
) -> None:
    claim = _line(secom_lines, _threshold_prefix(model))
    _assert_threshold_f1(claim, secom_evidence, model)


@pytest.mark.parametrize("model", MODELS)
@pytest.mark.parametrize("cost_variant", THRESHOLD_VARIANTS)
def test_secom_threshold_claim_check_rejects_a_cost_mean(
    secom_evidence: dict[str, Any], model: str, cost_variant: str
) -> None:
    # Substitute one displayed number using the existing cost mean.
    test_mean, training_mean = (
        _mean(secom_evidence, variant, model, "cost" if variant == cost_variant else "f1")
        for variant in THRESHOLD_VARIANTS
    )
    claim = _threshold_claim(model, test_mean, training_mean)
    with pytest.raises(AssertionError, match="threshold claim must use the F1 means"):
        _assert_threshold_f1(claim, secom_evidence, model)
