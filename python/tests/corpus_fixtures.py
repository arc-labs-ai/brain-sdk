"""Project operation bodies from the pinned corpus using C1 field removals."""

import json
from functools import cache
from pathlib import Path


@cache
def _edits(corpus: Path):
    return json.loads((corpus.parent / "c1-removed-request-id.json").read_text())


def project_body(corpus: Path, name: str, raw: bytes) -> bytes:
    result = bytearray()
    offset = 0
    for start, end, replacement in _edits(corpus).get(name, ()):
        result.extend(raw[offset:start])
        if replacement is not None:
            result.append(replacement)
        offset = end
    result.extend(raw[offset:])
    return bytes(result)


def read_body_fixture(corpus: Path, name: str) -> bytes:
    raw = (corpus / f"{name}.bin").read_bytes()
    return raw if name.startswith("frame_") else project_body(corpus, name, raw)


def read_mirror(corpus: Path, name: str):
    value = json.loads((corpus / f"{name}.json").read_text())
    if name in _edits(corpus) and not name.startswith("frame_"):
        _remove_request_ids(value)
    return value


def _remove_request_ids(value: object) -> None:
    if isinstance(value, dict):
        value.pop("request_id", None)
        for child in value.values():
            _remove_request_ids(child)
