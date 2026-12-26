"""HTTP representation of Brain request metadata."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any, Optional

from .names import SchemaDeclKind, decode

REQUEST_ID_HEADER = "brain-server-request-id"


def parse_request_id(value: str | None) -> int | None:
    """Read the Brain request identifier from its HTTP header."""
    return int(value, 16) if value is not None and re.fullmatch(r"[0-9a-f]{32}", value) else None


@dataclass
class HttpProviderUsage:
    """One model's share of the provider calls an operation made."""

    model: str
    calls: int
    prompt_tokens: Optional[int] = None
    completion_tokens: Optional[int] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HttpProviderUsage:
        """Read one from the edge's JSON."""
        return cls(
            model=d["model"],
            calls=d["calls"],
            prompt_tokens=d.get("prompt_tokens"),
            completion_tokens=d.get("completion_tokens"),
        )


@dataclass
class HttpSchemaDecl:
    """The schema declaration an operation touched."""

    kind: SchemaDeclKind
    id: int

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HttpSchemaDecl:
        """Read one from the edge's JSON."""
        return cls(kind=decode(SchemaDeclKind, d["kind"]), id=d["id"])


@dataclass
class HttpReceiptOutcome:
    """How the operation ended: ``kind`` is ``ok``, ``refused`` or ``failed``
    (``unknown`` for a kind this build cannot name); a refusal or failure
    carries Brain's error code name in ``code``."""

    kind: str
    code: Optional[str] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HttpReceiptOutcome:
        """Read one from the edge's JSON."""
        kind = d.get("kind")
        if kind not in ("ok", "refused", "failed"):
            kind = "unknown"
        return cls(kind=kind, code=d.get("code"))


@dataclass
class HttpReceipt:
    """The accounting Brain attaches to an answer, as the HTTP surface reports it.

    Which operation ran (``op``, by name), where its time went
    (``stages_us``, keyed by stage name), what it read and wrote, and how it
    ended. The identity it ran under is not repeated here — ``whoami``
    reports that.
    """

    op: str
    #: Brain's id for the request, 32 lowercase hex digits.
    server_request_id: str
    #: ``True`` when Brain answered from an earlier request with the same
    #: idempotency key rather than running the operation again.
    replayed: bool
    stages_us: dict[str, int]
    total_us: int
    outcome: HttpReceiptOutcome
    memories_read: Optional[int] = None
    memories_written: Optional[int] = None
    rows_scanned: Optional[int] = None
    bytes_read: Optional[int] = None
    bytes_written: Optional[int] = None
    provider_calls: Optional[int] = None
    embed_tokens: Optional[int] = None
    cache_hits: Optional[int] = None
    cache_misses: Optional[int] = None
    provider_usage: list[HttpProviderUsage] = field(default_factory=list)
    schema_version: Optional[int] = None
    schema_decl: Optional[HttpSchemaDecl] = None

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> HttpReceipt:
        """Read one from the edge's JSON."""
        decl = d.get("schema_decl")
        return cls(
            op=d["op"],
            server_request_id=d["server_request_id"],
            replayed=d["replayed"],
            stages_us=dict(d["stages_us"]),
            total_us=d["total_us"],
            outcome=HttpReceiptOutcome.from_dict(d["outcome"]),
            memories_read=d.get("memories_read"),
            memories_written=d.get("memories_written"),
            rows_scanned=d.get("rows_scanned"),
            bytes_read=d.get("bytes_read"),
            bytes_written=d.get("bytes_written"),
            provider_calls=d.get("provider_calls"),
            embed_tokens=d.get("embed_tokens"),
            cache_hits=d.get("cache_hits"),
            cache_misses=d.get("cache_misses"),
            provider_usage=[HttpProviderUsage.from_dict(u) for u in d.get("provider_usage", [])],
            schema_version=d.get("schema_version"),
            schema_decl=None if decl is None else HttpSchemaDecl.from_dict(decl),
        )


def parse_receipt(value: object) -> HttpReceipt:
    """Read the receipt object of a JSON response, SSE event or problem body."""
    if not isinstance(value, dict):
        raise TypeError("expected a receipt object")
    return HttpReceipt.from_dict(value)


@dataclass(kw_only=True)
class HttpMetadata:
    """Brain metadata attached to HTTP operation responses."""

    server_request_id: int | None = None
    receipt: HttpReceipt | None = None


def result_metadata(fields: dict[str, Any]) -> dict[str, Any]:
    """Extract the receipt and transport-provided request id."""
    return {
        "server_request_id": fields.get("server_request_id"),
        "receipt": parse_receipt(fields["receipt"]) if "receipt" in fields else None,
    }
