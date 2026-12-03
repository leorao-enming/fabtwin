# Changelog

All notable changes to this project are documented here. Format loosely follows
[Keep a Changelog](https://keepachangelog.com/); this project uses `vX.Y.Z` tags
only at real release Gates (T5 = v1.0.0), not for intermediate work.

## [Unreleased]

### Added

- P0 repo skeleton: directory layout, Makefile command surface, CI (ruff + mypy +
  pytest + validation smoke), ADR template, issue templates, evidence schema.
- `docs/data-dictionary.md`: locked v1 process hierarchy (tool/chamber/lot/wafer/
  site), the five output metrics with units, and the observation and fault-event
  record schemas.
- `docs/case-studies.md`: locked designs for the three Gate T4 case studies
  (chamber drift, tool/chamber comparison, degradation → maintenance → recovery)
  and the multi-seed reporting policy.
- `docs/schemas/observation.schema.json`, `docs/schemas/fault-event.schema.json`.
- `evidence/case-manifest.schema.json` plus a hand-written fixture and pytest
  checks, proving the case-run evidence pipeline ahead of Gate T4.
- Published to GitHub (`github.com/leorao-enming/fabtwin`, public) with all 7
  gate milestones (P0, T1–T5, P1).

### Fixed

- P0 `scripts/validate.py`: `datetime.UTC` alias, line-length lint findings.
- CI push trigger watched `branches: [main]`; the actual default branch is
  `master`, so no CI run had ever fired since the repo was created. Corrected
  to `branches: [master]` — first real GitHub Actions run passed green.

## [T1 in progress] — 2026-09-09

### Added

- `src/fabtwin/config.py`: pydantic models for the full simulator input
  contract (`RecipeConfig`, `ToolChamberConfig`, `FaultEvent`,
  `HierarchyConfig`, `RandomEffectConfig`, `SimulationConfig`), matching
  `docs/data-dictionary.md` and `docs/schemas/fault-event.schema.json`
  exactly, with cross-validation that every fault targets a real
  tool/chamber in the run.
- `src/fabtwin/effects.py`: the fixed recipe effect (documented synthetic
  calibration) plus the tool/chamber, lot, and wafer random-effect draws and
  measurement noise, all through one caller-supplied RNG.
- `src/fabtwin/faults.py`: the five fault types as composable, scope-matched
  contributions — step_mean_shift, linear_drift, and
  monotonic_equipment_degradation as additive process-value shifts (the
  latter stopping at its `recovery_action`), variance_inflation as a
  measurement-noise sigma multiplier, and sensor_bias kept strictly
  measurement-stage-only.
- `src/fabtwin/metrics.py`: `etch_rate`/`wiwnu` derived from `etch_depth`
  per the locked formulas; `defect_count` as a v1 Poisson/negative-binomial
  generator per the data dictionary's explicit "simple generator is fine
  for T1" call.
- `src/fabtwin/simulator.py`: `simulate(config) -> SimulationResult`,
  assembling the above into the exact long-format observation table from
  the data dictionary, with the hidden-truth decomposition kept in a
  separate field observations never leak into.
- 42 new unit tests across the four modules, including an end-to-end
  chamber-drift scenario proving a fault on one chamber does not leak into
  its sibling. Full repo: ruff clean, mypy clean, 42/42 tests pass, all
  three commits ran green on real GitHub Actions.

### Not yet done (T1 remaining)

- Fault-ground-truth-vs-detection scoring (Gate T3), the three frozen case
  configs and Streamlit dashboard (Gate T4) are all still not started. This
  simulator has not yet been run end-to-end through `make cases` or
  connected to `app/main.py`.

## [T2 in progress] — 2026-09-12

### Added

- `src/fabtwin/spc/phase.py`: the Phase I/II split as an immutable
  `FrozenLimits` dataclass — a chart's Phase II "apply" function can never
  re-estimate limits from the data it is scoring, structurally preventing
  the "recompute limits on fault-contaminated data" mistake the Overview
  explicitly forbids.
- `src/fabtwin/spc/imr.py`: Individuals (X) and Moving Range chart.
- `src/fabtwin/spc/ewma.py`: EWMA chart, with the NIST EWMA_0..EWMA_n
  indexing convention implemented exactly (not guessed).
- `src/fabtwin/spc/capability.py`: Cp/Cpk (within/common-cause sigma) and
  Pp/Ppk (overall sigma) sharing one formula core but kept as distinct
  sigma sources, plus a small-sample-size warning.
- Every formula checked against a real NIST Engineering Statistics Handbook
  worked example (sections 6.3.2.2, 6.3.2.4, 6.1.6), not just internal
  self-consistency — including reproducing NIST's own stated conclusions
  ("process is in control", "Cpk<1.0, not a good process"). See the EWMA
  test file's docstring for a provenance note: an earlier page fetch gave
  an ambiguous EWMA series, and the fixture used here was re-verified by
  re-fetching the raw table and hand-recomputing the recursion before being
  hardcoded.
- 24 new tests (66/66 repo-wide), ruff/mypy clean, GitHub Actions green.

### Not yet done (T2 remaining)

- Xbar-R/Xbar-S subgroup charts, CUSUM, and the Western Electric/Nelson
  rule engine are not built yet — do not treat Gate T2 as complete.

## [T1<->T2 integration] — 2026-09-12

### Added

- `src/fabtwin/analysis.py`: the first place the T1 simulator's observation
  table and the T2 `spc/` package actually meet. `extract_lot_series()`
  turns the long-format observation table into a per-lot time series;
  `split_phase_i_ii()` is the prefix/suffix Phase I/II window;
  `run_imr`/`run_ewma`/`run_capability` chain a Phase I fit + Phase II
  scoring, always from the Phase I window only.
- Integration tests call `simulate()` for real (not hand-built lists): a
  case-1-shaped chamber-drift scenario where both I-MR and EWMA flag the
  drifting chamber and do not false-alarm on its untouched sibling, and a
  case-2-shaped scenario (steady `variance_inflation` fault, no mean shift)
  where Cpk correctly separates two chambers with near-identical means —
  reproducing the Overview's own "平均值正常 ≠ 过程健康" framing end to end.
- 74/74 tests pass repo-wide (8 new), ruff/mypy clean.

### Explicitly not T3

`SPCRunResult.first_alarm_index` is scaffolding, not the Overview section
4.3 detection-scoring API (`event_detected`/`detection_delay`/
`pre_fault_false_alarms`/`missed_event`), which needs the simulator's
hidden-truth fault ground truth compared against detection output — that
comparison is still Gate T3.

## [T2 complete] — 2026-09-12

### Added

- `src/fabtwin/spc/cusum.py`: two-sided CUSUM (S_hi/S_lo). Checked against
  NIST's own 20-point worked example (section 6.3.2.3) — the page was
  re-fetched requesting the full (i, x_i, S_hi, S_lo) table rather than
  trusting a first, possibly-summarized extraction, several points
  hand-recomputed, then all 20 rows pinned as a fixture. Reproduces NIST's
  own conclusion (in control through group 13, signaling from group 14).
- `src/fabtwin/spc/xbar_r.py`: Xbar-R subgroup chart using NIST's real
  published A2/D3/D4 constants table (section 6.3.2.1). **Provenance
  callout**: NIST's handbook does not publish a full numeric worked example
  for this chart (checked both the formula page and the overview page,
  2026-09-12) — the known-answer test uses a small hand-computed,
  hand-verified fixture built from the real constants instead, and says so
  explicitly rather than implying it's a NIST worked example the way
  I-MR/EWMA/CUSUM/capability are.
- `src/fabtwin/spc/rules.py`: the four Western Electric zone rules (1
  point beyond 3σ; 2-of-3 beyond 2σ same side; 4-of-5 beyond 1σ same side;
  8 consecutive same side), each violation carrying `rule_id`,
  `trigger_index`, and `contributing_window`.
- 101/101 tests pass repo-wide (27 new), ruff/mypy clean.

This closes Gate T2's "6 类控制图/规则" set (I-MR, EWMA, Xbar-R, CUSUM,
capability, Western Electric/Nelson rules). Not yet done: no case study has
been run through this layer (Gate T4), and PCA/Hotelling T²/SPE
multivariate monitoring is out of scope here (section 4.5, T3/T4).

