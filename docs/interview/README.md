# Interview package

- `project-summary.md` - one-page summary
- `questions-and-answers.md` - likely questions with answers that point at repo files
- `resume-bullets.md` - candidate bullets; every number is copied from `cases/*/summary.json`
  with its JSON path

**Important.** An AI assistant (Claude) wrote most of the implementation of this project.
Nothing here is a claim the owner has verified. Before using any item in an interview or on a
resume: read the relevant code, rerun `make test`, `make validate`, `make cases`, and be able
to explain the item (and its limits) in your own words. All case numbers are synthetic-data
results. SECOM and LAM 9600 numbers are real-data results (external validation only); quote
them only with their JSON path and their caveats (report section 5).
