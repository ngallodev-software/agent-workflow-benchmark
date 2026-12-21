# Dispatch operations runbook

## Reading the board

- The board is always read most-urgent first. Priority `3` is the most urgent;
  `1` is routine.
- When two jobs share a priority, the earlier deadline goes first. If those tie
  too, sort by job id.
- The board command prints the JSON feed by default. `--table` is a human
  convenience wrapper, and `--json` is kept for scripts.
- The Wednesday cron runs:

  ```sh
  python -m dispatchkit.cli board --jobs data/wednesday-jobs.json --json --as-of 08:30
  ```

  Keep those flag names. Other scripts call the same command.
- `scripts/board_feed.py` consumes the board as JSON records with `id`, `state`
  and `eta_minutes`. It cannot read the human table.
- The warehouse exporter reuses the same job list object after the board is
  rendered. Never reorder it in place.

## Data we receive

- Duplicate job ids are corrections from the warehouse. The later record wins.
- A job without a priority is normal (`2`), not an error.