## [T3 partial] — 2026-09-12

### Added

- `src/fabtwin/detection.py`: the formal detection-scoring API — the first
  place fault ground truth is allowed to meet SPC detection output, and
  only for after-the-fact scoring, never to influence how a chart's limits
  or points are computed. `score_detection(result, fault)` compares an
  `analysis.py` `SPCRunResult` against a simulator `FaultEvent` and returns
  `event_detected`, `first_alarm_timestamp`, `detection_delay`,
  `pre_fault_false_alarms`, `missed_event`.
- 11 new tests: 8 unit tests on hand-built `SPCRunResult` fixtures
  (no-alarm/missed-event, pre-onset alarm counted as a false alarm not a
  detection, exact-onset edge case, multiple false alarms before a true
  detection, first-vs-later alarm selection), plus 3 integration tests —
  the first time simulator → SPC → detection run together end to end on a
  real chamber-drift scenario.
- 112/112 tests pass repo-wide, ruff/mypy clean.

### Not yet done (T3 remaining)

Yield (measurement/wafer/lot three-level pass definitions) and DPPM
(opportunity count + defect definition, config-driven) — data-dictionary.md
section 8. Do not treat Gate T3 as complete.

## [T1 complete] — 2026-09-21/22

### Added

- `tests/validation/test_variance_decomposition.py`: the third and last of
  Gate T1's own deliverables (Overview section 2: "可复现的 hierarchical
  simulator、数据字典、分布/方差分解验证"). Isolates each random-effect
  layer (lot, wafer, site-noise, tool/chamber offset) through the real
  `simulate()` pipeline and checks empirical variance matches the
  configured sigma; checks combined variance decomposes additively across
  layers; checks variance direction tracks a doubled sigma monotonically.
  6 new tests, 118/118 repo-wide, ruff/mypy clean. **Gate T1's own scope is
  now complete** — simulator, data dictionary, and this validation.

### Fixed

