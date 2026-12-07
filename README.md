# FabTwin

Hierarchical synthetic plasma-etch process simulator with SPC / process-capability / fault-diagnostics analytics, built to demonstrate semiconductor manufacturing analytics competency.

**Status: Gates T1-T4 deliverables are implemented and the three case studies have been run (30 seeds each); T5 (release) is being prepared. There is no `v1.0.0` tag yet** — tagging is the owner's decision after the checklist in `docs/release/v1.0.0-checklist.md`. The SECOM methodology audit has been run on the real UCI data under its frozen protocol (2026-12-03; results in `evidence/secom-audit.json` and the report's external-validation chapter). The LAM 9600 comparison has also been run on the real Eigenvector data (2026-12-03, config frozen and hashed first; `evidence/lam9600-comparison.json`). The Docker image has been built and its smoke test passed in CI ([`docker-smoke` on merge commit `76bcf31`](https://github.com/leorao-enming/fabtwin/actions/runs/47051248332) on 2026-12-03); it has not been built on a developer machine. No demo video exists yet.

## Synthetic data: what this can and cannot tell you

Every number from the simulator and the three cases is computed on **synthetic data produced by this project's own model**. That has consequences you should read before trusting anything:

- **It shows that the methods behave as designed under stated assumptions** (how fast I-MR/EWMA/CUSUM catch a drift, what calibrated limits cost in sensitivity, why Ppk and Cpk can disagree). It does **not** show how they would perform in a real fab.
- **Assumptions baked into the generator:** tool/chamber, lot, wafer and site effects are independent **normal** random effects; lots are **i.i.d.** (no autocorrelation, no seasonality, no recipe or product mix changes beyond the configured faults); faults are clean, single-cause and have known onset; measurement noise is Gaussian and stationary.
- **Assumptions baked into the analysis:** classical Shewhart/EWMA/CUSUM limits assume normal, independent data. The *calibrated* limits (ADR 0003) are Monte Carlo multipliers computed **assuming normality**, and target a family-wise false-alarm rate averaged over Phase I samples; one particular Phase I can still be unlucky. Cp/Cpk/Pp/Ppk assume a stable, normal process.
- **Wilson confidence intervals** on rates (detection rate, false-alarm rate, lot yield) assume the trials are independent. Seeds and lots are independent units, so those rates are fine in that sense. Wafers within a lot are not independent (they share the lot effect), so the **wafer-yield** interval is a design-effect-adjusted Wilson interval with lots as clusters (`fabtwin.yields.cluster_wilson_interval`: n_eff = n / DEFF, DEFF = 1 + (m - 1) ICC, ICC by one-way ANOVA on the lot pass fractions); the plain, too-narrow Wilson interval is kept alongside (`wafer_yield_wilson_ci95_*`) for comparison. In a clustered beta-binomial simulation the adjusted interval covers about 94 % against 74 % for plain Wilson; with few lots or rare failures the estimated ICC is itself noisy, so the seed-to-seed spread stays the headline uncertainty. With 30 seeds the intervals are wide; differences of a few seeds are not meaningful.
- **It cannot represent a real fab:** no real sensor data, no metrology error structure, no unit-to-unit hardware variation beyond the configured offsets, no operator or scheduling effects, no missing data. The specification limits, drift rates and costs are chosen for illustration.
- **Tuning risk:** the fault sizes and sigmas were chosen by the project, so "method X detects the drift in N hours" is a property of that choice, not a benchmark. Compare methods against each other under the same scenario, not against the world.

The two external studies below examine specific methods on public datasets. They do not calibrate this simulator or establish its performance on production data.

## External validation status

| Dataset | Status |
|---|---|
| SECOM (UCI) methodology audit | **Run on the real data** (2026-12-03) under the frozen protocol (`docs/secom-protocol.md`, hash in `evidence/secom-protocol.sha256`; input file hashes in `evidence/secom-data.sha256`). Results: `evidence/secom-audit.json`, summarised in `docs/report/report.md` §5. Raw data is not committed; to rerun, download from UCI and run `python scripts/secom_audit.py --data-dir <dir>`. |
| LAM 9600 metal-etch per-experiment SPC | **Run on the real data** (2026-12-03): analysis config frozen and hashed before the run (`evidence/lam9600-config.sha256`), input hash in `evidence/lam9600-data.sha256`. Results per experiment, never pooled, in `evidence/lam9600-comparison.json` and report §5. Raw data is not committed; to rerun, download `MACHINE_Data.mat` from Eigenvector Research, then `python scripts/lam9600_convert.py --mat <file> --out <dir>` and `python scripts/lam9600_compare.py --data-dir <dir>`. |

Keep claims from these studies separate from the synthetic case results and within the scope documented in `docs/report/report.md` §5.

## Dashboard

`streamlit run app/main.py` (frozen case results + an interactive canonical-seed run). All data it shows is **synthetic**: simulator output, not a real fab; the page carries a permanent banner saying so. Run `make cases` first to populate the frozen-results view.

## What this project demonstrates

- Hierarchical process simulation with explicit fixed/random-effect decomposition (recipe, tool/chamber, lot/wafer, drift, noise)
- Statistically correct SPC/capability analysis (Phase I/II separation, I-MR/Xbar/EWMA/CUSUM, Cp/Cpk vs Pp/Ppk) and multivariate monitoring (PCA/Hotelling T²/SPE) where univariate charts don't apply
- Fault injection and detection scoring (detection delay, false alarms, missed events) with honest multi-seed statistics
- External validation against two real public datasets (SECOM, LAM9600) with an explicit audit of common evaluation mistakes in this space, not just another accuracy number — **both run on the real data (2026-12-03)**

See the full plan and the differentiation rationale in the Obsidian project vault:
- `FabTwin & FabChem Overview.md` (roadmap, gates, engineering contract)
- `FabTwin 差异化维度选择.md` (why the external-validation layer, why multivariate SPC)

## Repository layout

```text
src/fabtwin/      # computation core, application services, I/O schema — no UI logic here
app/              # Streamlit dashboard; reads results via the service layer only
configs/          # baseline / fault / case configs (version-controlled)
tests/unit/       # fast, no network — single function / formula tests
tests/validation/ # known-answer tests, fixture comparisons, balance checks
cases/            # frozen case-study inputs, results, figures, short conclusions
docs/             # architecture notes, ADRs, assumptions, report source, interview pack
evidence/         # machine-readable validation-summary + run manifests
scripts/          # reproduce_cases, export_figures, build_report
```

## Reproducibility

`requirements.lock` pins runtime + dev deps for Python 3.11 (regenerate: `uv pip compile pyproject.toml --extra dev --universal --python-version 3.11 -o requirements.lock`). NumPy random streams are not guaranteed identical across versions, so cross-machine numbers are checked by `python scripts/fingerprint.py` against `tests/validation/golden/fingerprint.json`.

`make validate` and `make cases` are the only commands allowed to produce numbers referenced in the report, README, or resume bullets — nothing here is hand-edited after the fact.

## Quickstart

```bash
make setup     # create .venv, install pinned deps from requirements.lock + the project
make test      # fast unit tests, no network
make validate  # engineering validation, writes evidence/validation-summary.json
make cases     # rebuild all three frozen case studies (~30 s)
make app       # Streamlit dashboard (frozen case results + canonical-seed run)
make report    # build docs/report/report.md|html from evidence + cases only
python scripts/check_lock.py  # verify requirements*.lock match pyproject.toml (needs `pip install uv`; `--update` rewrites)
```

Docker (the image build, two-seed case smoke and manifest validation passed in [GitHub Actions](https://github.com/leorao-enming/fabtwin/actions/runs/47051248332); these commands are for local reproduction):

```bash
docker build -t fabtwin .
docker run --rm fabtwin                      # default: runs one case for 2 seeds, validates the manifest
docker run --rm -p 8501:8501 fabtwin streamlit run app/main.py --server.address=0.0.0.0
```

`requirements-external.lock` (`--extra dev --extra external`, adds scikit-learn for the SECOM audit) is kept separate so the core lock stays small; install it instead of `requirements.lock` only to run the external-validation tests.

## Where results live

| What | Where |
|---|---|
| Case 1 chamber drift | `cases/chamber-drift/` (`README.md` conclusion, `summary.json` numbers, `results.csv`, `figures/`, `manifest.json`) |
| Case 2 tool/chamber comparison | `cases/tool-chamber-comparison/` |
| Case 3 degradation, maintenance, recovery | `cases/degradation-maintenance-recovery/` |
| Case designs and seed policy | `docs/case-studies.md` |
| Technical report (generated) | `docs/report/report.md`, `report.html` |
| Validation evidence | `evidence/` |
| Decisions and their trade-offs | `docs/adr/` |
| Interview package | `docs/interview/` |
| Release checklist, release-notes draft, dependency licenses | `docs/release/` |

Case results use 30 seeds (2000-2029) and are the only citable numbers; the canonical-seed (42) figures are demos. Numbers in the README, report or resume bullets must be copied from `cases/*/summary.json`, never typed from memory.

## Status against the roadmap

| Gate | Deliverable | Status |
|---|---|---|
| P0 | Repo skeleton, ADR template, CI empty-run | done `73323d1` |
| T1 | Simulator + data dictionary + variance-decomposition validation | done `a710bcf` |
| T2 | SPC + capability (I-MR, EWMA, Xbar-R, Xbar-S, CUSUM, Cp/Cpk/Pp/Ppk, Western Electric rules) | done `bd7efb6` |
| T3 | Fault detection scoring, three-level yield, DPPM, PCA / T^2 / SPE, calibrated limits | done; review fixes in ADR 0002/0003/0004; **milestone review still open** |
| T4 | Dashboard + 3 cases + external validation | dashboard, report builder and the 3 cases (30 seeds) done; SECOM audit and LAM9600 comparison run on the real data; milestone review still open |
| T5 | v1.0.0 release | **in preparation**: Docker smoke passed in CI on `76bcf31`; both external studies ran. License inventory, interview package and release checklist are in place. Milestone reviews, release-commit checks, demo video, report checksums and the owner’s tag decision remain (`docs/release/v1.0.0-checklist.md`) |

"Done" means the gate's own listed deliverable is implemented and tested (see `CHANGELOG.md` for what shipped in which commit). T2 was marked done once prematurely (commit `18d977b`, missing Xbar-S — see `CHANGELOG.md`'s "[T2 fix]" entry) before the gap was found and closed; the SHA above is the corrected one. Every chart/capability formula is checked against a real NIST Engineering Statistics Handbook worked example, with two exceptions that say so in their own test files: Xbar-R (NIST publishes the constants but no full numeric example — checked against a hand-verified fixture) and Xbar-S (NIST publishes no constants table — constants derived from their closed form and cross-checked against textbook values).

## Non-goals (v1)

Accounts, databases, cloud deployment, real-time streaming, ML anomaly detection in place of statistical methods, 3D digital twin. See the risk table in the Overview doc for what gets cut first if a gate slips.

## License

MIT — see `LICENSE`.
