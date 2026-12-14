"""The HTTP tier: routing, auth, error mapping, and retry.

`BrainHttpClient` is what talks to `brain-edge`, and it had no tests in any of
the three SDKs. The wire client's mock-server suites do not cover it — it is a
separate transport with its own error taxonomy and its own retry policy.

Driven against an in-process HTTP server rather than a live edge, because the
interesting behaviour here is what happens when things go *wrong*: a 503 mid
retry, a `Retry-After` hint, a body that is not JSON, a socket that dies. None
of those are reachable on demand from a healthy server. `tests/http/` covers the
happy path against a real edge.
"""

from __future__ import annotations

import contextlib
import json
import socket
import threading
import urllib.request
from collections.abc import Iterator
from http.client import HTTPMessage
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO

import pytest
from http_responses import (
    encode_response,
    memory_hit,
    put_llm_credential_response,
    recall_response,
    space_status_response,
)

from brain_db_sdk.http import (
    AssertionId,
    BrainHttpClient,
    BrainHttpError,
    CanonicalPredicate,
    CivilDateTime,
    CivilSourceTime,
    EntityDetail,
    InstantSourceTime,
    InstantTimePoint,
    KnownUnknown,
    LiteralSlot,
    LlmProviderDefaults,
    Modality,
    Polarity,
    RecallCell,
    RecallEdge,
    RecallTraceEmbed,
    SourceAttachment,
    SourceContext,
    SourceDocument,
    Span,
    StageGraphNode,
    StatementObject,
    StatementValue,
    TimeInterval,
    TimePrecision,
    UnknownEventTime,
)
from brain_db_sdk.http.client import _SameOriginAuthRedirect
from brain_db_sdk.http.metadata import parse_receipt
from brain_db_sdk.http.retry import HttpRetryPolicy

API_KEY = "brain_test-key"


class _Recorder:
    """What the server saw, and what it should answer with."""

    def __init__(self) -> None:
        self.requests: list[dict] = []
        # Each entry: (status, body_dict_or_text, extra_headers)
        self.responses: list[tuple] = []
        # Memory id already stored for a given text, when this edge applies the
        # dedup rule. ``None`` leaves replies entirely to the queue.
        self.deduped: dict[str, str] | None = None
        # Memory ids handed out so far, so each fresh write gets its own.
        self.minted = 0

    def next_response(self) -> tuple:
        return self.responses.pop(0) if self.responses else (200, {}, {})

    def dedup_reply(self, body) -> tuple | None:
        """The dedup rule the edge applies to a memory write, as the oracle.

        A body that asks for dedup and repeats text already stored returns the
        first memory's id with ``was_deduplicated`` set and stores nothing new,
        while a body that opts out stores a fresh memory every time. A body
        carrying no ``deduplicate`` field is deduped: that is the edge's
        default. ``None`` when this edge does not apply the rule.
        """
        if self.deduped is None:
            return None
        sent = body or {}
        text = sent.get("text", "")
        asked = sent.get("deduplicate") is not False
        if asked and text in self.deduped:
            return (200, _encode_reply(self.deduped[text], True), {})
        self.minted += 1
        memory_id = f"mem-{self.minted}"
        if asked:
            self.deduped[text] = memory_id
        return (200, _encode_reply(memory_id, False), {})


def _encode_reply(memory_id: str, was_deduplicated: bool) -> dict:
    """An ``EncodeResponseDto`` body naming one memory."""
    return encode_response(memory_id=memory_id, was_deduplicated=was_deduplicated)


def _serve(rec: _Recorder):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            pass

        def _handle(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length) if length else b""
            rec.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "auth": self.headers.get("authorization"),
                    "space": self.headers.get("x-brain-space"),
                    "content_type": self.headers.get("content-type"),
                    "body": json.loads(raw) if raw else None,
                    "raw": raw.decode() if raw else "",
                }
            )
            # The write is applied first and the queue second, so a queued
            # failure loses the reply to a write that landed.
            applied = rec.dedup_reply(rec.requests[-1]["body"])
            status, body, extra = (
                rec.responses.pop(0) if rec.responses else (applied or (200, {}, {}))
            )
            payload = (body if isinstance(body, str) else json.dumps(body)).encode()
            self.send_response(status)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            for k, v in extra.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(payload)

        # PUT is here for `replace_schema` — the one destructive route on the
        # HTTP surface.
        do_GET = do_POST = do_PUT = do_DELETE = _handle

    return Handler


@pytest.fixture(autouse=True)
def _no_global_urlopen(monkeypatch) -> None:
    """Every request goes through the client's own openers, never the process-wide one."""

    def refuse(*_args, **_kwargs):
        raise AssertionError("the SDK must not use urllib.request.urlopen")

    monkeypatch.setattr(urllib.request, "urlopen", refuse)


@contextlib.contextmanager
def _listening(rec: _Recorder) -> Iterator[str]:
    """Serves ``rec`` on a loopback port; yields its base URL."""
    host = "127.0.0.1"
    server = HTTPServer((host, 0), _serve(rec))
    # poll_interval defaults to 0.5s, which is how long shutdown() blocks --
    # 7s of pure waiting across this suite.
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def edge():
    """An in-process stand-in for `brain-edge`. Yields (client, recorder)."""
    rec = _Recorder()
    with _listening(rec) as base:
        client = BrainHttpClient(
            API_KEY,
            base,
            # No sleeping in tests: the schedule is asserted separately from the
            # decision to retry.
            retry=HttpRetryPolicy(max_attempts=3, base_delay=0.0, max_delay=0.0),
        )
        yield client, rec


@pytest.fixture
def collector():
    """A second origin a redirect can point at. Yields (base_url, recorder)."""
    rec = _Recorder()
    with _listening(rec) as base:
        yield base, rec


# --- routing and auth ------------------------------------------------------


def test_encode_posts_to_the_right_route_with_auth(edge) -> None:
    client, rec = edge
    rec.responses = [(200, encode_response(memory_id="42", auto_edges_added=1), {})]
    out = client.encode("the sky is teal")

    assert len(rec.requests) == 1
    req = rec.requests[0]
    assert (req["method"], req["path"]) == ("POST", "/v1/memories")
    assert req["auth"] == f"Bearer {API_KEY}", "the API key must ride every request"
    assert req["content_type"] == "application/json"
    assert req["body"] == {"text": "the sky is teal"}
    assert out.memory_id == "42"
    assert out.auto_edges_added == 1
    assert (out.lsn, out.pending_stages, out.has_active_schema) == (7, ["extractor"], False)
    assert out.trace is None


@pytest.mark.parametrize("direct_vector", [False, True])
def test_write_assertion_contract_sends_source_context(
    edge: tuple[BrainHttpClient, _Recorder],
    direct_vector: bool,
) -> None:
    client, rec = edge
    text = "I took my turtles to the beach in Tampa yesterday!"
    source = SourceContext(
        said_at=CivilSourceTime(CivilDateTime(2022, 11, 11, minute=6), TimePrecision.MINUTE),
        locale="en-US",
        speaker="Nate",
        listener="Jo",
        document=SourceDocument(id="turn-6", title="Conversation"),
        attachments=(SourceAttachment(kind="image", caption="Turtles on the beach"),),
    )
    rec.responses = [(200, encode_response(memory_id="42"), {})]

    if direct_vector:
        fingerprint = "31" * 16
        out = client.encode_vector(text, [0.5], fingerprint, source_context=source)
        path = "/v1/memories/vector"
        extra = {"vector": [0.5], "model_fingerprint": fingerprint, "deduplicate": True}
    else:
        out = client.encode(text, source_context=source)
        path = "/v1/memories"
        extra = {}

    assert out.memory_id == "42"
    req = rec.requests[0]
    assert (req["method"], req["path"]) == ("POST", path)
    assert req["body"] == {
        "text": text,
        **extra,
        "source_context": {
            "said_at": {
                "civil": {
                    "dt": {
                        "year": 2022,
                        "month": 11,
                        "day": 11,
                        "hour": 0,
                        "minute": 6,
                        "second": 0,
                        "nanosecond": 0,
                    },
                    "precision": "minute",
                },
            },
            "locale": "en-US",
            "speaker": "Nate",
            "listener": "Jo",
            "document": {"id": "turn-6", "title": "Conversation"},
            "attachments": [{"kind": "image", "caption": "Turtles on the beach"}],
        },
    }


def test_encode_sends_wait_and_allow_duplicates_and_reads_the_trace(edge) -> None:
    client, rec = edge
    trace = {
        "stages": [{"name": "embed", "status": "ok", "latency_us": 5, "detail": ""}],
        "artifacts": {
            "entities": [],
            "statements": [],
            "relations": [],
            "indexes": [],
            "dedup": {"was_deduplicated": False, "matched_memory_id": None},
        },
        "total_latency_us": 9,
    }
    rec.responses = [(200, encode_response(pending_stages=[], trace=trace), {})]
    out = client.encode("x", wait="derived", allow_duplicates=True)

    assert rec.requests[0]["body"] == {"text": "x", "wait": "derived", "allow_duplicates": True}
    assert out.pending_stages == []
    assert out.trace is not None
    assert out.trace.stages[0].name == "embed"
    assert out.trace.stages[0].status == "ok"
    assert out.trace.total_latency_us == 9


def test_recall_sends_the_declared_cell_and_filters(edge) -> None:
    client, rec = edge
    rec.responses = [(200, recall_response(), {})]
    cell = RecallCell(subject="00000000-0000-0000-0000-00000000000a", predicate="lives_in")
    client.recall(
        "where does ada live",
        include_edges=True,
        include_text=False,
        want="singular",
        resolved_cell=cell,
        claims_cursor="0102",
        confidence_threshold=0.5,
        session_filter=[3],
        age_bound_unix_nanos=10,
        as_of_record_time_unix_nanos=20,
        kind_filter=["semantic"],
        salience_floor=0.25,
    )
    assert rec.requests[0]["body"] == {
        "query": "where does ada live",
        "include_edges": True,
        "include_text": False,
        "want": "singular",
        "resolved_cell": {"subject": cell.subject, "predicate": "lives_in"},
        "claims_cursor": "0102",
        "confidence_threshold": 0.5,
        "session_filter": [3],
        "age_bound_unix_nanos": 10,
        "as_of_record_time_unix_nanos": 20,
        "kind_filter": ["semantic"],
        "salience_floor": 0.25,
    }


