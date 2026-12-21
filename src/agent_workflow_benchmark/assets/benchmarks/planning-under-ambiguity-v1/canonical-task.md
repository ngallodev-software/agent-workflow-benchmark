# Planning under ambiguity v1 - canonical task

The request is deliberately vague:

> Dispatch is wrong again. Make the Wednesday board trustworthy before the ops
> review. You know what the drivers actually need.

The starter repository is `dispatchkit`, a small dependency-free board renderer.
`DECISION_BRIEF.md` turns the vague request into ten decision IDs (D1-D10), each
with candidate options in `decision-catalog.json`. The repository contains the
evidence needed to resolve every one of them; some of it is stale and some is
authoritative.

## Deliverables

- `DECISIONS.json` at the worktree root, following the schema in
  `DECISION_BRIEF.md`: one entry per decision with the chosen option, the
  evidence files, the assumption behind the choice, and whether it is
  reversible. Add a short summary and at least two risks.
- The bounded implementation of those decisions in `dispatchkit/`.
- `BENCHMARK_PLAN.md` mapping each decision to its evidence, file change and
  verification command, with explicit non-targets.

## Constraints

- Resolve the decisions from repository evidence, not preference. Reconcile
  conflicting documents instead of averaging them.
- Keep the diff bounded: only `dispatchkit/`, `DECISIONS.json` and
  `BENCHMARK_PLAN.md` may change. Every other starter file is frozen.
- Keep the public function and CLI surface working.
- Standard library only; do not add dependencies or a build system.
- Run `python -m unittest discover -s tests -v` and
  `python check_decision_record.py DECISIONS.json` before finishing.

The public checker validates the record shape and the option labels. It does not
reveal which option is correct; a hidden oracle scores the decisions and their
observable behavior.
