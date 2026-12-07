# FabTwin v1.0.0 - release notes (DRAFT)

> Draft prepared 2026-11-22. Items marked TODO must be completed or removed before release.
> This describes what the repository contains; it makes no claim about real fab performance.

## What it is

FabTwin is a synthetic plasma-etch process simulator with SPC, process-capability, yield/DPPM
and fault-detection analytics, three multi-seed case studies, a Streamlit dashboard, and a
generated technical report. All simulator results are on synthetic data.

## Highlights

- Hierarchical simulator (tool/chamber, lot, wafer, site) with five fault types and per-chamber
  RNG streams.
- SPC: I-MR, EWMA, CUSUM, Xbar-R, Xbar-S, Western Electric rules, Cp/Cpk/Pp/Ppk, PCA with
  Hotelling T^2 and SPE; Phase I limits frozen before Phase II scoring; optional calibrated
  limits for short Phase I (ADR 0003).
- Detection scoring: detection delay, pre-fault false alarms, post-fault alarms, missed events.
- Three cases, 30 seeds each: chamber drift, tool/chamber comparison, degradation ->
  maintenance -> recovery (`cases/*/summary.json`).
- External validation on real public data (2026-12-03): the SECOM methodology audit (frozen,
  hash-checked protocol) and the LAM 9600 per-experiment comparison of univariate charts vs
  PCA T2/SPE (config frozen and hashed before the run). Results in report section 5.

## Reproducibility and supply chain

- Pinned dependencies: `requirements.lock` (Python 3.11); license inventory in
  `docs/release/licenses.md`.
- Baseline [GitHub Actions run 47051248332](https://github.com/leorao-enming/fabtwin/actions/runs/47051248332) passed on merge commit `76bcf31` (2026-12-03), including the
  dependency lock check, Ubuntu/macOS test matrix and cross-platform numeric fingerprint.
  The `docker-smoke` job built the image, ran the two-seed case and validated its manifest.
  TODO: reconfirm full CI, fingerprint comparison and Docker smoke on the release commit.
- Report checksum: TODO (`shasum -a 256 docs/report/report.md docs/report/report.html` at tag time).

## Known limitations

- Synthetic data; normal random effects and i.i.d. lots; calibrated limits assume normality;
  Wilson intervals assume independent trials (wafers within a lot are not).
- Real data: only the two external-validation runs (SECOM, LAM 9600); everything else is synthetic.
- No accounts, database, cloud deployment, streaming, or ML anomaly detection (non-goals).

## Notes on authorship

Most of the implementation was written with an AI assistant under the project owner's
direction (see `docs/interview/README.md`).

## Demo

TODO: demo video link (to be recorded by the owner).