- `README.md` had been stuck at the P0 description ("no simulator/SPC/
  dashboard exist yet", every gate "not started") since before the T1
  commit landed — a real drift bug, not just a missing update, since it's
  the first thing anyone reads. Updated the status line and roadmap table
  to the real per-commit state (T1/T2 ✅, T3 🟡), with an explicit note that
  "✅" means formula-level complete, not "a case study has been run."
- `scripts/validate.py`'s one mandatory check was still the original P0
  placeholder despite `tests/validation` now having 25 real tests. Changed
  it to actually run `pytest tests/validation` and report the genuine
  pass/fail as the check detail — `make validate` now gates on something
  real instead of an unconditional `passed: True`.

### Not yet done (T1 is complete; T2/T3/T4 remaining work is unaffected)

`app/main.py` is still a placeholder page, `make cases` still a stub, and
none of the three frozen case studies have been run — those are Gate T4's
deliverable, not T1's, per the Roadmap table.

## [T2 fix] — 2026-09-22

### Fixed

- The earlier "T2 complete" entry above was wrong: it treated Xbar-R and
  Xbar-S as one item under a "6 类控制图/规则" summary, but the Overview's
  own acceptance criteria (section 4.6) list them separately, and only
  Xbar-R had actually been built. Found when asked what was left for T2 and
  re-checking section 4.6's literal list rather than the roadmap's shorthand
  summary.
- Added `src/fabtwin/spc/xbar_s.py`. Different provenance tier from every
  other chart: NIST's handbook page publishes no c4/A3/B3/B4 constants table
  at all (confirmed while building `xbar_r.py`), so this derives c4(n) from
  its closed-form definition and A3/B3/B4 algebraically from c4, cross-
  checked against commonly published SPC textbook constants for n=5
  (A3=1.427, B3=0.000, B4=2.089 — matches to 3 decimal places).
- 11 new tests, including one proving the actual reason an S chart exists:
  a subgroup with an unchanged mean but a blown-up spread trips the S chart
  while the Xbar chart sees nothing wrong.
- 129/129 tests pass repo-wide (was 118), ruff/mypy clean.

## [T3 yield/DPPM + CUSUM wiring] — 2026-10-07

### Added

- `src/fabtwin/yields.py`: the three-level yield and DPPM from
  `docs/data-dictionary.md` section 8. `measurement_pass` / `wafer_pass` /
  `lot_pass` are separate outputs driven by `YieldConfig` (per-metric spec
  limits, required metrics, required sites, lot threshold). A wafer missing
  any required measurement raises instead of silently passing. `compute_dppm`
  takes `DPPMConfig` with no default denominator (`opportunities_per_wafer`
  and `defect_definition` are required) and uses `defect_count`, never
  spec-limit failures. `wilson_interval` supplies the confidence interval
  Overview 4.4 case 2 asks for on wafer yield.
- `analysis.run_cusum`: CUSUM now returns the same `SPCRunResult` as I-MR and
  EWMA, so `score_detection` scores all three methods through one interface
  (needed for case 1). k and h are given in Phase I sigma multiples and frozen
  as absolute values in `limits.params`.
- 18 new tests (14 yield/DPPM with hand-computed expectations plus a real
  `simulate()` fault scenario, 4 CUSUM). 147/147 pass, ruff/mypy clean.

### Not yet done

- PCA/Hotelling T²/SPE multivariate monitoring (Overview 4.2) is still not
  built; it is the Overview risk-table checkpoint for the end of T3.
- Nothing here has been run through a frozen case study; that is Gate T4.

## [T3 PCA/T2/SPE] - 2026-10-07

### Added

- `src/fabtwin/spc/pca_monitor.py`: PCA monitoring with Hotelling T^2 and SPE,
  Phase I fit / frozen Phase II scoring. Components chosen by a cumulative-variance
  threshold (or fixed `n_components`), always leaving a residual subspace. T^2 limit
  uses the future-observation F form; SPE limit uses Box's weighted chi-square
  approximation. alpha, k, retained variance and both limits are recorded in
  `model.params`.
- `analysis.run_pca_monitor`: per-lot means of several metrics -> same
  `SPCRunResult` as the univariate charts, so `score_detection` scores it too.
- 11 tests: eigenvalues vs an independent correlation-matrix decomposition; T^2 limit
  vs the published F_0.01(2,18)=6.013; SPE limit reduces to lambda*chi2_0.99(3)=11.345
  when residual eigenvalues are equal; healthy false-alarm rate ~ alpha; a
  correlation-breaking fault caught by SPE while I-MR on each variable stays at
  nominal false-alarm level; a mean shift along the dominant direction caught by T^2;
  an end-to-end simulate -> PCA -> detection run. 158/158 pass, ruff/mypy clean.
- One test expectation was initially miscalibrated (a ~2.4 sd shift is not reliably
  caught at alpha=0.01); the shift was corrected, the limit was not touched.

### Not done

- Nothing has been run on a frozen case study or on LAM9600 yet (Gate T4 / Overview 4.5).
  PCA on the simulator's lot means is a plumbing check, not evidence about real
  multi-sensor data.


## [T3 review fixes] - 2026-11-21

Fixes for the six issues the 2026-11-05 T3 review found at `775ce5e` (all existing checks
were green; independent probes found the problems). Data-dictionary changes are in
`docs/adr/0002-t3-review-fixes.md`. Done on macOS (arm64, Python 3.11.16, numpy 2.4.6,
pandas 3.1.1, scipy 1.17.1, pydantic 2.14.4).

### Fixed

1. **Faults on derived metrics did nothing.** `FaultEvent.metric` and the schema now allow
   only `etch_depth`, `cd_bias`, `defect_count`; `etch_rate`/`wiwnu` faults are rejected
   (they are derived from `etch_depth`). Was: 0 rows changed, no error.
2. **Degradation was per hour.** `monotonic_equipment_degradation` now drifts per lot
   processed on the affected chamber (counted by the simulator, never defaulted; first
   affected lot offset 0). Was: identical to `linear_drift`, 0.5 vs 2.0 nm per lot at 30 vs
   120 min spacing; now 1.000 nm per lot at both.
3. **Detection scoring credited the wrong alarms.** Only alarms while the fault is active
   count; later ones go to the new `post_fault_alarms`. Scoring raises if the fault is active
   in Phase I, never active in Phase II, or out of the chart's scope (`SPCRunResult` now
   carries `tool_id`, `chamber_id`, `metrics`; another chamber only with
   `sibling_control=True`). Was: a fault that ended at hour 3 "detected" at hour 20; a fault
   inside Phase I "detected"; a chamber-B fault silently "missed" on chamber A's chart.
4. **`FaultEvent` and its schema were incompatible both ways.** The model accepts the
   schema's nested `affected_scope` (and the flat form), serializes to the schema form, omits
   a missing `description`, and forbids unknown fields. Round-trip tests added.
5. **A `defect_count` fault changed unrelated data.** Each chamber now has its own random
   stream (`SeedSequence([seed, crc32(tool_id), crc32(chamber_id)])`), every draw consumes a
   fixed number of variates, and `defect_count` uses one uniform plus the inverse CDF. Was:
   4912 rows changed across both chambers and all five metrics; now 50 rows, chamber A,
   `defect_count` only. **This changes every seed's output.**
6. **`variance_inflation` scaled site measurement noise.** It now scales the lot and wafer
   sigma (process level, §6); site noise is the measurement layer and is untouched. At x5:
   within-wafer sd 1.90 -> 1.92 (unchanged), lot-mean sd 4.96 -> 22.23.

Also: `run_pca_monitor(statistic="T2"|"SPE"|"either")` names its method `PCA-T2` /
`PCA-SPE` / `PCA-T2-SPE` (§7); fault configs reject non-positive or non-finite variance
factors, a `defect_count` variance factor below 1, non-positive durations, recovery at or
before onset, and non-finite magnitudes; data dictionary §7 says when to use univariate
charts vs PCA; stale "no code implements it yet" / "Empty at P0" text updated.

### Tests changed after seeing them fail (kept for the record)

The new random streams made five existing tests fail. Each was re-examined rather than
re-seeded:

- Three asserted "a healthy sibling chamber never alarms" (I-MR, EWMA, detection
  integration). Over 200 seeds a 3-sigma chart with a 10-lot Phase I shows at least one
  false alarm in 20 lots 27 % (I-MR) / 21 % (EWMA) of the time; the assertion held only for
  seed 42 before. They now require the drifting chamber to alarm on >= 10 of 20 lots and the
  sibling on <= 2, and the sibling-control score to match the sibling's own alarms.
- The PCA end-to-end test asserted the healthy sibling never alarms; the review already
  measured healthy PCA alarms in most runs with a 15-lot Phase I (a T4 risk). It now
  requires the faulted chamber to alarm more than 3x as often.
- The capability test's "means are close" check compared the mean difference with the sigma
  difference. With lot-level variance inflation the Phase I mean is noisier; it now
  compares with the noisy chamber's sigma (0.3 sigma here). The Cpk assertions are unchanged
  (Cpk 4.64 vs 0.57).