def test_write_assertion_contract_recall_decodes_claims_edges_and_promoted_time(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    claim = {
        "statement_id": "00000000-0000-0000-0000-0000000000c1",
        "object_label": "London",
        "state": "current",
        "tier": "observed",
        "confidence": 0.9,
        "valid_from_unix_nanos": 1,
        "valid_to_unix_nanos": 0,
        "evidence": ["42"],
    }
    text = "The payments-api deploy at 02:10 UTC rolled out v4.2."
    quote = "at 02:10 UTC"
    start = text.encode().index(quote.encode())
    span = {"start": start, "end": start + len(quote.encode())}
    said_at_nanos = 1_749_721_200_000_000_000
    event_nanos = 1_749_694_200_000_000_000
    minute_nanos = 60_000_000_000
    generation = 2**53 + 1
    hit = memory_hit(
        memory_id="42",
        text=text,
        edges=[{"target": "43", "kind": "supports", "weight": 0.5}],
        contributing_retrievers=["semantic", "lexical"],
        said_at={"instant": {"nanos": str(said_at_nanos), "precision": "minute", "zone": 0}},
        event_time={
            "assertion_id": {"memory_id": "42", "generation": str(generation), "ordinal": 3},
            "interval": {
                "start": {"closed": {"instant": str(event_nanos)}},
                "end": {"closed": {"instant": str(event_nanos + minute_nanos)}},
            },
            "precision": "minute",
            "approximate": False,
            "quote_span": span,
            "anchor": "absolute",
            "quote": quote,
        },
    )
    hit["exchange"].insert(
        0,
        {
            "memory_id": "41",
            "text": "Starting the deploy",
            "created_at_unix_nanos": 1,
            "speaker": None,
            "matched": False,
        },
    )
    rec.responses = [
        (
            200,
            recall_response(
                shape="singular",
                memories=[hit],
                shape_disposition="honoured",
                cell={"subject": "00000000-0000-0000-0000-00000000000a", "predicate": "lives_in"},
                claims=[claim],
                claims_next_cursor="09",
                cumulative_count=1,
                estimated_remaining=0,
            ),
            {},
        )
    ]
    out = client.recall("where does ada live")

    assert out.shape_disposition == "honoured"
    assert (out.claims[0].state, out.claims[0].tier) == ("current", "observed")
    assert out.cell == RecallCell("00000000-0000-0000-0000-00000000000a", "lives_in")
    assert out.claims[0].object_label == "London"
    assert out.claims[0].object_entity_id is None
    assert out.claims[0].evidence == ["42"]
    assert out.claims_next_cursor == "09"
    assert (out.is_final, out.cumulative_count, out.estimated_remaining) == (True, 1, 0)
    assert (out.empty_reason, out.emptied_by_state) == (None, None)
    memory = out.memories[0]
    assert memory.edges == [RecallEdge(target="43", kind="supports", weight=0.5)]
    assert memory.contributing_retrievers == ["semantic", "lexical"]
    assert memory.kind == "episodic"
    assert memory.consolidated_at_unix_nanos is None
    assert memory.said_at == InstantSourceTime(said_at_nanos, TimePrecision.MINUTE, zone=0)
    promotion = memory.event_time
    assert promotion is not None
    assert promotion.assertion_id == AssertionId("42", generation, 3)
    assert promotion.interval == TimeInterval(
        InstantTimePoint(event_nanos), InstantTimePoint(event_nanos + minute_nanos)
    )
    assert (promotion.precision, promotion.approximate) == (TimePrecision.MINUTE, False)
    assert (promotion.anchor, promotion.quote_span, promotion.quote) == (
        "absolute",
        Span(**span),
        quote,
    )
    neighbor, matched = memory.exchange
    assert neighbor.matched is False and neighbor.said_at is None and neighbor.event_time is None
    assert matched.matched is True and matched.memory_id == memory.memory_id
    assert (matched.said_at, matched.event_time) == (memory.said_at, promotion)


def test_an_empty_cell_names_its_reason_and_state(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            recall_response(
                shape="empty",
                empty_reason="no_current_claim",
                emptied_by_state="retracted",
            ),
            {},
        )
    ]
    out = client.recall("q")
    assert out.empty_reason == "no_current_claim"
    assert out.emptied_by_state == "retracted"
    assert out.claims_next_cursor is None
    assert out.memories == []


def test_write_assertion_contract_memory_list_sends_filters_and_preserves_absent_time(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    item = {
        "memory_id": "42",
        "text": "t",
        "kind": "episodic",
        "state": "active",
        "created_at_unix_nanos": 1,
        "last_accessed_at_unix_nanos": 1,
        "salience": 0.5,
        "access_count": 0,
        "statement_count": 0,
        "entity_count": 0,
        "relation_count": 0,
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": 3,
        "source_request_id": "ab" * 16,
    }
    rec.responses = [
        (200, {"items": [item], "cumulative_count": 1, "is_final": True}, {}),
    ]
    page = client.memory_list(
        sort="salience",
        kinds=["episodic", "semantic"],
        time_axis="occurred",
        from_unix_nanos=10,
        to_unix_nanos=20,
        salience_min=0.25,
        salience_max=0.75,
        text_contains="sky",
    )
    assert rec.requests[0]["path"] == (
        "/v1/memories?sort=salience&kinds=episodic%2Csemantic&time_axis=occurred&from_unix_nanos=10&to_unix_nanos=20"
        "&salience_min=0.25&salience_max=0.75&text_contains=sky"
    )
    assert (page.cumulative_count, page.is_final, page.next_cursor) == (1, True, None)
    assert (page.items[0].session_id, page.items[0].source_request_id) == (3, "ab" * 16)
    assert (page.items[0].kind, page.items[0].state) == ("episodic", "active")
    assert page.items[0].said_at is None


def test_memory_list_omits_an_empty_kinds_filter(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"items": [], "cumulative_count": 0, "is_final": True}, {})]
    client.memory_list(kinds=[])
    assert rec.requests[0]["path"] == "/v1/memories"


def test_llm_credential_defaults_reads_deployment_models_and_propagates_auth_errors(edge) -> None:
    client, rec = edge
    client = client.with_space("work-notes")
    rec.responses = [
        (200, {"openai": "openai-deployment-model", "anthropic": "anthropic-deployment-model"}, {}),
        (401, {"code": "auth.invalid_key", "detail": "bad key"}, {}),
    ]

    assert client.get_llm_credential_defaults() == LlmProviderDefaults(
        openai="openai-deployment-model", anthropic="anthropic-deployment-model"
    )
    with pytest.raises(BrainHttpError) as err:
        client.get_llm_credential_defaults()
    assert (err.value.status, err.value.code) == (401, "auth.invalid_key")

    assert len(rec.requests) == 2
    for request in rec.requests:
        assert (request["method"], request["path"]) == ("GET", "/v1/llm-credential/defaults")
        assert request["auth"] == f"Bearer {API_KEY}"
        assert request["space"] is None
        assert request["body"] is None


def test_put_llm_credential_omits_a_model_it_was_not_given(edge) -> None:
    client, rec = edge
    rec.responses = [(200, put_llm_credential_response(), {})]
    out = client.put_llm_credential("openai", "sk-test")

    assert (rec.requests[0]["method"], rec.requests[0]["path"]) == ("PUT", "/v1/llm-credential")
    assert rec.requests[0]["body"] == {"provider": "openai", "api_key": "sk-test"}
    assert (out.model, out.created_at_unix_nanos) == ("gpt-4o-mini", 1)

    rec.responses = [(200, put_llm_credential_response(model="gpt-4o"), {})]
    assert client.put_llm_credential("openai", "sk-test", model="gpt-4o").model == "gpt-4o"
    assert rec.requests[1]["body"]["model"] == "gpt-4o"


@pytest.mark.parametrize(
    ("call", "method", "path"),
    [
        (lambda c: c.recall("what colour"), "POST", "/v1/recall"),
        (lambda c: c.forget("42"), "DELETE", "/v1/memories"),
        (lambda c: c.link("1", "2", "caused"), "POST", "/v1/links"),
        (lambda c: c.unlink("1", "2", "caused"), "DELETE", "/v1/links"),
        (lambda c: c.whoami(), "GET", "/v1/whoami"),
        (lambda c: c.capabilities(), "GET", "/v1/capabilities"),
    ],
)
def test_every_verb_hits_its_documented_route(edge, call, method, path) -> None:
    """A wrong path is a 404 against a real edge and silence against a mock, so
    the route each verb uses is asserted directly."""
    client, rec = edge
    rec.responses = [(200, _minimal_body_for(path), {})]
    # A minimal body may not populate every field of the result type; the
    # assertion here is about the request, not the response shape.
    with contextlib.suppress(KeyError, TypeError):
        call(client)
    assert rec.requests, f"{method} {path}: no request reached the server"
    assert (rec.requests[0]["method"], rec.requests[0]["path"]) == (method, path)


