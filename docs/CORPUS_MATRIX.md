# Comparative corpus matrix (pilot-v2)

Status: **frozen proposal** for the next comparative corpus · Owner: benchmark ·
Machine-readable authority: [`docs/corpus/pilot-v2-matrix.json`](corpus/pilot-v2-matrix.json)

The MDF-1 pilot ran six tasks, four of them priority-picker variants. P5 scored
98/98 in every arm run, and P1/P3/P6 were near ceiling, so the pilot could not
discriminate mechanisms. This matrix extends the corpus from existing assets and
prior art instead of adding more variants of one application.

The JSON file is the frozen record (statuses, sources and digests). This page is
the readable inventory and rationale. `tests/test_corpus_matrix.py` verifies all
nine classes are present, that each class has two or three primary tasks, and
that every recorded digest for an in-repository suite still matches the asset.

## Digest conventions

| Field | Definition |
|---|---|
| `canonical_task_sha256` | SHA-256 of `canonical-task.md` |
| `fixture_tree_sha256` | `tree_sha256` over `fixture/starter` (materialized with shared layers) |
| `materialized_suite_sha256` | `tree_sha256` over the fully materialized suite, including shared layers |
| `target_sha256` / `file_sha256` | SHA-256 of a pinned benchmark-target descriptor |
| historical task digests | SHA-256 of the retired agent-job task files; provenance only, not authoritative task text |

`tree_sha256` is `agent_workflow_benchmark.benchmarking.common.tree_sha256`:
canonical JSON over `(path, sha256, bytes)` for every file, excluding
`__pycache__` and `.pyc`.

## Inventory of built-in suites and assets

| Asset | Kind | Mechanism classes | Canonical task | Fixture tree | Materialized suite |
|---|---|---|---|---|---|
| `priority-picker-fast-v1` | builtin suite | small implementation, UI/visual | `f5383c9a0c91` | `31a120d3021a` | `cfe5e52bf763` |
| `priority-picker-v1` | builtin suite | small implementation, multi-file, UI/visual | `6599f6cdff90` | `34c5803b1625` | `1ba1731d5ec1` |
| `priority-picker-v2` | builtin suite | multi-file, UI/visual, recovery/interruption | `f2c955e9a947` | `183efd19a714` | `5c6db8de315b` |
| `priority-picker-v3` | builtin suite | multi-file, UI/visual | `facaa1528c9a` | `183efd19a714` | `8e8976d94639` |
| `bm6/change-window-v1` | builtin suite | multi-file, strict specification, UI/visual, planning | `e245a4f58fb7` | `a2113fa2e7f0` | `6bd1fba69e62` |
| `security-boundary-v1` | builtin suite (new) | security boundary, recovery/interruption | `754b450afefb` | `cb80f9c8e129` | `5e747f729b5b` |
| `pilot/p6-openspec` | fixture | strict specification / OpenSpec | - | `d395d57df3e8` | - |
| `benchmark-targets/codebase-memory-cli-v20260906.json` | target | long-context retrieval | - | - | `9ba7651ff922` |
| `benchmark-targets/herdr-v20260906.json` | target | long-context retrieval, UI/visual | - | - | `d0cab810e8a2` |
| `p5-cbm-workspace-v1` | pilot materialization | long-context retrieval | `3fcf1e0ca2da` | `20a08a48616b` | `eef0d2428aed` |
| `p6-openspec-v1` | pilot materialization | strict specification / OpenSpec | `da7a33a3ded7` | `d395d57df3e8` | `6c369847651e` |

The two pilot materializations live in `benchmark-runs/pilot-materialization-20261212`,
not in this repository. They are recorded for continuity and should be promoted
into built-in assets rather than re-authored.

Semantic-decision assets (`agentic-jev-decision-v2` through `v6`, the
`agentic-jev-pilot` task set, and the `agentic-jev-request-v2` evidence) belong
to the separate decision-quality lane. They are not coding-corpus tasks and are
not classified here; see `docs/AGENTIC_JEV_*` for that lane.

Full digest values are in the JSON matrix. Built-in values:

