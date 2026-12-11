"""Regression for the generated Case 2 README.

Place this file at verify/twin/tests/unit/test_case2_readme.py.
"""

import re
import tomllib
from copy import deepcopy
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
from types import SimpleNamespace

import pytest

from fabtwin.cases import CaseConfig

ROOT = Path(__file__).resolve().parents[2]
CASE2 = ROOT / "configs" / "cases" / "case2_chamber_comparison.toml"

# Use fixed values from the supplied Case 2 example so formatting, chamber order,
# signed differences, and percentage scaling can be checked without simulation.
# Each tuple contains the median, IQR endpoints, and 2.5/97.5 percentiles.
CHAMBER_STATS = {
    "mean": (
        "mean (nm)",
        1,
        False,
        (1200.1, 1198.9, 1200.6, 1197.5, 1202.5),
        (1200.2, 1199.0, 1201.3, 1196.9, 1203.1),
    ),
    "sigma_within": (
        "sigma within-lot (nm)",
        2,
        False,
        (3.57, 3.53, 3.60, 3.47, 3.68),
        (5.12, 5.08, 5.22, 4.99, 5.33),
    ),
    "sigma_overall": (
        "sigma overall (nm)",
        2,
        False,
        (6.14, 5.88, 6.44, 5.57, 6.69),
        (9.41, 9.02, 9.87, 8.56, 10.92),
    ),
    "cp": ("Cp", 2, False, (2.34, 2.31, 2.36, 2.27, 2.40), (1.63, 1.60, 1.64, 1.56, 1.67)),
    "cpk": ("Cpk", 2, False, (2.25, 2.21, 2.30, 2.08, 2.37), (1.52, 1.47, 1.61, 1.41, 1.65)),
    "pp": ("Pp", 2, False, (1.36, 1.29, 1.42, 1.25, 1.50), (0.89, 0.84, 0.92, 0.77, 0.97)),
    "ppk": ("Ppk", 2, False, (1.31, 1.25, 1.39, 1.12, 1.46), (0.84, 0.78, 0.90, 0.71, 0.95)),
    "lot_mean_cpk": (
        "Cpk on lot means (naive, not valid vs per-site spec)",
        2,
        False,
        (1.58, 1.46, 1.70, 1.24, 2.08),
        (1.01, 0.91, 1.05, 0.72, 1.25),
    ),
    "wafer_yield": (
        "wafer yield",
        2,
        True,
        (1.0, 1.0, 1.0, 0.9966, 1.0),
        (0.9856, 0.9794, 0.9894, 0.9638, 0.9962),
    ),
    "lot_yield": (
        "lot yield",
        2,
        True,
        (1.0, 1.0, 1.0, 0.9745, 1.0),
        (0.88, 0.84, 0.915, 0.7435, 0.94),
    ),
}
PAIR_STATS = {
    "mean_diff": ("mean difference (nm)", False, (-0.40, -1.31, 2.10, -4.30, 4.86)),
    "sigma_ratio_overall": ("sigma ratio, overall", False, (1.53, 1.48, 1.64, 1.35, 1.85)),
    "sigma_ratio_within": ("sigma ratio, within-lot", False, (1.44, 1.41, 1.49, 1.39, 1.54)),
    "ppk_diff": ("Ppk difference", False, (-0.50, -0.53, -0.41, -0.65, -0.27)),
    "cpk_diff": ("Cpk difference", False, (-0.69, -0.81, -0.61, -0.86, -0.50)),
    "wafer_yield_diff": (
        "wafer yield difference",
        True,
        (-0.0144, -0.0206, -0.0086, -0.036, -0.0032),
    ),
    "lot_yield_diff": ("lot yield difference", True, (-0.12, -0.16, -0.085, -0.251, -0.06)),
}
QUANTILE_KEYS = ("median", "q25", "q75", "p2_5", "p97_5")


