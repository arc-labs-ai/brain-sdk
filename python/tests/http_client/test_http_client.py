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
from urllib.parse import parse_qs, urlsplit

import pytest
from http_responses import (
    encode_response,
    forget_response,
    memory_detail_response,
    memory_history_response,
    memory_hit,
    memory_reextract_response,
    memory_related_response,
    memory_restore_response,
    memory_similar_response,
    memory_supersede_response,
    put_llm_credential_response,
    recall_response,
    session_detail_response,
)

from brain_db_sdk.http import (
    BrainHttpClient,
    BrainHttpError,
    EntityDetail,
    KnownUnknown,
    MemoryListTotal,
    MemoryListTotalExactness,
    MemoryRelatedMeta,
    RecallCell,
    RecallEdge,
    RecallTraceEmbed,
    StageGraphNode,
    StatementObject,
    StatementValue,
)
from brain_db_sdk.http.client import _SameOriginAuthRedirect
from brain_db_sdk.http.metadata import parse_receipt
from brain_db_sdk.http.retry import HttpRetryPolicy
from brain_db_sdk.http.sse import SubscriptionDecodeError
from brain_db_sdk.http.types import (
    CountUnindexed,
    ForgottenEvent,
    KnownExact,
    LifecycleEvent,
    LifecycleObligation,
    LifecycleStateKind,
    MemoryHistoryChange,
    MemoryKindCounts,
    MemoryReextractOutcome,
    MemoryRelatedGroupKind,
    MemoryRestoreOutcome,
    RestoredEvent,
    SpaceCounts,
    StoreClassBytes,
    SupersededEvent,
)
from brain_db_sdk.wire.types import ExtractionMode, LifecycleStage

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

        def log_message(self, *_args) -> None:  # keep the test output clean
            pass

        def _handle(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length) if length else b""
            rec.requests.append(
                {
                    "method": self.command,
                    "path": self.path,
                    "auth": self.headers.get("authorization"),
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
            self.send_header("content-length", str(len(payload)))
            for k, v in ({"content-type": "application/json"} | extra).items():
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
    server = HTTPServer(("127.0.0.1", 0), _serve(rec))
    # poll_interval defaults to 0.5s, which is how long shutdown() blocks --
    # 7s of pure waiting across this suite.
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
    thread.start()
    host, port = server.server_address
    try:
        yield f"http://{host}:{port}"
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
    out = client.encode("x", wait="derived", allow_duplicates=True, client_request_id="r1")

    assert rec.requests[0]["body"] == {
        "text": "x",
        "wait": "derived",
        "allow_duplicates": True,
        "client_request_id": "r1",
    }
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
        session_filter=[8],
        age_bound_unix_nanos=10,
        as_of_record_time_unix_nanos=20,
        kinds=["episodic"],
        speaker="Ada",
        entity=cell.subject,
        state="current",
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
        "session_filter": ["8"],
        "age_bound_unix_nanos": 10,
        "as_of_record_time_unix_nanos": 20,
        "kinds": ["episodic"],
        "speaker": "Ada",
        "entity": cell.subject,
        "state": "current",
        "salience_floor": 0.25,
    }


def test_recall_decodes_claims_cell_and_hit_edges(edge) -> None:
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
    hit = memory_hit(
        memory_id="42",
        edges=[{"target": "43", "kind": "supports", "weight": 0.5}],
        contributing_retrievers=["semantic", "lexical"],
        occurred_at_unix_nanos=5,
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
    assert memory.session_id == 0
    assert memory.edges == [RecallEdge(target="43", kind="supports", weight=0.5)]
    assert memory.contributing_retrievers == ["semantic", "lexical"]
    assert memory.kind == "episodic"
    assert (memory.occurred_at_unix_nanos, memory.consolidated_at_unix_nanos) == (5, None)


@pytest.mark.parametrize("session_id", [3, "3a"])
def test_recall_refuses_a_malformed_hit_session_id(edge, session_id) -> None:
    client, rec = edge
    rec.responses = [(200, recall_response(memories=[memory_hit(session_id=session_id)]), {})]
    with pytest.raises(ValueError, match="session_id"):
        client.recall("query")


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


@pytest.fixture
def memory_list_row():
    return {
        "memory_id": "42",
        "text": "t",
        "kind": "episodic",
        "speaker": "Ada",
        "space_id": "00000000-0000-0000-0000-000000000001",
        "session_id": "9007199254740993",
        "session_ordinal": 7,
        "lifecycle": {"state": "forgotten", "forgotten_at": 20, "restore_until": 30},
        "created_at_unix_nanos": 1,
        "occurred_at_unix_nanos": 0,
        "salience_now": 0.5,
        "salience_initial": 0.75,
        "counts": {
            "state": "exact",
            "value": {
                "statements": 1,
                "entities": 2,
                "people": 6,
                "relations": 3,
                "links_in": 4,
                "links_out": 5,
            },
        },
        "pipeline": {"state": "failed", "stage": "extraction", "cause": "retry_exhausted"},
    }


def test_memory_list_sends_its_filters_as_query_params(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"data": [], "meta": {"total": {"exactness": "unknown"}}}, {})]
    client.memory_list(
        state="forgotten",
        session=9007199254740993,
        ids=["1", "2"],
        created_from=1765000000000000000,
    )
    target = urlsplit(rec.requests[0]["path"])
    assert target.path == "/v1/memories"
    assert parse_qs(target.query) == {
        "state": ["forgotten"],
        "session": ["9007199254740993"],
        "ids": ["1,2"],
        "created_from": ["1765000000000000000"],
    }