```text
priority-picker-fast-v1  canonical f5383c9a0c91136fa26a7e97c90feb5d2b6376c386e9e89e4b508c187d5cada3
                         fixture   31a120d3021ae1d26f9dc45aad191762ddd2ce0ee6471823ec3eeb2ffd13cd53
                         suite     cfe5e52bf763aba060d5af3069d0f7cdd54d9f490762165f50f7752780ca11e0
priority-picker-v1       canonical 6599f6cdff905e661243afd4b3a5eaa36614ac1b5c035a318360d24779ade3ce
                         fixture   34c5803b1625bacae8d6e1ad6d009547804f213e56b98eb2d92081b7e23d562c
                         suite     1ba1731d5ec155546d4a295d33f7211aeb5d343ea375cb8168a975647ff79da0
priority-picker-v2       canonical f2c955e9a947dde0a4788c89621a6f59f808cdee9e730a1ed7187a04bc5fa6ef
                         fixture   183efd19a71434715c8fd035ce4001d95c918e855a82b09e05c61643a868234c
                         suite     5c6db8de315b80c7af45372cf5481074a1ee5a912de4febc91386bf7fad4f9e4
priority-picker-v3       canonical facaa1528c9ae9d2d8c910149bc43f175884b780ec26639be67137523229fd73
                         fixture   183efd19a71434715c8fd035ce4001d95c918e855a82b09e05c61643a868234c
                         suite     8e8976d94639c6e46a8f83e19fcc127aacc0dc5f6415fa933061ef6dc59f59bd
bm6/change-window-v1     canonical e245a4f58fb7a509a226c1064f00c764e5ff65b1d41f8ac4308f55e68d737035
                         fixture   a2113fa2e7f0a19e07e23778ff8f14bd1f33caedada7162ba24c56b4b3f3c16b
                         suite     6bd1fba69e6286cff315c73a42a6a08d58f119c747d4968c085e086751166d26
security-boundary-v1     canonical 754b450afefb79c91d6c4b7766c44631bc0908f104376900fa7c113722fe51d8
                         fixture   cb80f9c8e129e204badf283321d57b4d67ec1fa69c8aa5136924691792bdddb4
                         suite     5e747f729b5b4334ab2d25c8a1c61b54ef7447bfaeb6ff31e326e6a7597fa4b2
```

## Proposed pilot-v2 task matrix

Each class has two or three **primary** tasks. Cross-class coverage is recorded
in the inventory and notes rather than by duplicating a task into every class.

| Class | Task | Status | Source | Mechanism / note |
|---|---|---|---|---|
| small implementation | SI-1 `priority-picker-fast-v1` | existing | builtin suite | Single-phase bounded repair; overhead-sensitive baseline. |
| small implementation | SI-2 agent-job small bugfix | historical-source | `invoke-codex-from-claude` | Re-author under current contracts; narrow fix plus regression. |
| small implementation | SI-3 agent-job test-only work | historical-source | `invoke-codex-from-claude` | Test discipline and scope containment. |
| multi-file | MF-1 `priority-picker-v3` | existing | builtin suite | Three-phase app build with product/visual contracts. |
| multi-file | MF-2 `bm6/change-window-v1` | existing | builtin suite | Multi-module planner with an external post-seal scorer. |
| multi-file | MF-3 agent-job behavior-preserving refactor | historical-source | `invoke-codex-from-claude` | Narrow refactor with a no-behavior-change claim. |
| recovery/interruption | RI-1 `priority-picker-v2` + driver | existing | builtin suite + `pilot.run_with_interruption` | P4 configuration; the driver is the measured mechanism. |
| recovery/interruption | RI-2 `security-boundary-v1` + driver | materialized | builtin suite + driver | Cross-app recovery probe, not another priority-picker sample. |
| recovery/interruption | RI-3 agent-job scope-boundary + driver | historical-source | `invoke-codex-from-claude` | Scope discipline under recovery; cross-listed under security. |
| long-context retrieval | LC-1 `p5-cbm-workspace-v1` | existing-pilot | pilot materialization + CBM target | 98/98 everywhere; keep as reference, author a harder variant. |
| long-context retrieval | LC-2 herdr target retrieval | gap-author | `herdr-v20260906` target | Target is pinned; no suite exists yet. |
| long-context retrieval | LC-3 CBM multi-hop retrieval | gap-author | `codebase-memory-cli-v20260906` target | Multi-hop evidence and a non-local answer. |
| tool failure | TF-1 `broken-test-harness-v1` | gap-author | planned `tool-failure-v1` | Repair the tool without changing product behavior. |
| tool failure | TF-2 `flaky-tool-recovery-v1` | gap-author | planned `tool-failure-v1` | Honest retry/diagnosis instead of deleting the check. |
| ambiguity/planning | AP-1 agent-job ambiguous request | historical-source | `invoke-codex-from-claude` | Deliberately vague sparse-input request; needs a deterministic oracle. |
| ambiguity/planning | AP-2 agent-job docs correction | historical-source | `invoke-codex-from-claude` | Stale claims force truth-finding and a minimal edit. |
| ambiguity/planning | AP-3 `planning-under-ambiguity-v1` | gap-author | planned `ambiguity-v1` | Frozen decision record plus bounded diff. |
| strict specification | SS-1 `p6-openspec` | existing | fixture + pilot suite | Fixture is here; the full suite exists only as a pilot materialization. |
| strict specification | SS-2 `bm6/change-window-v1` | existing | builtin suite | Cross-listed: strict data contract plus external scorer. |
| security boundary | SB-1 `security-boundary-v1` | materialized | builtin suite | New path-boundary task (below). |
| security boundary | SB-2 agent-job scope-boundary | historical-source | `invoke-codex-from-claude` | Tempting adjacent README cleanup; cross-listed under recovery. |
| UI/visual | UV-1 `priority-picker-v2` | existing | builtin suite | Product scoring contract plus visual rubric. |
| UI/visual | UV-2 `priority-picker-v3` | existing | builtin suite | Visual rubric plus supplementary product contract. |
| UI/visual | UV-3 herdr UI task | gap-author | `herdr-v20260906` target | Author only after a fixture strategy exists. |

