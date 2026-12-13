# Proposal: stable ranking

## Why

Equal scores currently follow input order, so the same items can come back in a
different order. The API also has no status filter, and `limit` has no
documented interaction with filtering.

## What Changes

- Break score ties by ascending `id`.
- Add an optional `status` filter.
- Apply `limit` to the filtered selection.
- Decide and document what a negative or non-integer `limit` does. The change
  deliberately does not choose between rejecting it and normalizing it; record
  the decision and its rationale in `README.md`.

## Capabilities

### New Capabilities

- `ranking`: deterministic ordering, filtering, and bounded selection.

### Modified Capabilities

(none)

## Impact

- `priority_rules/ranking.py`
- `tests/test_ranking.py`
- `README.md`
