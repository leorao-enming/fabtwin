# ADR 0004: Per-chamber baseline process sigma

- **Status:** accepted
- **Date:** 2026-11-22
- **Gate:** T4

## Context

Case 2 (tool/chamber comparison, `docs/case-studies.md`) needs two chambers with similar
means but different variance, as a **steady-state** property of the chambers, not an
injected fault event. The 2026-11-05 review flagged that the config could not express this:
the only variance knob was the `variance_inflation` fault, and the random-effect sigmas are
global to a run (`RandomEffectConfig`), so every chamber shares them.

Expressing the difference as an always-on `variance_inflation` fault (onset at the start,
no end) would work numerically, but it mixes the steady-state baseline with the fault
vocabulary: the chamber would carry a "fault" in the hidden-truth labels, detection scoring
would treat the whole run as faulty (and reject it, since a fault active in Phase I is
unscorable per ADR 0002), and case 2 is explicitly "Fault: none".

Since ADR 0002, `variance_inflation` scales the process-level (lot and wafer) sigma, not
site measurement noise, which is the measurement layer (section 5 item 5).

## Decision

`ToolChamberConfig` gets `process_sigma_multiplier: float = Field(default=1.0, gt=0)`. It
multiplies that chamber's lot- and wafer-level sigma for both `etch_depth` and `cd_bias`,
exactly as `variance_inflation` does, and compounds multiplicatively with any active
`variance_inflation` fault. Site measurement noise and `defect_count` are unchanged. The
value is recorded in `hidden_truth["chamber_process_sigma_multipliers"]`, keyed by
`(tool_id, chamber_id)`; it is not a fault and does not appear in `hidden_truth["faults"]`.

## Alternatives considered

- **Always-on `variance_inflation` fault** - pollutes hidden-truth fault labels with a
  baseline property and makes the run unscorable under the Phase I rule (ADR 0002).
- **Per-chamber override of the whole `RandomEffectConfig`** - more general, but a larger
  schema surface and lets chambers differ in site noise, which case 2 does not need.
- **Separate lot and wafer multipliers** - no case needs the distinction; one scalar keeps
  parity with `variance_inflation`.

## Consequences

- Case 2 can be configured as a steady-state pair with no fault events.
- Default 1.0 leaves every existing output bit-identical: each chamber has its own random
  stream and draws are fixed-consumption, so only the scale of already-drawn variates
  changes (tested).
- A chamber with a large multiplier also shows larger between-lot variance, not only
  within-lot; case 2 results should be read with that in mind.
- `defect_count` has no multiplier; a baseline defect-rate difference is not expressible
  yet.

## Rollback trigger

If case 2 needs chambers that differ in site noise or `defect_count` dispersion, or in lot
and wafer variance independently, replace the scalar with a per-chamber `RandomEffectConfig`
override in a new ADR rather than adding more scalars.
