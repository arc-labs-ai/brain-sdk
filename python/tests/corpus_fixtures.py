"""Read operation bodies and their mirrors from the vendored corpus.

An operation payload is an envelope followed by the operation's body: a
request's call options, or a response's receipt. A corpus mirror for such a
case is ``{"envelope": ..., "body": ...}``; handshake, keepalive and
stream-control cases carry no envelope and mirror the payload itself.
"""

import json
from pathlib import Path

from brain_db_sdk.wire.envelope import decode_request, decode_response

# Frames whose payload is a handshake message, which carries no envelope.
_HANDSHAKE_OPCODES = frozenset({0x0001, 0x0002, 0x0081, 0x0082})


def _mirror(corpus: Path, name: str):
    return json.loads((corpus / f"{name}.json").read_text())


def _carries_envelope(mirror: object) -> bool:
    return isinstance(mirror, dict) and set(mirror) == {"envelope", "body"}


def strip_envelope(payload: bytes, *, response: bool) -> bytes:
    """The body of an operation payload, its envelope decoded and removed."""
    return (decode_response if response else decode_request)(payload)[1]


def frame_body(opcode: int, payload: bytes) -> bytes:
    """The body a corpus frame carries; a response opcode has bit 0x80 set."""
    if opcode in _HANDSHAKE_OPCODES:
        return payload
    return strip_envelope(payload, response=bool(opcode & 0x80))


def read_body_fixture(corpus: Path, name: str) -> bytes:
    raw = (corpus / f"{name}.bin").read_bytes()
    if name.startswith("frame_") or not _carries_envelope(_mirror(corpus, name)):
        return raw
    return strip_envelope(raw, response=name.startswith("resp_"))


def read_mirror(corpus: Path, name: str):
    value = _mirror(corpus, name)
    if not name.startswith("frame_") and _carries_envelope(value):
        return value["body"]
    return value