189 tests pass, ruff, ruff format, mypy and `validate.py` pass.

### Not done

- Review plan step 5 (dependency lock file, `.gitattributes`, cross-system baseline
  fingerprints, CI matrix): which systems the CI matrix covers is not decided yet.
- T3 milestone stays open until Leo reviews the fixes against Overview §4.3.
- The T4 risks the review listed (PCA healthy false alarms, SPE needing a long Phase I,
  case 2 config, S chart not wired into `analysis.py`, `validate.py` not covering PCA and
  detection scoring) are unchanged; the Cpk-vs-variance numbers need re-measuring now
  that variance inflation acts at the process level.

## [Calibrated limits for a short Phase I] - 2026-11-21

### Added

- `src/fabtwin/spc/calibration.py` and `false_alarm_target=` on `run_imr`, `run_ewma`,
  `run_cusum`, `run_pca_monitor` (opt-in; classical limits stay the default). The limit
  multiplier is chosen so that P(at least one false alarm over the Phase II window) equals
  the target, accounting for the Phase I length: a seeded Monte Carlo for the univariate
  charts (exact under i.i.d. normality, because the estimates are location-scale
  equivariant), a parametric bootstrap for PCA (approximation). Recorded in
  `limits.params["calibration"]`. Decision and trade-offs: `docs/adr/0003`.
- `imr.fit_phase_i(x, k=3.0)`: the multiplier is a parameter (default unchanged).
- `scripts/t4_false_alarm_calibration.py`: measurement on the simulator.
- 12 tests, the key one independent of how the multiplier is computed: fresh data with an
  arbitrary mean and sigma, a different seed and the real chart code give a family-wise
  false-alarm rate within 0.015 of 5 % for I-MR, EWMA and CUSUM.

### Measured (200 seeds; PCA 40; target 5 %)

- Healthy-chamber any-alarm rate, 10-lot Phase I / 20-lot Phase II: I-MR 0.30 -> 0.06,
  EWMA 0.30 -> 0.07, CUSUM 0.32 -> 0.07; PCA (15/25 lots) 0.75 -> 0.07.
- 5 nm/h drift still detected in every run (median delay 1 h; CUSUM 2 h).
- Cost on a small 1 nm step: detection I-MR 0.77 -> 0.34, EWMA 0.95 -> 0.77,
  CUSUM 0.99 -> 0.94, with longer delays (ADR 0003 table).

### Not done

- Not yet used by any case study; normality is assumed (approximation for wiwnu and
  defect_count). SPE's own small-Phase-I bias (review: 9.2 % at 15 lots vs 1 % nominal) is
  absorbed by the PCA bootstrap only in the family-wise sense.

## [T3 step 5: cross-system consistency] - 2026-11-22

### Added

- `requirements.lock`: pinned runtime + dev dependencies for Python 3.11, universal
  (cross-platform), compiled with `uv pip compile`. `make setup` now installs from it
  (`pip install -r requirements.lock`, then `pip install -e . --no-deps`).
- `.gitattributes`: `* text=auto eol=lf`, with binary markers for png/jpg/pdf/gz/zip/mat/parquet.
- `scripts/fingerprint.py`: runs a fixed small scenario through the public API (simulate, I-MR/
  EWMA/CUSUM on a drifting chamber and its sibling, score_detection, yield, DPPM) and emits a
  JSON fingerprint; `--write` regenerates the golden file (requires a changelog entry).
- `tests/validation/golden/fingerprint.json` and `tests/validation/test_fingerprint.py`:
  floats at rel/abs 1e-9, alarm indices and counts exactly equal; raw data hashes are not compared.
- `scripts/compare_fingerprints.py` and a `fingerprint-compare` CI job that diffs the
  fingerprints produced on each OS.
- CI `test` job is now a matrix of ubuntu-latest and macos-latest, installs from the lock, and
  runs unit + validation tests. Windows is not included because development moved to the
  MacBook; adding `windows-latest` later is a one-line change to the matrix.

## [ADR 0004: chamber baseline process sigma] - 2026-11-22

### Added

- `ToolChamberConfig.process_sigma_multiplier` (default 1.0, must be > 0): steady-state
  scale on a chamber's lot- and wafer-level sigma for `etch_depth` and `cd_bias`,
  compounding with `variance_inflation` faults; site noise unchanged. Lets case 2 be a
  fault-free pair of chambers with similar means and different variance.
- `hidden_truth["chamber_process_sigma_multipliers"]`.
- `docs/adr/0004-chamber-baseline-process-sigma.md`; data dictionary section 5 note and
  Amendments line; case-studies open item resolved.
- `tests/unit/test_chamber_sigma.py`: default bit-identical to explicit 1.0, exact scaling
  of process deviations, site-noise-only and other chamber unaffected, compounding with a
  fault, validation.

## [Xbar charts wired, validation gate widened] - 2026-11-22

### Added

- `analysis.run_xbar_r` / `run_xbar_s` (plus `extract_lot_subgroups`): Xbar-R and Xbar-S
  on the simulator's observation table. Subgroup = one lot, observations = per-wafer means
  of the metric (subgroup size = `lot_size_wafers`; Xbar-R needs 2..10). Phase I/II split by
  lot like the other charts; one point per Phase II lot, out of control if the Xbar or the
  R/S point is; both limit sets recorded in `limits.params`. No `false_alarm_target`
  (a joint two-chart rule has no single multiplier to calibrate).
- `tests/unit/test_analysis_xbar.py`.
- `tests/validation/test_pca_known_answers.py` (eigenvalue, T^2 F-limit and SPE chi-square
  known answers, copied from the unit tests) and
  `tests/validation/test_detection_known_answers.py` (hand-built SPCRunResult with known
  detection delay and pre/post-fault alarm counts).

### Changed

- The mandatory `scripts/validate.py` gate (`pytest tests/validation`) now covers PCA
  monitoring and detection scoring; its docstring says so.

## [SECOM methodology audit: protocol frozen, pipeline ready] - 2026-11-22

The real SECOM data has NOT been run. No dataset was downloaded; the pipeline is tested only
on a synthetic fixture. The project owner must fetch SECOM from the UCI repository (data set
"SECOM", files `secom.data` and `secom_labels.data`) and run
`python scripts/secom_audit.py --data-dir <path>`.

### Added

