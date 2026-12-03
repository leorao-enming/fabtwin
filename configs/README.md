# Configs

Version-controlled, human-readable configuration for everything a case run needs to
be reproducible: baseline recipe/tool/lot parameters, fault schedules, random seeds,
SPC method parameters (lambda/L/k/h/target), and case-study definitions.

Nothing here is generated — these are the frozen inputs that `make cases` reads.
`cases/*.toml` (TOML, read with the standard-library `tomllib`, validated by
`fabtwin.cases.CaseConfig`): one file per case study. `make cases` runs every file here and
writes `cases/<case-name>/`. Each manifest records the sha256 of the validated config, so
comments and formatting can change without changing the hash, but any value change does.

- `cases/case1_chamber_drift.toml` - Case 1, chamber drift (docs/case-studies.md).
