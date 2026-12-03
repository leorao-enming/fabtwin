# Resume bullet candidates

**Read first.** An AI assistant wrote most of this project's implementation. You must read the
code, rerun the commands, and be able to explain each bullet in your own words (and say it is
synthetic data) before using it. Every number below is copied exactly from a frozen
`summary.json` produced by `make cases` (30 seeds, 2000-2029, synthetic simulator data); the
JSON path is given so you can verify it. Rounded values in a bullet are marked and the exact
value is listed. LAM 9600 numbers come from `evidence/lam9600-comparison.json` (`E` = its
`"experiments"` list; per experiment, never pooled). SECOM numbers come from
`evidence/secom-audit.json` (`V` = its `"variants"` key) and are cross-validation means over 25
folds of the real UCI data, not simulator results.

Paths are relative to the repo root. `S` = the top-level `"summary"` key of the file.

## Candidate bullets

1. Built a hierarchical synthetic plasma-etch simulator and SPC toolkit (I-MR, EWMA, CUSUM,
   Xbar, PCA T^2/SPE) in Python; compared drift-detection methods over 30 independent seeds:
   CUSUM detected a slow chamber drift in 30/30 runs (median delay 14.0 h) vs I-MR 26/30
   (median 18.5 h) at classical limits, on synthetic data.
   - `cases/chamber-drift/summary.json` `S["CUSUM"]["classical"]["detection"]["count"]` = 30 of `n` = 30
   - `S["CUSUM"]["classical"]["detection_delay_h"]["median"]` = 14.0
   - `S["I-MR"]["classical"]["detection"]["count"]` = 26 of 30; `S["I-MR"]["classical"]["detection_delay_h"]["median"]` = 18.5

2. Quantified the false-alarm vs detection-delay trade-off of Phase I-calibrated control
   limits (synthetic, 30 seeds): EWMA healthy-sibling false alarms fell from 5/30 to 1/30 runs
   with 30/30 detection kept, at a median delay increase from 15.0 h to 18.5 h.
   - `cases/chamber-drift/summary.json` `S["EWMA"]["classical"]["sibling_false_alarm"]["count"]` = 5; `S["EWMA"]["calibrated"]["sibling_false_alarm"]["count"]` = 1
   - `S["EWMA"]["classical"]["detection_delay_h"]["median"]` = 15.0; `S["EWMA"]["calibrated"]["detection_delay_h"]["median"]` = 18.5
   - `S["EWMA"]["calibrated"]["detection"]["count"]` = 30 of 30

3. Showed that matching chamber means can hide a capability gap (synthetic, 30 seeds): a
   chamber with 1.6x process sigma had median Ppk 0.84 vs 1.31 and lot yield 88 % vs 100 %,
   while the Ppk was lower in 30/30 seeds.
   - `cases/tool-chamber-comparison/summary.json` `S["chambers"]["CH-B"]["ppk"]["median"]` = 0.835152 (0.84 rounded); `S["chambers"]["CH-A"]["ppk"]["median"]` = 1.306901 (1.31 rounded)
   - `S["chambers"]["CH-B"]["lot_yield"]["median"]` = 0.88; `S["chambers"]["CH-A"]["lot_yield"]["median"]` = 1.0
   - `S["comparison"]["comparison_lower_ppk"]["count"]` = 30 of `n` = 30

4. Measured monitoring lead time against a counterfactual yield breach for a degrading
   chamber (synthetic, 30 seeds): CUSUM alarmed before the breach in 26/30 runs with a median
   lead time of 22.0 h; the breach came a median 41.0 h after onset, and in 6/30 runs before
   the scheduled maintenance would have happened.
   - `cases/degradation-maintenance-recovery/summary.json` `S["detection"]["CUSUM"]["classical"]["alarm_before_breach"]["count"]` = 26; `...["lead_time_h"]["median"]` = 22.0
   - `S["counterfactual"]["breach_h_after_onset"]["median"]` = 41.0
   - `S["counterfactual"]["breach_before_maintenance"]["count"]` = 6 of 30

