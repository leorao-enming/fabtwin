# SECOM methodology audit: frozen protocol

Status: FROZEN before any result on the real SECOM data was seen. The sha256 of this file
is recorded in `evidence/secom-protocol.sha256` and committed in its own commit before any
pipeline code exists. `fabtwin.external.secom` refuses to run if the hash does not match.
Any change to this file after the freeze is a protocol amendment and must be reported as
such (new hash, new commit, old results discarded).

Purpose: a METHODOLOGY AUDIT, not an accuracy contest. Published SECOM results range from
"96.4% accuracy with perfect recall" to "best F1 13.6%" under proper imbalance handling.
The audit reproduces how evaluation choices alone move the headline number.

## 1. Data

Source: UCI Machine Learning Repository, "SECOM" data set. It is NOT downloaded by this
project; the project owner places the files manually in one directory (`--data-dir`).

| File | Content | Expected shape |
|---|---|---|
| `secom.data` | whitespace-separated sensor features, missing values written `NaN` | 1567 rows x 590 columns |
| `secom_labels.data` | label (`-1` pass, `1` fail) then a quoted timestamp `"dd/mm/yyyy HH:MM:SS"` | 1567 rows x 2 fields |

Expected class counts: 1463 pass, 104 fail (prevalence 104/1567 = 6.64%, about 1:14).
The loader maps labels to y = 1 for fail, 0 for pass. Timestamps are parsed but NOT used
as a feature (the time order is not exploited; rows are treated as exchangeable, which is
itself a documented limitation: see section 8).

## 2. Preprocessing (always fitted on the training fold only in the correct pipeline)

Applied in this exact order, with every statistic estimated on the training fold and then
applied to the test fold:

1. Drop features with more than **40%** missing values in the training fold.
2. Median imputation (training-fold median per remaining feature).
3. Variance filter: drop features whose training-fold variance is <= 1e-12 (constant).
4. Standardization (training-fold mean and standard deviation).
5. Optional supervised feature selection (variant `select` only): keep the **k = 20**
   features with the largest absolute point-biserial correlation with the label
   (equivalent ranking to the ANOVA F-statistic), computed on the training fold.

## 3. Models (fixed hyper-parameters, no tuning)

No hyper-parameter is tuned on any test fold, and no nested CV is used: the parameters
below are fixed here, before results, and never changed. (Choice: fixed parameters instead of
nested CV, because with 104 positives a nested search would mostly add noise and cost.)

- `logreg`: scikit-learn `LogisticRegression(penalty="l2", C=0.01, class_weight="balanced",
  solver="lbfgs", max_iter=2000)`.
- `rf`: scikit-learn `RandomForestClassifier(n_estimators=300, min_samples_leaf=3,
  max_features="sqrt", class_weight="balanced_subsample", n_jobs=1, random_state=<repeat seed>)`.

## 4. Cross-validation

Repeated stratified k-fold: **5 folds x 5 repeats** (25 test folds per model and variant).
Repeat r in 0..4 uses `StratifiedKFold(n_splits=5, shuffle=True, random_state=20261122 + r)`.
Model seeds are 20261122 + r as well. Every pipeline variant uses identical splits so that
variants are directly comparable fold by fold.

## 5. Metrics

Primary: **PR-AUC**, computed as average precision (`sklearn.metrics.average_precision_score`)
per test fold on the predicted probability of fail. Its no-skill baseline is the prevalence of
the test fold; every PR-AUC is reported next to that baseline and as a lift over it.
ROC-AUC is reported only as a secondary figure, because on 1:14 imbalance it flatters.

Threshold-dependent secondary metrics (recall, precision, F1, expected cost, accuracy) use a
threshold chosen INSIDE the training fold: inner stratified 3-fold cross-validation
(`random_state` = repeat seed + 1000) of the same pipeline on the training fold yields
out-of-fold training scores; the threshold is the candidate (unique OOF scores) that
**minimises the expected cost** on those OOF scores (ties: the higher threshold). The model
is then refit on the full training fold and the threshold is applied to the test-fold scores
(predict fail if score >= threshold). A second threshold, maximising F1 on the same OOF
scores, is also applied to report F1 and its precision/recall.

Expected cost per wafer = (C_FN * FN + C_FP * FP) / n, with **C_FN : C_FP = 10 : 1**
(C_FP = 1, C_FN = 10). Rationale: a false alarm costs one extra inspection or a held wafer,
while a missed fail escapes to downstream steps and costs the yield of the wafer and the
later processing spent on it; an order of magnitude is a conservative, round,
literature-agnostic assumption stated here so it cannot be tuned to results. Reference costs
reported with it: all-pass (flag nothing) costs 10 * prevalence per wafer, flag-everything
costs (1 - prevalence) per wafer. A model is only useful if its cost beats both. A
sensitivity table at ratios 5:1, 10:1 and 20:1 on fixed (ratio-10) thresholds is NOT
produced; the ratio is fixed at 10:1.

Accuracy (at the cost-chosen threshold, and for the all-pass classifier) is reported ONLY to
show that it is misleading: an all-pass classifier scores about 1 - prevalence = 93.4%.

Summaries: mean, standard deviation and 5th-95th percentile over the 25 folds, per model and
variant. Pooled-over-folds numbers are not used.

## 6. Pipeline variants

Correct (the headline):

- `correct`: section 2 steps 1-4, per fold, no feature selection.
- `correct_select`: as `correct` plus step 5, with selection inside each training fold
  (the honest counterpart of the leaky `select` variants).

Wrong evaluations to reproduce (exactly these, side by side with the correct ones):

- `wrong_accuracy`: report accuracy (threshold 0.5, as a naive user would) of the `correct`
  pipeline's models as the headline, together with the all-pass classifier accuracy. Shows
  accuracy rewards ignoring the minority class.
- `wrong_roc_auc`: report ROC-AUC as the headline instead of PR-AUC (same predictions as
  `correct`; this is a metric-choice error, not a leak).
- `wrong_leak_preprocess`: steps 1-4 (missing-drop, median impute, variance filter,
  standardize) fitted on the FULL data set before CV, then the usual CV. Unsupervised leakage.
- `wrong_leak_select`: steps 1-5 fitted on the FULL data set before CV, including the
  supervised top-20 feature selection using all labels. Supervised leakage; this is the
  classic error and is expected to inflate PR-AUC and F1 the most.
- `wrong_threshold_on_test`: `correct` scores, but the cost-minimising and F1-maximising
  thresholds are picked on the TEST fold itself. Optimistic threshold selection.

The wrong variants use the same models, splits and seeds as the correct ones. For
`wrong_leak_*` and `wrong_threshold_on_test`, PR-AUC, recall, precision, F1 and cost are
reported in the same format. Nothing about the wrong variants is a recommendation.

## 7. Reporting rules

- The correct-variant PR-AUC is always shown with the prevalence baseline.
- The gap between wrong and correct variants (same model) is reported as the audit's finding.
- No result may be reported without the protocol hash.
- No metric, split, seed, cost ratio or hyper-parameter may be changed after seeing results.
- Reported numbers are whatever the frozen protocol produces, including a result at or near
  the no-skill baseline.

## 8. Known limitations (declared in advance)

- Rows are treated as exchangeable although they are a time series of production runs; a
  time-ordered split would likely be more pessimistic.
- 104 positives give wide fold-to-fold variance; the 25 folds are not independent (overlapping
  training sets), so the standard deviation across folds understates uncertainty.
- The 10:1 cost ratio is an assumption, not a measured fab cost.
- The sensor features are anonymised; no domain-based feature engineering is attempted.
