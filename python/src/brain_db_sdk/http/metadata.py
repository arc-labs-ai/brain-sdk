"""HTTP representation of Brain request metadata."""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from brain_db_sdk.wire.envelope import Receipt, decode_receipt

STAGES = (
    "queue",
    "admit",
    "route",
    "embed",
    "plan",
    "retrieve",
    "rank",
    "wal",
    "apply",
    "index",
    "execute",
    "respond",
)
REQUEST_ID_HEADER = "brain-server-request-id"


def parse_request_id(value: str | None) -> int | None:
    """Read the Brain request identifier from its HTTP header."""
    return int(value, 16) if value is not None and re.fullmatch(r"[0-9a-f]{32}", value) else None


def parse_receipt(value: object) -> Receipt:
    """Read exact accounting facts from an HTTP receipt object."""
    if not isinstance(value, dict):
        raise TypeError("expected a receipt object")
    fields = dict(value)
    fields["server_request_id"] = bytes.fromhex(fields["server_request_id"])
    for field in ("namespace", "space"):
        if field in fields:
            fields[field] = uuid.UUID(fields[field]).bytes
    fields["stages_us"] = {
        STAGES.index(stage): micros for stage, micros in fields["stages_us"].items()
    }
    return decode_receipt(fields)


@dataclass(kw_only=True)
class HttpMetadata:
    """Brain metadata attached to HTTP operation responses."""

    server_request_id: int | None = None
    receipt: Receipt | None = None


def result_metadata(fields: dict[str, Any]) -> dict[str, Any]:
    """Extract the receipt and transport-provided request id."""
    return {
        "server_request_id": fields.get("server_request_id"),
        "receipt": parse_receipt(fields["receipt"]) if "receipt" in fields else None,
    }
