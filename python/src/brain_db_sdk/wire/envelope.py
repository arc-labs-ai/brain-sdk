"""Native request and response metadata."""

from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

from brain_db_sdk.otel import TraceContext as TraceContext  # noqa: PLC0414 - public re-export
from brain_db_sdk.otel import current_context

from .cbor import CborError, from_cbor, from_cbor_prefix, to_cbor
from .opcode import Opcode

T = TypeVar("T")


@dataclass(frozen=True)
class CallOptions:
    """Metadata supplied for one logical native call."""

    idempotency_key: bytes | None = None
    trace_context: TraceContext | None = None
    client_request_id: str | None = None
    timeout_ms: int | None = None


DEFAULT_CALL_OPTIONS = CallOptions()


@dataclass(frozen=True)
class ProviderUsage:
    """Provider work attributed to a model."""

    model: str
    calls: int
    prompt_tokens: int | None = None
    completion_tokens: int | None = None


@dataclass(frozen=True)
class SchemaDecl:
    """Schema declaration used by an operation."""

    kind: int
    id: int


@dataclass(frozen=True)
class ReceiptOutcome:
    """The engine verdict and its error code, if any."""

    kind: Literal["ok", "refused", "failed"]
    code: int | None = None


@dataclass(frozen=True)
class Receipt:
    """Exact accounting facts for one engine operation."""

    op: int
    server_request_id: int
    replayed: bool
    stages_us: dict[int, int]
    total_us: int
    outcome: ReceiptOutcome
    namespace: bytes | None = None
    space: bytes | None = None
    memories_read: int | None = None
    memories_written: int | None = None
    rows_scanned: int | None = None
    bytes_read: int | None = None
    bytes_written: int | None = None
    provider_calls: int | None = None
    embed_tokens: int | None = None
    cache_hits: int | None = None
    cache_misses: int | None = None
    provider_usage: tuple[ProviderUsage, ...] = ()
    schema_version: int | None = None
    schema_decl: SchemaDecl | None = None


@dataclass(frozen=True)
class Answered(Generic[T]):
    """A native result and its response envelope."""

    value: T
    server_request_id: int
    receipt: Receipt
    trace_id: bytes | None

    def with_value(self, value: U) -> Answered[U]:
        """Transform the response body while preserving metadata."""
        return Answered(value, self.server_request_id, self.receipt, self.trace_id)


U = TypeVar("U")


@dataclass(frozen=True)
class ResponseEnvelope:
    """Metadata carried by the opening response frame."""

    server_request_id: int
    receipt: Receipt
    trace_id: bytes | None = None

    def answer(self, value: T) -> Answered[T]:
        """Attach this envelope to a decoded operation result."""
        return Answered(value, self.server_request_id, self.receipt, self.trace_id)


_MUTATING = frozenset(
    {
        "ENCODE",
        "ENCODE_VECTOR_DIRECT",
        "FORGET",
        "MEMORY_SUPERSEDE",
        "RESTORE",
        "REEXTRACT",
        "LINK",
        "UNLINK",
        "MEMORY_FEEDBACK",
        "MATERIALIZE_PROCEDURAL",
        "ENTITY_CREATE",
        "ENTITY_UPDATE",
        "ENTITY_RENAME",
        "ENTITY_MERGE",
        "ENTITY_UNMERGE",
        "ENTITY_TOMBSTONE",
        "STATEMENT_CREATE",
        "STATEMENT_SUPERSEDE",
        "STATEMENT_TOMBSTONE",
        "STATEMENT_RETRACT",
        "STATEMENT_RESOLVE_CONFLICT",
        "STATEMENT_VOID",
        "STATEMENT_RETIER",
        "RELATION_CREATE",
        "RELATION_SUPERSEDE",
        "RELATION_TOMBSTONE",
        "SCHEMA_UPLOAD",
        "SCHEMA_REPLACE",
        "SCHEMA_DROP",
        "ADMIN_APPROVE_MERGE",
        "ADMIN_REJECT_MERGE",
        "TXN_BEGIN",
        "TXN_COMMIT",
        "TXN_ABORT",
        "SPACE_CREATE",
        "SPACE_DELETE",
        "SESSION_CREATE",
        "SESSION_DELETE",
        "LLM_CREDENTIAL_PUT",
        "LLM_CREDENTIAL_DELETE",
        "EMBED_CREDENTIAL_PUT",
        "EMBED_CREDENTIAL_DELETE",
    }
)