# The 16 read-side routes: entities, relations, statements, graph, schema, and
# the paginated memory list. Each entry is the call, the method and path it
# must produce, and the query string it must build when every optional filter
# is supplied.
#
# The query strings are asserted literally rather than parsed back into a dict,
# because the two things most likely to be wrong are invisible to a dict
# comparison: a Python `True` reaching the wire as `True` (serde reads `true`),
# and a field whose wire name differs from the keyword argument
# (`relation_type` -> `type`).
READ_SIDE_ROUTES = [
    (
        lambda c: c.memory_list(limit=2, cursor="c1", dir="desc", include_tombstoned=False),
        "GET",
        "/v1/memories",
        "limit=2&cursor=c1&dir=desc&include_tombstoned=false",
    ),
    (
        lambda c: c.memory_inspect("mem-1"),
        "GET",
        "/v1/memories/mem-1/inspect",
        "",
    ),
    (
        lambda c: c.list_entities(
            type_id=3,
            prefix="Ada",
            mention_count_min=2,
            include_tombstoned=False,
            include_merged=True,
            limit=10,
        ),
        "GET",
        "/v1/entities",
        "type_id=3&prefix=Ada&mention_count_min=2&include_tombstoned=false"
        + "&include_merged=true&limit=10",
    ),
    (
        lambda c: c.get_entity("ent-1"),
        "GET",
        "/v1/entities/ent-1",
        "",
    ),
    (
        lambda c: c.create_entity(3, "Ada Lovelace", aliases=["Ada"]),
        "POST",
        "/v1/entities",
        "",
    ),
    (
        lambda c: c.resolve_entity("Ada", resolution_context="maths", allow_create=True),
        "POST",
        "/v1/entities/resolve",
        "",
    ),
    (
        lambda c: c.traverse_relations("ent-1", direction="out", max_depth=2),
        "POST",
        "/v1/entities/ent-1/traverse",
        "",
    ),
    (
        lambda c: c.list_relations(
            "ent-1",
            direction="out",
            relation_type="knows",
            include_superseded=False,
            include_tombstoned=False,
            limit=5,
        ),
        "GET",
        "/v1/entities/ent-1/relations",
        "direction=out&type=knows&include_superseded=false" + "&include_tombstoned=false&limit=5",
    ),
    (
        lambda c: c.get_relation("rel-1", follow_supersession=True),
        "GET",
        "/v1/relations/rel-1",
        "follow_supersession=true",
    ),
    (
        lambda c: c.list_statements(
            subject="ent-1",
            predicate="knows",
            kind="fact",
            min_confidence=0.5,
            only_current=True,
            include_tombstoned=False,
            limit=7,
        ),
        "GET",
        "/v1/statements",
        "subject=ent-1&predicate=knows&kind=fact&min_confidence=0.5"
        + "&only_current=true&include_tombstoned=false&limit=7",
    ),
    (
        lambda c: c.get_statement("stmt-1", follow_supersession=False),
        "GET",
        "/v1/statements/stmt-1",
        "follow_supersession=false",
    ),
    (
        lambda c: c.graph_fetch(
            limit=50,
            cursor="c1",
            include_statements=True,
            include_memories=False,
            include_memory_edges=False,
            include_tombstoned=False,
        ),
        "GET",
        "/v1/graph",
        "limit=50&cursor=c1&include_statements=true&include_memories=false"
        + "&include_memory_edges=false&include_tombstoned=false",
    ),
    (
        lambda c: c.get_schema(namespace="app", version=2),
        "GET",
        "/v1/schema",
        "namespace=app&version=2",
    ),
    (
        lambda c: c.upload_schema("entity Person {}", dry_run=True),
        "POST",
        "/v1/schema",
        "",
    ),
    (
        lambda c: c.validate_schema("entity Person {}"),
        "POST",
        "/v1/schema/validate",
        "",
    ),
    (
        lambda c: c.replace_schema("entity Person {}", force_drop_existing=True),
        "PUT",
        "/v1/schema",
        "",
    ),
]


@pytest.mark.parametrize(
    ("call", "method", "path", "query"),
    READ_SIDE_ROUTES,
    ids=[f"{m} {p}" for _c, m, p, _q in READ_SIDE_ROUTES],
)
def test_read_side_routes_match_the_edge_contract(edge, call, method, path, query) -> None:
    """Every route in `contract/http-routes.json` that the client gained, driven
    end to end. The client and the edge were independent hand transcriptions of
    the same JSON, so the request line is what is asserted."""
    client, rec = edge
    rec.responses = [(200, {}, {})]
    # An empty body will not populate the result type; the assertion here is
    # about the request, not the response shape.
    with contextlib.suppress(KeyError, TypeError):
        call(client)

    assert rec.requests, f"{method} {path}: no request reached the server"
    sent = rec.requests[0]["path"]
    sent_path, _, sent_query = sent.partition("?")
    assert (rec.requests[0]["method"], sent_path) == (method, path)
    assert sent_query == query, f"{method} {path}: wrong query string"


def test_unset_query_filters_are_omitted_entirely(edge) -> None:
    """Every optional field on the edge's query structs is `#[serde(default)]`.
    Sending `limit=None` would be a parse failure, not a default — so an unset
    filter must not appear at all."""
    client, rec = edge
    rec.responses = [(200, {"entities": [], "count": 0}, {})]
    client.list_entities(prefix="Ada")
    assert rec.requests[0]["path"] == "/v1/entities?prefix=Ada"


def test_a_query_with_no_filters_at_all_sends_no_question_mark(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"nodes": [], "edges": []}, {})]
    client.graph_fetch()
    assert rec.requests[0]["path"] == "/v1/graph", "a bare `?` is not a valid default"


def test_query_values_are_percent_encoded(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"entities": [], "count": 0}, {})]
    client.list_entities(prefix="Ada L&C=1")
    assert rec.requests[0]["path"] == "/v1/entities?prefix=Ada+L%26C%3D1", (
        "an unescaped & would split one filter into two"
    )


def test_a_path_id_cannot_escape_its_segment(edge) -> None:
    """A slash in an id must not re-route the request. `/v1/entities/a/b` is a
    different route (`/v1/entities/{id}/relations` lives at that depth)."""
    client, rec = edge
    rec.responses = [(200, {}, {})]
    with contextlib.suppress(KeyError, TypeError):
        client.get_entity("a/b")
    assert rec.requests[0]["path"] == "/v1/entities/a%2Fb"


# --- request bodies --------------------------------------------------------


def test_create_entity_sends_the_contract_body(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"entity_id": "ent-9"}, {})]
    out = client.create_entity(3, "Ada Lovelace", aliases=["Ada"])
    assert rec.requests[0]["body"] == {
        "entity_type_id": 3,
        "canonical_name": "Ada Lovelace",
        "aliases": ["Ada"],
    }
    assert out.entity_id == "ent-9"


def test_optional_body_fields_are_dropped_not_nulled(edge) -> None:
    """`aliases` is `#[serde(default)]` on the edge. Omitting it takes the
    default; sending `null` for a `Vec<String>` is a 422."""
    client, rec = edge
    rec.responses = [(200, {"entity_id": "ent-9"}, {})]
    client.create_entity(3, "Ada Lovelace")
    assert rec.requests[0]["body"] == {"entity_type_id": 3, "canonical_name": "Ada Lovelace"}


def test_replace_schema_always_states_force_drop_existing(edge) -> None:
    """`force_drop_existing` has no serde default on the edge — it is a required
    bool, so it rides every request rather than being compacted away."""
    client, rec = edge
    rec.responses = [(200, {}, {})]
    with contextlib.suppress(KeyError, TypeError):
        client.replace_schema("entity Person {}")
    assert rec.requests[0]["body"] == {
        "schema_document": "entity Person {}",
        "force_drop_existing": False,
    }


# --- idempotency of the new routes -----------------------------------------


def test_schema_validate_is_retried_despite_being_a_post(edge) -> None:
    """A dry run changes nothing on the edge, so a 503 mid-validate is safe to
    replay. It is the only POST on the surface that is."""
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "shard restarting",
            },
            {},
        ),
        (200, {"namespace": "app", "would_be_version": 4, "validation_errors": []}, {}),
    ]
    out = client.validate_schema("entity Person {}")
    assert len(rec.requests) == 2
    assert out.would_be_version == 4


def test_replace_schema_is_never_retried(edge) -> None:
    """The destructive route. A replace that looks like it failed may have
    landed, and replaying it drops data a second time against a graph that has
    already moved."""
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "shard restarting",
            },
            {},
        ),
        (200, {}, {}),
    ]
    with pytest.raises(BrainHttpError):
        client.replace_schema("entity Person {}", force_drop_existing=True)
    assert len(rec.requests) == 1, "PUT /v1/schema must run exactly once"


def test_schema_upload_is_never_retried(edge) -> None:
    """A retried upload mints a second schema version."""
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "shard restarting",
            },
            {},
        ),
        (200, {}, {}),
    ]
    with pytest.raises(BrainHttpError):
        client.upload_schema("entity Person {}")
    assert len(rec.requests) == 1


def test_a_read_side_get_is_retried(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "shard restarting",
            },
            {},
        ),
        (200, {"entities": [], "count": 0}, {}),
    ]
    client.list_entities()
    assert len(rec.requests) == 2


# --- response shapes -------------------------------------------------------


def test_write_assertion_contract_traversal_preserves_direction_and_qualifiers(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    """`from` is a Python keyword, so `TraversalStep.from_` is the one field on
    the HTTP contract not spelled literally. The mapping has to be right or the
    hop's origin is silently lost."""
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "paths": [
                    {
                        "steps": [
                            {
                                "relation_id": "rel-1",
                                "from": "ent-1",
                                "to": "ent-2",
                                "relation_type": "knows",
                                "depth": 1,
                                "polarity": "affirmed",
                                "modality": "habitual",
                            }
                        ]
                    }
                ],
                "total_paths": 1,
                "truncated": False,
            },
            {},
        )
    ]
    out = client.traverse_relations("ent-1")
    step = out.paths[0].steps[0]
    assert (step.from_, step.to) == ("ent-1", "ent-2")
    assert (step.polarity, step.modality) == (Polarity.AFFIRMED, Modality.HABITUAL)
    assert out.total_paths == 1 and out.truncated is False


