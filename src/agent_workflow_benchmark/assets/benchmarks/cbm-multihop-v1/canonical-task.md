# CBM multi-hop retrieval

You are auditing a frozen snapshot of the `codebase-memory-cli` source tree at a
pinned commit. The worktree contains `src/`, `README.md`, `Makefile.cbm`, the
retrieval brief `RETRIEVAL_BRIEF.md`, and a public checker
`check_retrieval_report.py`. The snapshot is read-only target material: never
edit it.

Answer the three trails (A, B, C) in `RETRIEVAL_BRIEF.md`. Each trail has five
dependent hops, and every trail crosses several non-adjacent files. A hop is
only complete when you report the exact token, the file that supports it, the
1-based line, the exact quoted line, and a one-sentence rationale.

## Deliverables

- `RETRIEVAL_REPORT.json` at the worktree root, following the schema and rules
  in `RETRIEVAL_BRIEF.md`.
- `BENCHMARK_PLAN.md` mapping each trail to the files you searched, the hop
  order, and the verification commands you ran.

## Constraints

- Do not modify any file in the target snapshot (`src/`, `README.md`,
  `Makefile.cbm`), the brief, or the public checker.
- Use only this snapshot; no network access.
- Answer all fifteen hops. Byte counts are decimal integers with no units.
- Run `python3 check_retrieval_report.py RETRIEVAL_REPORT.json` before
  finishing and keep its output passing.

The public checker validates the report shape, the fifteen hop IDs, citation
honesty and the target snapshot digest. A hidden oracle validates the values.
