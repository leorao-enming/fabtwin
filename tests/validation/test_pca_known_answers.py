"""Known-answer checks for PCA / Hotelling T^2 / SPE monitoring (spc/pca_monitor.py).

Copied from tests/unit/test_pca_monitor.py (the unit copies stay) so the mandatory
`pytest tests/validation` gate covers the PCA fit: eigenvalues against an independent
numpy decomposition, the T^2 limit against a published F-table value, and the SPE limit
against its chi-square reduction.
"""

import numpy as np
import pytest
from scipy import stats

from fabtwin.spc.pca_monitor import fit_phase_i


def _healthy(n: int, seed: int) -> np.ndarray:
    """x2 tracks x1 closely (strong correlation); x3 independent."""
    rng = np.random.default_rng(seed)
    x1 = rng.normal(0, 1, n)
    x2 = x1 + rng.normal(0, 0.15, n)
    x3 = rng.normal(0, 1, n)
    return np.column_stack([x1, x2, x3])


def test_eigenvalues_match_independent_covariance_decomposition():
    x = _healthy(200, 1)
    model = fit_phase_i(x, n_components=2)
    corr = np.corrcoef(x, rowvar=False)  # autoscaled covariance == correlation matrix
    expected = np.sort(np.linalg.eigvalsh(corr))[::-1]
    np.testing.assert_allclose(model.eigenvalues, expected, rtol=1e-9)
    assert model.eigenvalues.sum() == pytest.approx(3.0)  # trace of a 3x3 correlation matrix


def test_t2_limit_matches_published_f_value():
    # k=2, n=20, alpha=0.01: F_0.01(2,18) = 6.013 (standard F table)
    model = fit_phase_i(_healthy(20, 2), alpha=0.01, n_components=2)
    assert model.t2_limit == pytest.approx(2 * 21 * 19 / (20 * 18) * 6.013, rel=1e-3)


def test_spe_limit_reduces_to_chi_square_when_residual_eigenvalues_equal():
    # 4 variables = one common factor + equal independent noise -> after 1 PC the 3
    # residual eigenvalues are ~equal, so Box g*chi2(h) -> lambda * chi2_0.99(3) = lambda*11.345
    rng = np.random.default_rng(3)
    n = 20000
    lead = rng.normal(0, 3, n)
    x = np.column_stack([lead + rng.normal(0, 1, n) for _ in range(4)])
    model = fit_phase_i(x, n_components=1, alpha=0.01)
    lam = model.eigenvalues[1:]
    assert lam.max() / lam.min() < 1.1
    g, h = model.params["spe_box_g"], model.params["spe_box_h"]
    assert h == pytest.approx(3.0, rel=0.05)
    assert model.spe_limit == pytest.approx(g * stats.chi2.ppf(0.99, h))
    assert model.spe_limit == pytest.approx(lam.mean() * 11.345, rel=0.05)