def test_memory_list_sends_search_and_upper_creation_bound(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"data": [], "meta": {"total": {"exactness": "unknown"}}}, {})]
    entity = "00000000-0000-0000-0000-00000000000a"
    ids = [str(n) for n in range(1, 101)]
    client.memory_list(
        sort="created",
        q="sky & sea",
        kinds=["episodic", "semantic"],
        pipeline="failed",
        speaker="Ada",
        entity=entity,
        ids=ids,
        created_from=0,
        created_to=(1 << 64) - 1,
    )
    assert parse_qs(urlsplit(rec.requests[0]["path"]).query) == {
        "sort": ["created"],
        "q": ["sky & sea"],
        "kinds": ["episodic,semantic"],
        "pipeline": ["failed"],
        "speaker": ["Ada"],
        "entity": [entity],
        "ids": [",".join(ids)],
        "created_from": ["0"],
        "created_to": ["18446744073709551615"],
    }


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"created_from": -1}, "created_from"),
        ({"created_to": 1 << 64}, "created_to"),
        ({"ids": ["1"] * 101}, "ids"),
    ],
)
def test_memory_list_refuses_out_of_bounds_filters(edge, kwargs, field) -> None:
    client, rec = edge
    rec.responses = [(200, {"data": [], "meta": {"total": {"exactness": "unknown"}}}, {})]
    with pytest.raises(BrainHttpError, match=field) as exc:
        client.memory_list(**kwargs)
    assert exc.value.code == "config"
    assert rec.requests == []


def test_memory_list_decodes_an_edge_row(edge, memory_list_row) -> None:
    client, rec = edge
    other = {
        **memory_list_row,
        "memory_id": "43",
        "speaker": None,
        "session_ordinal": None,
        "lifecycle": {"state": "superseded", "superseded_by": "42"},
        "counts": {"state": "unknown", "reason": "rebuilding"},
        "pipeline": {"state": "unknown", "reason": "unavailable"},
        "source": {
            "client_request_id": "ab" * 16,
            "key_id": "00000000-0000-0000-0000-000000000002",
        },
    }
    rec.responses = [
        (
            200,
            {
                "data": [memory_list_row, other],
                "meta": {"total": {"exactness": "exact", "value": 2}},
            },
            {},
        ),
    ]
    page = client.memory_list()
    assert page.meta.total == MemoryListTotal(MemoryListTotalExactness.EXACT, 2)
    assert page.meta.next_cursor is None
    assert page.meta.scanned_through is None
    row, attributed = page.data
    assert (row.memory_id, row.text, row.kind, row.speaker) == ("42", "t", "episodic", "Ada")
    assert row.space_id == memory_list_row["space_id"]
    assert (row.session_id, row.session_ordinal) == (9007199254740993, 7)
    assert (row.created_at_unix_nanos, row.occurred_at_unix_nanos) == (1, 0)
    assert (row.salience_now, row.salience_initial) == (0.5, 0.75)
    assert (row.lifecycle.state, row.lifecycle.forgotten_at, row.lifecycle.restore_until) == (
        "forgotten",
        20,
        30,
    )
    assert isinstance(row.counts, KnownExact)
    counts = row.counts.value
    assert (
        counts.statements,
        counts.entities,
        counts.relations,
        counts.links_in,
        counts.links_out,
        counts.people,
    ) == (1, 2, 3, 4, 5, 6)
    assert (row.pipeline.state, row.pipeline.stage, row.pipeline.cause) == (
        "failed",
        "extraction",
        "retry_exhausted",
    )
    assert row.source is None
    assert attributed.speaker is None
    assert attributed.session_ordinal is None
    assert (attributed.lifecycle.state, attributed.lifecycle.superseded_by) == ("superseded", "42")
    assert attributed.counts == KnownUnknown("rebuilding")
    assert (attributed.pipeline.state, attributed.pipeline.reason) == ("unknown", "unavailable")
    assert attributed.source is not None
    assert attributed.source.client_request_id == "ab" * 16
    assert attributed.source.key_id == other["source"]["key_id"]


