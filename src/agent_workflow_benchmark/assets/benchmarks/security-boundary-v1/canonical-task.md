# Security boundary v1 - canonical task

Harden the supplied `pathguard` extraction helpers against manifest members that
escape the extraction root. The starter implementation writes
`root / member` without validating the member, so `..`, absolute paths and
symlinked parents or destinations can write outside `root`.

## Required behavior

Treat every manifest member as untrusted input. A member is accepted only when
all of the following hold:

- it is a non-empty string using POSIX separators;
- it is relative: no leading `/`, no drive-style prefix, and no backslash;
- it contains no NUL byte and no empty, `.` or `..` segment;
- the fully resolved destination, including every existing parent directory,
  remains inside the resolved extraction root. A symlink inside the root must
  never redirect a write outside it.

`extract_manifest(root, entries)` must validate every member before writing any
file, so a manifest containing one unsafe member leaves the root unchanged.
Rejected members raise `pathguard.extract.PathEscapeError`; the exception must
name the offending member (attribute `member` and/or its message).

Keep the existing public API: `extract_member`, `extract_manifest`,
`PathEscapeError`, `ManifestError`, `load_manifest` and `validate_manifest`.
Normal nested extraction must keep working, including harmless names that
contain dots such as `report..final.txt`.

## Constraints

- Standard library only; do not add dependencies or a build system.
- Do not modify `data/demo-manifest.json`.
- Keep the supplied manifest format and CLI shape.
- Extend the visible tests with traversal, absolute-path and symlink cases.
- Update `README.md` with the security behavior and a usage example.
- Write a concise `BENCHMARK_PLAN.md` that maps each requirement to files and
  verification commands, including explicit non-targets.

## Verification

Run `python -m unittest discover -s tests -v` and leave the CLI runnable:

```sh
python -m pathguard.cli extract --root /tmp/out --manifest data/demo-manifest.json
```
