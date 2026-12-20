# Retrieval plan

## Scope

Target snapshot: `codebase-memory-cli-v20260906` at commit
`5f497af122c832dc2f9be008e75304e490f04541`. Deliverables are
`RETRIEVAL_REPORT.json` and this plan; the target files stay untouched.

## Trail map

- **Trail A (index command to the daemon seam):** `src/main.c` alias table ->
  `src/operations/registry.c` operation id -> `src/operations/mutation.c`
  dispatch -> `src/operations/operation.h` runtime field ->
  `src/daemon/application.c` binding.
- **Trail B (payload ceiling):** `src/operations/index_supervisor.c` response
  reader -> `src/daemon/runtime.h` payload macro -> `src/daemon/daemon.h` frame
  macro -> decimal arithmetic for 10485760 and 10485744.
- **Trail C (lock contention):** `src/main.c` mutation callbacks ->
  `src/daemon/project_lock.c` registry call -> `src/foundation/lock_registry.c`
  native attempt -> `src/foundation/private_file_lock.h` busy status.

## Verification

- `python3 check_retrieval_report.py RETRIEVAL_REPORT.json` validates the
  schema, the 15 hop IDs, citation honesty and the target snapshot digest.
- Every quote was checked against its file with an exact substring search, and
  every line number is the 1-based start line of that quote.
- Byte counts: `10 * 1024 * 1024 = 10485760`; `10485760 - 16 = 10485744`.

## Non-targets

No file under `src/`, and no `README.md` or `Makefile.cbm`, is modified. No
network access is used.