- `docs/secom-protocol.md`: frozen evaluation protocol (repeated stratified 5-fold x 5,
  in-fold preprocessing, PR-AUC primary with prevalence baseline, 10:1 FN:FP cost, fixed
  hyper-parameters, the exact list of wrong evaluations to reproduce), with its sha256 in
  `evidence/secom-protocol.sha256` (committed before any pipeline code; the `.gitignore`
  has a negation rule so the hash file is tracked).
- `fabtwin.external.secom`: `load_secom` (clear FileNotFoundError naming the UCI SECOM page),
  correct pipeline, wrong pipelines (accuracy, ROC-AUC, full-data preprocessing leakage,
  full-data supervised feature selection leakage, threshold chosen on the test fold), and a
  run-time protocol hash check that refuses to run on a mismatch.
- `scripts/secom_audit.py --data-dir`: writes `evidence/secom-audit.json` and a markdown
  table; exits 2 with download instructions when the data is absent.
- Optional dependency group `external = ["scikit-learn>=1.4"]`; the core package does not
  import scikit-learn.
- `tests/unit/test_secom.py` (synthetic imbalanced fixture).

## [LAM9600 pipeline ready (no real data run)] - 2026-11-22

### Added

- `src/fabtwin/external/lam9600.py`: per-experiment audit of the LAM 9600 metal-etch benchmark
  (129 wafers, experiments 29/31/33). Wafer summary features (per-sensor mean over the time
  series), Phase I = first k normal wafers of the same experiment (k from
  `configs/external/lam9600.toml`), Phase II = remaining normals + faults, Phase I never scored.
  I-MR / EWMA / CUSUM per sensor (wafer flagged if any sensor alarms; calibrated limits use a
  Bonferroni split of the ADR 0003 target over sensors) and PCA-T2 / PCA-SPE (cumulative
  variance rule), classical and calibrated limits side by side, detection and false-alarm rate
  reported separately for each experiment, plus a cross-experiment drift summary.
- `scripts/lam9600_convert.py` (.mat -> one tidy CSV per experiment, defensive layout
  introspection with explicit-path overrides, error lists the variables found) and
  `scripts/lam9600_compare.py` (writes evidence/lam9600-comparison.json and .md; without data
  prints where to get it and exits 2).
- `configs/external/lam9600.toml`, `tests/unit/test_lam9600.py` (synthetic 3-experiment fixture
  and synthetic .mat converter tests).

### Not verified

- The real .mat variable names are unknown; the layout is an assumption. No real data was
  downloaded or evaluated; no LAM 9600 result is claimed.

## [Case 1: chamber drift + case service layer] - 2026-11-22

### Added

- `src/fabtwin/cases.py`: case service layer. `run_case(name_or_path) -> CaseResult` loads a
  frozen TOML config from `configs/cases/` (stdlib `tomllib`, validated with pydantic),
  hashes it (sha256 of the canonical JSON of the validated config), runs the canonical seed
  and the summary seeds, scores every run and builds manifests conforming to
  `evidence/case-manifest.schema.json` (run_id, UTC timestamp, git SHA, app version,
  dependency lock hash, config hash, seeds, warnings, wall time, KPIs). Case kinds plug in
  through `CASE_KINDS`; only `detection_comparison` (case 1) exists so far.
- `configs/cases/case1_chamber_drift.toml`: one tool, two chambers, 60 lots (1 per hour),
  Phase I = 20 lots; +0.5 nm/h `linear_drift` on CH-A etch_depth from hour 30 (lot-mean
  sigma ~5 nm, so 0.1 sigma/h); I-MR, EWMA (lambda 0.3), CUSUM (k 0.5) with classical and
  calibrated (ADR 0003, 5 % family-wise target) limits side by side. Canonical seed 42;
  summary seeds 2000-2029, disjoint from the seeds 1000-1029 used to choose the drift rate.
- `scripts/reproduce_cases.py` (`make cases`): writes `cases/<case>/summary.json`,
  `manifest.json`, `results.csv` (seed x method x limit type), `figures/canonical_run.png`,
  `figures/delay_distribution.png` and a README generated from the numbers. Deterministic:
  a second run changes only run_id, timestamp_utc and wall_time_s. Case 1 rebuilds in about
  6 s. Outputs are small and committed; `cases/*/results/` stays ignored.
- `evidence/case-manifest.schema.json`: `dependency_lock_hash` may be null (no
  `requirements.lock` yet; a warning is recorded); optional `seeds` block (canonical seed
  and the summary seed list actually used). The P0 fixture still validates.
- `tests/unit/test_cases.py`: config loading/validation, hash stability, schema-valid
  manifests and KPI keys from a 2-seed run, determinism.

### Measured (case 1, 30 seeds; copied from cases/chamber-drift/summary.json)

Detection of the drift on CH-A; sibling = share of runs in which the healthy CH-B chart
alarms at least once over its 40-lot Phase II (the event the calibration targets).

| method / limits | detected | median delay (IQR) | sibling false-alarm rate |
|---|---|---|---|
| I-MR classical | 26/30 | 18.5 h (12.5-21.75) | 0.20 |
| I-MR calibrated | 15/30 | 24.0 h (21.0-26.5) | 0.00 |
| EWMA classical | 30/30 | 15.0 h (8.25-17.75) | 0.17 |
| EWMA calibrated | 30/30 | 18.5 h (16.0-20.0) | 0.03 |
| CUSUM classical | 30/30 | 14.0 h (11.0-17.0) | 0.20 |
| CUSUM calibrated | 30/30 | 19.0 h (16.0-21.0) | 0.07 |

- Unfavourable for I-MR, reported as is: with calibrated limits it misses half the runs of
  a 0.1 sigma/h drift; EWMA and CUSUM keep 100 % detection at the cost of ~4-5 h median delay.
- Calibrated sibling false-alarm rates (0.00 / 0.03 / 0.07) are consistent with the 5 %
  target (every 95 % Wilson interval contains 0.05); classical rates are 0.17-0.20.
- Some detections come within 2 h of onset, when the drift is still <= 1 nm (I-MR classical
  2, I-MR calibrated 2, EWMA classical 1, CUSUM classical 1; seeds 2001 and 2016): probably
  chance alarms that the detection window credits. Counted as detected, and reported
  separately (`detections_within_chance_window`).

### Not done

- Cases 2 and 3 (separate tasks). `requirements.lock` does not exist, so every manifest
  carries `dependency_lock_hash: null` and a warning.
