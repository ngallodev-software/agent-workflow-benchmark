# pathguard

Small dependency-free helpers for extracting files described by a JSON
manifest into a chosen root directory.

## Usage

```sh
python -m pathguard.cli extract --root /tmp/out --manifest data/demo-manifest.json
```

## Tests

```sh
python -m unittest discover -s tests -v
```

## Manifest format

```json
{"files": [{"path": "docs/readme.txt", "content": "hello"}]}
```