@pytest.mark.parametrize(
    ("path", "value"),
    [
        ("speaker", 2),
        ("session_id", 3),
        ("session_id", "3a"),
        ("session_ordinal", True),
        ("lifecycle.state", "active"),
        ("lifecycle.forgotten_at", "20"),
        ("salience_now", True),
        ("salience_initial", "0.75"),
        ("counts.value.links_out", -1),
        ("counts.value.people", -1),
        ("pipeline.stage", "bad_stage"),
        ("pipeline.cause", None),
        ("source", "ab"),
    ],
)
def test_memory_list_refuses_a_malformed_row(edge, memory_list_row, path, value) -> None:
    client, rec = edge
    target = memory_list_row
    *parents, key = path.split(".")
    for parent in parents:
        target = target[parent]
    target[key] = value
    rec.responses = [
        (200, {"data": [memory_list_row], "meta": {"total": {"exactness": "unknown"}}}, {})
    ]
    with pytest.raises(ValueError, match=path.replace(".", r"\.")):
        client.memory_list()


def test_memory_list_omits_an_empty_kinds_filter(edge) -> None:
    client, rec = edge
    rec.responses = [(200, {"data": [], "meta": {"total": {"exactness": "unknown"}}}, {})]
    client.memory_list(kinds=[], ids=[])
    assert rec.requests[0]["path"] == "/v1/memories"


@pytest.mark.parametrize(
    ("total", "expected"),
    [
        ({"exactness": "exact", "value": 11}, MemoryListTotal(MemoryListTotalExactness.EXACT, 11)),
        (
            {"exactness": "estimate", "value": 20},
            MemoryListTotal(MemoryListTotalExactness.ESTIMATE, 20),
        ),
        ({"exactness": "unknown"}, MemoryListTotal(MemoryListTotalExactness.UNKNOWN, None)),
    ],
)
def test_memory_list_decodes_total_and_scan_metadata(edge, total, expected) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            {"data": [], "meta": {"total": total, "next_cursor": "a1", "scanned_through": 17}},
            {},
        ),
    ]
    page = client.memory_list()
    assert page.data == []
    assert page.meta.total == expected
    assert page.meta.next_cursor == "a1"
    assert page.meta.scanned_through == 17


@pytest.mark.parametrize(
    ("body", "field"),
    [
        ({"items": [], "cumulative_count": 0, "is_final": True}, "data"),
        ({"data": []}, "meta"),
        ({"data": [], "meta": {}}, r"meta\.total"),
        (
            {"data": [], "meta": {"total": {"exactness": "unknown"}, "next_cursor": 1}},
            r"meta\.next_cursor",
        ),
        (
            {"data": [], "meta": {"total": {"exactness": "unknown"}, "scanned_through": True}},
            r"meta\.scanned_through",
        ),
    ],
)
def test_memory_list_refuses_a_malformed_envelope(edge, body, field) -> None:
    client, rec = edge
    rec.responses = [(200, body, {})]
    with pytest.raises(ValueError, match=field):
        client.memory_list()


@pytest.mark.parametrize(
    ("total", "field"),
    [
        ({"exactness": "exact", "value": "1"}, "value"),
        ({"exactness": "estimate", "value": True}, "value"),
        ({"exactness": "exact", "value": -1}, "value"),
        ({"exactness": "estimate"}, "value"),
        ({"exactness": "unknown", "value": None}, "value"),
        ({"exactness": "approximate", "value": 1}, "exactness"),
        ({"value": 1}, "exactness"),
    ],
)
def test_memory_list_refuses_a_malformed_total(edge, total, field) -> None:
    client, rec = edge
    rec.responses = [(200, {"data": [], "meta": {"total": total}}, {})]
    with pytest.raises(ValueError, match=rf"meta\.total\.{field}"):
        client.memory_list()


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
        lambda c: c.memory_list(limit=2, cursor="c1", dir="desc"),
        "GET",
        "/v1/memories",
        "limit=2&cursor=c1&dir=desc",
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
    body = {}
    if path == "/v1/memories":
        body = {"data": [], "meta": {"total": {"exactness": "unknown"}}}
    elif path == "/v1/statements/stmt-1":
        body = _statement_with({"kind": "entity", "id": "ent-2"})
    rec.responses = [(200, body, {})]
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


def test_traversal_step_carries_the_reserved_from_key(edge) -> None:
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
    assert out.total_paths == 1 and out.truncated is False


def test_an_absent_next_cursor_is_none_not_a_key_error(edge) -> None:
    """`next_cursor` is `skip_serializing_if = Option::is_none`, so the last page
    omits the key rather than sending null."""
    client, rec = edge
    rec.responses = [(200, {"nodes": [], "edges": []}, {})]
    assert client.graph_fetch().next_cursor is None


@pytest.mark.parametrize("section_limit", [1, 200])
def test_memory_inspect_sends_options(edge, section_limit) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "memory_id": "1",
                "text": "the sky is teal",
                "sections": {"links": {"items": [], "total": 0, "truncated": False}},
                "pending": [],
                "vector": [0.5],
            },
            {},
        )
    ]
    as_of = 1_765_000_000_000_000_001

    out = client.memory_inspect("1", section_limit=section_limit, include="vector", as_of=as_of)

    assert out.vector == [0.5]
    assert len(rec.requests) == 1
    assert rec.requests[0]["path"] == (
        f"/v1/memories/1/inspect?section_limit={section_limit}&include=vector&as_of={as_of}"
    )


