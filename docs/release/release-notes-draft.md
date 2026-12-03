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
- External validation pipelines for SECOM (frozen, hash-checked protocol) and LAM9600.
  TODO: state "run on real data" with results, or "pipelines only; real-data run not
  performed" (current truth: not run). TODO: if LAM9600 is dropped, say so here.

## Reproducibility and supply chain

- Pinned dependencies: `requirements.lock` (Python 3.11); license inventory in
  `docs/release/licenses.md`.
- Cross-platform numeric fingerprint (`scripts/fingerprint.py`) compared ubuntu vs macos in CI.
  TODO: confirm green on the release commit.
- Docker image: `Dockerfile`; CI `docker-smoke` builds it and runs a 2-seed case smoke with
  manifest validation. TODO: confirm first CI run; until then the image is unverified.
- Report checksum: TODO (`shasum -a 256 docs/report/report.md docs/report/report.html` at tag time).

## Known limitations

- Synthetic data; normal random effects and i.i.d. lots; calibrated limits assume normality;
  Wilson intervals assume independent trials (wafers within a lot are not).
- Real data: the SECOM methodology audit only (UCI, frozen protocol). LAM9600 has no real-data result unless its run is completed (see checklist).
- No accounts, database, cloud deployment, streaming, or ML anomaly detection (non-goals).

## Notes on authorship

Most of the implementation was written with an AI assistant under the project owner's
direction (see `docs/interview/README.md`).

## Demo

TODO: demo video link (to be recorded by the owner).
