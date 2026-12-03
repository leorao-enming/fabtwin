# LAM 9600 comparison (per experiment, never pooled)

Detection = share of faulty wafers flagged; FA = share of held-out normal wafers flagged.

| experiment | limits | method | detection | false alarm | faults | normals scored |
|---|---|---|---|---|---|---|
| 29 | classical | I-MR | 1.00 | 1.00 | 9 | 17 |
| 29 | classical | EWMA | 1.00 | 1.00 | 9 | 17 |
| 29 | classical | CUSUM | 1.00 | 1.00 | 9 | 17 |
| 29 | classical | PCA-T2 | 0.56 | 0.00 | 9 | 17 |
| 29 | classical | PCA-SPE | 1.00 | 1.00 | 9 | 17 |
| 29 | calibrated | I-MR | 1.00 | 0.35 | 9 | 17 |
| 29 | calibrated | EWMA | 1.00 | 1.00 | 9 | 17 |
| 29 | calibrated | CUSUM | 1.00 | 1.00 | 9 | 17 |
| 29 | calibrated | PCA-T2 | 0.67 | 0.00 | 9 | 17 |
| 29 | calibrated | PCA-SPE | 0.89 | 0.12 | 9 | 17 |
| 31 | classical | I-MR | 1.00 | 0.79 | 6 | 19 |
| 31 | classical | EWMA | 1.00 | 0.95 | 6 | 19 |
| 31 | classical | CUSUM | 1.00 | 0.95 | 6 | 19 |
| 31 | classical | PCA-T2 | 0.67 | 0.05 | 6 | 19 |
| 31 | classical | PCA-SPE | 1.00 | 0.95 | 6 | 19 |
| 31 | calibrated | I-MR | 0.83 | 0.26 | 6 | 19 |
| 31 | calibrated | EWMA | 1.00 | 0.95 | 6 | 19 |
| 31 | calibrated | CUSUM | 1.00 | 0.95 | 6 | 19 |
| 31 | calibrated | PCA-T2 | 0.67 | 0.05 | 6 | 19 |
| 31 | calibrated | PCA-SPE | 1.00 | 0.11 | 6 | 19 |
| 33 | classical | I-MR | 1.00 | 0.95 | 6 | 19 |
| 33 | classical | EWMA | 1.00 | 1.00 | 6 | 19 |
| 33 | classical | CUSUM | 1.00 | 1.00 | 6 | 19 |
| 33 | classical | PCA-T2 | 0.33 | 0.00 | 6 | 19 |
| 33 | classical | PCA-SPE | 1.00 | 1.00 | 6 | 19 |
| 33 | calibrated | I-MR | 1.00 | 0.74 | 6 | 19 |
| 33 | calibrated | EWMA | 1.00 | 1.00 | 6 | 19 |
| 33 | calibrated | CUSUM | 1.00 | 1.00 | 6 | 19 |
| 33 | calibrated | PCA-T2 | 0.50 | 0.00 | 6 | 19 |
| 33 | calibrated | PCA-SPE | 1.00 | 0.42 | 6 | 19 |

## Cross-experiment drift

mean_shift_in_sigma: mean over sensors of |difference of Phase I means| / pooled within-experiment std. cross_false_alarm_rate: fraction of ALL normal wafers of the second experiment flagged by a classical-limit PCA model fitted on the first experiment's Phase I; values far above alpha show the drift makes a frozen model stale.

| from -> to | mean shift (sigma) | PCA-T2 FA | PCA-SPE FA |
|---|---|---|---|
| 29->31 | 4.00 | 1.00 | 1.00 |
| 29->33 | 11.15 | 1.00 | 1.00 |
| 31->29 | 4.00 | 1.00 | 1.00 |
| 31->33 | 13.32 | 1.00 | 1.00 |
| 33->29 | 11.15 | 1.00 | 1.00 |
| 33->31 | 13.32 | 1.00 | 1.00 |