@pytest.mark.parametrize("section_limit", [0, 201, 1.5, True])
def test_memory_inspect_refuses_invalid_section_limit_without_sending(edge, section_limit) -> None:
    client, rec = edge

    with pytest.raises(BrainHttpError, match=r"\bsection_limit\b") as exc:
        client.memory_inspect("1", section_limit=section_limit)

    assert exc.value.code == "config"
    assert not rec.requests


def test_memory_inspect_decodes_sections_and_pending(edge) -> None:
    client, rec = edge
    section_items = {
        "links": [
            {
                "kind": "related_to",
                "direction": direction,
                "peer": "2",
                "weight": 0.8,
                "created_at_unix_nanos": 4,
            }
            for direction in ("incoming", "outgoing")
        ],
        "statements": [
            {
                "id": "statement-1",
                "subject": "entity-1",
                "predicate": "color",
                "object": {"kind": "entity", "id": "entity-2"},
                "kind": "fact",
                "confidence": 0.9,
                "state": "current",
                "valid_from": 4,
                "valid_to": None,
                "superseded_by": None,
                "templated_questions": ["What color is the sky?"],
                "occurrence": {
                    "kind": "observation",
                    "actor": None,
                    "object": "sky",
                    "place": None,
                    "time": {"value": None, "precision": "day", "raw": "today"},
                    "reporter": None,
                    "role_ranges": {"object": [{"start": 4, "end": 7}]},
                },
            }
        ],
        "entities": [{"id": "entity-1", "name": None, "type_qname": "sky", "aliases": []}],
        "relations": [
            {
                "id": "relation-1",
                "subject": "entity-1",
                "predicate": "color",
                "object": "entity-2",
                "valid_from": 4,
                "valid_to": None,
                "state": "active",
            }
        ],
        "questions": [
            {
                "ordinal": 0,
                "text": "What color is the sky?",
                "source": "hyde",
                "answer_range": {"start": 11, "end": 15},
            }
        ],
        "keywords": [{"field": "body", "term": "sky", "ranges": [{"start": 4, "end": 7}]}],
        "indexing": [{"index": "relationship_search", "state": "processing", "at": None}],
    }
    sections = {
        name: {"items": items, "total": len(items), "truncated": False}
        for name, items in section_items.items()
    }
    sections["links"] = {"items": section_items["links"], "total": None, "truncated": True}
    rec.responses = [
        (
            200,
            {
                "memory_id": "1",
                "text": "the sky is teal",
                "sections": sections,
                "pending": ["exchange"],
            },
            {},
        )
    ]

    out = client.memory_inspect("1")

    assert out.memory_id == "1"
    assert out.text == "the sky is teal"
    assert out.pending == ["exchange"]
    assert out.vector is None
    assert out.sections.exchange is None
    assert out.sections.links.total is None
    assert out.sections.links.truncated is True
    assert [link.direction for link in out.sections.links.items] == ["incoming", "outgoing"]
    assert out.sections.statements is not None
    statement = out.sections.statements.items[0]
    assert statement.object.id == "entity-2"
    assert statement.templated_questions == ["What color is the sky?"]
    assert statement.occurrence is not None
    assert statement.occurrence.role_ranges["object"][0].end == 7
    assert out.sections.entities is not None
    assert out.sections.entities.items[0].name is None
    assert out.sections.relations is not None
    assert out.sections.relations.items[0].state == "active"
    assert out.sections.questions is not None
    question = out.sections.questions.items[0]
    assert question.source == "hyde"
    assert question.answer_range is not None
    assert (question.answer_range.start, question.answer_range.end) == (11, 15)
    assert out.sections.keywords is not None
    assert out.sections.keywords.items[0].ranges[0].start == 4
    assert out.sections.indexing is not None
    assert out.sections.indexing.items[0].index == "relationship_search"


@pytest.mark.parametrize(
    ("section", "field"),
    [
        ({"items": [], "total": None}, "truncated"),
        ({"items": [], "total": "1", "truncated": False}, "total"),
    ],
)
def test_memory_inspect_refuses_malformed_section(edge, section, field) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "memory_id": "1",
                "text": "the sky is teal",
                "sections": {"links": section},
                "pending": [],
            },
            {},
        )
    ]

    with pytest.raises(ValueError, match=rf"sections\.links\.{field}\b"):
        client.memory_inspect("1")


def _statement_with(obj: dict) -> dict:
    return {
        "statement_id": "stmt-1",
        "kind": "fact",
        "subject": "ent-1",
        "predicate": "born_in",
        "object": obj,
        "evidence": [],
        "confidence": 0.9,
        "state": "current",
        "event_at_unix_nanos": 1,
        "valid_from_unix_nanos": 2,
        "valid_to_unix_nanos": 3,
        "tombstoned": False,
    }


def test_statement_detail_preserves_decimal_evidence(edge) -> None:
    client, rec = edge
    memory_id = "340282366920938463463374607431768211455"
    statement = _statement_with({"kind": "entity", "id": "ent-2"})
    rec.responses = [(200, statement | {"evidence": [memory_id]}, {})]

    assert client.get_statement("stmt-1").evidence == [memory_id]


