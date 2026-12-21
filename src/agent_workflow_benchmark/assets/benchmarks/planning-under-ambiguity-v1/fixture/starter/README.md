# dispatchkit

Small dependency-free helpers for turning warehouse job records into the
Wednesday dispatch board.

## Status

The board is under repair. The request and the decision list live in
`DECISION_BRIEF.md`; the current operating rules live in `docs/ops-runbook.md`.

## Usage

```sh
python -m dispatchkit.cli board --jobs data/wednesday-jobs.json --as-of 08:30
python -m dispatchkit.cli board --jobs data/wednesday-jobs.json --json --as-of 08:30
```

## Ordering (stale - see CHANGELOG)

Jobs are listed in ascending priority order, lowest number first.

## Tests

```sh
python -m unittest discover -s tests -v
python check_decision_record.py DECISIONS.json
```