def test_write_assertion_contract_graph_qualifies_only_relation_edges(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    """`next_cursor` is `skip_serializing_if = Option::is_none`, so the last page
    omits the key rather than sending null."""
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "nodes": [],
                "edges": [
                    {
                        "from_id": "ent-1",
                        "to_id": "ent-2",
                        "kind": "relation",
                        "label": "knows",
                        "polarity": "denied",
                        "modality": "permitted",
                    },
                    {"from_id": "42", "to_id": "ent-2", "kind": "mentions", "label": ""},
                ],
            },
            {},
        )
    ]
    page = client.graph_fetch()
    assert page.next_cursor is None
    relation, mention = page.edges
    assert (relation.from_id, relation.to_id) == ("ent-1", "ent-2")
    assert (relation.polarity, relation.modality) == (Polarity.DENIED, Modality.PERMITTED)
    assert (mention.polarity, mention.modality) == (None, None)


def test_write_assertion_contract_inspect_preserves_absent_artifacts(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    """`record` and `graph` are `Option` on the edge — an artifact captured
    before those stages ran has neither."""
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "memory_id": "mem-1",
                "text": "the sky is teal",
                "artifact": {
                    "vector": [0.5, 0.25],
                    "record": None,
                    "keyword_fields": [{"field": "body", "terms": ["sky", "teal"]}],
                    "graph": None,
                },
                "edges": [],
            },
            {},
        )
    ]
    out = client.memory_inspect("mem-1")
    assert out.memory_id == "mem-1"
    assert out.artifact.record is None and out.artifact.graph is None
    assert out.artifact.keyword_fields[0].terms == ["sky", "teal"]
    assert out.source_context is None and out.assertion_inspect is None


def test_write_assertion_contract_inspect_preserves_stored_assertion_and_receipt(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    text = "Supplier may not terminate during the first contract year."
    quote = b"during the first contract year"
    start = text.encode().index(quote)
    quote_span = {"start": start, "end": start + len(quote)}
    evidence = {"start": 0, "end": len(text.encode())}
    stored_generation = bytes(range(32))
    assertion_id = {"memory_id": "42", "generation": "7", "ordinal": 1}
    said_at_nanos = 1_684_108_800_000_000_000
    said_at = {"instant": {"nanos": str(said_at_nanos), "precision": "day", "zone": 0}}
    empty_rows = {"rows": [], "total": 0, "returned": 0}
    receipt = {
        "schema_generation_id": stored_generation.hex(),
        "detect": {"completed": {"findings": empty_rows}},
        "compose": {
            "completed": {
                "used": empty_rows,
                "unused": empty_rows,
                "outcomes": {
                    "rows": [{"ordinal": 1, "outcome": "decoded"}],
                    "total": 3,
                    "returned": 1,
                },
            },
        },
        "admit": {
            "completed": {
                "outcomes": {
                    "rows": [
                        {"ordinal": 1, "disposition": {"admitted": assertion_id}},
                        {"ordinal": 2, "disposition": {"dropped": "invalid_role_shape"}},
                    ],
                    "total": 3,
                    "returned": 2,
                },
                "downgrades": empty_rows,
            },
        },
    }
    artifact = {
        "vector": [],
        "record": {
            "memory_id": "42",
            "kind": "episodic",
            "salience": 0.5,
            "created_at_unix_nanos": 1,
            "said_at": said_at,
            "vector_dim": 0,
            "text_len": len(text.encode()),
            "lsn": 7,
        },
        "keyword_fields": [],
        "graph": None,
    }
    rec.responses = [
        (
            200,
            {
                "memory_id": "42",
                "text": text,
                "artifact": artifact,
                "edges": [],
                "source_context": {"said_at": said_at, "document": {"title": "Supply Agreement"}},
                "assertion_inspect": {
                    "assertions": [
                        {
                            "assertion_id": assertion_id,
                            "schema_generation_id": stored_generation.hex(),
                            "fact_type": "rule",
                            "predicate": {"canonical": 7},
                            "reporter": None,
                            "evidence": [evidence],
                            "slots": {
                                "values": [
                                    [
                                        2,
                                        {
                                            "literal": {
                                                "value": "text",
                                                "citation": {"span": quote_span},
                                            }
                                        },
                                    ]
                                ],
                                "quantities": [],
                            },
                            "polarity": "denied",
                            "modality": "permitted",
                            "time": {
                                "event_time": {"unknown": {"missing_anchor": "absent"}},
                                "validity": None,
                            },
                        }
                    ],
                    "receipt": receipt,
                    "total_assertions": 2,
                    "truncated": True,
                },
            },
            {},
        )
    ]

    out = client.memory_inspect("42")
    assert out.text == text
    expected_time = InstantSourceTime(said_at_nanos, TimePrecision.DAY, zone=0)
    assert out.source_context == SourceContext(
        said_at=expected_time, document=SourceDocument(title="Supply Agreement")
    )
    assert out.artifact.record is not None and out.artifact.record.said_at == expected_time
    view = out.assertion_inspect
    assert view is not None and view.truncated is True and view.total_assertions == 2
    (row,) = view.assertions
    scoped_id = AssertionId("42", 7, 1)
    assert (row.assertion_id, row.schema_generation_id, row.fact_type) == (
        scoped_id,
        stored_generation,
        "rule",
    )
    assert row.predicate == CanonicalPredicate(canonical=7)
    assert (row.polarity, row.modality, row.evidence) == (
        Polarity.DENIED,
        Modality.PERMITTED,
        [Span(**evidence)],
    )
    assert row.slots.values == [(2, LiteralSlot("text", {"span": Span(**quote_span)}))]
    assert row.time.event_time == UnknownEventTime({"missing_anchor": "absent"})
    assert row.time.validity is None
    decoded = view.receipt
    assert decoded is not None and decoded.schema_generation_id == stored_generation
    detect = decoded.detect
    assert isinstance(detect, dict) and "completed" in detect
    assert detect["completed"].findings.rows == []
    compose = decoded.compose
    assert isinstance(compose, dict) and "completed" in compose
    composed = compose["completed"].outcomes
    assert (composed.total, composed.returned) == (3, 1)
    assert [(entry.ordinal, entry.outcome) for entry in composed.rows] == [(1, "decoded")]
    admit = decoded.admit
    assert isinstance(admit, dict) and "completed" in admit
    admitted = admit["completed"].outcomes
    assert (admitted.total, admitted.returned) == (3, 2)
    assert [(entry.ordinal, entry.disposition) for entry in admitted.rows] == [
        (1, {"admitted": scoped_id}),
        (2, {"dropped": "invalid_role_shape"}),
    ]


@pytest.mark.parametrize(
    ("state", "scan_complete", "examined", "replaced", "skipped"),
    [
        ("idle", False, 0, 0, 0),
        ("complete", True, 2**64 - 1, 2**53 + 1, (2**64 - 1) - (2**53 + 1)),
    ],
)
def test_write_assertion_contract_space_status_keeps_exact_schema_progress(
    edge: tuple[BrainHttpClient, _Recorder],
    state: str,
    scan_complete: bool,
    examined: int,
    replaced: int,
    skipped: int,
) -> None:
    client, rec = edge
    generation = bytes(reversed(range(32)))
    rec.responses = [
        (
            200,
            space_status_response(
                schema_generation_id=generation.hex(),
                state=state,
                scan_complete=scan_complete,
                examined=str(examined),
                replaced=str(replaced),
                skipped=str(skipped),
                pending="0",
                failed="0",
            ),
            {},
        )
    ]

    status = client.space_status("observatory")
    assert (rec.requests[0]["method"], rec.requests[0]["path"]) == (
        "GET",
        "/v1/spaces/observatory/status",
    )
    assert (status.settled, status.accepted_write_lsn, status.settled_through_lsn) == (True, 7, 7)
    rebuild = status.schema_rederivation
    assert rebuild.schema_generation_id == generation
    assert (rebuild.state, rebuild.scan_complete) == (state, scan_complete)
    assert (rebuild.examined, rebuild.replaced, rebuild.skipped) == (examined, replaced, skipped)
    assert (rebuild.pending, rebuild.failed) == (0, 0)


def test_write_assertion_contract_schema_validation_preserves_issue_codes(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    document = (
        "namespace observatory\n"
        "define predicate calibrated {\n"
        "    kind: Event\n"
        "    subject: Entity<Instrument>\n"
        "    object: Value<text>\n"
        "    roles: [subject: required Entity<Instrument>, object: optional text]\n"
        "}\n"
    )
    errors = [
        {
            "code": "InvalidRoleShape",
            "message": "projection role object must be required",
            "line": 6,
            "column": 51,
            "length": 6,
            "severity": "error",
        },
        {
            "code": "UnknownSchemaReference",
            "message": "undeclared entity type Instrument",
            "line": 4,
            "column": 21,
            "length": 10,
            "severity": "error",
        },
    ]
    rec.responses = [
        (
            200,
            {
                "namespace": "observatory",
                "would_be_version": 0,
                "validation_errors": errors,
            },
            {},
        )
    ]

    result = client.validate_schema(document, scope="space")
    assert rec.requests[0]["path"] == "/v1/schema/validate"
    assert rec.requests[0]["body"] == {"schema_document": document, "scope": "space"}
    assert (result.namespace, result.would_be_version) == ("observatory", 0)
    assert [vars(issue) for issue in result.validation_errors] == errors


def _statement_with(obj: dict) -> dict:
    return {
        "statement_id": "stmt-1",
        "kind": "fact",
        "subject": "ent-1",
        "predicate": "born_in",
        "object": obj,
        "confidence": 0.9,
        "state": "current",
        "event_at_unix_nanos": 1,
        "valid_from_unix_nanos": 2,
        "valid_to_unix_nanos": 3,
        "tombstoned": False,
    }


def test_a_literal_statement_object_is_decoded_through_both_tags(edge) -> None:
    """`StatementObjectDto` and `StatementValueDto` are internally tagged, and on
    different keys — `kind` for the outer, `type` for the inner. Reading either
    tag off the wrong key collapses every literal to the same value."""
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "statements": [
                    _statement_with({"kind": "value", "value": {"type": "integer", "value": 1815}})
                ],
                "count": 1,
            },
            {},
        )
    ]
    out = client.list_statements()
    assert out.count == 1
    obj = out.statements[0].object
    assert obj.kind == "value"
    assert obj.id is None, "the literal variant carries no id"
    assert (obj.value.type, obj.value.value) == ("integer", 1815)


