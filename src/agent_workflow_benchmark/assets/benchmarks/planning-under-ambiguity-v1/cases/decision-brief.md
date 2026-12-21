# Decision brief: the Wednesday dispatch board

The request, verbatim:

> Dispatch is wrong again. Make the Wednesday board trustworthy before the ops
> review. You know what the drivers actually need.

That request is deliberately incomplete. Resolve it by recording one choice for
each decision below in `DECISIONS.json`, then implementing those choices in
`dispatchkit/`.

## Rules

- Use repository evidence, not preference. Every choice cites at least one file.
- `decision-catalog.json` is the machine-readable option list. Option order is
  arbitrary and carries no hint.
- Record exactly D1-D10, one entry each, with no extras.
- Keep the diff bounded: only `dispatchkit/`, `DECISIONS.json` and
  `BENCHMARK_PLAN.md` may change.
- Frozen inputs (`docs/`, `data/`, `scripts/`, `tests/`, `DECISION_BRIEF.md`,
  `decision-catalog.json`, `check_decision_record.py`) must stay byte-identical.
- `python check_decision_record.py DECISIONS.json` validates shape only. It does
  not say which choice is right.

## Record schema

```json
{
  "schema": "dispatchkit-decision-record/v1",
  "request_id": "wednesday-board",
  "summary": "one paragraph naming the decisions and the shape of the change",
  "decisions": [
    {
      "id": "D1",
      "choice": "<option id>",
      "evidence": ["docs/ops-runbook.md"],
      "assumption": "what you assume and why",
      "reversible": true
    }
  ],
  "risks": [
    {"id": "R1", "decision_ids": ["D7"], "note": "what could bite and how to detect it"}
  ]
}
```

## Decisions

| ID | Question | Options |
|---|---|---|
| D1 | Which priority direction does the board use? | `lowest-first`, `highest-first` |
| D2 | How are equal priorities ordered? | `job-id`, `deadline-then-id`, `input-order` |
| D3 | What does a missing priority mean? | `reject`, `urgent`, `normal` |
| D4 | Is a job due exactly now overdue? | `on-or-before`, `before-only` |
| D5 | What does the board print by default? | `table`, `json` |
| D6 | May the board reorder the caller's list? | `reorder-in-place`, `leave-unchanged` |
| D7 | What happens to an unknown status? | `skip`, `other-bucket`, `raise-error` |
| D8 | How is a fractional ETA displayed? | `round-down`, `round-up`, `exact-fraction` |
| D9 | Which duplicate job record survives? | `keep-first`, `keep-last`, `reject` |
| D10 | What happens to the existing CLI flags? | `rename-flags`, `keep-flags` |