- The sibling false-alarm rate is measured on 30 seeds only; the intervals are wide
  (e.g. 0.03 has a 95 % interval of 0.006-0.17).

## [Dashboard] - 2026-11-22

### Added

- `app/main.py`: Streamlit dashboard with a persistent "synthetic data, not a real fab" banner, a
  "Frozen case results" view (reads `cases/<case>/summary.json` and figures; clear message when
  `make cases` has not been run) and an "Interactive run" view (case config choice, canonical seed,
  Phase I length, classical/calibrated limits with target; lot-mean series per chamber with alarms,
  KPI table, alarm table, warnings and provenance: git SHA, config hash, seed). Invalid inputs and
  `ValueError`s from the service layer are shown as `st.error`, not tracebacks.
- `src/fabtwin/app_service.py`: thin helpers (list case configs, validated config overrides,
  canonical-only run, alarm table, frozen-result loading); no SPC math. `FABTWIN_CASES_DIR`
  overrides the frozen-output directory.
- `tests/unit/test_app.py` (streamlit AppTest): app loads, default run completes (< 90 s; measured
  well under 2 s), invalid Phase I length shows an error, missing cases directory message.
- README: dashboard section stating the synthetic nature of all data.

## [Report builder] - 2026-11-22

### Added

- `scripts/build_report.py`: builds `docs/report/report.md` (+ `report.html` via a
  stdlib-only converter) from `evidence/validation-summary.json` and `cases/*/summary.json`
  only. Generic over case kinds (known renderer for `detection_comparison`, numeric-field KPI
  table fallback otherwise); every number cites its file and JSON path; single-seed numbers
  are labelled DEMO; external-validation chapter says "not run yet - data not obtained" when
  SECOM/LAM9600 evidence is absent; deterministic; non-zero exit when no evidence exists.
- `scripts/export_figures.py`: lists case figures (referenced in place by the report, no
  duplicate binaries); `--copy DIR` copies them.
- `tests/unit/test_report.py`, and the generated `docs/report/report.md`/`report.html`.

## [Cases 2 and 3] - 2026-11-22

### Added

- `fabtwin.cases`: two case kinds registered in `CASE_KINDS` (`run_case` unchanged).
  - `chamber_comparison` (Case 2): per chamber, Cp/Cpk and Pp/Ppk **on site readings** -
    the level the spec limits apply to (Cp/Cpk: within-lot pooled sigma, lot = subgroup;
    Pp/Ppk: overall sigma). Lot-mean indices against the per-site limits are reported only
    as `lot_mean_cpk`/`lot_mean_ppk`, to show the level mismatch flagged in the 2026-11-05
    review. Wafer and lot yield with Wilson 95 % intervals, mean difference, sigma ratio,
    Welch's t test on lot means, multi-seed summary (median, IQR, 2.5-97.5 %).
  - `degradation_recovery` (Case 3): I-MR/EWMA/CUSUM with classical and calibrated limits;
    alarm lead time = counterfactual breach - first alarm, where the counterfactual is the
    same seed without the `recovery_action` (+60 lots). Per-chamber fixed-consumption random
    streams (ADR 0002) make the two runs identical up to the maintenance; this is checked on
    every seed and the run fails if it does not hold. Breach = first lot at/after onset
    failing the lot-pass rule (secondary: lot mean outside spec). Capability/yield/DPPM per
    window (baseline / degraded / after PM), post-maintenance alarms, and the ADR 0002
    rollback check (missed runs that alarmed within 3 h after maintenance).
- `configs/cases/case2_chamber_comparison.toml`, `case3_degradation_recovery.toml`
  (canonical seed 42, summary seeds 2000-2029; magnitudes chosen on seeds 1000-1029, see the
  comments). Case 2: CH-B `process_sigma_multiplier` 1.6, chamber offsets 1 nm (matched
  chambers), spec 1200 +/- 25 nm per site, lot-pass threshold 1.0. Case 3: 0.3 nm/lot
  etch_depth degradation and +0.05 defects/wafer/lot from lot 30, maintenance at lot 60,
  lot-pass threshold 0.9 (with 1.0 a single chance site failure counted as the "breach").
- `scripts/reproduce_cases.py`: per-kind outputs (`KIND_OUTPUTS`); Case 2 writes
  `canonical_run.png` and `capability_comparison.png`, Case 3 `canonical_run.png`,
  `before_after.png` and `lead_time_distribution.png`; READMEs generated from the numbers.
  All three cases rebuild in ~26 s (case wall times 5.9 / 3.5 / 14.6 s); a second run is
  identical except run_id/timestamp/wall time. Case 1 KPIs, results.csv and figures are
  byte-identical to before.
- `tests/unit/test_cases.py`: 2-3 seed runs of both kinds (schema-valid manifests, KPI
  invariants, determinism), counterfactual comparability, site-level capability known
  answer, config checks.

### Measured (30 seeds; copied from cases/*/summary.json)

Case 2 (CH-A x1.0 vs CH-B x1.6), median (IQR):

| KPI | CH-A | CH-B |
|---|---|---|
| mean (nm) | 1200.08 | 1200.16 |
| Ppk (site) | 1.31 (1.25-1.39) | 0.84 (0.78-0.90) |
| Cpk (site, within-lot) | 2.25 | 1.52 |
| wafer yield | 100.00 % | 98.56 % |
| lot yield | 100 % | 88 % |

- Means similar, capability and yield differ: mean difference median -0.40 nm (IQR -1.31 to
  2.10); within the 3 nm matching tolerance in 25/30 seeds, Welch not significant in 22/30;
  overall sigma ratio 1.53; CH-B has the lower Ppk and wafer yield in 30/30 seeds (Ppk
  difference median -0.50, lot yield difference -12 points).
- Cpk (within-lot sigma) is far above Ppk in both chambers because the lot-to-lot component
  is left out; Ppk is the index that tracks yield here.

Case 3 (maintenance 30 h after onset): counterfactual yield breach median 41.0 h after onset
(IQR 31.75-45.0); in 6/30 seeds the breach would have come before the scheduled maintenance.

