# FabTwin: one-page project summary

> AI-assistance disclosure: most of this project's implementation was written by an AI
> assistant (Claude) under the owner's direction. Before using anything in an interview or on
> a resume, the owner must read the code, rerun the commands below, and be able to explain
> every item in their own words. See `docs/interview/README.md`.

**What it is.** FabTwin is a Python 3.11 synthetic plasma-etch simulator plus an SPC /
process-capability / fault-detection analysis layer, with three frozen case studies, a
Streamlit dashboard, a generated technical report, and (pipelines only) two external
validation studies on public datasets. All simulator numbers are synthetic.

**Why it exists.** To demonstrate, with checkable code, the statistics a semiconductor
process/yield engineer needs: Phase I vs Phase II control charting, capability indices with
the right sigma, honest false-alarm accounting, multi-seed reporting, and awareness of
common evaluation mistakes on imbalanced fab data.

**How it is built.**
- *Simulator* (`src/fabtwin/simulator.py`, `effects.py`, `faults.py`): recipe effect plus
  independent normal random effects at tool/chamber, lot, wafer and site level; five fault
  types with known onset. Each chamber has its own RNG stream, so a fault on one chamber
  changes nothing else (ADR 0002).
- *SPC* (`src/fabtwin/spc/`): I-MR, EWMA, CUSUM, Xbar-R, Xbar-S, Western Electric rules,
  Cp/Cpk/Pp/Ppk, PCA with Hotelling T^2 and SPE. Limits are estimated on Phase I and frozen
  (`FrozenLimits`); Phase II scoring cannot re-estimate them. Formulas are checked against
  NIST Engineering Statistics Handbook examples.
- *Detection scoring* (`detection.py`): an alarm counts as a detection only while the fault
  is active; earlier alarms are false alarms, later ones are post-fault alarms.
- *Calibrated limits* (ADR 0003): optional Monte Carlo multipliers so the family-wise
  false-alarm rate over the Phase II window matches a target.
- *Cases* (`src/fabtwin/cases.py`, `cases/`): 30 seeds each (2000-2029), results in
  `cases/*/summary.json`, run manifests validated against `evidence/case-manifest.schema.json`.

**What the cases show (synthetic).**
1. Drift detection: EWMA/CUSUM catch a slow drift faster and more reliably than I-MR;
   calibrated limits cut healthy-chamber false alarms at the cost of later detection.
2. Chamber comparison: two chambers with matching means can differ in capability (Ppk) and
   yield; a mean comparison alone would call them equal.
3. Degradation then maintenance: alarm lead time before a counterfactual yield breach, and
   recovery visible in Ppk/DPPM, not just in an alarm.

**What is not done.** The LAM9600 pipeline is ready but its real data has not been run. No
demo video yet. No `v1.0.0` tag. (Done since: SECOM audit run on the real data; Docker image
built and smoke-tested in CI.)

**Limits to state out loud.** Synthetic data; normal/i.i.d. assumptions; calibrated limits
assume normality; Wilson intervals assume independent trials (wafer yield uses a
design-effect-adjusted Wilson interval with lots as clusters instead); cannot represent a
real fab.

**Reproduce.** `make setup && make test && make validate && make cases && make report`.