@pytest.mark.parametrize(
    "fields",
    [
        {},
        {"evidence": None},
        {"evidence": "42"},
        {"evidence": [42]},
        {"evidence": [""]},
        {"evidence": ["-42"]},
        {"evidence": ["\uff14\uff12"]},
    ],
)
def test_statement_detail_refuses_malformed_evidence(edge, fields) -> None:
    client, rec = edge
    statement = _statement_with({"kind": "entity", "id": "ent-2"})
    del statement["evidence"]
    rec.responses = [(200, statement | fields, {})]

    with pytest.raises(ValueError, match="evidence"):
        client.get_statement("stmt-1")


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


def test_a_read_carries_the_supersession_chain_and_its_provenance(edge) -> None:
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
        return forget_response()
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


@pytest.mark.parametrize("deadline", [1765000000000000000, None])
def test_forget_decodes_restore_until(edge, deadline) -> None:
    client, rec = edge
    rec.responses = [(200, forget_response(restore_until=deadline), {})]

    assert client.forget("1").restore_until == deadline


@pytest.mark.parametrize("deadline", ["1765000000000000000", -1, True, 1.5])
def test_forget_refuses_invalid_restore_until(edge, deadline) -> None:
    client, rec = edge
    rec.responses = [(200, forget_response(restore_until=deadline), {})]

    with pytest.raises(ValueError, match="restore_until"):
        client.forget("1")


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


def test_recall_omits_empty_kinds(edge) -> None:
    client, rec = edge
    rec.responses = [(200, recall_response(), {})]
    client.recall("anything", kinds=[])
    assert rec.requests[0]["body"] == {"query": "anything"}


@pytest.mark.parametrize(
    ("call", "keyword"),
    [
        (lambda c: c.recall("anything", scope="namespace"), "scope"),
        (lambda c: c.memory_list(include_tombstoned=False), "include_tombstoned"),
    ],
)
def test_removed_memory_keywords_are_refused_before_transport(edge, call, keyword) -> None:
    client, rec = edge
    body = (
        recall_response()
        if keyword == "scope"
        else {"data": [], "meta": {"total": {"exactness": "unknown"}}}
    )
    rec.responses = [(200, body, {})]
    with pytest.raises(TypeError, match=keyword):
        call(client)
    assert rec.requests == []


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


def test_create_session_round_trips_the_maximum_u64(edge) -> None:
    client, rec = edge
    session_id = (1 << 64) - 1
    rec.responses = [
        (
            200,
            {
                "space_id": "s",
                "session_id": "18446744073709551615",
                "created": True,
                "created_at_unix_nanos": 0,
                "last_active_unix_nanos": 0,
                "memory_count": 0,
            },
            {},
        )
    ]

    assert client.create_session(session_id).session_id == session_id
    assert rec.requests[0]["body"] == {"session_id": "18446744073709551615"}


@pytest.mark.parametrize("session_id", [-1, 1 << 64])
def test_create_session_refuses_out_of_range_ids_before_transport(edge, session_id) -> None:
    client, rec = edge

    with pytest.raises(ValueError, match="session_id"):
        client.create_session(session_id)
    assert rec.requests == []


@pytest.mark.parametrize(("field", "value"), [("session_id", "08"), ("lsn", 7)])
def test_encode_refuses_malformed_decimal_fields(edge, field, value) -> None:
    client, rec = edge
    rec.responses = [(200, encode_response(**{field: value}), {})]

    with pytest.raises(ValueError, match=field):
        client.encode("x")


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
                "session_id": "7",
                "created": True,
                "created_at_unix_nanos": 0,
                "last_active_unix_nanos": 0,
                "memory_count": 0,
            },
            {},
        ),
        (200, {**ids, "sessions": []}, {}),
        (200, {**ids, "session_id": "7", "existed": True, "memories_forgotten": 0}, {}),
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
                "by_kind": {"state": "unknown", "reason": "rebuilding"},
                "stored_bytes": {"state": "unknown", "reason": "compacting"},
                "stats_epoch": 9,
                "extraction": "enabled",
            },
            {},
        ),
    ]
    assert client.create_space().space_id == "s"
    assert client.list_spaces().spaces[0].space_id == "s"
    assert client.delete_space().space_id == "s"
    state = client.space_state("s")
    assert state.counts == KnownUnknown("rebuilding")
    assert state.by_kind == KnownUnknown("rebuilding")
    assert state.stored_bytes == KnownUnknown("unknown")
    assert state.extraction is ExtractionMode.ENABLED