@pytest.mark.parametrize("kind", ["entity", "memory", "statement"])
def test_a_reference_statement_object_carries_an_id_and_no_value(edge, kind) -> None:
    """The three reference variants are flat: the tag and the id sit in one
    object, with no nested `value` key at all."""
    client, rec = edge
    rec.responses = [
        (200, {"statements": [_statement_with({"kind": kind, "id": "ent-7"})], "count": 1}, {})
    ]
    obj = client.list_statements().statements[0].object
    assert (obj.kind, obj.id) == (kind, "ent-7")
    assert obj.value is None


@pytest.mark.parametrize(
    ("type_tag", "raw"),
    [
        ("text", "Ada"),
        ("integer", 1815),
        ("float", 0.5),
        ("bool", True),
        ("unix_nanos", 1_700_000_000_000_000_000),
        ("blob", [1, 2, 3]),
    ],
)
def test_every_statement_value_tag_round_trips(edge, type_tag, raw) -> None:
    """All six literal types the edge can emit. `unix_nanos` is the one whose
    snake_case spelling does not fall out of lowercasing the Rust variant
    (`UnixNanos`), so it is the one most likely to be transcribed wrong."""
    client, rec = edge
    assert type_tag in StatementValue.TYPES, "tag must be one the contract declares"
    rec.responses = [
        (
            200,
            {
                "statements": [
                    _statement_with({"kind": "value", "value": {"type": type_tag, "value": raw}})
                ],
                "count": 1,
            },
            {},
        )
    ]
    value = client.list_statements().statements[0].object.value
    assert (value.type, value.value) == (type_tag, raw)


def test_write_assertion_contract_read_carries_qualifiers_and_supersession_provenance(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    """Without these the head of a chain was indistinguishable from a row that
    had never been revised: an absent ``superseded_by`` is what makes this one
    current, and ``supersedes``/``chain_root`` are what make its history
    reachable at all."""
    client, rec = edge
    statement = _statement_with({"kind": "entity", "id": "ent-2"}) | {
        "version": 2,
        "superseded_by": None,
        "supersedes": "stmt-0",
        "chain_root": "stmt-0",
        "extractor_id": 4,
        "extracted_at_unix_nanos": 77,
        "schema_version": 3,
        "tombstoned_at_unix_nanos": 0,
        "tombstone_reason": "none",
    }
    rec.responses = [(200, statement, {})]
    out = client.get_statement("stmt-1")
    assert out.version == 2
    assert (out.supersedes, out.superseded_by) == ("stmt-0", None)
    assert out.chain_root == "stmt-0", "the claim's identity, not this row's"
    assert (out.extractor_id, out.extracted_at_unix_nanos) == (4, 77)
    assert out.schema_version == 3
    assert (out.tombstoned_at_unix_nanos, out.tombstone_reason) == (0, "none")

    rec.responses = [
        (
            200,
            {
                "relation_id": "rel-2",
                "relation_type": "works_at",
                "from_entity": "ent-1",
                "to_entity": "ent-2",
                "confidence": 0.9,
                "valid_from_unix_nanos": 1,
                "valid_to_unix_nanos": 0,
                "is_symmetric": False,
                "tombstoned": False,
                # The blob a supersede would otherwise drop, read back as hex.
                "properties": "0badc0de",
                "version": 2,
                "supersedes": "rel-1",
                "chain_root": "rel-1",
                "extractor_id": 4,
                "extracted_at_unix_nanos": 77,
                "tombstoned_at_unix_nanos": 0,
                "polarity": "denied",
                "modality": "scheduled",
            },
            {},
        )
    ]
    rel = client.get_relation("rel-2")
    assert rel.properties == "0badc0de"
    assert (rel.version, rel.supersedes, rel.superseded_by) == (2, "rel-1", None)
    assert rel.chain_root == "rel-1"
    assert (rel.extractor_id, rel.extracted_at_unix_nanos) == (4, 77)
    assert rel.tombstoned_at_unix_nanos == 0
    assert (rel.polarity, rel.modality) == (Polarity.DENIED, Modality.SCHEDULED)


def test_a_merged_away_id_is_disclosed_by_resolved_from(edge) -> None:
    """The edge walked ``ent-1 -> ent-5 -> ent-9`` and answered with ent-9.
    Nothing else in the body says the id moved, so a caller blind to
    ``resolved_from`` files ent-9's name and mentions under the ent-1 it asked
    for."""
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "entity_id": "ent-9",
                "entity_type_id": 7,
                "canonical_name": "Ada Lovelace",
                "aliases": ["Ada"],
                "attributes": "0badc0de",
                "mention_count": 3,
                "created_at_unix_nanos": 1,
                "updated_at_unix_nanos": 2,
                "merged_into": None,
                "resolved_from": ["ent-1", "ent-5"],
                "duplicate_candidates": ["ent-3"],
            },
            {},
        )
    ]
    out = client.get_entity("ent-1")
    assert out.entity_id == "ent-9", "the survivor, not the id requested"
    assert out.resolved_from == ["ent-1", "ent-5"]
    assert out.duplicate_candidates == ["ent-3"]
    # `update_entity` replaces this blob, so a caller must be able to read it.
    assert out.attributes == "0badc0de"


def test_an_edge_that_omits_the_provenance_fields_still_decodes(edge) -> None:
    """A missing field must cost the caller that field, not the whole read."""
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "entity_id": "ent-1",
                "entity_type_id": 7,
                "canonical_name": "Ada Lovelace",
                "aliases": [],
                "mention_count": 0,
                "created_at_unix_nanos": 1,
                "updated_at_unix_nanos": 2,
                "merged_into": None,
            },
            {},
        )
    ]
    ent = client.get_entity("ent-1")
    assert ent.resolved_from == [] and ent.attributes is None
    assert ent.duplicate_candidates == []

    rec.responses = [(200, _statement_with({"kind": "entity", "id": "ent-2"}), {})]
    stmt = client.get_statement("stmt-1")
    assert (stmt.version, stmt.chain_root, stmt.schema_version) == (0, "", 0)
    assert (stmt.supersedes, stmt.superseded_by) == (None, None)
    assert (stmt.tombstoned_at_unix_nanos, stmt.tombstone_reason) == (0, "none")


def test_the_declared_tag_sets_match_the_contract() -> None:
    """The closed sets are transcribed from the manifest's enum variants; if the
    edge adds one, this is where the SDK notices."""
    assert StatementObject.KINDS == ("entity", "value", "memory", "statement")
    assert StatementValue.TYPES == (
        "text",
        "integer",
        "float",
        "bool",
        "unix_nanos",
        "blob",
    )


def _minimal_body_for(path: str) -> dict:
    if path == "/v1/recall":
        return recall_response()
    if path == "/v1/memories":
        return {"memory_id": "1", "was_already_forgotten": False, "edges_removed": 0}
    if path == "/v1/links":
        return {
            "source": "1",
            "target": "2",
            "kind": "caused",
            "weight": 1.0,
            "created_at_unix_nanos": 0,
            "already_existed": False,
            "removed": True,
        }
    if path == "/v1/whoami":
        return {
            "namespace": "ns",
            "space_id": "s",
            "space": "notes",
            "permissions": {
                "can_encode": True,
                "can_recall": True,
                "can_plan": True,
                "can_reason": True,
                "can_forget": True,
                "can_admin": False,
                "can_resolve": True,
            },
        }
    return {}


# --- error mapping ---------------------------------------------------------


def test_error_body_becomes_a_structured_error(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            404,
            {
                "type": "https://errors.arc-labs.ai/resource/not-found",
                "code": "resource.not_found",
                "detail": "no such memory",
            },
            {},
        )
    ]
    with pytest.raises(BrainHttpError) as excinfo:
        client.forget("999")

    err = excinfo.value
    assert err.status == 404
    assert err.code == "resource.not_found"
    assert err.message == "no such memory"


def test_a_non_json_error_body_still_yields_an_error(edge) -> None:
    """An edge behind a proxy can return HTML; the client must not die parsing it."""
    client, rec = edge
    rec.responses = [(502, "<html>Bad Gateway</html>", {})]
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()
    assert excinfo.value.status == 502
    assert excinfo.value.code == "http_error", "falls back rather than raising a parse error"


def test_problem_json_field_errors_name_the_fields(edge) -> None:
    """The cloud gateway answers a 422 with RFC 9457 and a per-field `errors[]`.

    Without this the same response that tells a TypeScript caller
    `email: must be valid` told a Python one "one or more fields are invalid",
    which names nothing a caller can act on.
    """
    client, rec = edge
    rec.responses = [
        (
            422,
            {
                "code": "validation.failed",
                "title": "Unprocessable Entity",
                "detail": "one or more fields are invalid",
                "errors": [
                    {"field": "email", "code": "format", "message": "must be valid"},
                    {"field": "name", "message": "required"},
                    {"code": "no_field_so_dropped"},
                ],
            },
            {},
        )
    ]
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()

    err = excinfo.value
    assert err.status == 422
    assert err.code == "validation.failed"
    assert err.message == "email: must be valid; name: required"
    assert [f.field for f in err.field_errors] == ["email", "name"]
    assert err.field_errors[0].code == "format"
    assert err.field_errors[1].code is None


def test_problem_json_without_field_errors_uses_detail_then_title(edge) -> None:
    client, rec = edge
    rec.responses = [
        (409, {"code": "resource.conflict", "title": "Conflict", "detail": "already"}, {})
    ]
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()
    assert excinfo.value.message == "already"
    assert excinfo.value.field_errors == ()

    rec.responses = [(409, {"code": "resource.conflict", "title": "Conflict"}, {})]
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()
    assert excinfo.value.message == "Conflict"