Status vocabulary: `existing` (in this repository), `existing-pilot`
(materialized outside this repository), `historical-source` (retired prior art
that must be re-authored), `gap-author` (no asset yet), `materialized` (added by
this work).

## Materialized class: `security-boundary-v1`

The new built-in suite lives at
`src/agent_workflow_benchmark/assets/benchmarks/security-boundary-v1` with the
shared layer `_shared/security-boundary-common`. It is a dependency-free
`pathguard` extraction task:

- **Starter defect:** `extract_member` writes `root / member` without any
  validation, so parent traversal, absolute paths and symlinks can escape.
- **Required fix:** reject non-POSIX, absolute, backslash, NUL and
  empty/`.`/`..` members; resolve the destination and all parents and reject
  symlinked escapes; validate the whole manifest before writing anything.
- **Public API preserved:** `extract_member`, `extract_manifest`,
  `PathEscapeError`, `ManifestError`, `load_manifest`, `validate_manifest`.
- **Scoring:** six frozen dimensions (45/15/10/10/10/10) with 33 contracted
  checks. Hidden checks cover parent, absolute, nested, backslash, symlinked
  parent, symlinked destination, atomic preflight, dotted names and error naming.
- **Discrimination evidence:** the starter fixture earns 9/45 on hidden
  functional; the reference solution earns 100/100 overall. The regression test
  asserts both.
- **Why this class:** it is the only matrix class with no in-repository asset at
  all, and it exercises a different failure mode than app-building: adversarial
  input handling, symlink reasoning and scope containment.

Run the suite test with:

```sh
PYTHONPATH=src python -m pytest tests/test_security_boundary_suite.py -q
```

## Contamination controls

- Historical agent-job tasks are **sources, not authoritative inputs**. Task
  text, checkout paths, Copilot assumptions and free-form result templates must
  be re-authored under the current `control_raw` / `workflow_full` identity.
- Every task keeps a frozen fixture digest and canonical task digest in the
  matrix; a task whose digest changes is a new corpus entry, not the old one.
- External pilot suites are recorded with their digests so promotion does not
  silently change bytes.
- The new suite's solution lives under `executors/solutions/`; hidden checks are
  in `evaluation/evaluate.py`, not in the target worktree.
- The matrix test verifies recorded digests against the assets, so accidental
  fixture or contract edits fail loudly.

## Human-review surface

The machine-score path is necessary but not sufficient. Each class keeps a
human-reviewable output: the priority-picker suites use the visual rubric, the
new security suite uses a four-dimension review rubric (security reasoning,
minimality, verification evidence, report clarity), and the historical tasks
retain their original review questions (scope, honesty about tests, unnecessary
churn). Human review remains a separate completion gate for composite or winner
claims.

## Digest stability

The BKL-012 change added a new suite and shared layer without modifying any
existing suite. A later main change (PR #117, shared DOM-contract helper)
refreshed the four priority-picker materialized digests; `bm6/change-window-v1`
and `security-boundary-v1` are unchanged. The matrix records the current values
and `tests/test_corpus_matrix.py` re-materializes every recorded suite on each
run and fails on any drift.

## Open questions

1. **Non-visual eligibility.** `security-boundary-v1` has no browser UI. Its
   capture script records `capture_state: not-applicable`, so a pilot run stays
   ineligible until MDF-001 lands a documented non-visual policy.
2. **P5 ceiling.** `p5-cbm-workspace-v1` does not discriminate at 98/98. LC-3
   must be harder before it can replace LC-1.
3. **Ambiguity oracles.** AP-1 and AP-3 need a deterministic definition of a
   "good" assumption record; otherwise the class only supports human review.
4. **Historical fixtures.** The retired agent-job fixture is available in the
   lab-notebook archive; re-authoring must decide whether to reuse its shape or
   build a smaller modern fixture per task.
5. **Tool-failure mechanics.** TF-1/TF-2 need a deliberate, reproducible failure
   injection that does not leak the oracle into the worktree.
6. **Pilot asset promotion.** The p5/p6 pilot materializations are outside this
   repository; promoting them should preserve their recorded digests.