5. Demonstrated recovery after maintenance in capability, not only alarms (synthetic, 30
   seeds): median Ppk 1.00 while degraded vs 1.31 after maintenance (higher after maintenance in 28/30 seeds), DPPM 5475 to 3981.
   - `cases/degradation-maintenance-recovery/summary.json` `S["windows"]["degraded"]["ppk"]["median"]` = 1.003987; `S["windows"]["post_maintenance"]["ppk"]["median"]` = 1.307541
   - `S["windows"]["degraded"]["dppm"]["median"]` = 5474.666667 (5475 rounded); `S["windows"]["post_maintenance"]["dppm"]["median"]` = 3981.333333 (3981 rounded)
   - `S["before_after"]["post_ppk_above_degraded"]["count"]` = 28 of `n` = 30

6. Ran a frozen-protocol methodology audit on the real UCI SECOM wafer data (1567 runs, 104
   fails): a properly cross-validated random forest reaches PR-AUC 0.20 against a no-skill
   0.066, while the "accuracy" framing scores 0.934 with recall 0 (it flags no failing
   wafer); supervised feature selection outside CV inflates logistic-regression PR-AUC from
   0.17 to 0.20.
   - `evidence/secom-audit.json` `V["correct"]["rf"]["summary"]["pr_auc"]["mean"]` = 0.204339 (0.20 rounded); `data.prevalence` = 0.066369
   - `V["wrong_accuracy"]["rf"]["summary"]["accuracy"]["mean"]` = 0.933632; `...["recall"]["mean"]` = 0.0
   - `V["correct_select"]["logreg"]["summary"]["pr_auc"]["mean"]` = 0.169526; `V["wrong_leak_select"]["logreg"]["summary"]["pr_auc"]["mean"]` = 0.20126
   - Real data, but say it is a methodology audit, not a deployed model; the honest result is weak (F1 0.23).

7. Compared univariate SPC with PCA T2/SPE on the real LAM 9600 etch data, per experiment
   (never pooled; settings frozen before the run): with calibrated limits, SPE flagged
   0.89 / 1.00 / 1.00 of faulty wafers at false-alarm rates 0.12 / 0.11 / 0.42
   (experiments 29 / 31 / 33), while an any-sensor EWMA rule flagged 1.00 / 0.95 / 1.00 of normal
   wafers - traced to sustained sensor offsets that break the i.i.d. assumption.
   - `evidence/lam9600-comparison.json` `E[0]["calibrated"]["methods"]["PCA-SPE"]["detection_rate"]` = 0.888889; `E[0]["calibrated"]["methods"]["PCA-SPE"]["false_alarm_rate"]` = 0.117647; `E[0]["calibrated"]["methods"]["EWMA"]["false_alarm_rate"]` = 1.0
   - `evidence/lam9600-comparison.json` `E[1]["calibrated"]["methods"]["PCA-SPE"]["detection_rate"]` = 1.0; `E[1]["calibrated"]["methods"]["PCA-SPE"]["false_alarm_rate"]` = 0.105263; `E[1]["calibrated"]["methods"]["EWMA"]["false_alarm_rate"]` = 0.947368
   - `evidence/lam9600-comparison.json` `E[2]["calibrated"]["methods"]["PCA-SPE"]["detection_rate"]` = 1.0; `E[2]["calibrated"]["methods"]["PCA-SPE"]["false_alarm_rate"]` = 0.421053; `E[2]["calibrated"]["methods"]["EWMA"]["false_alarm_rate"]` = 1.0
   - Real data, but only 6-9 faulty wafers per experiment: one wafer moves a detection rate by 0.11-0.17.

## Non-numeric bullets (no number to verify)

- Implemented Phase I/II-separated SPC with immutable frozen limits, NIST-handbook known-answer
  tests, and a detection-scoring API that credits only alarms during the active fault.
- Designed a frozen, hash-checked methodology-audit protocol for the SECOM dataset and froze it
  (sha256 recorded) before any real data was read.

## Before you use any of these

- Say "synthetic" wherever the number appears.
- Rerun `make cases` and check the numbers still match (the file may be regenerated).
- Be ready to explain: what a Phase I limit is, what Ppk vs Cpk measures here, what the
  counterfactual breach is, and why the Wilson intervals are wide.
- Disclose AI assistance honestly if asked.
