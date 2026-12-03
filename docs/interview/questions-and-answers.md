# Likely interview questions, with answers grounded in the repo

Answers point at files so you can open and re-read them. Draft answers are starting points:
rewrite them in your own words and check each claim against the code before an interview
(AI wrote most of the implementation; see `docs/interview/README.md`). Numbers below are
copied from `cases/*/summary.json` (30 seeds, synthetic data) unless marked otherwise.

## Design choices

**1. Why separate Phase I and Phase II?**
Control limits describe what a stable process does. If you estimate them from the data you
are scoring, a fault inflates sigma or shifts the mean and hides itself. So limits are fitted
on a Phase I window and frozen (`src/fabtwin/spc/phase.py`, `FrozenLimits` is immutable);
Phase II only applies them. Scoring raises if the fault is already active in Phase I
(ADR 0002) because that run cannot be scored fairly.

**2. Why offer calibrated limits, and what is the trade-off?**
With a short Phase I (20 lots in the cases) the estimated sigma is noisy, and classical
3-sigma multipliers treat it as truth. Measured in ADR 0003: healthy-chamber any-alarm rates
of about 30 % for I-MR/EWMA/CUSUM instead of the nominal few percent. Calibrated limits pick
the multiplier so the probability of at least one false alarm over the Phase II window hits a
target (5 %). The price is sensitivity: in case 1, I-MR classical detects 26/30 runs and
I-MR calibrated 15/30 (`summary["I-MR"]["classical"|"calibrated"]["detection"]["count"]`);
EWMA keeps 30/30 but its median delay moves from 15.0 h to 18.5 h. Caveats: the multipliers
assume normal i.i.d. data, and the rate is an average over Phase I samples.

**3. Why define a detection window, and why only count alarms during the fault?**
Otherwise a chart that alarms at hour 3 on noise gets credit for a drift that starts at hour
30, or an alarm after maintenance gets credit for the fault it no longer sees. ADR 0002:
only alarms while the fault is active are detections; earlier ones are
`pre_fault_false_alarms`, later ones `post_fault_alarms`. Case 1 also reports detections
within 2 h of onset (drift still tiny, probably chance) separately. Case 3 checks the cost of
this strictness: no run was missed only because its alarm landed within 3 h after maintenance.

**4. Why per-chamber RNG streams?**
Each chamber's stream is `SeedSequence([seed, crc32(tool_id), crc32(chamber_id)])` and every
draw consumes a fixed number of variates. Adding a fault on chamber A then changes only A's
affected rows (before the fix, a `defect_count` fault changed 4912 rows across both
chambers; after, 50). It also makes the case-3 counterfactual (same seed without the
maintenance) identical up to the maintenance. Cost: all seeds' outputs changed when this was
introduced, so golden fingerprints were regenerated.

**5. Why Ppk and not only Cpk in the chamber comparison?**
Cpk uses within-lot sigma, so lot-to-lot variation is left out; Ppk uses overall sigma. In
case 2, CH-B (process sigma multiplier 1.6) has median Ppk 0.84 vs 1.31 for CH-A
(`summary.chambers["CH-B"]["ppk"]["median"]`) while their means differ by a median of
-0.40 nm and a Welch test is not significant in 22/30 seeds. Ppk tracks the yield difference
(lot yield median 88 % vs 100 %).

**6. How do you know the SPC code is right?**
Known-answer tests against NIST Handbook worked examples (I-MR, EWMA, CUSUM, capability);
Xbar-R and Xbar-S say explicitly in their test files that they are not NIST worked examples.
A review found six real bugs after all checks were green (ADR 0002) which is why detection
scoring now refuses ambiguous cases instead of guessing.

**7. Why PCA / T^2 / SPE at all?**
Univariate charts on each variable miss faults that break the correlation between variables
without moving any single one out of range. SPE catches those; T^2 catches shifts along the
dominant directions (`tests/unit` PCA tests; data dictionary section 7). It is a plumbing
check on the simulator, not evidence about real multi-sensor data.

**8. Why PR-AUC as the primary SECOM metric?**
SECOM is about 1:14 imbalanced (104 fails in 1567). Accuracy rewards predicting everything
pass (about 93 %), ROC-AUC flatters on imbalance, PR-AUC has a clear no-skill baseline (the
prevalence). The frozen protocol (`docs/secom-protocol.md`) reports PR-AUC with its baseline,
uses a cost-chosen threshold picked inside the training fold, and reproduces the wrong
evaluations (leaky preprocessing, leaky feature selection, threshold on test) next to the
correct ones. The protocol is hashed before any real result. **No SECOM result exists yet;**
do not quote one.

**9. Why freeze the SECOM protocol with a hash?**
So metrics, splits, costs and hyper-parameters cannot be changed after seeing results.
`fabtwin.external.secom` refuses to run if the hash does not match.

**10. Why 30 seeds, and what do the confidence intervals mean?**
One seed is an anecdote. The cases report medians and IQR over seeds 2000-2029 and Wilson
intervals for rates; fewer than 30 seeds is flagged non-citable. The intervals are wide
(26/30 detected has a 95 % Wilson interval of about 0.70-0.95), so differences of a few seeds
are noise.

## Challenge questions

**11. Is this real data?** No. All case numbers are synthetic, generated by a model whose
assumptions (normal random effects, i.i.d. lots, known fault onset) favour the methods under
test. It supports "these methods behave this way under these assumptions", not "this works
in a fab".

**12. What would you do differently with real data?** Check normality and autocorrelation
first, use time-ordered splits, handle missing data and sensor drift, and validate limits on
held-out periods. The SECOM audit and the LAM 9600 comparison (both on real data, settings frozen first)
are a first step - and LAM 9600 already shows why: the univariate limits assume i.i.d. wafers,
the real sensors have sustained offsets within an experiment, and the any-sensor EWMA/CUSUM
rule then flags most normal wafers.

**13. Did you write this yourself?** Be honest: an AI assistant wrote most of the
implementation; you directed the scope, reviewed it, and (to the extent you have) verified it.
Say which parts you can fully explain. Do not claim authorship of anything you cannot explain.

**14. What is the weakest part?** Real-data validation is not run; the wafer-yield interval
now accounts for within-lot correlation with a design effect (lots as clusters), but the ICC
behind it is estimated from one run's lots and is noisy; calibrated limits assume normality;
PCA monitoring is only exercised on simulator lot means; the Docker image and demo video were
not part of the verified build at the time of writing (check the release checklist).
