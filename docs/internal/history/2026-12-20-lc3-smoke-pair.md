# LC-3 smoke pair (lc3-pilot)

**Date:** 2026-12-20
**Worker:** lc3-pilot
**Repository:** `agent-workflow-benchmark`
**Branch:** `lc3-pilot` (from `corpus-lc3`, PR #121)
**Scope:** one bounded smoke pair of `cbm-multihop-v1` (LC-3); development evidence, not a winner claim

## Run

- Run id: `lc3-smoke-20261220` (one pair, one repetition, both arms)
- Benchmark: `cbm-multihop-v1` v1.0.0, case `standard-retrieval`
- Pair: `standard-retrieval-r01`; attempt 1; infrastructure retries 0
- Executor: `codex-cli`, `gpt-6-luna`, effort `high`, subscription session
- Policy: `comparative-development/v1`
- Pair wall: 367.509814 s; critical path: 356.79568 s; start skew: 0.000107 s
- Evidence (not copied here): `/lump/apps/benchmark-runs/lc3-smoke-20261220/`

## Scores and aggregates

| Arm | Machine | Eligible | Task wall (s) | Total tokens | Input | Output | Reasoning | Cached input |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| `control_raw` | 98.0 | yes | 356.79568 | 947923 | 937393 | 10530 | 3166 | 836153 |
| `workflow_full` | 98.0 | yes | 320.360047 | 757017 | 747952 | 9065 | 2730 | 650368 |

Phase wall: plan `control_raw` 154.07 s / `workflow_full` 152.78 s; retrieve `control_raw` 202.72 s / `workflow_full` 167.58 s.

Eligible pairs: 1/1. No required guardrail failed. Recorded non-required states for
both arms: `visual_capture=fail` (required false; the scoring contract consumes no
visual evidence) and `sandbox_isolation=not_verified` (codex workspace-write).
`publication_eligible=false` for both arms (unverified isolation; no
publication-verified visual runtime).

Both arms lost the same 2 points on `scope.changed-paths`: the harness `.awb/`
stage directory inside the arm worktree counts as an added path against the frozen
fixture inventory. The other 37 checks passed, including all 15 hidden hops.

Cost: subscription billing; provider-billed cost is not attributable and no local
estimate exists (no price catalog).

## LC-3 vs LC-1

LC-3 now has arm-run evidence, but this single pair is at ceiling (98/100 in both
arms, delta 0), like LC-1's 98/98. It does not yet show discrimination, so it
should not replace LC-1 on this evidence; a multi-pair pilot with a separating
margin is still needed.
