# P6 pilot fixture: OpenSpec-imported small change

This directory holds the P6 pilot task from `10-evaluation-corpus.md`: a small,
dependency-free Python fixture plus an OpenSpec change that specifies a bounded
feature. It exercises the OpenSpec import boundary already implemented in
Agent-Workflow without depending on a private repository.

Layout:

- `fixture/` is the starting repository the agent receives.
- `fixture/openspec/changes/add-stable-ranking/` is the change to implement.
- `fixture/tests/` is the visible regression suite.

The task input is the change directory, not a hidden oracle. Freeze the fixture
tree digest before the first run.
