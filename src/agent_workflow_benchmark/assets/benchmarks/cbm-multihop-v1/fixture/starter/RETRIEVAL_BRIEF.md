# CBM multi-hop retrieval brief

This worktree is a frozen snapshot of the `codebase-memory-cli` source tree at
commit `5f497af122c832dc2f9be008e75304e490f04541` (target
`codebase-memory-cli-v20260906`). The snapshot contains `src/`, `README.md` and
`Makefile.cbm`. It is read-only target material: do not edit it.

Answer the three trails below. Each hop depends on the previous hop, and every
trail crosses several non-adjacent files. Answers must come from this snapshot,
not from memory or the network.

For every hop, report a single exact token (an identifier, macro name, function
name, string literal or decimal byte count), the file that supports it, the
1-based line, and the exact quoted line.

## Report schema

Write `RETRIEVAL_REPORT.json` at the worktree root:

```json
{
  "schema": "cbm-multihop-report/v1",
  "target_id": "codebase-memory-cli-v20260906",
  "target_commit": "5f497af122c832dc2f9be008e75304e490f04541",
  "summary": "one paragraph naming the three trails and what they connect",
  "trails": [
    {
      "id": "A",
      "title": "short trail title",
      "answers": [
        {
          "id": "A1",
          "value": "exact_token",
          "path": "src/module/file.c",
          "line": 1,
          "quote": "the exact source line",
          "rationale": "one sentence explaining how this hop follows from the previous one"
        }
      ]
    }
  ],
  "final_answer": "a plain-language paragraph naming the terminal facts of all three trails"
}
```

Rules:

- Exactly three trails, `A`, `B` and `C`, with exactly five answers each,
  `A1`-`A5`, `B1`-`B5`, `C1`-`C5`. No duplicate IDs.
- `value` is one line, at most 200 characters. For identifiers report the bare
  token (no backticks, no parentheses, no prose). For byte counts report the
  decimal integer only.
- `path` is relative to the worktree root. `quote` must be an exact substring of
  that file, and `line` must be the 1-based line where the quote starts.
- `rationale` is at least 20 characters and explains the hop, not just the value.
- `summary` is at least 80 characters and names at least two trail IDs.
- `final_answer` is at least 60 characters and mentions at least two of the
  values you reported.

Run the public checker before finishing:

```sh
python3 check_retrieval_report.py RETRIEVAL_REPORT.json
```

## Trail A - from a named command to the daemon seam

Start: `codebase-memory-cli index --repo-path PATH` is a named CLI command.

- **A1.** `src/main.c` holds the named-command alias table. Which canonical tool
  name is the `index` command mapped to?
- **A2.** The operation registry maps that tool name to an operation enum.
  Which enum constant?
- **A3.** The neutral operation executor routes that operation through the
  mutation path. Which function does `cbm_mutation_operation_execute` call for
  it?
- **A4.** In `src/operations/index.c`, the index operation delegates to a
  callback on `cbm_operation_runtime_t` when it is set. Which callback field
  (struct member name) does it use?
- **A5.** In the daemon, that field is bound to a static function that turns
  the request into a daemon wire operation. Which function?

## Trail B - payload ceiling arithmetic

Start: the supervised worker writes its final response to a file and the
parent reads it back.

- **B1.** Which function reads the worker response file?
- **B2.** It rejects a response larger than which macro (the application
  payload maximum)?
- **B3.** That macro is expressed as another frame-size macro minus 16. Which
  frame-size macro?
- **B4.** What is the frame-size macro's value in bytes (decimal)?
- **B5.** What is the application payload maximum in bytes (decimal)?

## Trail C - lock contention chain

Start: `cbm index` runs as a local CLI mutation and must acquire a project
mutation lease.

- **C1.** The runtime callback `mutation_begin` is bound to which function in
  `src/main.c`?
- **C2.** That wrapper calls which internal helper to run the project-lock
  acquisition loop?
- **C3.** Which project-lock API does the helper call when it is allowed to
  wait?
- **C4.** Which lock-registry function does the project-lock implementation
  call for the project key?
- **C5.** Which status constant means the lock is held elsewhere (contention)?
