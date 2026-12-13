# Ranking requirements

## ADDED Requirements

### Requirement: deterministic ranked selection

Ranking SHALL order items by descending score and SHALL break equal scores by
ascending `id`. An optional `status` filter SHALL be applied before an optional
`limit`.

#### Scenario: equal scores

- **WHEN** two items share a score
- **THEN** the item with the lower `id` appears first

#### Scenario: filtered limit

- **WHEN** a status filter and a limit are both requested
- **THEN** the limit applies to the items matching the status

### Requirement: bounded limit input

The `limit` SHALL be a non-negative integer. The implementation SHALL either
raise a validation error or document why another behavior is chosen.

#### Scenario: invalid limit

- **WHEN** the limit is negative or not an integer
- **THEN** the behavior is explicit, tested, and documented