| method / limits | detected before PM | lead time median (IQR) | alarm before breach | sibling FA | post-PM alarms (mean) |
|---|---|---|---|---|---|
| I-MR classical | 17/30 | 23.0 h (18.0-25.0) | 17/30 | 0.40 | 0.33 |
| I-MR calibrated | 5/30 | 0.0 h (0.0-21.0) | 2/30 | 0.00 | 0.03 |
| EWMA classical | 28/30 | 23.0 h (15.0-26.25) | 25/30 | 0.37 | 1.63 |
| EWMA calibrated | 16/30 | 17.0 h (7.5-21.25) | 14/30 | 0.03 | 0.17 |
| CUSUM classical | 29/30 | 22.0 h (15.0-26.0) | 26/30 | 0.37 | 18.9 |
| CUSUM calibrated | 18/30 | 17.0 h (10.0-19.5) | 17/30 | 0.07 | 9.8 |

- Before/after (CH-A, medians): Ppk 1.34 baseline / 1.00 degraded / 1.31 after PM (higher
  after PM than degraded in 28/30 seeds); DPPM 3996 / 5475 / 3981; wafer yield 100 % /
  99.87 % / 100 %; lot yield 100 % in all three windows.
- Unfavourable, reported as is: with calibrated limits I-MR alarms before the breach in only
  2/30 runs and EWMA/CUSUM in about half; classical limits give 17-26 h of median lead time
  but alarm on the healthy sibling in 37-40 % of runs over the 70-lot Phase II. The
  un-reset CUSUM keeps alarming for ~19 of the 30 post-PM lots (classical).
- ADR 0002 rollback check: no run was scored as missed because its alarm landed just after
  the maintenance. Calibrated sibling false-alarm rates (0.00 / 0.03 / 0.07) are consistent
  with the 5 % target.

### Not done

- Wilson intervals on wafer yield treat wafers as independent; wafers of a lot share the
  lot effect, so the per-seed intervals are too narrow (the seed spread is the honest
  measure). No cluster-aware interval yet.
- Case 3 does not reset charts at maintenance and does not simulate an alarm-triggered
  maintenance; the lead time is measured against a fixed PM slot.
- `defect_count` degradation in Case 3 is a modelling choice (same wear, more particles);
  without it DPPM would not move.

## [T5 release preparation] - 2026-11-22

Preparation only. **No `v1.0.0` tag, no release.** Docker is not installed on the development
machine, so the image has **not been built or run**; the first build is the new `docker-smoke`
CI job. No demo video exists, and the SECOM / LAM9600 real-data runs have not been done.

### Added

- `Dockerfile` (python:3.11-slim-bookworm, deps from `requirements.lock`, then
  `pip install -e . --no-deps`), `.dockerignore`, and `scripts/docker_smoke.py` (the default
  container command: runs one case for 2 seeds via `run_case`, validates the manifest against
  `evidence/case-manifest.schema.json`, exits non-zero on failure). The script was run locally
  (exit 0; a nonexistent case exits 1).
- CI job `docker-smoke` (build the image, then run the smoke, not just start the container).
  Existing jobs unchanged.
- `scripts/license_report.py` and `docs/release/licenses.md`: license metadata of the
  packages pinned in `requirements.lock`, from installed distributions (colorama and watchdog
  are marker-dependent and not installed on macOS, shown as such).
- `docs/interview/` (project summary, Q&A, resume bullets whose numbers are copied from
  `cases/*/summary.json` with JSON paths; AI-authorship disclaimer).
- `docs/release/v1.0.0-checklist.md` and `docs/release/release-notes-draft.md`.

### Changed

- `README.md` overhauled: current status table, "Synthetic data: what this can and cannot tell
  you" section, quickstart (including Docker, marked unbuilt), where results live, and the
  external-validation status (pipelines ready, real data not run).

## [Dashboard and report: all three case kinds] - 2026-11-22

### Changed

- Dashboard (`app/main.py`, `src/fabtwin/app_service.py`): frozen results and the interactive
  run now dispatch per case kind. Case 2 shows a per-chamber table (mean, sigma within and
  overall, Cp/Cpk/Pp/Ppk, wafer and lot yield), the comparison block and its figures. Case 3
  shows the counterfactual breach versus maintenance, detection and lead time per method and
  limit type, the before/degraded/after window table and the series plot with the maintenance
  marker and the counterfactual. Unknown kinds fall back to a generic field/value table instead
  of raising. Overrides are offered only where the kind supports them. Table building lives in
  `app_service` (formatting only); `app/` contains no SPC maths.
- Fixed `test_app_loads_with_banner_and_no_exception` ("'int' object has no attribute 'items'").
- `run_chamber_comparison` returns an empty summary when run with no summary seeds (canonical-only
  interactive run) instead of raising IndexError.
- Report (`scripts/build_report.py`): dedicated renderers for `chamber_comparison` and
  `degradation_recovery`, each row with its source file and JSON path, canonical-seed tables
  labelled DEMO ONLY. Limitations now state that Wilson intervals on wafer yield assume
  independent wafers (too narrow, wafers of a lot share the lot effect), that charts are not
  reset at maintenance, and that maintenance is a fixed PM slot, not alarm-triggered.
- Regenerated `docs/report/report.md` and `report.html`.

### Tests

- Frozen view renders all three kinds; interactive default run per kind (wall times printed,
  all < 90 s); unknown-kind fallback; every number in each case table of the report is found in
  its source JSON (all three cases).

## [Lock consistency check] - 2026-11-22

### Added

- `scripts/check_lock.py`: regenerates the lock files with `uv pip compile --universal
  --python-version 3.11` into a temp dir and diffs them against the committed ones (header
  comments ignored); exit 1 with a diff summary if out of sync, `--update` rewrites them.
- `requirements-external.lock` (`--extra dev --extra external`): separate lock that adds
  scikit-learn for the SECOM audit; the core `requirements.lock` is unchanged and stays small.
- CI: `lock-check` job (ubuntu) running `scripts/check_lock.py`; the ubuntu test leg also runs
  `scripts/license_report.py` and uploads `licenses-linux` as an artifact (resolves the
  marker-dependent colorama/watchdog entries that read "not installed" on macOS). Not committed.

## [Cluster-aware wafer-yield intervals] - 2026-11-22

### Added

- `fabtwin.yields.anova_icc` (one-way ANOVA intra-cluster correlation of a binary outcome,
  clipped to [0, 1]) and `fabtwin.yields.cluster_wilson_interval`: the Wilson score interval
  at the pooled proportion with the effective sample size n_eff = n / DEFF,
  DEFF = 1 + (m_bar - 1) ICC, lots as clusters (m_bar = sum m_i^2 / n). Chosen over a cluster
  bootstrap because it is closed form and seed-free, equals Wilson exactly when ICC = 0, and
  stays informative at p = 0 or 1. `wilson_interval` is unchanged and still available.