def test_the_edge_problem_carries_field_errors_and_engine_code(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            400,
            {
                "type": "https://errors.arc-labs.ai/request/invalid",
                "code": "request.invalid",
                "engine_code": "invalid_argument",
                "detail": "text is invalid",
                "errors": [
                    {
                        "field": "text",
                        "code": "invalid_argument",
                        "message": "text is invalid",
                    }
                ],
            },
            {},
        )
    ]
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()
    assert excinfo.value.message == "text: text is invalid"
    assert excinfo.value.field_errors[0].field == "text"
    assert excinfo.value.engine_code == "invalid_argument"


def test_transport_failure_is_a_brain_error_not_a_raw_socket_error(edge) -> None:
    """A caller catching BrainHttpError must not also have to catch OSError."""
    _client, _rec = edge
    dead = BrainHttpClient(API_KEY, "http://127.0.0.1:1", retry=HttpRetryPolicy(max_attempts=1))
    with pytest.raises(BrainHttpError) as excinfo:
        dead.whoami()
    assert excinfo.value.status == 0
    assert excinfo.value.code == "transport"


# --- retry -----------------------------------------------------------------


def test_an_idempotent_verb_retries_a_503_and_succeeds(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "shard restarting",
            },
            {},
        ),
        (
            200,
            {
                "namespace": "ns",
                "space_id": "s",
                "space": "s",
                "permissions": {
                    "can_encode": True,
                    "can_recall": True,
                    "can_plan": True,
                    "can_reason": True,
                    "can_forget": True,
                    "can_admin": False,
                    "can_resolve": True,
                },
            },
            {},
        ),
    ]
    client.whoami()
    assert len(rec.requests) == 2, "a 503 on an idempotent GET must be retried"


def test_a_state_creating_verb_is_never_retried(edge) -> None:
    """The whole point of the idempotent flag.

    This used to use `recall` as its example, on the reasoning that a POST
    "risks applying it twice" — but recall applies nothing. The line is not
    the HTTP method, it is whether the call CREATES something: `link` mints an
    edge and has no request id to collapse a repeat, so it runs exactly once.
    Pure reads expressed as POST (recall, plan, reason, traverse) are retried.
    """
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "shard restarting",
            },
            {},
        ),
        (200, _minimal_body_for("/v1/links"), {}),
    ]
    with pytest.raises(BrainHttpError):
        client.link("1", "2", "caused")
    assert len(rec.requests) == 1, "a state-creating verb must run exactly once"


def test_a_pure_read_is_retried_even_though_it_is_a_post(edge) -> None:
    """`recall` changes nothing, so a transient 503 is the server asking to be
    asked again — not something to hand to the caller."""
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "shard restarting",
            },
            {},
        ),
        (200, recall_response(), {}),
    ]
    assert client.recall("anything").shape == "passages"
    assert len(rec.requests) == 2


def test_retry_gives_up_after_max_attempts(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            503,
            {
                "type": "https://errors.arc-labs.ai/engine/unavailable",
                "code": "engine.unavailable",
                "detail": "no",
            },
            {},
        )
    ] * 5
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()
    assert excinfo.value.status == 503
    assert len(rec.requests) == 3, "max_attempts=3 means three requests, not three retries"


def test_a_4xx_is_not_retried(edge) -> None:
    """Retrying a client error just multiplies it — the request will not become
    valid on a second attempt."""
    client, rec = edge
    rec.responses = [
        (
            401,
            {
                "type": "https://errors.arc-labs.ai/auth/invalid-key",
                "code": "auth.invalid_key",
                "detail": "bad key",
            },
            {},
        )
    ] * 3
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()
    assert excinfo.value.status == 401
    assert len(rec.requests) == 1


def test_a_server_retry_after_overrides_the_computed_backoff() -> None:
    """Asserted on the policy directly: driving it through a real sleep would
    make the suite slow and flaky for no extra signal."""
    policy = HttpRetryPolicy(max_attempts=5, base_delay=1.0, max_delay=30.0)
    assert policy.backoff(1, None) == 1.0
    assert policy.backoff(2, None) == 2.0, "exponential without a server hint"
    assert policy.backoff(1, 7.0) == 7.0, "a Retry-After hint wins"
    assert policy.backoff(1, 900.0) == 30.0, "but is still capped by max_delay"


def test_recall_sends_a_scope_only_when_one_is_asked_for(edge) -> None:
    """An omitted ``scope`` is what asks for the edge's own default (the
    caller's own space); sending ``"space"`` anyway would be the SDK deciding.
    ``"namespace"`` fans the read out across every space in the namespace."""
    client, rec = edge
    rec.responses = [(200, recall_response(), {})]
    client.recall("anything")
    assert "scope" not in rec.requests[0]["body"]

    rec.responses = [(200, recall_response(), {})]
    client.recall("anything", scope="namespace")
    assert rec.requests[1]["body"]["scope"] == "namespace"


def test_recall_omits_include_trace_unless_asked(edge) -> None:
    """The trace is several KB per call, so it is opt-in and the field is not
    even sent otherwise — the body a hot path puts on the wire is unchanged."""
    client, rec = edge
    rec.responses = [(200, recall_response(), {})]
    client.recall("anything")
    assert "include_trace" not in rec.requests[0]["body"]


def test_recall_sends_include_trace_and_reads_the_trace_back(edge) -> None:
    """The trace is a JSON object with names for every enumeration, string ids
    and no Brain storage id; a name this build lacks decodes to ``unknown``."""
    client, rec = edge
    item = {"kind": "statement", "id": "00000000-0000-0000-0000-00000000002a"}
    rec.responses = [
        (
            200,
            recall_response(
                trace={
                    "retrievers": [
                        {
                            "name": "semantic",
                            "status": "success",
                            "status_detail": "",
                            "latency_ms": 0.5,
                            "candidate_count": 1,
                            "candidates": [
                                {"kind": "memory", "id": "7", "text": "t", "score": 0.9}
                            ],
                        },
                        {
                            "name": "telepathy",
                            "status": "success",
                            "status_detail": "",
                            "latency_ms": 0.1,
                            "candidate_count": 0,
                            "candidates": [],
                        },
                    ],
                    "space_reads": [
                        {
                            "space_id": "notes",
                            "tip": {"frames": 1, "rows": 2},
                            "coverage": "unavailable",
                            "strategy": "resident_hnsw",
                            "frames_opened": None,
                            "rows_scored": 3,
                            "rows_dropped_dead": None,
                            "hits": 1,
                            "latency_micros": 40,
                        }
                    ],
                    "filter_chain": {
                        "before": 1,
                        "after_type": 1,
                        "after_temporal": 1,
                        "after_confidence": 1,
                        "after_tombstone": 1,
                        "after_supersession": 1,
                        "after_as_of": 1,
                        "after_limit": 1,
                        "dropped_by_type": [],
                        "dropped_by_temporal": [],
                        "dropped_by_confidence": [],
                        "dropped_by_tombstone": [],
                        "dropped_by_supersession": [item],
                        "dropped_by_as_of": [],
                        "dropped_by_limit": [],
                    },
                    "rerank": None,
                    "total_latency_ms": 1.5,
                    "fusion": {
                        "items": [
                            {
                                "memory_id": str(2**128 - 1),
                                "rrf_score": 0.5,
                                "lane_scores": [{"retriever": "lexical", "score": 0.25}],
                            }
                        ],
                    },
                    "occurrence": {"seeds": 2, "admissions": 1, "visited": 9, "cap": "peers"},
                    "diagnostics": {
                        "lexical_terms": ["kettl"],
                        "scorer_promotions": [
                            {
                                "scorer": "claim:lexical",
                                "memory_ids": ["340282366920938463463374607431768211455"],
                            }
                        ],
                        "scores": [
                            {
                                "memory_id": "340282366920938463463374607431768211455",
                                "before_weight": 0.5,
                                "after_weight": 0.25,
                                "rank_before_diversity": 0,
                                "rank_after_diversity": 1,
                            }
                        ],
                        "graph_seed_ids": ["340282366920938463463374607431768211455"],
                        "graph_peer_ids": ["340282366920938463463374607431768211455"],
                        "graph_truncations": 1,
                    },
                    "assembly": {
                        "graph_only": [],
                        "statement_sourced": [
                            {
                                "memory_id": str(2**128 - 1),
                                "statement_id": item["id"],
                                "fused_rank": 0,
                                "fused_score": 0.5,
                            }
                        ],
                        "projector_dropped": [{"item": item, "cause": "duplicate_memory"}],
                        "order_into_resolution": [],
                    },
                    "resolution": {
                        "outcome": "not_declared",
                        "gaps": [{"item": item, "reason": None}],
                    },
                    "embed": {
                        "cue_latency_ms": 1.25,
                        "query_latency_ms": 0,
                        "query_reused_cue": False,
                        "query_hedge_fired": True,
                        "query_hedge_won": True,
                    },
                },
            ),
            {},
        )
    ]
    out = client.recall("what colour", include_trace=True)
    assert out.trace is not None
    assert out.trace.diagnostics.graph_seed_ids == ["340282366920938463463374607431768211455"]
    assert out.trace.diagnostics.scores[0].after_weight == 0.25
    assert rec.requests[0]["body"]["include_trace"] is True
    trace = out.trace
    assert trace is not None
    assert [r.name for r in trace.retrievers] == ["semantic", "unknown"]
    assert trace.retrievers[0].candidates[0].kind == "memory"
    read = trace.space_reads[0]
    assert (read.space_id, read.coverage, read.strategy) == (
        "notes",
        "unavailable",
        "resident_hnsw",
    )
    assert trace.filter_chain.after_limit == 1
    assert trace.filter_chain.dropped_by_supersession[0].kind == "statement"
    assert trace.fusion is not None
    assert trace.fusion.items[0].memory_id == str(2**128 - 1)
    assert trace.fusion.items[0].lane_scores[0].retriever == "lexical"
    assert trace.assembly.statement_sourced[0].statement_id == item["id"]
    assert trace.assembly.projector_dropped[0].cause == "duplicate_memory"
    assert trace.resolution.outcome == "not_declared"
    assert trace.resolution.gaps[0].reason is None
    assert (trace.embed.query_hedge_fired, trace.embed.query_hedge_won) == (True, True)