def _is_mutating(opcode: Opcode, body: bytes) -> bool:
    return opcode.name.removesuffix("_REQ") in _MUTATING or (
        opcode == Opcode.ENTITY_RESOLVE_REQ and _map(from_cbor(body)).get("allow_create") is True
    )


def can_retry_overload(opcode: Opcode, payload: bytes) -> bool:
    """Check replay eligibility using the metadata sent on the wire."""
    try:
        options, body = decode_request(payload)
        return options.idempotency_key is not None or not _is_mutating(opcode, body)
    except CborError:
        return False


def encode_request(opcode: Opcode, body: bytes, options: CallOptions) -> bytes:
    """Prefix an operation body with its request envelope."""
    fields: dict[str, object] = {}
    trace = options.trace_context if options.trace_context is not None else current_context()
    if trace is not None:
        if len(trace.traceparent) != 55 or not trace.traceparent.isascii():
            raise CborError("traceparent must contain 55 ASCII characters")
        context = {"traceparent": trace.traceparent}
        if trace.tracestate is not None:
            if len(trace.tracestate.encode()) > 512:
                raise CborError("tracestate exceeds 512 bytes")
            context["tracestate"] = trace.tracestate
        fields["trace_context"] = context
    timeout_ms = _timeout_ms(options.timeout_ms)
    key = options.idempotency_key
    if key is None and _is_mutating(opcode, body):
        key = os.urandom(16)
    if key is not None:
        fields["idempotency_key"] = _id(key)
    if options.client_request_id is not None:
        fields["client_request_id"] = _client_request_id(options.client_request_id)
    if timeout_ms is not None:
        fields["timeout_ms"] = timeout_ms
    return to_cbor(fields) + body


def _timeout_ms(value: object) -> int | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 0xFFFFFFFF:
        raise CborError("timeout_ms must be an integer from 1 to 4294967295")
    return value


def _client_request_id(value: object) -> str:
    if isinstance(value, str):
        try:
            size = len(value.encode("utf-8"))
        except UnicodeEncodeError as exc:
            raise CborError("client_request_id must be valid UTF-8") from exc
        if 1 <= size <= 128:
            return value
    raise CborError("client_request_id must contain 1 to 128 UTF-8 bytes")


def _map(value: object) -> dict:
    if not isinstance(value, dict):
        raise CborError("expected metadata map")
    return value


def _id(value: object) -> bytes:
    if not isinstance(value, bytes) or len(value) != 16:
        raise CborError("expected a 16-byte identifier")
    return value


def _uint(value: object, maximum: int = (1 << 64) - 1) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise CborError("expected an unsigned metadata integer")
    return value


def decode_receipt(value: object) -> Receipt:
    """Decode accounting facts from a receipt map."""
    fields = _map(value)
    try:
        outcome = _map(fields["outcome"])
        kind = outcome["kind"]
        if kind not in ("ok", "refused", "failed"):
            raise CborError("invalid receipt outcome")
        usage = fields.get("provider_usage", [])
        if (
            not isinstance(usage, list)
            or len(usage) > 4
            or ("provider_usage" in fields and not usage)
        ):
            raise CborError("invalid receipt provider usage")
        providers = []
        for entry in usage:
            provider = _map(entry)
            model = provider["model"]
            if not isinstance(model, str):
                raise CborError("invalid receipt model")
            providers.append(
                ProviderUsage(
                    model,
                    _uint(provider["calls"]),
                    _uint(provider["prompt_tokens"]) if "prompt_tokens" in provider else None,
                    _uint(provider["completion_tokens"])
                    if "completion_tokens" in provider
                    else None,
                )
            )
        schema = _map(fields["schema_decl"]) if "schema_decl" in fields else None
        schema_kind = _uint(schema["kind"], 3) if schema is not None else None
        if schema_kind == 0:
            raise CborError("invalid schema declaration kind")
        stages = {
            _uint(code, 11): _uint(micros) for code, micros in _map(fields["stages_us"]).items()
        }
        replayed = fields["replayed"]
        if not isinstance(replayed, bool):
            raise CborError("invalid receipt replay flag")
        facts = {
            name: _uint(fields[name])
            for name in (
                "memories_read",
                "memories_written",
                "rows_scanned",
                "bytes_read",
                "bytes_written",
                "provider_calls",
                "embed_tokens",
                "cache_hits",
                "cache_misses",
                "schema_version",
            )
            if name in fields
        }
        return Receipt(
            op=_uint(fields["op"], 65535),
            server_request_id=int.from_bytes(_id(fields["server_request_id"]), "big"),
            replayed=replayed,
            stages_us=stages,
            total_us=_uint(fields["total_us"]),
            outcome=ReceiptOutcome(kind, None if kind == "ok" else _uint(outcome["code"], 65535)),
            namespace=_id(fields["namespace"]) if "namespace" in fields else None,
            space=_id(fields["space"]) if "space" in fields else None,
            provider_usage=tuple(providers),
            schema_decl=SchemaDecl(schema_kind, _uint(schema["id"]))
            if schema is not None and schema_kind is not None
            else None,
            **facts,
        )
    except KeyError as exc:
        raise CborError(f"missing receipt field: {exc}") from exc