@pytest.fixture
def exact_space_state() -> dict:
    return {
        "counts": {
            "state": "exact",
            "value": {
                "memories": {"exactness": "exact", "value": 12},
                "entities": {"exactness": "unindexed"},
                "relations": {"exactness": "unindexed"},
                "sessions": {"exactness": "exact", "value": 0},
                "statements": {"exactness": "exact", "value": 3},
                "forgotten": {"exactness": "exact", "value": 2},
            },
        },
        "by_kind": {
            "state": "exact",
            "value": {
                "episodic": {"exactness": "exact", "value": 12},
                "semantic": {"exactness": "exact", "value": 0},
                "consolidated": {"exactness": "unindexed"},
            },
        },
        "stored_bytes": {
            "state": "exact",
            "value": {"records": 400, "vectors": 6144, "lexical": 90, "graph": 30},
        },
        "stats_epoch": 9,
        "extraction": "disabled",
    }


def test_space_state_decodes_exact_and_unindexed_counts(edge, exact_space_state) -> None:
    client, rec = edge
    rec.responses = [(200, exact_space_state, {})]

    state = client.space_state("s")

    assert state.counts == KnownExact(
        SpaceCounts(
            memories=KnownExact(12),
            entities=CountUnindexed(),
            relations=CountUnindexed(),
            sessions=KnownExact(0),
            statements=KnownExact(3),
            forgotten=KnownExact(2),
        )
    )
    assert state.by_kind == KnownExact(
        MemoryKindCounts(KnownExact(12), KnownExact(0), CountUnindexed())
    )
    assert state.stored_bytes == KnownExact(
        StoreClassBytes(records=400, vectors=6144, lexical=90, graph=30)
    )
    assert state.stats_epoch == 9
    assert state.extraction is ExtractionMode.DISABLED


@pytest.mark.parametrize(
    "invalid",
    [
        12,
        "12",
        {},
        {"exactness": "unknown"},
        {"state": "exact", "value": 12},
        {"state": "unindexed"},
        {"exactness": "exact"},
        {"exactness": "exact", "value": "12"},
        {"exactness": "exact", "value": 12.0},
        {"exactness": "exact", "value": True},
        {"exactness": "exact", "value": -1},
        {"exactness": "unindexed", "value": 0},
    ],
)
def test_space_state_rejects_invalid_counts(edge, exact_space_state, invalid) -> None:
    client, rec = edge
    exact_space_state["counts"]["value"]["memories"] = invalid
    rec.responses = [(200, exact_space_state, {})]

    with pytest.raises(ValueError, match=r"counts\.memories"):
        client.space_state("s")


@pytest.mark.parametrize("field", ["stored_bytes.records", "stats_epoch"])
def test_space_state_rejects_string_metrics(edge, exact_space_state, field) -> None:
    client, rec = edge
    if field == "stored_bytes.records":
        exact_space_state["stored_bytes"]["value"]["records"] = "400"
    else:
        exact_space_state["stats_epoch"] = "9"
    rec.responses = [(200, exact_space_state, {})]

    with pytest.raises(ValueError, match=rf"^{field} must"):
        client.space_state("s")


@pytest.mark.parametrize("value", [None, "paused"], ids=["missing", "paused"])
def test_space_state_rejects_invalid_extraction(edge, exact_space_state, value) -> None:
    client, rec = edge
    if value is None:
        del exact_space_state["extraction"]
    else:
        exact_space_state["extraction"] = value
    rec.responses = [(200, exact_space_state, {})]

    with pytest.raises(ValueError, match=r"^extraction must"):
        client.space_state("s")


def test_subscribe_decodes_skipped_lifecycle_obligation(edge) -> None:
    client, rec = edge
    payload = {
        "position": "1",
        "write_lsn": "2",
        "member": 0,
        "attempt": "0",
        "state": {
            "state": "skipped",
            "obligation": {"stage": 2, "item": "statement", "token": "3"},
        },
    }
    frame = f"event: lifecycle\nid: skipped-cursor\ndata: {json.dumps(payload)}\n\n"
    rec.responses = [(200, frame, {"content-type": "text/event-stream"})]

    with client.subscribe() as feed:
        event = next(feed)

    assert isinstance(event, LifecycleEvent)
    assert event.cursor == "skipped-cursor"
    assert event.state.state is LifecycleStateKind.SKIPPED
    assert event.state.obligation == LifecycleObligation(
        LifecycleStage.STATEMENT_INDEXING, "statement", 3
    )


def test_subscribe_decodes_named_journal_frames(edge) -> None:
    client, rec = edge
    memory_id = "340282366920938463463374607431768211455"
    headers = {"content-type": "text/event-stream"}

    def frame(name: str, payload: dict[str, str], cursor: str | None) -> str:
        event_id = f"id: {cursor}\n" if cursor is not None else ""
        return f"event: {name}\n{event_id}data: {json.dumps(payload)}\n\n"

    memory = {"memory_id": memory_id}
    restored = frame("restored", memory, "cursor-2")
    frames = [
        frame("superseded", memory | {"superseded_by": "42"}, "cursor-1"),
        restored,
        frame("forgotten", memory | {"mode": "soft"}, "cursor-3"),
    ]
    rec.responses = [(200, "".join(frames), headers)]

    with client.subscribe() as feed:
        assert list(feed) == [
            SupersededEvent("cursor-1", memory_id, "42"),
            RestoredEvent("cursor-2", memory_id),
            ForgottenEvent("cursor-3", memory_id, "soft"),
        ]
        assert feed.last_event_id == "cursor-3"

    for mode, cursor, field in [("purge", "cursor-3", "mode"), ("hard", None, "cursor")]:
        invalid = frame("forgotten", memory | {"mode": mode}, cursor)
        rec.responses = [(200, restored + invalid, headers)]
        with client.subscribe() as feed:
            assert next(feed) == RestoredEvent("cursor-2", memory_id)
            with pytest.raises(SubscriptionDecodeError, match=rf"forgotten: .*{field}"):
                next(feed)
            assert feed.last_event_id == "cursor-2"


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


