# pathguard

Small dependency-free helpers for extracting files described by a JSON
manifest into a chosen root directory.

## Usage

```sh
python -m pathguard.cli extract --root /tmp/out --manifest data/demo-manifest.json
```

## Security behavior

Manifest members are untrusted. A member is rejected with `PathEscapeError`
unless it is a relative POSIX path with no empty, `.` or `..` segment, no NUL
byte and no backslash, and unless the fully resolved destination stays inside
the resolved extraction root. Symlinked parents and symlinked destinations are
therefore rejected. `extract_manifest` validates the whole manifest before it
writes anything, so a mixed manifest leaves the root unchanged.

## Tests

```sh
python -m unittest discover -s tests -v
```

## Manifest format

```json
{"files": [{"path": "docs/readme.txt", "content": "hello"}]}
```