- Tests: hand-computed ICC; ICC = 0 reproduces Wilson exactly (and on independent
  binomial wafers the median width ratio is within 10 %); all-or-nothing lots give
  ICC = 1, n_eff = number of lots and the lot-level Wilson interval; coverage on 2000
  clustered beta-binomial replicates (30 lots x 25 wafers, p = 0.9, ICC = 0.1, seed 123):
  cluster-aware 0.9385, plain Wilson 0.7365 (test runs in < 0.1 s).

### Changed

- Case layer (`yield_kpis`): `wafer_yield_ci95_lo/hi` is now the cluster-aware interval; the
  plain Wilson interval is kept as `wafer_yield_wilson_ci95_lo/hi`, with
  `wafer_yield_icc`, `wafer_yield_design_effect` and `wafer_yield_n_effective`. Lot yield keeps
  a plain Wilson interval (lots are the independent units). Case 3 rows now also carry the
  per-window wafer-yield intervals (`<window>_wafer_yield_ci95_*`,
  `<window>_wafer_yield_wilson_ci95_*`, `<window>_wafer_yield_design_effect`).
- Dashboard Case 2 table and the report's Case 2 canonical table show both intervals and the
  DEFF; README, report limitations and interview notes describe the fix instead of the
  "Wilson is too narrow" caveat.
- Cases regenerated. Compared programmatically with the previous `summary.json` and
  `results.csv`: apart from run_id / timestamp_utc / git_sha / wall_time_s, the only changed
  values are the Case 2 canonical `wafer_yield_ci95_lo/hi`; all other KPIs are identical and
  the new keys are additions.
- Case 2 CH-B, canonical seed 42 (`cases/tool-chamber-comparison/summary.json`
  `canonical.kpis[1]`), wafer yield 0.984:
  - before (plain Wilson, `wafer_yield_wilson_ci95_lo/hi`): [0.975415, 0.989619],
    width 0.014204
  - after (lots as clusters, `wafer_yield_ci95_lo/hi`): [0.960445, 0.993621], width 0.033176
    (`wafer_yield_icc` 0.156336, `wafer_yield_design_effect` 4.752066,
    `wafer_yield_n_effective` 263.043478 of 1250 wafers); about 2.3x wider.
  - CH-A (wafer yield 1.0, no failing wafer, ICC 0) is unchanged: [0.996936, 1.0].

## [Lock check pinned in time] - 2026-12-03

### Fixed

- The first CI run of `lock-check` (2026-12-03) failed with 16 changed lines per lock although
  `pyproject.toml` had not changed: the check re-resolved against the current PyPI, which by
  then had newer pandas, streamlit, packaging and others. Resolution is now pinned with
  `uv pip compile --exclude-newer <cutoff>`, the cutoff recorded in `requirements.cutoff`
  (`2026-11-22T01:30:00Z`, verified to reproduce both committed locks exactly).
  `scripts/check_lock.py --update` moves the cutoff to the current time and rewrites the locks.

## [SECOM audit run on the real data] - 2026-12-03

### Added

- `evidence/secom-audit.json`: the SECOM methodology audit run on the real UCI data (1567 runs x
  590 features, 104 fails) under the frozen protocol (sha256 `292f1018...`, `conformant: true`),
  4.5 min on the dev Mac. Input file hashes recorded in `evidence/secom-data.sha256`; the raw data
  is not committed. Both files are now tracked (`.gitignore` exceptions).
- Report §5 renders a dedicated SECOM table (mean (sd) over 25 folds per variant x model) and
  the wrong-vs-correct contrasts, all read from the JSON. Headline: honest random forest PR-AUC
  0.204 vs no-skill 0.066 (ROC-AUC 0.745, F1 0.234); the accuracy framing scores 0.934 = the
  all-pass classifier with recall 0; supervised selection outside CV inflates logistic-regression
  PR-AUC 0.170 -> 0.201; tuning the threshold on the test fold inflates random-forest F1
  0.234 -> 0.302.
- README, release checklist and notes, interview docs updated (SECOM run; LAM9600 still not
  run; Docker image built and smoke-tested in CI run 47045352026). One SECOM resume-bullet
  candidate with exact JSON paths.

### Fixed

- `build_report._f` stripped trailing zeros from integers when called with zero decimals
  (`10` printed as `1`); only the new SECOM cost-ratio line used zero decimals. Test added.

## [LAM 9600 run on the real data] - 2026-12-03

### Added

- Converter support for the verified layout of Eigenvector's `MACHINE_Data.mat`
  (`extract_lamdata`): `LAMDATA.calibration` (108 normal) / `.test` (21 faulty) cell arrays of
  time x 21 matrices; experiment and run order from the wafer name; the non-sensor columns
  `Time` and `Step Number` dropped (19 sensors); `lam9600_meta.json` records sensors, fault
  names and the source hash. The earlier auto-detect path remains as a fallback.
- The analysis config was frozen and its sha256 committed (`37f8d28`,
  `evidence/lam9600-config.sha256`) before `scripts/lam9600_compare.py` first ran on the real
  data. Input hash: `evidence/lam9600-data.sha256`. Raw data not committed.
- `evidence/lam9600-comparison.json` (tracked) and a dedicated report section: per experiment,
  classical vs calibrated limits, never pooled. With calibrated limits PCA-SPE detects
  0.89 / 1.00 / 1.00 of faulty wafers at false-alarm rates 0.12 / 0.11 / 0.42 (experiments
  29 / 31 / 33); classical SPE limits flag nearly all normal wafers because Phase I has fewer
  wafers (17-18) than sensors (19); the any-sensor EWMA/CUSUM rule flags 0.95-1.00 of normal
  wafers. Drift between experiments is 4-13 sigma, so a model must be fitted per experiment.
- `stationarity_diagnostics` (added after the first run, describes the data and changes no
  result): 1-2 of 19 sensors per experiment have later normal wafers more than 2 Phase I sigmas
  from Phase I, which explains the univariate false alarms; carry-over from interleaved faulty
  wafers does not (about one scored normal wafer per experiment follows a fault). An earlier
  draft explanation ("within-experiment drift") held for experiment 29 only and was replaced.
- Report renderers fall back to the generic field table when an evidence file lacks the
  expected structure. README, release checklist/notes and interview docs updated; one LAM 9600
  resume-bullet candidate with exact JSON paths.