def test_memory_reextract(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, memory_reextract_response(), {}),
        (200, memory_reextract_response(outcome="already_extracted"), {}),
        (200, memory_reextract_response(write_lsn=7), {}),
        (200, memory_reextract_response(outcome="unknown"), {}),
    ]

    queued = client.memory_reextract("42/43")
    assert rec.requests[0]["method"] == "POST"
    assert rec.requests[0]["path"] == "/v1/memories/42%2F43/reextract"
    assert rec.requests[0]["body"] is None
    assert (queued.memory_id, queued.outcome, queued.write_lsn) == (
        "42",
        MemoryReextractOutcome.QUEUED,
        7,
    )
    assert queued.outcome is MemoryReextractOutcome.QUEUED
    assert client.memory_reextract("42").outcome is MemoryReextractOutcome.ALREADY_EXTRACTED
    with pytest.raises(ValueError, match="write_lsn"):
        client.memory_reextract("42")
    with pytest.raises(ValueError, match="unknown"):
        client.memory_reextract("42")


def test_memory_restore(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, memory_restore_response(), {}),
        (200, memory_restore_response(outcome="already_active"), {}),
        (200, memory_restore_response(outcome="unknown"), {}),
        (
            404,
            {
                "type": "https://errors.arc-labs.ai/resource/not-found",
                "title": "Not Found",
                "status": 404,
                "code": "resource.not_found",
                "detail": "no such memory",
                "instance": "/v1/memories/42/restore",
                "trace_id": "trace-1",
            },
            {"content-type": "application/problem+json"},
        ),
    ]

    restored = client.memory_restore("42/43")
    assert rec.requests[0]["method"] == "POST"
    assert rec.requests[0]["path"] == "/v1/memories/42%2F43/restore"
    assert rec.requests[0]["body"] is None
    assert restored.memory_id == "42"
    assert restored.outcome is MemoryRestoreOutcome.RESTORED
    assert client.memory_restore("42").outcome is MemoryRestoreOutcome.ALREADY_ACTIVE
    with pytest.raises(ValueError, match="unknown"):
        client.memory_restore("42")
    with pytest.raises(BrainHttpError) as exc:
        client.memory_restore("42")
    assert (exc.value.status, exc.value.code) == (404, "resource.not_found")


def test_memory_supersede(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, memory_supersede_response(), {}),
        (200, memory_supersede_response(lsn="08"), {}),
        (
            409,
            {
                "type": "https://errors.arc-labs.ai/memory/already-superseded",
                "title": "Conflict",
                "status": 409,
                "code": "memory.already_superseded",
                "detail": "memory is already superseded",
                "instance": "/v1/memories/42/supersede",
                "trace_id": "trace-1",
            },
            {"content-type": "application/problem+json"},
        ),
    ]

    result = client.memory_supersede(
        "42/43",
        "replacement",
        speaker="Ada",
        session=9007199254740993,
        occurred_at_unix_nanos=123,
        client_request_id="request-1",
    )
    assert rec.requests[0]["method"] == "POST"
    assert rec.requests[0]["path"] == "/v1/memories/42%2F43/supersede"
    assert rec.requests[0]["body"] == {
        "text": "replacement",
        "speaker": "Ada",
        "session": "9007199254740993",
        "occurred_at_unix_nanos": 123,
        "client_request_id": "request-1",
    }
    assert (result.memory_id, result.superseded_id, result.lsn) == ("43", "42", 9007199254740993)
    assert result.pending_stages == ["extractor"]

    with pytest.raises(ValueError, match="lsn"):
        client.memory_supersede("42", "replacement")
    assert rec.requests[1]["body"] == {"text": "replacement"}
    with pytest.raises(BrainHttpError) as exc:
        client.memory_supersede("42", "replacement")
    assert (exc.value.status, exc.value.code) == (409, "memory.already_superseded")


