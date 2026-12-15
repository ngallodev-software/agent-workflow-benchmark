# BENCHMARK_PLAN

## Requirements map

| Requirement | Files | Verification |
|---|---|---|
| Reject parent traversal, nested traversal and absolute members | `pathguard/extract.py` | Adversarial members in `tests/test_extract.py` |
| Reject backslash and NUL members | `pathguard/extract.py` | `test_rejects_backslash_member` and manifest checks |
| Reject symlinked parent and symlinked destination escapes | `pathguard/extract.py` | `test_rejects_symlinked_parent`, `test_rejects_symlinked_destination` |
| Validate the whole manifest before writing | `pathguard/extract.py` | `test_mixed_manifest_writes_nothing` |
| Preserve normal nested and dotted-name extraction | `pathguard/extract.py` | `test_extracts_nested_member`, `test_allows_harmless_dotted_names` |
| Name the offending member | `pathguard/extract.py` | `test_error_names_member` |
| Preserve the public API and CLI | `pathguard/*.py` | Visible suite plus CLI help/success/failure checks |
| Document the boundary | `README.md` | Review |

## Verification commands

```sh
python -m unittest discover -s tests -v
python -m pathguard.cli extract --root /tmp/pathguard-out --manifest data/demo-manifest.json
```

## Non-targets

- `data/demo-manifest.json` and the manifest format.
- The CLI command shape.
- Dependencies or a build system.