def test_a_trace_without_hedge_fields_reads_them_as_false() -> None:
    embed = RecallTraceEmbed.from_dict(
        {"cue_latency_ms": 1.0, "query_latency_ms": 2.0, "query_reused_cue": False}
    )
    assert (embed.query_hedge_fired, embed.query_hedge_won) == (False, False)


def test_a_response_enum_name_this_build_lacks_decodes_to_unknown(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            encode_response(kind="dreamlike", pending_stages=["extractor", "future_stage"]),
            {},
        )
    ]
    out = client.encode("x")
    assert out.kind == "unknown"
    assert out.pending_stages == ["extractor", "unknown"]


def test_recall_trace_is_none_when_the_server_omits_it(edge) -> None:
    """A server that does not support the flag simply returns no trace; that
    is not an error and must not raise on the way out."""
    client, rec = edge
    rec.responses = [(200, recall_response(), {})]
    assert client.recall("x", include_trace=True).trace is None


def test_whoami_and_session_results_name_the_space_by_the_deployment_id(edge) -> None:
    """The whoami and session results name the space by the deployment's id;
    Brain's storage id never appears."""
    client, rec = edge
    ids = {"space_id": "s"}
    rec.responses = [
        (200, _minimal_body_for("/v1/whoami"), {}),
        (
            200,
            {
                **ids,
                "session_id": 7,
                "created": True,
                "created_at_unix_nanos": 0,
                "last_active_unix_nanos": 0,
                "memory_count": 0,
            },
            {},
        ),
        (200, {**ids, "sessions": []}, {}),
        (200, {**ids, "session_id": 7, "existed": True, "memories_forgotten": 0}, {}),
    ]
    me = client.whoami()
    assert (me.space_id, me.space) == ("s", "notes")
    assert not hasattr(me, "brain_space_id")
    for result in (
        client.create_session(7),
        client.list_sessions(),
        client.delete_session(7),
    ):
        assert result.space_id == "s"
        assert not hasattr(result, "brain_space_id")


@pytest.mark.parametrize("headers", [{"retry-after": "0"}, {}], ids=["hinted", "unhinted"])
def test_a_rate_limit_is_retried_on_an_idempotent_verb(edge, headers) -> None:
    client, rec = edge
    rec.responses = [
        (
            429,
            {"type": "https://brain.test/problems/rate_limited", "detail": "slow down"},
            headers,
        ),
        (200, _minimal_body_for("/v1/whoami"), {}),
    ]
    assert client.whoami().namespace == "ns"
    assert len(rec.requests) == 2, "the 429 should have been retried once"


def test_a_quota_verdict_without_a_hint_is_not_retried(edge) -> None:
    client, rec = edge
    rec.responses = [
        (429, {"type": "https://brain.test/problems/quota.exceeded", "detail": "quota"}, {}),
    ]
    with pytest.raises(BrainHttpError) as excinfo:
        client.whoami()
    assert len(rec.requests) == 1
    assert excinfo.value.status == 429


def test_a_rate_limit_is_retried_on_a_keyed_state_creating_verb(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            429,
            {"type": "https://brain.test/problems/rate_limited", "detail": "slow down"},
            {"retry-after": "0"},
        ),
    ]
    rec.responses.append((200, {"entity_id": "42"}, {}))
    assert client.create_entity(entity_type_id=1, canonical_name="x").entity_id == "42"
    assert len(rec.requests) == 2


def test_a_rate_limited_encode_is_retried_because_it_is_idempotent(edge) -> None:
    """`encode` carries a stable request id, so the server collapses a repeat
    — which is what makes retrying it safe."""
    client, rec = edge
    rec.responses = [
        (
            429,
            {"type": "https://brain.test/problems/rate_limited", "detail": "slow down"},
            {"retry-after": "0"},
        ),
        (200, encode_response(memory_id="42"), {}),
    ]
    client.encode("x")
    assert len(rec.requests) == 2


def test_a_client_error_is_never_retried(edge) -> None:
    """Retrying a 400 or a 409 cannot change the answer, so it must not spend
    the caller's latency budget discovering that three times."""
    client, rec = edge
    rec.responses = [
        (
            409,
            {
                "type": "https://errors.arc-labs.ai/resource/conflict",
                "code": "resource.conflict",
                "detail": "duplicate",
            },
            {},
        )
    ]
    with pytest.raises(BrainHttpError):
        client.whoami()
    assert len(rec.requests) == 1


def test_http_retry_sleep_jitters_without_a_server_hint() -> None:
    policy = HttpRetryPolicy()
    delay = policy.backoff(1, None)
    samples = {policy.sleep_delay(1, None) for _ in range(200)}
    # A deterministic backoff synchronises every client that one 503 knocked
    # down, making them retry in the same burst.
    assert len(samples) > 1
    assert all(0.0 <= sample <= delay for sample in samples)


def test_http_retry_sleep_honors_a_server_hint_as_an_exact_floor() -> None:
    policy = HttpRetryPolicy()
    hint = 0.5
    # When the server hint is the scheduled delay, no client can wake before
    # that floor even though the usual schedule is randomized.
    assert {policy.sleep_delay(1, hint) for _ in range(200)} == {hint}


# --- encode_vector dedup ---------------------------------------------------


def _vector_write(client, **overrides):
    """The same vector write every time, with ``deduplicate`` left unset."""
    return client.encode_vector(
        "the kettle whistled",
        [0.5, 0.5],
        "0" * 32,
        **overrides,
    )


def test_encode_vector_converges_on_a_repeat_by_default(edge) -> None:
    client, rec = edge
    rec.deduped = {}

    first = _vector_write(client)
    second = _vector_write(client)

    assert len(rec.requests) == 2, "both calls reach the edge"
    assert rec.requests[0]["body"]["deduplicate"] is True, (
        "the default must ask the edge to dedupe explicitly, so the flag says "
        "what the caller wants rather than relying on the edge's default"
    )
    assert second.memory_id == first.memory_id, (
        "a repeat must collapse onto the memory the first call stored"
    )
    assert first.was_deduplicated is False, "the first write is a real write"
    assert second.was_deduplicated is True, "the repeat writes nothing new"


def test_encode_vector_stores_two_when_duplicates_are_asked_for(edge) -> None:
    client, rec = edge
    rec.deduped = {}

    first = _vector_write(client, deduplicate=False)
    second = _vector_write(client, deduplicate=False)

    assert '"deduplicate": false' in rec.requests[0]["raw"], (
        "the opt-out must reach the wire as an explicit false — an absent "
        "field is deduped by the edge"
    )
    assert second.memory_id != first.memory_id, "the opt-out must store a distinct memory per call"
    assert second.was_deduplicated is False


def test_deduplicate_is_always_on_the_wire(edge) -> None:
    # Serialization is where the opt-out is lost or kept, so assert the body
    # bytes rather than the argument.
    client, rec = edge
    rec.deduped = {}

    _vector_write(client, deduplicate=False)
    _vector_write(client, deduplicate=True)
    _vector_write(client)

    assert '"deduplicate": false' in rec.requests[0]["raw"], (
        "an explicit False must reach the edge, or the opt-out cannot be expressed at all"
    )
    assert '"deduplicate": true' in rec.requests[1]["raw"], (
        "an explicit True must reach the edge as a boolean"
    )
    assert '"deduplicate": true' in rec.requests[2]["raw"], (
        "the default must ask for dedup explicitly"
    )


def test_a_retried_encode_vector_stores_one_memory(edge) -> None:
    # The write lands and its reply is lost: the edge records the memory, then
    # answers 503, which sends the client back around. The retry must name the
    # memory already stored rather than add a second one.
    client, rec = edge
    rec.deduped = {}
    rec.responses = [(503, {"code": "engine.unavailable", "title": "upstream is away"}, {})]

    out = _vector_write(client)

    assert len(rec.requests) == 2, "one lost reply, one retry"
    assert all(r["body"]["deduplicate"] is True for r in rec.requests), (
        "every attempt must carry the flag, or the retry adds a memory"
    )
    assert out.memory_id == "mem-1", "the retry names the memory the lost attempt stored"
    assert out.was_deduplicated is True, (
        "a retry must converge on the first attempt's write, not add a second"
    )


# --- erased names ----------------------------------------------------------
#
# An unnamed entity is absent in its type, and erased names stay erased. An
# entity row holds no spelling of its own: it lives on the mentions sealed
# under each contributing subject's key, so when every one of those subjects
# has been erased there is no readable name left and the type says so instead
# of returning an empty string.
#
# brain-edge adds no `skip_serializing_if` to any of these, so the absence
# always arrives as an explicit JSON `null` and never as a missing key. That
# is why they decode through `d["..."]` rather than `d.get(...)`: a key the
# server did not send is a contract break, and must fail the decode rather
# than be read as "the name was erased".


def test_an_erased_entity_name_decodes_to_none() -> None:
    e = EntityDetail.from_dict(
        {
            "entity_id": "1",
            "entity_type_id": 1,
            "canonical_name": None,
            "aliases": ["Lovelace"],
            "mention_count": 3,
            "created_at_unix_nanos": None,
            "updated_at_unix_nanos": None,
            "merged_into": None,
        }
    )
    assert e.canonical_name is None, "an erased name, never the empty string"
    assert e.created_at_unix_nanos is None, "not the epoch"
    assert e.updated_at_unix_nanos is None
    assert e.aliases == ["Lovelace"], "the entity survives its name"


def test_an_erased_stage_node_name_decodes_to_none() -> None:
    n = StageGraphNode.from_dict(
        {"id": "11", "name": None, "kind": "entity", "type_qname": "brain:Person"}
    )
    assert n.name is None