@pytest.fixture(scope="module")
def renderer():
    # Import the build script by path so pytest needs no scripts package or path change.
    spec = spec_from_file_location("case2_readme_renderer", ROOT / "scripts" / "reproduce_cases.py")
    assert spec is not None and spec.loader is not None
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture(params=(100, 80), ids=("all-wafers", "eighty-percent"))
def generated(renderer, request, tmp_path, monkeypatch):
    # Validate the real config with each threshold. Hold KPIs fixed to isolate rendering.
    raw = tomllib.loads(CASE2.read_text(encoding="utf-8"))
    threshold = request.param
    raw["analysis"]["lot_pass_threshold"] = threshold / 100
    config = CaseConfig.model_validate(raw)
    n = len(config.seeds.summary)
    counts = {
        "means_within_tolerance": n - 5,
        "welch_not_significant": n - 8,
        "comparison_lower_ppk": n,
        "comparison_lower_wafer_yield": n,
        "means_matched_and_ppk_lower": n - 5,
    }
    summary = {
        "n_seeds": n,
        "chambers": {
            chamber: {
                "process_sigma_multiplier": multiplier,
                **{
                    key: dict(zip(QUANTILE_KEYS, row[column], strict=True))
                    for key, row in CHAMBER_STATS.items()
                },
            }
            for chamber, multiplier, column in (("CH-A", 1.0, 3), ("CH-B", 1.6, 4))
        },
        "comparison": {
            "mean_match_tolerance": 3.0,
            "welch_alpha": 0.05,
            **{
                key: dict(zip(QUANTILE_KEYS, values, strict=True))
                for key, (_, _, values) in PAIR_STATS.items()
            },
            **{key: {"count": count, "rate": count / n} for key, count in counts.items()},
        },
    }

    # Supply the fields the writer reads. The two majority rates select the
    # conclusion branch that interprets Welch's result on every run.
    result = SimpleNamespace(
        config=config,
        summary=summary,
        summary_document=lambda: {"config_path": CASE2.relative_to(ROOT).as_posix()},
        canonical=None,
        manifest={"warnings": []},
    )

    # The canonical plot is skipped by the real writer. Stub the summary plot,
    # which consumes per-seed rows outside this README regression.
    monkeypatch.setattr(renderer, "figure_comparison_summary", lambda result, path: None)
    original = deepcopy(summary)
    renderer.KIND_OUTPUTS[config.case.kind](result, tmp_path)
    assert result.summary == original
    return (tmp_path / "README.md").read_text(encoding="utf-8"), threshold, n, counts


def _conclusion_bullet(readme, *patterns):
    section = readme.split("\n## Conclusion\n", 1)[1].split("\n## ", 1)[0]
    bullets = [" ".join(part.split()) for part in re.split(r"(?m)^- ", section)[1:]]
    matches = [
        bullet
        for bullet in bullets
        if all(re.search(pattern, bullet, re.IGNORECASE) for pattern in patterns)
    ]
    assert len(matches) == 1, (patterns, bullets)
    return matches[0]


def test_ppk_and_empirical_yield_are_explained_at_their_respective_levels(generated):
    readme, _, _, _ = generated
    capability = readme.split("**Capability level.**", 1)[1].split("\n\n", 1)[0].lower()
    yield_bullet = _conclusion_bullet(readme, r"\bwafer\b", r"\blot[- ]yields?\b")
    assert "ppk" in capability
    assert "overall" in capability
    assert re.search(r"\bsite(?:[- ]level| readings?)\b", capability)
    assert not re.search(
        r"\b(?:predicts|determines)\s+(?:the\s+)?"
        r"(?:yields?\s+below|(?:empirical|observed|reported|wafer|lot)\b[^.]*\byields?\b)",
        capability,
    )
    # Accept descriptions of direct measurement and descriptions of pass-rule counting.
    assert re.search(
        r"\b(?:empirical|observed|measured|counted|counting|tallied)\b"
        r"|\b(?:computed|calculated)\b[^.]*\bpass(?:ing)? (?:rules?|criteria)\b",
        capability + "\n" + yield_bullet,
        re.IGNORECASE,
    )


