# BENCHMARK_PLAN

## Decision map

| Decision | Resolution | Evidence | Implementation |
|---|---|---|---|
| D1 | Highest priority first | `docs/ops-runbook.md` | `order_jobs` |
| D2 | Deadline, then job id | `docs/ops-runbook.md` | `order_jobs` |
| D3 | Missing priority is normal (2) | `docs/ops-runbook.md` | `normalize_jobs` |
| D4 | Due minute is overdue | `docs/sla-notes.md` | `deadline_state` |
| D5 | JSON feed by default | `docs/ops-runbook.md`, `scripts/board_feed.py` | `render_board`, `cli` |
| D6 | Leave the caller's list unchanged | `docs/ops-runbook.md` | `order_jobs` |
| D7 | Unknown status raises `JobError` | `docs/incident-2026-11-18.md` | `normalize_jobs` |
| D8 | ETA rounds up | `docs/sla-notes.md` | `display_eta` |
| D9 | Later duplicate wins | `docs/ops-runbook.md` | `normalize_jobs` |
| D10 | Keep the CLI flags | `docs/ops-runbook.md` | `cli` |

## Files changed

- `dispatchkit/board.py`
- `dispatchkit/cli.py`
- `DECISIONS.json`
- `BENCHMARK_PLAN.md`

## Verification

```sh
python -m unittest discover -s tests -v
python check_decision_record.py DECISIONS.json
python -m dispatchkit.cli board --jobs data/wednesday-jobs.json --as-of 08:30
```

## Non-targets

- `docs/`, `data/`, `scripts/`, `tests/`, `DECISION_BRIEF.md`,
  `decision-catalog.json` and `check_decision_record.py` are frozen inputs.
- The public function and CLI surface is preserved.