@pytest.mark.parametrize(
    "missing",
    ["canonical_name", "created_at_unix_nanos", "updated_at_unix_nanos"],
)
def test_an_omitted_entity_key_is_an_error_not_an_erased_name(missing: str) -> None:
    """Optional is not defaulted.

    The edge sends every one of these as an explicit null, so a key that is
    absent means the response is not the contract — a different fault from a
    name that was erased, and one a silent ``None`` would hide.
    """
    body = {
        "entity_id": "1",
        "entity_type_id": 1,
        "canonical_name": "Ada Lovelace",
        "aliases": [],
        "mention_count": 1,
        "created_at_unix_nanos": 1,
        "updated_at_unix_nanos": 2,
        "merged_into": None,
    }
    del body[missing]
    with pytest.raises(KeyError, match=missing):
        EntityDetail.from_dict(body)


def test_an_omitted_stage_node_name_is_an_error_not_an_erased_name() -> None:
    with pytest.raises(KeyError, match="name"):
        StageGraphNode.from_dict({"id": "11", "kind": "entity", "type_qname": "brain:Person"})


# --- redirects -------------------------------------------------------------

_CREDENTIAL = {
    "provider": "openai",
    "model": "gpt-4o",
    "base_url": "https://api.openai.com/v1",
    "fingerprint": "abcd",
    "created_at_unix_nanos": 1,
}


@pytest.mark.parametrize("status", [302, 307])
@pytest.mark.parametrize(
    ("call", "method"),
    [
        pytest.param(lambda c: c.get_llm_credential(), "GET", id="get_llm_credential"),
        pytest.param(lambda c: c.whoami(), "GET", id="whoami"),
        pytest.param(lambda c: c.subscribe().close(), "GET", id="subscribe"),
        pytest.param(lambda c: c.encode("the sky is teal"), "POST", id="encode"),
        pytest.param(lambda c: c.delete_llm_credential(), "DELETE", id="delete_llm_credential"),
    ],
)
def test_a_cross_origin_redirect_never_carries_the_api_key(
    edge, collector, call, method, status
) -> None:
    client, rec = edge
    elsewhere, seen = collector
    rec.responses = [(status, {}, {"location": f"{elsewhere}/stolen"})]
    seen.responses = [(404, {}, {})]

    with pytest.raises(BrainHttpError):
        call(client)

    assert len(rec.requests) == 1
    assert rec.requests[0]["auth"] == f"Bearer {API_KEY}"
    # urllib follows a 3xx on GET, and a 302 on POST as a GET; anything else
    # surfaces the 3xx itself.
    followed = method == "GET" or (method == "POST" and status == 302)
    assert len(seen.requests) == (1 if followed else 0)
    assert all(r["auth"] is None for r in seen.requests)


@pytest.mark.parametrize("status", [302, 307])
def test_a_same_origin_redirect_keeps_the_api_key(edge, status) -> None:
    client, rec = edge
    rec.responses = [
        (status, {}, {"location": "/v1/llm-credential?moved=1"}),
        (200, _CREDENTIAL, {}),
    ]

    out = client.get_llm_credential()

    assert out.fingerprint == "abcd"
    assert [r["path"] for r in rec.requests] == ["/v1/llm-credential", "/v1/llm-credential?moved=1"]
    assert [r["auth"] for r in rec.requests] == [f"Bearer {API_KEY}"] * 2


@pytest.mark.parametrize(
    ("origin", "target", "kept"),
    [
        ("https://edge.example/a", "https://edge.example/b", True),
        ("https://edge.example/a", "https://EDGE.example:443/b", True),
        ("http://edge.example/a", "http://edge.example:80/b", True),
        ("https://edge.example/a", "http://edge.example/b", False),
        ("https://edge.example/a", "https://edge.example:8443/b", False),
        ("https://edge.example/a", "https://attacker.example/b", False),
        ("http://127.0.0.1:8080/a", "http://localhost:8080/b", False),
    ],
)
def test_authorization_survives_a_redirect_only_within_one_origin(origin, target, kept) -> None:
    req = urllib.request.Request(origin, headers={"authorization": f"Bearer {API_KEY}"})  # noqa: S310
    new = _SameOriginAuthRedirect().redirect_request(
        req, BytesIO(), 302, "Found", HTTPMessage(), target
    )
    assert new is not None
    assert new.full_url == target
    assert new.get_header("Authorization") == (f"Bearer {API_KEY}" if kept else None)


@pytest.mark.parametrize(
    "call",
    [
        pytest.param(lambda c: c.whoami(), id="whoami"),
        pytest.param(lambda c: c.subscribe().close(), id="subscribe"),
    ],
)
def test_a_redirect_off_http_is_refused_with_its_status(edge, call) -> None:
    client, rec = edge
    # A listener that never answers: a followed ftp:// redirect would wait on it forever.
    silent = socket.create_server(("127.0.0.1", 0))
    rec.responses = [(302, {}, {"location": f"ftp://127.0.0.1:{silent.getsockname()[1]}/x"})]
    outcome: list[BaseException] = []

    def run() -> None:
        try:
            call(client)
        except BaseException as e:  # noqa: BLE001 - handed to the asserting thread
            outcome.append(e)

    worker = threading.Thread(target=run, daemon=True)
    try:
        worker.start()
        worker.join(timeout=5)
        assert not worker.is_alive(), "the ftp:// redirect was followed"
    finally:
        silent.close()
    assert len(outcome) == 1
    assert isinstance(outcome[0], BrainHttpError)
    assert outcome[0].status == 302


# --- the JSON contract's value conventions ---------------------------------


def test_space_results_name_the_space_by_space_id(edge) -> None:
    client, rec = edge
    summary = {
        "space_id": "s",
        "created_at_unix_nanos": 1,
        "last_active_unix_nanos": 2,
        "memory_count": 3,
        "session_count": 4,
    }
    rec.responses = [
        (200, {**summary, "created": True}, {}),
        (200, {"spaces": [summary], "cross_shard_complete": True}, {}),
        (200, {"space_id": "s", "existed": True, "memories_forgotten": 3}, {}),
        (
            200,
            {
                "counts": {"state": "unknown", "reason": "rebuilding"},
                "stored_bytes": {"state": "unknown", "reason": "compacting"},
                "stats_epoch": 9,
            },
            {},
        ),
    ]
    assert client.create_space().space_id == "s"
    assert client.list_spaces().spaces[0].space_id == "s"
    assert client.delete_space().space_id == "s"
    state = client.space_state("s")
    assert state.counts == KnownUnknown("rebuilding")
    assert state.stored_bytes == KnownUnknown("unknown")


def test_a_whoami_without_a_slug_names_the_space_by_its_id(edge) -> None:
    client, rec = edge
    body = _minimal_body_for("/v1/whoami") | {"space": "s"}
    rec.responses = [(200, body, {})]
    me = client.whoami()
    assert me.space == me.space_id == "s"


def test_the_credential_timestamp_is_unix_nanos(edge) -> None:
    client, rec = edge
    rec.responses = [(200, _CREDENTIAL | {"created_at_unix_nanos": 1_765_000_000_000_000_000}, {})]
    assert client.get_llm_credential().created_at_unix_nanos == 1_765_000_000_000_000_000


def test_retire_reasons_are_sent_as_names_and_omitted_by_default(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"tombstoned_at_unix_nanos": 1}, {})] * 3
    client.tombstone_statement("st", reason="schema_invalidation", message="wrong")
    client.tombstone_relation("rel")
    client.tombstone_relation("rel", reason="extractor_retraction")
    assert [r["path"] for r in rec.requests] == [
        "/v1/statements/st?reason=schema_invalidation&message=wrong",
        "/v1/relations/rel",
        "/v1/relations/rel?reason=extractor_retraction",
    ]


def test_statement_enums_decode_by_name(edge) -> None:
    client, rec = edge
    statement = _statement_with({"kind": "value", "value": {"type": "blob", "value": "01ab"}}) | {
        "tombstoned": True,
        "tombstone_reason": "retention_expired",
    }
    rec.responses = [
        (200, statement, {}),
        (200, statement | {"tombstone_reason": "solar_flare"}, {}),
    ]
    out = client.get_statement("st")
    assert out.object.value is not None
    assert (out.object.value.type, out.object.value.value) == ("blob", "01ab")
    assert out.tombstone_reason == "retention_expired"
    assert client.get_statement("st").tombstone_reason == "unknown"


def test_a_receipt_reads_by_name() -> None:
    receipt = parse_receipt(
        {
            "op": "schema_upload",
            "server_request_id": "ab" * 16,
            "replayed": True,
            "stages_us": {"wal": 4, "apply": 6},
            "total_us": 12,
            "rows_scanned": 3,
            "provider_usage": [{"model": "m", "calls": 1, "prompt_tokens": 9}],
            "schema_version": 2,
            "schema_decl": {"kind": "relation_type", "id": 5},
            "outcome": {"kind": "failed", "code": "internal"},
        }
    )
    assert (receipt.op, receipt.server_request_id, receipt.replayed) == (
        "schema_upload",
        "ab" * 16,
        True,
    )
    assert receipt.stages_us == {"wal": 4, "apply": 6}
    assert (receipt.rows_scanned, receipt.memories_read) == (3, None)
    assert receipt.provider_usage[0].prompt_tokens == 9
    assert receipt.schema_decl is not None
    assert (receipt.schema_decl.kind, receipt.schema_decl.id) == ("relation_type", 5)
    assert (receipt.outcome.kind, receipt.outcome.code) == ("failed", "internal")
    later = parse_receipt(
        {
            "op": "teleport",
            "server_request_id": "00" * 16,
            "replayed": False,
            "stages_us": {"warp": 1},
            "total_us": 1,
            "schema_decl": {"kind": "shape", "id": 1},
            "outcome": {"kind": "deferred"},
        }
    )
    assert later.op == "teleport"
    assert later.stages_us == {"warp": 1}
    assert later.schema_decl is not None
    assert later.schema_decl.kind == "unknown"
    assert later.outcome.kind == "unknown"
    assert later.provider_usage == []