def test_welch_conclusion_reports_nonsignificance(generated):
    readme, _, n, counts = generated
    verdict = _conclusion_bullet(readme, r"\bwelch\b")
    assert f"{counts['welch_not_significant']}/{n}" in verdict
    assert re.search(
        r"\b(?:non[- ]?significant|not (?:statistically )?significant|"
        r"no (?:statistically )?significant (?:mean )?difference|"
        r"failed to reject|did not reject)\b",
        verdict,
        re.IGNORECASE,
    )
    assert not re.search(
        r"\b(?:finds?|found|shows?|showed)\s+no\s+(?:mean\s+)?difference\b",
        verdict,
        re.IGNORECASE,
    )


def test_yield_conclusion_uses_the_configured_lot_pass_rule(generated):
    readme, threshold, _, _ = generated
    scenario = readme.split("**Scenario.**", 1)[1].split("\n\n", 1)[0]
    minimum = rf"(?:>=|≥|at least)\s*{threshold}(?:\.0+)?\s*%"
    assert re.search(minimum, scenario, re.IGNORECASE)

    yield_bullet = _conclusion_bullet(readme, r"\bwafer\b", r"\blot[- ]yields?\b")
    all_required = (
        r"\ba lot\s+(?:needs?|requires?|must have)\s+all\s+"
        r"(?:(?:of\s+)?(?:its|the)\s+)?wafers\b"
    )
    configured_rule = r"\b(?:configured|specified)\b[^.]*\b(?:threshold|lot[- ]pass rule)\b"
    # A reference to the configured rule can use the percentage already given in the scenario.
    if threshold < 100:
        assert not re.search(all_required, yield_bullet, re.IGNORECASE)
        assert re.search(rf"{minimum}|{configured_rule}", yield_bullet, re.IGNORECASE)
    else:
        pattern = rf"{minimum}|{configured_rule}|{all_required}"
        assert re.search(pattern, yield_bullet, re.IGNORECASE)


def _expected_cell(values, places, percent):
    # Build expectations from fixture values without importing renderer formatters.
    median, q25, q75, lo, hi = [
        f"{100 * value:.{places}f} %" if percent else f"{value:.{places}f}" for value in values
    ]
    return f"{median} (IQR {q25} to {q75}) [{lo} to {hi}]"


def test_readme_preserves_reported_numbers(generated):
    readme, _, n, counts = generated
    rows = {}
    for line in readme.splitlines():
        if line.startswith("| ") and line.endswith(" |"):
            label, *cells = (part.strip() for part in line.strip("|").split("|"))
            rows[label] = cells

    assert rows["KPI"] == ["CH-A", "CH-B"]
    for label, places, percent, ref, comp in CHAMBER_STATS.values():
        assert rows[label] == [
            _expected_cell(ref, places, percent),
            _expected_cell(comp, places, percent),
        ]
    for label, percent, values in PAIR_STATS.values():
        assert rows[label] == [_expected_cell(values, 2, percent)]

    welch_label, welch_cells = next(
        (label, cells) for label, cells in rows.items() if "welch" in label.lower()
    )
    assert re.search(r"\b0\.05\b", welch_label)
    assert welch_cells == [f"{counts['welch_not_significant']}/{n}"]
    for label, key in (
        ("seeds with means within +/-3.0 nm", "means_within_tolerance"),
        ("seeds where CH-B has the lower Ppk", "comparison_lower_ppk"),
        ("seeds where CH-B has the lower wafer yield", "comparison_lower_wafer_yield"),
        ("seeds with matched means AND lower CH-B Ppk", "means_matched_and_ppk_lower"),
    ):
        assert rows[label] == [f"{counts[key]}/{n}"]

    # Check the conclusion's numbers as well as the table cells.
    verdict = _conclusion_bullet(readme, r"\bwelch\b")
    for value in (f"{n - 5}/{n}", f"{n - 8}/{n}", f"{n}/{n}", "-0.40", "0.84", "1.31", "1.53"):
        assert value in verdict
    yield_bullet = _conclusion_bullet(readme, r"\bwafer\b", r"\blot[- ]yields?\b")
    for value in ("100.00", "98.56", "100", "88"):
        assert re.search(rf"(?<![\d.]){re.escape(value)}\s*%", yield_bullet)