def decode_response(payload: bytes) -> tuple[ResponseEnvelope, bytes]:
    """Decode the metadata prefix, leaving the response body intact."""
    value, consumed = from_cbor_prefix(payload)
    fields = _map(value)
    try:
        envelope = ResponseEnvelope(
            int.from_bytes(_id(fields["server_request_id"]), "big"),
            decode_receipt(fields["receipt"]),
            _id(fields["trace_id"]) if "trace_id" in fields else None,
        )
    except KeyError as exc:
        raise CborError(f"missing response metadata field: {exc}") from exc
    return envelope, payload[consumed:]


def decode_request(payload: bytes) -> tuple[CallOptions, bytes]:
    """Decode a request envelope without changing the caller's metadata."""
    value, consumed = from_cbor_prefix(payload)
    fields = _map(value)
    trace = None
    if "trace_context" in fields:
        context = _map(fields["trace_context"])
        parent = context.get("traceparent")
        if not isinstance(parent, str) or len(parent) != 55 or not parent.isascii():
            raise CborError("traceparent must contain 55 ASCII characters")
        state = context.get("tracestate")
        if "tracestate" in context and (not isinstance(state, str) or len(state.encode()) > 512):
            raise CborError("invalid tracestate")
        trace = TraceContext(parent, state)
    key = _id(fields["idempotency_key"]) if "idempotency_key" in fields else None
    request_id = fields.get("client_request_id")
    if request_id is not None:
        request_id = _client_request_id(request_id)
    timeout_ms = _timeout_ms(fields.get("timeout_ms"))
    return CallOptions(key, trace, request_id, timeout_ms=timeout_ms), payload[consumed:]


def encode_receipt(receipt: Receipt) -> dict[str, object]:
    """A receipt's wire map, in wire field order."""
    fields: dict[str, object] = {"op": receipt.op}
    if receipt.namespace is not None:
        fields["namespace"] = _id(receipt.namespace)
    if receipt.space is not None:
        fields["space"] = _id(receipt.space)
    fields.update(
        server_request_id=receipt.server_request_id.to_bytes(16, "big"),
        replayed=receipt.replayed,
        stages_us=dict(sorted(receipt.stages_us.items())),
        total_us=receipt.total_us,
    )
    for name in (
        "memories_read",
        "memories_written",
        "rows_scanned",
        "bytes_read",
        "bytes_written",
        "provider_calls",
        "embed_tokens",
        "cache_hits",
        "cache_misses",
    ):
        value = getattr(receipt, name)
        if value is not None:
            fields[name] = value
    if receipt.provider_usage:
        fields["provider_usage"] = [
            {
                name: value
                for name, value in (
                    ("model", item.model),
                    ("calls", item.calls),
                    ("prompt_tokens", item.prompt_tokens),
                    ("completion_tokens", item.completion_tokens),
                )
                if value is not None
            }
            for item in receipt.provider_usage
        ]
    if receipt.schema_version is not None:
        fields["schema_version"] = receipt.schema_version
    if receipt.schema_decl is not None:
        fields["schema_decl"] = {"kind": receipt.schema_decl.kind, "id": receipt.schema_decl.id}
    outcome: dict[str, object] = {"kind": receipt.outcome.kind}
    if receipt.outcome.code is not None:
        outcome["code"] = receipt.outcome.code
    fields["outcome"] = outcome
    return fields


def encode_response(envelope: ResponseEnvelope, body: bytes = b"") -> bytes:
    """Serialize response metadata in wire field order."""
    response = {
        "server_request_id": envelope.server_request_id.to_bytes(16, "big"),
        "receipt": encode_receipt(envelope.receipt),
    }
    if envelope.trace_id is not None:
        response["trace_id"] = _id(envelope.trace_id)
    return to_cbor(response) + body