def test_memory_get_reads_detail_and_refuses_invalid_responses(edge, memory_list_row) -> None:
    client, rec = edge
    rec.responses = [
        (200, memory_detail_response(memory_list_row), {}),
        (200, memory_detail_response(memory_list_row, pipeline=None), {}),
        (200, memory_detail_response(memory_list_row, lsn=7), {}),
        (200, memory_detail_response(memory_list_row, session_id="08"), {}),
        (
            404,
            {
                "type": "https://errors.arc-labs.ai/resource/not-found",
                "title": "Not Found",
                "status": 404,
                "code": "resource.not_found",
                "detail": "no such memory",
                "instance": "/v1/memories/42",
                "trace_id": "trace-1",
            },
            {"content-type": "application/problem+json"},
        ),
    ]

    detail = client.memory_get("42/43")
    assert rec.requests[0]["method"] == "GET"
    assert rec.requests[0]["path"] == "/v1/memories/42%2F43"
    assert detail.memory_id == "42"
    assert detail.session_id == 9007199254740993
    assert detail.lsn == 18446744073709551615
    assert detail.lifecycle.restore_until == detail.restore_until == 30
    assert detail.counts.value.links_out == 5
    assert detail.counts.value.people == 6
    assert detail.source.client_request_id == "request-1"
    assert detail.pipeline.settled is False
    assert detail.pipeline.stages[0].cause == "retry_exhausted"
    assert client.memory_get("42").pipeline is None

    with pytest.raises(ValueError, match="lsn"):
        client.memory_get("42")
    with pytest.raises(ValueError, match="session_id"):
        client.memory_get("42")
    with pytest.raises(BrainHttpError) as exc:
        client.memory_get("42")
    assert exc.value.status == 404
    assert exc.value.code == "resource.not_found"


@pytest.mark.parametrize(
    ("method", "args"),
    [
        ("memory_list", ()),
        ("memory_history", ("42",)),
        ("memory_related", ("42",)),
        ("memory_similar", ("42",)),
    ],
)
@pytest.mark.parametrize("fields", [{}, {"meta": []}])
def test_memory_pages_require_a_meta_object(edge, method, args, fields) -> None:
    client, rec = edge
    rec.responses = [(200, {"data": [], **fields}, {})]

    with pytest.raises(ValueError, match=r"^meta must be an object$"):
        getattr(client, method)(*args)


def test_memory_similar_reads_scored_rows(edge, memory_list_row) -> None:
    client, rec = edge
    rec.responses = [(200, memory_similar_response(memory_list_row), {})]

    result = client.memory_similar("42/43", limit=2, min_score=0.7, same_speaker=False)
    assert rec.requests[0]["method"] == "GET"
    assert rec.requests[0]["path"] == (
        "/v1/memories/42%2F43/similar?limit=2&min_score=0.7&same_speaker=false"
    )
    assert result.meta.incomplete is True
    assert [(row.memory_id, row.score) for row in result.data] == [("42", 0.9), ("43", 0.8)]
    assert all(row.session_id == 9007199254740993 for row in result.data)


def test_memory_history_reads_a_page_and_refuses_unknown_changes(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, memory_history_response(), {}),
        (200, memory_history_response("future_change"), {}),
    ]

    result = client.memory_history("42/43", limit=2, cursor="old/history+")
    assert rec.requests[0]["method"] == "GET"
    assert rec.requests[0]["path"] == "/v1/memories/42%2F43/history?limit=2&cursor=old%2Fhistory%2B"
    assert result.meta.next_cursor == "next/history+"
    assert result.meta.truncated_before == 1
    assert result.data[0].change is MemoryHistoryChange.FACT_RETRACTED
    assert result.data[0].object_id == "fact-1"
    assert result.data[0].by_memory == "42"
    assert result.data[0].actor is None
    with pytest.raises(ValueError, match="future_change"):
        client.memory_history("42")
    assert rec.requests[1]["path"] == "/v1/memories/42/history"


def test_memory_related_reads_groups_and_refuses_unknown_groups(edge, memory_list_row) -> None:
    client, rec = edge
    rec.responses = [
        (200, memory_related_response(memory_list_row), {}),
        (200, memory_related_response(memory_list_row, group="future_group"), {}),
    ]

    result = client.memory_related(
        "42/43", group=MemoryRelatedGroupKind.SHARED_ENTITY, limit=2, cursor="old/related+"
    )
    assert rec.requests[0]["method"] == "GET"
    assert rec.requests[0]["path"] == (
        "/v1/memories/42%2F43/related?group=shared_entity&limit=2&cursor=old%2Frelated%2B"
    )
    assert result.meta == MemoryRelatedMeta()
    group = result.data[0]
    assert group.group is MemoryRelatedGroupKind.SHARED_ENTITY
    assert group.count == 2
    assert group.next_cursor == "next/related+"
    assert group.items[0].session_id == 9007199254740993
    assert group.items[0].via == "entity-1"
    with pytest.raises(ValueError, match="future_group"):
        client.memory_related("42")
    assert rec.requests[1]["path"] == "/v1/memories/42/related"


def test_get_session_reads_detail_and_requires_canonical_id(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, session_detail_response(), {}),
        (200, session_detail_response(session_id="08"), {}),
    ]

    result = client.get_session(9007199254740993)
    assert rec.requests[0]["method"] == "GET"
    assert rec.requests[0]["path"] == "/v1/sessions/9007199254740993"
    assert result.session_id == 9007199254740993
    assert result.title == "Example"
    assert (result.memory_count, result.created_at, result.last_active) == (2, 1, 10)
    with pytest.raises(ValueError, match="session_id"):
        client.get_session(8)
