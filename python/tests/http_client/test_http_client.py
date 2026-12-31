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
from pathlib import Path
from typing import get_args
from urllib.parse import parse_qs, urlsplit

import pytest
from http_responses import (
    INGESTED_AT,
    encode_response,
    forget_response,
    memory_detail_response,
    memory_history_response,
    memory_hit,
    memory_inspect_response,
    memory_reextract_response,
    memory_related_response,
    memory_restore_response,
    memory_similar_response,
    memory_supersede_response,
    put_llm_credential_response,
    recall_response,
    session_detail_response,
    space_status_response,
)

from brain_db_sdk.http import (
    AssertionId,
    AudienceMember,
    BrainHttpClient,
    BrainHttpError,
    CreatedAt,
    EdgeEndKind,
    EdgeEvent,
    EdgeEventKind,
    EdgeKind,
    EdgeOrigin,
    EntityDetail,
    GraphStatement,
    InstantTimePoint,
    KnownUnknown,
    ListEntityTypesMeta,
    ListEntityTypesResult,
    ListExtractorsMeta,
    ListExtractorsResult,
    ListSessionsMeta,
    ListSessionsResult,
    ListSpacesMeta,
    ListSpacesResult,
    LlmProviderDefaults,
    MemoryListTotal,
    MemoryListTotalExactness,
    MemoryRelatedMeta,
    Modality,
    OpenRelationLabel,
    Polarity,
    Quantity,
    RecallCell,
    RecallEdge,
    RecallTimeWindow,
    RecallTraceEmbed,
    RecallTraceWalk,
    RecallTraceWalkDepth,
    RecallTraceWalkPath,
    RecallTraceWalkRefusals,
    RecallTraceWalkStop,
    Recurrence,
    RelationEvidence,
    RelationRole,
    RelationSource,
    Source,
    SourceAttachment,
    SourceContext,
    Span,
    StageGraphNode,
    StatementObject,
    StatementValue,
    SubscriptionEvent,
    TimePrecision,
    TraversalNode,
)
from brain_db_sdk.http.client import _SameOriginAuthRedirect
from brain_db_sdk.http.metadata import parse_receipt
from brain_db_sdk.http.retry import HttpRetryPolicy
from brain_db_sdk.http.sse import SubscriptionDecodeError
from brain_db_sdk.http.types import (
    AssertionInspectRow,
    CountUnindexed,
    FillerReference,
    ForgottenEvent,
    KnownExact,
    LifecycleEvent,
    LifecycleObligation,
    LifecycleStateKind,
    LiveLaggedEvent,
    MemoryFeedbackItem,
    MemoryFeedbackVerdict,
    MemoryHistoryChange,
    MemoryKindCounts,
    MemoryReextractOutcome,
    MemoryRelatedGroupKind,
    MemoryRestoreOutcome,
    MemorySpeaker,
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
                    "idempotency_key": self.headers.get("idempotency-key"),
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
    rec.responses = [
        (
            200,
            encode_response(
                memory_id="42",
                auto_edges_added=1,
                pending_stages=["embedding", "extractor"],
                processing_lag=3,
            ),
            {},
        )
    ]
    out = client.encode("the sky is teal")

    assert len(rec.requests) == 1
    req = rec.requests[0]
    assert (req["method"], req["path"]) == ("POST", "/v1/memories")
    assert req["auth"] == f"Bearer {API_KEY}", "the API key must ride every request"
    assert req["content_type"] == "application/json"
    assert req["body"] == {"text": "the sky is teal"}
    assert out.memory_id == "42"
    assert out.auto_edges_added == 1
    assert (out.lsn, out.pending_stages, out.has_active_schema) == (
        7,
        ["embedding", "extractor"],
        False,
    )
    assert out.processing_lag == 3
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


def test_write_assertion_contract_recall_decodes_claims_edges_and_promoted_time(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    claim = {
        "statement_id": "00000000-0000-0000-0000-0000000000c1",
        "object_label": "London",
        "state": "current",
        "polarity": "positive",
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
    created_at_nanos = 1_749_721_200_000_000_001
    event_nanos = 1_749_694_200_000_000_000
    minute_nanos = 60_000_000_000
    generation = 2**53 + 1
    hit = memory_hit(
        memory_id="42",
        text=text,
        attachments=[
            {"text": "deploy dashboard screenshot", "media_type": "image/png"},
            {"text": "release notes v4.2", "media_type": "text/markdown"},
        ],
        edges=[{"target": "43", "kind": "supports", "weight": 0.5}],
        contributing_retrievers=["semantic", "lexical"],
        created_at={
            "value": {"instant": str(created_at_nanos)},
            "precision": "nanos",
            "zone": {"offset": 0},
        },
        assertion={
            "id": {"memory_id": "42", "generation": str(generation), "ordinal": 3},
            "time": {
                "start": {"known": {"instant": str(event_nanos)}},
                "end": {"known": {"instant": str(event_nanos + minute_nanos)}},
                "precision": "minute",
                "approximate": False,
                "span": span,
                "anchor": None,
                "text": quote,
            },
        },
    )
    hit["exchange"].insert(
        0,
        {
            "memory_id": "41",
            "text": "Starting the deploy",
            "ingested_at": str(INGESTED_AT - 1),
            "creator": None,
            "attachments": [{"text": "rollout plan", "media_type": "application/pdf"}],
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
                settled_through_lsn="9007199254740993",
                accepted_write_lsn="18446744073709551615",
            ),
            {},
        )
    ]
    out = client.recall("where does ada live")
    assert (out.settled_through_lsn, out.accepted_write_lsn) == (2**53 + 1, 2**64 - 1)

    assert out.shape_disposition == "honoured"
    assert (out.claims[0].state, out.claims[0].tier) == ("current", "observed")
    assert out.claims[0].polarity is Polarity.POSITIVE
    assert out.cell == RecallCell("00000000-0000-0000-0000-00000000000a", "lives_in")
    assert out.claims[0].object_label == "London"
    assert out.claims[0].object_entity_id is None
    assert out.claims[0].evidence == ["42"]
    assert out.claims_next_cursor == "09"
    assert (out.is_final, out.cumulative_count, out.estimated_remaining) == (True, 1, 0)
    assert (out.empty_reason, out.emptied_by_state) == (None, None)
    memory = out.memories[0]
    assert memory.session_id is None
    assert memory.edges == [RecallEdge(target="43", kind="supports", weight=0.5)]
    assert memory.contributing_retrievers == ["semantic", "lexical"]
    assert memory.kind == "episodic"
    assert memory.consolidated_at_unix_nanos is None
    assert memory.ingested_at == INGESTED_AT
    assert memory.created_at == CreatedAt(
        InstantTimePoint(created_at_nanos), TimePrecision.NANOS, {"offset": 0}
    )
    promotion = memory.assertion
    assert promotion is not None
    assert promotion.id == AssertionId("42", generation, 3)
    time = promotion.time
    assert time is not None
    assert time.start == {"known": InstantTimePoint(event_nanos)}
    assert time.end == {"known": InstantTimePoint(event_nanos + minute_nanos)}
    assert (time.precision, time.approximate) == (TimePrecision.MINUTE, False)
    assert (time.anchor, time.span, time.text) == (None, Span(**span), quote)
    assert memory.attachments == (
        SourceAttachment("deploy dashboard screenshot", "image/png"),
        SourceAttachment("release notes v4.2", "text/markdown"),
    )
    neighbor, matched = memory.exchange
    assert neighbor.attachments == (SourceAttachment("rollout plan", "application/pdf"),)
    assert matched.attachments == ()
    assert (neighbor.matched, neighbor.created_at, neighbor.assertion) == (False, None, None)
    assert neighbor.ingested_at == INGESTED_AT - 1
    assert matched.matched is True and matched.memory_id == memory.memory_id
    assert (matched.created_at, matched.ingested_at, matched.assertion) == (
        memory.created_at,
        memory.ingested_at,
        promotion,
    )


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
        "ingested_at": str(INGESTED_AT),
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
        ingested_from=1765000000000000000,
    )
    target = urlsplit(rec.requests[0]["path"])
    assert target.path == "/v1/memories"
    assert parse_qs(target.query) == {
        "state": ["forgotten"],
        "session": ["9007199254740993"],
        "ids": ["1,2"],
        "ingested_from": ["1765000000000000000"],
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
        ingested_from=0,
        ingested_to=(1 << 64) - 1,
    )
    assert parse_qs(urlsplit(rec.requests[0]["path"]).query) == {
        "sort": ["created"],
        "q": ["sky & sea"],
        "kinds": ["episodic,semantic"],
        "pipeline": ["failed"],
        "speaker": ["Ada"],
        "entity": [entity],
        "ids": [",".join(ids)],
        "ingested_from": ["0"],
        "ingested_to": ["18446744073709551615"],
    }


@pytest.mark.parametrize(
    ("kwargs", "field"),
    [
        ({"ingested_from": -1}, "ingested_from"),
        ({"ingested_to": 1 << 64}, "ingested_to"),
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
    assert row.created_at is None
    assert row.ingested_at == INGESTED_AT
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

    rec.responses = [
        (
            200,
            put_llm_credential_response(
                model="gpt-4o",
                base_url="https://proxy.example/v1",
            ),
            {},
        )
    ]
    custom = client.put_llm_credential(
        "openai",
        "sk-test",
        model="gpt-4o",
        base_url="HTTPS://proxy.example:443/v1/",
    )
    assert custom.model == "gpt-4o"
    assert custom.base_url == "https://proxy.example/v1"
    assert rec.requests[1]["body"]["base_url"] == "HTTPS://proxy.example:443/v1/"


def test_credential_outcome_and_key_reentry_are_typed(edge) -> None:
    from brain_db_sdk.http import LlmCredentialBaseUrlProblem, LlmCredentialVerifyOutcome

    client, rec = edge
    rec.responses = [
        (409, {"code": "llm_credential.base_url_key_required", "detail": "re-enter the key"}, {}),
        (200, {"status": "rate_limited", "provider": "openai"}, {}),
    ]
    with pytest.raises(BrainHttpError) as error:
        client.put_llm_credential("openai", base_url="https://another.example/v1")
    assert error.value.llm_credential_base_url_problem is LlmCredentialBaseUrlProblem.KEY_REQUIRED
    assert rec.requests[0]["body"] == {
        "provider": "openai",
        "base_url": "https://another.example/v1",
    }
    result = client.verify_llm_credential()
    assert result.status is LlmCredentialVerifyOutcome.RATE_LIMITED
    assert result.valid is None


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


def _traversal_relations() -> dict:
    fixture = Path(__file__).resolve().parents[3] / "contract/fixtures/traversal-relations.json"
    return json.loads(fixture.read_text(encoding="utf-8"))


def test_traversal_steps_follow_walk_order_and_name_each_relation(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    rec.responses = [(200, _traversal_relations(), {})]
    start = "00000000-0000-0000-0000-000000000001"
    out = client.traverse_relations(start, max_depth=3)
    assert out.total_paths == 1 and out.truncated is False
    declared, opened, projected = out.paths[0].steps
    assert declared.from_ == start
    assert declared.to == opened.from_
    assert opened.to == projected.from_
    assert [declared.depth, opened.depth, projected.depth] == [1, 2, 3]
    assert [declared.direction, opened.direction, projected.direction] == [
        "forward",
        "reverse",
        "forward",
    ]
    assert declared.relation_id == "00000000-0000-0000-0000-000000000011"
    assert (declared.relation_type, declared.open_label) == ("org:works_at", None)
    assert declared.symmetric is False
    assert declared.evidence == RelationEvidence(1, [RelationSource("42", None)], ())
    assert declared.recurrence == Recurrence.RECURRING
    assert opened.symmetric is True
    assert opened.open_label == OpenRelationLabel("coaches", "provides regular training")
    assert projected.open_label == OpenRelationLabel(
        "sent", "cause to be delivered", RelationRole("recipient"), 17
    )
    assert projected.evidence.count == 3
    assert projected.evidence.sources[0].assertion_id == AssertionId(
        "170141183460469231731687303715884105728", 9_007_199_254_740_993, 2
    )
    assert (projected.polarity, projected.modality, projected.recurrence) == (
        Polarity.NEGATIVE,
        Modality.POSSIBLE,
        Recurrence.SINGLE,
    )
    assert out.nodes[0] == TraversalNode(start, "Ada", "person")
    assert out.nodes[2] == TraversalNode("00000000-0000-0000-0000-000000000003", None, None)


def test_traversal_refuses_an_unknown_step_direction(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    response = _traversal_relations()
    response["paths"][0]["steps"][0]["direction"] = "sideways"
    rec.responses = [(200, response, {})]
    with pytest.raises(ValueError, match="direction"):
        client.traverse_relations("ent-1")


def test_traversal_refuses_more_evidence_sources_than_a_read_lists(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    response = _traversal_relations()
    evidence = response["paths"][0]["steps"][0]["evidence"]
    evidence["sources"] = evidence["sources"] * 33
    rec.responses = [(200, response, {})]
    with pytest.raises(ValueError, match="at most 32 sources"):
        client.traverse_relations("ent-1")


def test_graph_relation_and_traversal_reads_send_their_label_and_validity_filters(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    rec.responses = [
        (200, _traversal_relations(), {}),
        (200, {"relations": [], "count": 0}, {}),
        (200, {"nodes": [], "edges": []}, {}),
        (200, {"entities": [], "count": 0}, {}),
    ]
    client.traverse_relations(
        "ent-1",
        relation_types=["org:works_at"],
        labels=["coaches"],
        as_of_unix_nanos=5,
        include_qualified=True,
    )
    client.list_relations("ent-1", label="moved to", valid_from_unix_nanos=100)
    client.graph_fetch(valid_from_unix_nanos=1, valid_to_unix_nanos=9)
    client.list_entities(kind="person")
    traverse, relations, graph, entities = rec.requests
    assert traverse["body"] == {
        "relation_types": ["org:works_at"],
        "labels": ["coaches"],
        "as_of_unix_nanos": 5,
        "include_qualified": True,
    }
    assert relations["path"] == (
        "/v1/entities/ent-1/relations?label=moved+to&valid_from_unix_nanos=100"
    )
    assert graph["path"] == "/v1/graph?valid_from_unix_nanos=1&valid_to_unix_nanos=9"
    assert entities["path"] == "/v1/entities?kind=person"


def test_relation_writes_send_open_wording_and_omit_an_unspecified_definition(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    rec.responses = [
        (200, {"relation_id": "r1"}, {}),
        (200, {"relation_id": "r2"}, {}),
        (200, {"new_relation_id": "r3", "version": 2}, {}),
    ]
    opened = client.create_relation("coaches", "e1", "e2", definition="provides regular training")
    assert opened.relation_id == "r1"
    assert client.create_relation("org:works_at", "e1", "e2").relation_id == "r2"
    replacement = client.supersede_relation("r1", "brain:related_to", "e1", "e2")
    assert replacement.new_relation_id == "r3"

    assert len(rec.requests) == 3
    for request, path, body in zip(
        rec.requests,
        ["/v1/relations", "/v1/relations", "/v1/relations/r1/supersede"],
        [
            {"relation_type": "coaches", "definition": "provides regular training"},
            {"relation_type": "org:works_at"},
            {"relation_type": "brain:related_to"},
        ],
        strict=True,
    ):
        assert (request["method"], request["path"]) == ("POST", path)
        assert request["body"] == {**body, "from_entity": "e1", "to_entity": "e2", "confidence": 1}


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
                        "relation_id": "rel-1",
                        "relation_type": "knows",
                        "open_label": None,
                        "symmetric": True,
                        "evidence": {"count": 2, "sources": [], "assertion_times": []},
                        "polarity": "negative",
                        "modality": "permitted",
                        "recurrence": "single",
                    },
                    {"from_id": "42", "to_id": "ent-2", "kind": "mentions", "label": ""},
                    {
                        "from_id": "ent-1",
                        "to_id": "stmt-1",
                        "kind": "has_statement",
                        "label": "salary",
                        "statement": {
                            "statement_id": "stmt-1",
                            "predicate": "brain:salary--1a2b3c4d5e6f7081",
                            "state": "contested",
                            "polarity": "negative",
                        },
                    },
                    {"from_id": "43", "to_id": "42", "kind": "supersedes", "label": "supersedes"},
                ],
            },
            {},
        )
    ]
    page = client.graph_fetch()
    assert page.next_cursor is None
    relation, mention, has_statement, supersedes = page.edges
    assert (relation.from_id, relation.to_id) == ("ent-1", "ent-2")
    assert (relation.polarity, relation.modality) == (Polarity.NEGATIVE, Modality.PERMITTED)
    assert (relation.relation_type, relation.symmetric, relation.label) == ("knows", True, None)
    assert relation.evidence == RelationEvidence(2, [], ())
    assert (mention.polarity, mention.modality, mention.statement) == (None, None, None)
    assert has_statement.statement == GraphStatement(
        "stmt-1", "brain:salary--1a2b3c4d5e6f7081", "contested", Polarity.NEGATIVE
    )
    assert (supersedes.kind, supersedes.label) == ("supersedes", "supersedes")


def test_graph_nodes_carry_declared_type_open_kind_and_statement_state(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "nodes": [
                    {
                        "id": "ent-1",
                        "kind": "entity",
                        "label": "Sarah Chen",
                        "type_qname": "org:Person",
                        "entity_kind": "person",
                    },
                    {
                        "id": "ent-2",
                        "kind": "entity",
                        "label": "Aurora",
                        "type_qname": None,
                        "entity_kind": None,
                    },
                    {
                        "id": "stmt-1",
                        "kind": "statement",
                        "label": "salary: 120000",
                        "type_qname": None,
                        "entity_kind": None,
                        "state": "contested",
                    },
                ],
                "edges": [],
            },
            {},
        )
    ]
    declared, open_type, statement = client.graph_fetch().nodes
    assert (declared.type_qname, declared.entity_kind, declared.state) == (
        "org:Person",
        "person",
        None,
    )
    assert (open_type.type_qname, open_type.entity_kind) == (None, None)
    assert statement.state == "contested"


def test_graph_refuses_a_fact_edge_without_its_statement(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "nodes": [],
                "edges": [
                    {"from_id": "ent-1", "to_id": "ent-2", "kind": "fact", "label": "works_at"}
                ],
            },
            {},
        )
    ]
    with pytest.raises(ValueError, match="statement"):
        client.graph_fetch()


def test_write_assertion_contract_inspect_reads_untraced_sections(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    """An untraced inspect carries the anatomy sections and no source context
    or assertion pages."""
    client, rec = edge
    rec.responses = [
        (
            200,
            {
                "memory_id": "mem-1",
                "text": "the sky is teal",
                "sections": {"links": {"items": [], "total": 0, "truncated": False}},
                "pending": ["statements"],
            },
            {},
        )
    ]
    out = client.memory_inspect("mem-1")
    assert out.memory_id == "mem-1"
    assert out.pending == ["statements"]
    assert out.sections.statements is None
    assert out.source_context is None and out.assertion_inspect is None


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
                "polarity": "positive",
                "kind": "fact",
                "confidence": 0.9,
                "state": "current",
                "valid_from": 4,
                "valid_to": None,
                "assertion_times": [],
                "superseded_by": None,
                "templated_questions": ["What color is the sky?"],
            }
        ],
        "entities": [
            {"id": "entity-1", "name": None, "type_qname": "sky", "kind": "thing", "aliases": []}
        ],
        "relations": [
            {
                "id": "relation-1",
                "subject": "entity-1",
                "predicate": "color",
                "object": "entity-2",
                "valid_from": 4,
                "valid_to": None,
                "assertion_times": [],
                "state": "active",
                "polarity": "negative",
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
    assert out.sections.entities is not None
    assert out.sections.entities.items[0].name is None
    assert out.sections.entities.items[0].kind == "thing"
    assert out.sections.relations is not None
    assert out.sections.relations.items[0].state == "active"
    assert out.sections.relations.items[0].polarity is Polarity.NEGATIVE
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


@pytest.mark.parametrize(
    "case",
    ["complete", "reordered", "untimed", "retired_clock", "retired_text", "float_quantity"],
)
def test_memory_http_roundtrip(edge: tuple[BrainHttpClient, _Recorder], case: str) -> None:
    client, rec = edge
    memory_id = str(2**128 - 1)
    generation = 2**53 + 1
    schema_generation = bytes(range(32))
    text = (
        "Measured 9007199254740995.0002 bytes. "
        "Míra asked whether 9007199254740993.0001\N{EN DASH}9007199254740994.0001 bytes changed "
        "thirty minutes later; Sol relayed the question."
    )
    utterance = text.encode()

    def span(quote: str) -> dict:
        cited = quote.encode()
        start = utterance.index(cited)
        return {"start": start, "end": start + len(cited)}

    def scoped_id(ordinal: int) -> dict:
        return {"memory_id": memory_id, "generation": str(generation), "ordinal": ordinal}

    def row(ordinal: int, quoted: str, **fields) -> dict:
        return {
            "assertion_id": scoped_id(ordinal),
            "schema_generation_id": schema_generation.hex(),
            "text": quoted,
            "span": span(quoted),
            "kind": "event",
            "predicate": None,
            "roles": [],
            "circumstances": [],
            "polarity": "positive",
            "modality": "actual",
            "recurrence": "single",
            "attribution": [],
            "links": [],
            "nested": False,
            "fallback": "open",
            **fields,
        }

    source_nanos = 1_668_125_160_000_000_001
    created_at = CreatedAt(InstantTimePoint(source_nanos), TimePrecision.NANOS, {"offset": 0})
    source = SourceContext(
        created_at=None if case == "untimed" else created_at,
        creator="Sol",
        submitter="archive-import",
        audience=(AudienceMember("Ira", True), AudienceMember("Cam", False)),
        source=Source(id="measurement-42", title="Measurements", part_of="audit-7"),
        attachments=(SourceAttachment("Instrument readings", "text/plain"),),
        lang="en",
        region="US",
        source_kind="log",
        creator_kind="device",
        participants=("Sol", "Ira"),
        organization="Acme",
    )
    source_json = {
        "creator": "Sol",
        "submitter": "archive-import",
        "audience": [{"agent": "Ira", "primary": True}, {"agent": "Cam", "primary": False}],
        "source": {"id": "measurement-42", "title": "Measurements", "part_of": "audit-7"},
        "attachments": [{"text": "Instrument readings", "media_type": "text/plain"}],
        "lang": "en",
        "region": "US",
        "source_kind": "log",
        "creator_kind": "device",
        "participants": ["Sol", "Ira"],
        "organization": "Acme",
    }
    if case != "untimed":
        source_json["created_at"] = {
            "value": {"instant": str(source_nanos)},
            "precision": "nanos",
            "zone": {"offset": 0},
        }
    rec.responses = [(200, encode_response(memory_id=memory_id), {}) for _ in range(2)]

    fingerprint = "31" * 16
    written = client.encode(text, source_context=source)
    vector = client.encode_vector(text, [0.5], fingerprint, source_context=source)
    assert written.memory_id == vector.memory_id == memory_id
    assert written.ingested_at == vector.ingested_at == INGESTED_AT
    expected_write = {"text": text, "source_context": source_json}
    assert [(req["method"], req["path"], req["body"]) for req in rec.requests] == [
        ("POST", "/v1/memories", expected_write),
        (
            "POST",
            "/v1/memories/vector",
            expected_write
            | {"vector": [0.5], "model_fingerprint": fingerprint, "deduplicate": True},
        ),
    ]

    total_value = "9007199254740995.0002"
    low, high = "9007199254740993.0001", "9007199254740994.0001"
    range_text = f"{low}\N{EN DASH}{high}"
    part_text = f"{range_text} bytes changed thirty minutes later"

    def quantity(amount: str, value: dict, *, subset_of: dict | None = None) -> dict:
        phrase_span = span(f"{amount} bytes")
        return {
            "slot": "quantity",
            "value": {
                "quantity": {
                    "value": value,
                    "unit": {"text": "bytes", "code": "By"},
                    "property": "size",
                    "of": None,
                    "bound": "at_least" if subset_of is not None else "exact",
                    "subset_of": subset_of,
                    "inferred": False,
                    "derived": False,
                    "spans": {
                        "value": span(amount),
                        "unit": {"start": phrase_span["end"] - 5, "end": phrase_span["end"]},
                        "of": None,
                    },
                }
            },
            "citation": {"span": phrase_span},
        }

    total_quantity = quantity(total_value, {"value": total_value})
    part_quantity = quantity(
        range_text,
        {"range": {"low": low, "high": high}},
        subset_of={"assertion": scoped_id(0), "ordinal": 0},
    )
    time = {
        "text": "thirty minutes later",
        "span": span("thirty minutes later"),
        "value": None,
        "precision": "minute",
        "zone": "floating",
        "approximate": True,
        "anchor": {"target": scoped_id(0), "relation": "after", "offset": {"exact": "PT30M"}},
        "rule": "FREQ=MONTHLY;BYDAY=1MO",
    }
    timing = {"slot": "time", "value": {"time": time}, "citation": {"span": time["span"]}}
    attribution = [
        {"agent": {"literal": "Míra"}, "basis": "reported", "span": span("Míra")},
        {"agent": "creator", "basis": "shared", "span": span("Sol")},
    ]
    circumstances = [part_quantity, timing]
    if case == "reordered":
        attribution.reverse()
        circumstances.reverse()
        part_quantity["value"]["quantity"]["value"]["range"] = {"high": high, "low": low}
    total = row(
        0,
        f"Measured {total_value} bytes",
        predicate={
            "base_form": "measure",
            "definition": "Determine size.",
            "text": "Measured",
            "span": span("Measured"),
            "lang": "en",
            "resolution": {"declared": 1},
            "symmetric": False,
        },
        circumstances=[total_quantity],
        fallback="declared",
    )
    part = row(
        1,
        part_text,
        predicate={
            "base_form": "change",
            "definition": "Become different.",
            "text": "changed",
            "span": span("changed"),
            "lang": "en",
            "resolution": "open",
            "symmetric": False,
        },
        circumstances=circumstances,
        attribution=attribution,
        links=[{"kind": "part_of", "target": scoped_id(0)}],
        nested=True,
        time=time,
    )
    report = row(
        2,
        f"Míra asked whether {part_text}",
        predicate={
            "base_form": "ask",
            "definition": "Request an answer.",
            "text": "asked",
            "span": span("asked"),
            "lang": "en",
            "resolution": "open",
            "symmetric": False,
        },
        roles=[
            {
                "slot": "content",
                "value": {"assertion": scoped_id(1)},
                "citation": {"span": span(part_text)},
                "question": "whether",
            }
        ],
    )
    unstructured = row(
        3,
        "Sol relayed the question",
        kind="state",
        fallback={"unstructured": {"created_at": source_json.get("created_at")}},
    )
    empty = {"rows": [], "total": 0}
    receipt_outcomes = [{"ordinal": i, "disposition": {"admitted": scoped_id(i)}} for i in range(4)]
    receipt_outcomes.append(
        {"ordinal": 4, "disposition": {"dropped": {"compose_rejected": "malformed_time"}}}
    )
    compose_outcomes = [{"ordinal": i, "outcome": "decoded"} for i in range(4)]
    compose_outcomes.append(
        {
            "ordinal": 4,
            "outcome": {
                "rejected": {
                    "reason": "malformed_time",
                    "path": "facts[4].time.value",
                    "detail": None,
                }
            },
        }
    )
    receipt = {
        "schema_generation_id": schema_generation.hex(),
        "detect": {"completed": {"findings": empty}},
        "compose": {
            "completed": {
                "used": empty,
                "unused": empty,
                "outcomes": {"rows": compose_outcomes, "total": 5},
                "opened": {"rows": [], "total": 0, "returned": 0},
            }
        },
        "admit": {
            "completed": {
                "outcomes": {"rows": receipt_outcomes, "total": 5},
                "downgrades": empty,
                "diagnostics": {
                    "rows": [{"ordinal": 4, "kind": "quote_normalized", "path": "facts[4].quote"}]
                    * 2,
                    "total": 2,
                },
            }
        },
    }
    response = memory_inspect_response(
        memory_id,
        text,
        source_json,
        assertion_inspect={
            "assertions": {
                "rows": [total, part, report, unstructured],
                "total": 5,
                "next": "next_assertions",
            },
            "receipt": receipt,
        },
    )
    if case == "retired_text":
        part["fact_text"] = part.pop("text")
    elif case == "float_quantity":
        part_quantity["value"]["quantity"]["value"]["range"]["low"] = float(low)

    rec.responses = [(200, response, {})]
    rejected = {
        "retired_clock": (KeyError, "ingested_at"),
        "retired_text": (KeyError, "text"),
        "float_quantity": (ValueError, "exact decimal string"),
    }
    if case == "retired_clock":
        retired = encode_response(memory_id=memory_id, created_at_unix_nanos=INGESTED_AT)
        del retired["ingested_at"]
        rec.responses = [(200, retired, {})]
        with pytest.raises(KeyError, match="ingested_at"):
            client.encode(text, source_context=source)
        return
    if case in rejected:
        error, message = rejected[case]
        with pytest.raises(error, match=message):
            client.memory_inspect(memory_id, trace=True)
        return

    inspected = client.memory_inspect(
        memory_id, trace=True, limit=4, cursors={"compose_used": "abc"}
    )
    assert (
        rec.requests[-1]["path"]
        == f"/v1/memories/{memory_id}/inspect?compose_used=abc&trace=true&limit=4"
    )
    assert (inspected.memory_id, inspected.text, inspected.source_context) == (
        memory_id,
        text,
        source,
    )
    view = inspected.assertion_inspect
    assert view is not None
    assert (view.assertions.total, view.assertions.next) == (5, "next_assertions")
    total_row, part_row, report_row, unstructured_row = view.assertions.rows
    ids = [AssertionId(memory_id, generation, i) for i in range(4)]
    assert [item.assertion_id for item in view.assertions.rows] == ids
    assert all(item.schema_generation_id == schema_generation for item in view.assertions.rows)
    assert total_row.fallback == "declared"
    assert total_row.predicate is not None and total_row.predicate.resolution == {"declared": 1}
    assert total_row.circumstances[0].value["quantity"].value == {"value": total_value}
    assert part_row.fallback == "open"
    assert part_row.predicate is not None and part_row.predicate.resolution == "open"
    assert part_row.text == part_text and part_row.span == Span(**span(part_text))
    assert part_row.nested is True
    assert [(link.kind, link.target) for link in part_row.links] == [("part_of", ids[0])]
    assert [(item.agent, item.basis, item.span) for item in part_row.attribution] == [
        (step["agent"], step["basis"], Span(**step["span"])) for step in attribution
    ]
    assert [item.slot for item in part_row.circumstances] == [
        item["slot"] for item in circumstances
    ]
    parsed_quantity = next(
        item.value["quantity"] for item in part_row.circumstances if item.slot == "quantity"
    )
    assert parsed_quantity.value == {"range": {"low": low, "high": high}}
    assert parsed_quantity.bound == "at_least"
    assert total_row.circumstances[0].value["quantity"].bound == "exact"
    assert (parsed_quantity.unit.text, parsed_quantity.unit.code, parsed_quantity.property) == (
        "bytes",
        "By",
        "size",
    )
    assert parsed_quantity.subset_of is not None
    assert (parsed_quantity.subset_of.assertion, parsed_quantity.subset_of.ordinal) == (ids[0], 0)
    assert parsed_quantity.spans.value == Span(**span(range_text))
    assert (parsed_quantity.bound, parsed_quantity.inferred, parsed_quantity.derived) == (
        "at_least",
        False,
        False,
    )
    parsed_time = part_row.time
    assert parsed_time is not None
    assert (parsed_time.text, parsed_time.span, parsed_time.value) == (
        time["text"],
        Span(**time["span"]),
        None,
    )
    assert (parsed_time.zone, parsed_time.precision, parsed_time.approximate) == (
        "floating",
        TimePrecision.MINUTE,
        True,
    )
    assert parsed_time.rule == "FREQ=MONTHLY;BYDAY=1MO"
    anchor = parsed_time.anchor
    assert anchor is not None
    assert (anchor.target, anchor.relation, anchor.offset) == (ids[0], "after", {"exact": "PT30M"})
    assert report_row.time is None and report_row.nested is False
    (content,) = report_row.roles
    assert (content.slot, content.value, content.question) == (
        "content",
        {"assertion": ids[1]},
        "whether",
    )
    assert unstructured_row.predicate is None
    assert unstructured_row.fallback["unstructured"].created_at == source.created_at
    assert view.receipt is not None and view.receipt.schema_generation_id == schema_generation
    compose = view.receipt.compose["completed"].outcomes
    assert (compose.total, len(compose.rows)) == (5, 5)
    assert [item.outcome for item in compose.rows] == ["decoded"] * 4 + [
        {"rejected": {"reason": "malformed_time", "path": "facts[4].time.value", "detail": None}},
    ]
    diagnostics = view.receipt.admit["completed"].diagnostics
    assert diagnostics.rows[0] == diagnostics.rows[1]
    assert diagnostics.rows[0].path == "facts[4].quote"
    outcomes = view.receipt.admit["completed"].outcomes
    assert (outcomes.total, len(outcomes.rows)) == (5, 5)
    assert [item.disposition for item in outcomes.rows] == [
        *({"admitted": assertion_id} for assertion_id in ids),
        {"dropped": {"compose_rejected": "malformed_time"}},
    ]


def _inspect_dropped_for(reason: object) -> dict:
    """A traced inspection whose admit stage dropped fact 1 for `reason`."""
    empty = {"rows": [], "total": 0}
    return {
        "memory_id": "42",
        "text": "Halvorsen Freight invoiced Halvorsen Freight",
        "sections": {"links": {"items": [], "total": 0, "truncated": False}},
        "pending": [],
        "assertion_inspect": {
            "assertions": empty,
            "receipt": {
                "schema_generation_id": "ab" * 32,
                "detect": "not_run",
                "compose": "not_run",
                "admit": {
                    "completed": {
                        "outcomes": {
                            "rows": [{"ordinal": 1, "disposition": {"dropped": reason}}],
                            "total": 1,
                        },
                        "downgrades": empty,
                        "diagnostics": empty,
                    }
                },
            },
        },
    }


def test_memory_inspect_reads_a_fact_refused_as_a_self_relation_as_dropped(
    edge: tuple[BrainHttpClient, _Recorder],
) -> None:
    client, rec = edge
    rec.responses = [(200, _inspect_dropped_for("self_relation"), {})]
    inspected = client.memory_inspect("42", trace=True)
    assert inspected.assertion_inspect is not None
    receipt = inspected.assertion_inspect.receipt
    assert receipt is not None
    (row,) = receipt.admit["completed"].outcomes.rows
    assert (row.ordinal, row.disposition) == (1, {"dropped": "self_relation"})


@pytest.mark.parametrize("reason", ["self_reference", "SelfRelation", "", 13, None])
def test_memory_inspect_refuses_an_admission_dropped_for_an_unknown_reason(
    edge: tuple[BrainHttpClient, _Recorder], reason: object
) -> None:
    client, rec = edge
    rec.responses = [(200, _inspect_dropped_for(reason), {})]
    with pytest.raises(ValueError, match=r"admission reason|compose rejection"):
        client.memory_inspect("42", trace=True)


#: Edge kind values no client accepts: an unlisted name, the edge's own
#: ``unknown``, other spellings of a listed name, and non-text values.
_REFUSED_EDGE_KINDS: list[object] = [
    "unknown",
    "refines",
    "Caused",
    "FOLLOWED_BY",
    "followedBy",
    3,
    None,
    ["caused"],
]


def _edge_event_with_kind(kind: object) -> dict[str, object]:
    return {
        "from_kind": "memory",
        "from_id": "5",
        "to_kind": "entity",
        "to_id": "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b",
        "kind": kind,
        "relation_type_id": None,
        "weight": 0.5,
        "relation_id": None,
        "superseded_relation_id": None,
        "origin": "auto_derived",
    }


@pytest.mark.parametrize("kind", get_args(EdgeKind))
def test_every_memory_edge_kind_reads_by_its_name_on_a_recalled_edge(kind: str) -> None:
    edge = RecallEdge.from_dict({"target": "7", "kind": kind, "weight": 0.5})
    assert edge == RecallEdge(target="7", kind=kind, weight=0.5)


@pytest.mark.parametrize("kind", _REFUSED_EDGE_KINDS)
def test_a_recalled_edge_with_an_unlisted_or_misspelled_kind_is_refused(kind: object) -> None:
    with pytest.raises(ValueError, match="invalid response name"):
        RecallEdge.from_dict({"target": "7", "kind": kind, "weight": 0.5})


@pytest.mark.parametrize("kind", get_args(EdgeEventKind))
def test_every_edge_event_kind_reads_by_its_name(kind: str) -> None:
    event = SubscriptionEvent.from_dict(
        {
            "event_type": "edge",
            "memory_id": "5",
            "session_id": None,
            "text": "",
            "kind": "episodic",
            "salience": 0.0,
            "timestamp_unix_nanos": 1,
            "lsn": "2",
            "edge": _edge_event_with_kind(kind),
        }
    )
    assert event.edge == EdgeEvent(
        from_kind="memory",
        from_id="5",
        to_kind="entity",
        to_id="0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b",
        kind=kind,
        relation_type_id=None,
        weight=0.5,
        relation_id=None,
        superseded_relation_id=None,
        origin="auto_derived",
    )


@pytest.mark.parametrize("kind", [*_REFUSED_EDGE_KINDS, "Mentions", "RELATION"])
def test_an_edge_event_with_an_unlisted_or_misspelled_kind_is_refused(kind: object) -> None:
    with pytest.raises(ValueError, match="invalid response name"):
        EdgeEvent.from_dict(_edge_event_with_kind(kind))


_ENTITY_ID = "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b"


def _edge_end_id(kind: str) -> str:
    return "5" if kind == "memory" else _ENTITY_ID


@pytest.mark.parametrize("from_kind", get_args(EdgeEndKind))
@pytest.mark.parametrize("to_kind", get_args(EdgeEndKind))
def test_every_edge_end_kind_reads_by_its_name(from_kind: str, to_kind: str) -> None:
    event = EdgeEvent.from_dict(
        {
            **_edge_event_with_kind("supports"),
            "from_kind": from_kind,
            "from_id": _edge_end_id(from_kind),
            "to_kind": to_kind,
            "to_id": _edge_end_id(to_kind),
        }
    )
    assert (event.from_kind, event.to_kind) == (from_kind, to_kind)
    assert (event.from_id, event.to_id) == (_edge_end_id(from_kind), _edge_end_id(to_kind))


def test_the_edge_end_kinds_are_memory_and_entity() -> None:
    assert get_args(EdgeEndKind) == ("memory", "entity")


@pytest.mark.parametrize("origin", get_args(EdgeOrigin))
def test_every_edge_origin_reads_by_its_name(origin: str) -> None:
    event = EdgeEvent.from_dict({**_edge_event_with_kind("supports"), "origin": origin})
    assert event.origin == origin


def test_the_edge_origins_are_explicit_and_auto_derived() -> None:
    assert get_args(EdgeOrigin) == ("explicit", "auto_derived")


#: End-kind and origin values no client accepts: the retired ``unknown``, an
#: unlisted name, other spellings of a listed name, and non-text values.
_REFUSED_EDGE_NAMES: list[object] = ["unknown", "statement", 0, None, ["memory"]]


@pytest.mark.parametrize("end", ["from_kind", "to_kind"])
@pytest.mark.parametrize("value", [*_REFUSED_EDGE_NAMES, "Memory", "ENTITY"])
def test_an_edge_event_with_an_unlisted_or_misspelled_end_kind_is_refused(
    end: str, value: object
) -> None:
    with pytest.raises(ValueError, match="invalid response name"):
        EdgeEvent.from_dict({**_edge_event_with_kind("supports"), end: value})


@pytest.mark.parametrize("value", [*_REFUSED_EDGE_NAMES, "Explicit", "autoDerived", "AUTO_DERIVED"])
def test_an_edge_event_with_an_unlisted_or_misspelled_origin_is_refused(value: object) -> None:
    with pytest.raises(ValueError, match="invalid response name"):
        EdgeEvent.from_dict({**_edge_event_with_kind("supports"), "origin": value})


@pytest.mark.parametrize(
    ("field", "value", "message"),
    [
        ("from_id", 5, "edge from_id must be an unsigned 128-bit decimal string"),
        ("from_id", "-5", "edge from_id must be an unsigned 128-bit decimal string"),
        ("from_id", "05", "edge from_id must be an unsigned 128-bit decimal string"),
        ("from_id", str(1 << 128), "edge from_id must be an unsigned 128-bit decimal string"),
        ("from_id", _ENTITY_ID, "edge from_id must be an unsigned 128-bit decimal string"),
        ("to_id", "5", "edge to_id must be a lowercase hyphenated UUID"),
        ("to_id", _ENTITY_ID.upper(), "edge to_id must be a lowercase hyphenated UUID"),
        ("to_id", _ENTITY_ID.replace("-", ""), "edge to_id must be a lowercase hyphenated UUID"),
        ("to_id", f"{{{_ENTITY_ID}}}", "edge to_id must be a lowercase hyphenated UUID"),
        ("to_id", None, "edge to_id must be a lowercase hyphenated UUID"),
        ("weight", "0.5", "edge weight must be a finite number"),
        ("weight", True, "edge weight must be a finite number"),
        ("weight", None, "edge weight must be a finite number"),
        ("weight", float("inf"), "edge weight must be a finite number"),
        ("weight", float("nan"), "edge weight must be a finite number"),
        ("relation_type_id", -1, "edge relation_type_id must be an unsigned 32-bit integer"),
        ("relation_type_id", 1 << 32, "edge relation_type_id must be an unsigned 32-bit integer"),
        ("relation_type_id", "7", "edge relation_type_id must be an unsigned 32-bit integer"),
        ("relation_type_id", 7.0, "edge relation_type_id must be an unsigned 32-bit integer"),
        ("relation_type_id", True, "edge relation_type_id must be an unsigned 32-bit integer"),
    ],
)
def test_an_edge_event_with_a_malformed_field_is_refused(
    field: str, value: object, message: str
) -> None:
    with pytest.raises(ValueError, match=f"^{message}$"):
        EdgeEvent.from_dict({**_edge_event_with_kind("relation"), field: value})


def test_an_edge_event_reads_its_relation_type_and_whole_number_weight() -> None:
    event = EdgeEvent.from_dict(
        {**_edge_event_with_kind("relation"), "relation_type_id": (1 << 32) - 1, "weight": 1}
    )
    assert (event.relation_type_id, event.weight) == ((1 << 32) - 1, 1.0)
    assert isinstance(event.weight, float)


def test_the_memory_edge_kinds_are_the_edge_event_kinds_without_mentions_and_relations() -> None:
    assert set(get_args(EdgeEventKind)) - set(get_args(EdgeKind)) == {"mentions", "relation"}
    assert set(get_args(EdgeKind)) < set(get_args(EdgeEventKind))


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
        "subject_name": "Ada Lovelace",
        "subject_kind": "person",
        "predicate": "born_in",
        "object": obj,
        "object_name": None,
        "object_kind": None,
        "polarity": "positive",
        "evidence": [],
        "confidence": 0.9,
        "state": "current",
        "event_at_unix_nanos": 1,
        "valid_from_unix_nanos": 2,
        "valid_to_unix_nanos": 3,
        "tombstoned": False,
        "assertion_times": [],
    }


def test_statement_detail_names_its_entity_endpoints(edge) -> None:
    client, rec = edge
    statement = _statement_with({"kind": "entity", "id": "ent-2"}) | {
        "object_name": "London",
        "object_kind": "place",
    }
    rec.responses = [(200, statement, {}), (200, {"statements": [statement], "count": 1}, {})]

    out = client.get_statement("stmt-1")
    assert (out.subject_name, out.subject_kind) == ("Ada Lovelace", "person")
    assert (out.object_name, out.object_kind) == ("London", "place")
    listed = client.list_statements().statements[0]
    assert (listed.subject_name, listed.object_name) == ("Ada Lovelace", "London")


def test_statement_detail_reads_unknown_endpoint_names_as_none(edge) -> None:
    client, rec = edge
    statement = _statement_with({"kind": "value", "value": {"type": "integer", "value": 1815}})
    rec.responses = [(200, statement | {"subject_name": None, "subject_kind": None}, {})]

    out = client.get_statement("stmt-1")
    assert (out.subject_name, out.subject_kind, out.object_name, out.object_kind) == (
        None,
        None,
        None,
        None,
    )


def _resolve_result(**overrides: object) -> dict:
    return {
        "outcome": "resolved",
        "tier": "exact",
        "confidence": 1.0,
        "entity_id": "ent-1",
        "candidate_ids": [],
    } | overrides


def test_resolve_entity_decodes_a_bound_id_or_ranked_candidates(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, _resolve_result(), {}),
        (
            200,
            _resolve_result(
                outcome="ambiguous", tier="fuzzy", entity_id=None, candidate_ids=["ent-2", "ent-1"]
            ),
            {},
        ),
    ]

    exact = client.resolve_entity("Acme Corp")
    assert (exact.outcome, exact.tier, exact.confidence) == ("resolved", "exact", 1.0)
    assert (exact.entity_id, exact.candidate_ids) == ("ent-1", [])
    ambiguous = client.resolve_entity("Acme")
    assert (ambiguous.outcome, ambiguous.tier) == ("ambiguous", "fuzzy")
    assert (ambiguous.entity_id, ambiguous.candidate_ids) == (None, ["ent-2", "ent-1"])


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
                "open_label": None,
                "symmetric": False,
                "evidence": {
                    "count": 1,
                    "sources": [{"memory_id": "42", "assertion_id": None}],
                    "assertion_times": [],
                },
                "from_entity": "ent-1",
                "from_name": "Ada Lovelace",
                "from_kind": "person",
                "to_entity": "ent-2",
                "to_name": None,
                "to_kind": None,
                "record": {
                    "confidence": 0.9,
                    "valid_from_unix_nanos": 1,
                    "valid_to_unix_nanos": 0,
                    "tombstoned": False,
                    # The blob a supersede would otherwise drop, read back as hex.
                    "properties": "0badc0de",
                    "version": 2,
                    "superseded_by": None,
                    "supersedes": "rel-1",
                    "chain_root": "rel-1",
                    "extractor_id": 4,
                    "extracted_at_unix_nanos": 77,
                    "tombstoned_at_unix_nanos": 0,
                },
                "polarity": "negative",
                "modality": "scheduled",
                "recurrence": "single",
            },
            {},
        )
    ]
    rel = client.get_relation("rel-2")
    record = rel.record
    assert (rel.from_name, rel.from_kind) == ("Ada Lovelace", "person")
    assert (rel.to_name, rel.to_kind) == (None, None)
    assert rel.evidence == RelationEvidence(1, [RelationSource("42", None)], ())
    assert record.properties == "0badc0de"
    assert (record.version, record.supersedes, record.superseded_by) == (2, "rel-1", None)
    assert record.chain_root == "rel-1"
    assert (record.extractor_id, record.extracted_at_unix_nanos) == (4, 77)
    assert record.tombstoned_at_unix_nanos == 0
    assert (rel.polarity, rel.modality) == (Polarity.NEGATIVE, Modality.SCHEDULED)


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
        "time",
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


def test_recall_sends_only_the_said_at_bounds_it_names(edge) -> None:
    client, rec = edge
    rec.responses = [(200, recall_response(), {}), (200, recall_response(), {})]
    client.recall("anything", time_window=RecallTimeWindow.range(from_unix_nanos=-5))
    client.recall("anything", time_window=RecallTimeWindow.reference(1_700_000_000_000_000_000))
    assert [request["body"]["time_window"] for request in rec.requests] == [
        {"from_unix_nanos": -5},
        {"reference_unix_nanos": 1_700_000_000_000_000_000},
    ]


@pytest.mark.parametrize("bound", ["exact", "approximate", "at_least", "at_most"])
def test_a_quantity_names_how_its_amount_bounds_the_value(bound) -> None:
    quantity = {
        "value": {"value": "3"},
        "unit": {"text": "doses", "code": None},
        "property": "count",
        "of": None,
        "bound": bound,
        "subset_of": None,
        "inferred": False,
        "derived": False,
        "spans": {"value": None, "unit": None, "of": None},
    }
    assert Quantity.from_dict(quantity).bound == bound


def test_a_quantity_with_an_unknown_bound_is_refused() -> None:
    quantity = {
        "value": {"value": "3"},
        "unit": {"text": "doses", "code": None},
        "property": "count",
        "of": None,
        "bound": "roughly",
        "subset_of": None,
        "inferred": False,
        "derived": False,
        "spans": {"value": None, "unit": None, "of": None},
    }
    with pytest.raises(ValueError, match="quantity bound"):
        Quantity.from_dict(quantity)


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
                            "lane": "semantic",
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
                            "lane": "hype",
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
                        "before": 3,
                        "after_salience": 2,
                        "after_type": 2,
                        "after_temporal": 2,
                        "after_confidence": 2,
                        "after_tombstone": 2,
                        "after_supersession": 1,
                        "after_as_of": 1,
                        "after_summary": 1,
                        "after_limit": 1,
                        "dropped_by_salience": [{"kind": "memory", "id": "9"}],
                        "dropped_by_type": [],
                        "dropped_by_temporal": [],
                        "dropped_by_confidence": [],
                        "dropped_by_tombstone": [],
                        "dropped_by_supersession": [item],
                        "dropped_by_as_of": [],
                        "dropped_by_summary": [],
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
                    "occurrence": {
                        "seeds": 2,
                        "admissions": 1,
                        "reached": 3,
                        "visited": 9,
                        "cap": "peers",
                        "hop": {
                            "reads": 4,
                            "hubs_skipped": 0,
                            "steps_rejected_by_witness": 1,
                            "paths": [
                                {
                                    "seed": "7",
                                    "r1": "07070707-0707-0707-0707-070707070707",
                                    "entity": "08080808-0808-0808-0808-080808080808",
                                    "r2": None,
                                    "target": "8",
                                    "path_score": 0.25,
                                    "depth": 2,
                                    "admitted": True,
                                }
                            ],
                        },
                    },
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
                        "omitted_evidence": ["sets"],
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
                        "semantic_unavailable": True,
                    },
                    "walk": {
                        "depths": [
                            {
                                "rows_allowed": 64,
                                "rows_read": 3,
                                "states_expanded": 1,
                                "pruned": 0,
                                "truncated": 1,
                            }
                        ],
                        "refused": {
                            "superseded": 1,
                            "denied": 0,
                            "modality": 2,
                            "unbound": 0,
                            "not_admitted": 0,
                            "out_of_window": 1,
                        },
                        "cycles_skipped": 0,
                        "witness_rejects": 1,
                        "stop": {"reason": "a_future_stop", "depth": 2},
                        "reads": 3,
                        "elapsed_us": 420,
                        "slowest_read_us": 180,
                        "paths": [{"complete": False, "reserved": 0}],
                    },
                },
            ),
            {},
        )
    ]
    out = client.recall("what colour", include_trace=True)
    assert out.trace is not None
    assert out.trace.diagnostics.graph_seed_ids == ["340282366920938463463374607431768211455"]
    assert out.trace.diagnostics.omitted_evidence == ["sets"]
    occurrence = out.trace.occurrence
    assert (occurrence.admissions, occurrence.reached) == (1, 3)
    (path,) = occurrence.hop.paths
    assert (path.seed, path.target, path.r2, path.depth, path.admitted) == ("7", "8", None, 2, True)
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
    assert trace.filter_chain.after_salience == 2
    assert trace.filter_chain.dropped_by_salience[0].id == "9"
    assert [retriever.lane for retriever in trace.retrievers] == ["semantic", "hype"]
    assert trace.filter_chain.dropped_by_supersession[0].kind == "statement"
    assert trace.fusion is not None
    assert trace.fusion.items[0].memory_id == str(2**128 - 1)
    assert trace.fusion.items[0].lane_scores[0].retriever == "lexical"
    assert trace.assembly.statement_sourced[0].statement_id == item["id"]
    assert trace.assembly.projector_dropped[0].cause == "duplicate_memory"
    assert trace.resolution.outcome == "not_declared"
    assert trace.resolution.gaps[0].reason is None
    assert (trace.embed.query_hedge_fired, trace.embed.query_hedge_won) == (True, True)
    assert trace.embed.semantic_unavailable is True
    walk = trace.walk
    assert walk is not None
    assert walk.depths == [RecallTraceWalkDepth(64, 3, 1, 0, 1)]
    assert walk.refused == RecallTraceWalkRefusals(1, 0, 2, 0, 0, 1)
    assert (walk.cycles_skipped, walk.witness_rejects, walk.reads) == (0, 1, 3)
    assert walk.stop == RecallTraceWalkStop("unknown", 2)
    assert (walk.elapsed_us, walk.slowest_read_us) == (420, 180)
    assert walk.paths == [RecallTraceWalkPath(complete=False, reserved=0)]


def test_a_walk_that_ran_out_of_states_reads_its_stop_as_none() -> None:
    walk = RecallTraceWalk.from_dict(
        {
            "depths": [],
            "refused": {
                "superseded": 0,
                "denied": 0,
                "modality": 0,
                "unbound": 0,
                "not_admitted": 0,
                "out_of_window": 0,
            },
            "cycles_skipped": 0,
            "witness_rejects": 0,
            "stop": None,
            "reads": 0,
            "elapsed_us": 0,
            "slowest_read_us": 0,
            "paths": [],
        }
    )
    assert walk.stop is None


def test_a_trace_without_hedge_fields_reads_them_as_false() -> None:
    embed = RecallTraceEmbed.from_dict(
        {
            "cue_latency_ms": 1.0,
            "query_latency_ms": 2.0,
            "query_reused_cue": False,
            "semantic_unavailable": False,
        }
    )
    assert (embed.query_hedge_fired, embed.query_hedge_won) == (False, False)
    assert embed.semantic_unavailable is False


def test_recall_names_the_pipeline_part_it_was_read_without(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, recall_response(degraded="semantic_unavailable"), {}),
        (200, recall_response(degraded="graph_walk"), {}),
        (200, recall_response(degraded="a_part_from_tomorrow"), {}),
        (200, recall_response(), {}),
    ]
    assert client.recall("kettle").degraded == "semantic_unavailable"
    assert client.recall("kettle").degraded == "graph_walk"
    assert client.recall("kettle").degraded == "unknown"
    assert client.recall("kettle").degraded is None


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
        (200, {"data": [], "meta": ids}, {}),
        (200, {**ids, "session_id": "7", "existed": True, "memories_forgotten": 0}, {}),
    ]
    me = client.whoami()
    assert (me.space_id, me.space) == ("s", "notes")
    assert not hasattr(me, "brain_space_id")
    for result in (
        client.create_session(7),
        client.list_sessions().meta,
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
    "base_url_allowed": True,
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


def test_routes_that_refuse_a_body_are_sent_none(edge) -> None:
    client, rec = edge
    rec.responses = [
        (200, {"space_id": "s", "existed": False, "memories_forgotten": 0}, {}),
        (200, {"deleted": False}, {}),
    ]
    client.delete_space()
    client.delete_llm_credential()
    assert [r["method"] for r in rec.requests] == ["DELETE", "DELETE"]
    for request in rec.requests:
        assert request["raw"] == "", request["path"]
        assert request["content_type"] is None, request["path"]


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
        (200, {"data": [summary], "meta": {"cross_shard_complete": True}}, {}),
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
    assert client.list_spaces().data[0].space_id == "s"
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


def test_a_live_feed_loss_frame_decodes_and_the_feed_continues(edge) -> None:
    client, rec = edge
    headers = {"content-type": "text/event-stream"}
    restored = 'event: restored\nid: cursor-43\ndata: {"memory_id": "42"}\n\n'
    notice = 'event: live_lagged\nid: cursor-42\ndata: {"missed": "7"}\n\n'
    rec.responses = [(200, notice + restored, headers)]

    with client.subscribe() as feed:
        assert list(feed) == [LiveLaggedEvent("cursor-42", 7), RestoredEvent("cursor-43", "42")]
        assert feed.last_event_id == "cursor-43"

    for invalid, field in [
        ('event: live_lagged\ndata: {"missed": "7"}\n\n', "cursor"),
        ('event: live_lagged\nid: cursor-44\ndata: {"missed": 7}\n\n', "missed"),
    ]:
        rec.responses = [(200, restored + invalid, headers)]
        with client.subscribe() as feed:
            assert next(feed) == RestoredEvent("cursor-43", "42")
            with pytest.raises(SubscriptionDecodeError, match=rf"live_lagged: .*{field}"):
                next(feed)
            assert feed.last_event_id == "cursor-43"


def test_a_whoami_without_a_slug_names_the_space_by_its_id(edge) -> None:
    client, rec = edge
    body = _minimal_body_for("/v1/whoami") | {"space": "s"}
    rec.responses = [(200, body, {})]
    me = client.whoami()
    assert me.space == me.space_id == "s"


def test_the_credential_timestamp_is_unix_nanos(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            _CREDENTIAL
            | {
                "created_at_unix_nanos": 1_765_000_000_000_000_000,
                "base_url_allowed": False,
            },
            {},
        )
    ]
    credential = client.get_llm_credential()
    assert credential.created_at_unix_nanos == 1_765_000_000_000_000_000
    assert credential.base_url == _CREDENTIAL["base_url"]
    assert credential.base_url_allowed is False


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


_FEEDBACK_REFUSAL = {
    "type": "about:blank",
    "title": "Bad Request",
    "status": 400,
    "code": "request.invalid",
    "detail": "items: must hold 1 to 64 distinct memories",
    "instance": "/v1/memories/feedback",
    "trace_id": "trace-1",
}


def test_memory_feedback(edge) -> None:
    client, rec = edge
    client = client.with_idempotency_key("feedback-42")
    wide = str((1 << 128) - 1)
    rec.responses = [
        (503, {"code": "engine.unavailable", "detail": "shard restarting"}, {}),
        (
            200,
            '{"recorded":1,"unknown":["' + wide + '"],'
            '"wrong_claims":["0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b"],'
            '"recorded_at_unix_nanos":1792843455566064875}',
            {},
        ),
        (
            200,
            {"recorded": 1, "unknown": [42], "wrong_claims": [], "recorded_at_unix_nanos": 1},
            {},
        ),
        (400, _FEEDBACK_REFUSAL, {"content-type": "application/problem+json"}),
    ]
    items = [
        MemoryFeedbackItem("42", MemoryFeedbackVerdict.USED),
        MemoryFeedbackItem(
            wide, MemoryFeedbackVerdict.WRONG, "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b"
        ),
        MemoryFeedbackItem("7", MemoryFeedbackVerdict.NOT_USED),
    ]

    result = client.memory_feedback(items)
    assert result.recorded == 1
    assert result.unknown == [wide]
    assert result.wrong_claims == ["0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b"]
    assert result.recorded_at_unix_nanos == 1792843455566064875
    with pytest.raises(ValueError, match="unknown"):
        client.memory_feedback(items)
    with pytest.raises(BrainHttpError) as exc:
        client.memory_feedback([])
    assert (exc.value.status, exc.value.code) == (400, "request.invalid")
    assert exc.value.message.startswith("items:")

    assert len(rec.requests) == 4, "the 503 is retried and the 400 is not"
    for request in rec.requests:
        assert (request["method"], request["path"]) == ("POST", "/v1/memories/feedback")
        assert request["idempotency_key"] == "feedback-42"
    expected = {
        "items": [
            {"memory_id": "42", "verdict": "used"},
            {
                "memory_id": wide,
                "verdict": "wrong",
                "statement_id": "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b",
            },
            {"memory_id": "7", "verdict": "not_used"},
        ]
    }
    assert rec.requests[0]["body"] == expected
    assert rec.requests[1]["body"] == expected
    assert rec.requests[3]["body"] == {"items": []}


def test_memory_feedback_without_a_key_mints_one_per_call(edge) -> None:
    client, rec = edge
    reply = {"recorded": 1, "unknown": [], "wrong_claims": [], "recorded_at_unix_nanos": 1}
    rec.responses = [
        (503, {"code": "engine.unavailable", "detail": "shard restarting"}, {}),
        (200, reply, {}),
        (200, reply, {}),
    ]
    items = [MemoryFeedbackItem("42", MemoryFeedbackVerdict.USED)]
    client.memory_feedback(items)
    client.memory_feedback(items)

    keys = [request["idempotency_key"] for request in rec.requests]
    assert len(keys) == 3
    assert all(keys)
    assert keys[0] == keys[1], "a retry repeats its call's key"
    assert keys[1] != keys[2], "a new call is a new write"


def test_list_memory_speakers(edge) -> None:
    client, rec = edge
    rec.responses = [
        (
            200,
            {"data": [{"name": "Ada"}, {"name": "Grace Hopper"}], "meta": {"next_cursor": "0a1b"}},
            {},
        ),
        (200, {"data": [], "meta": {}}, {}),
        (
            400,
            {
                "type": "about:blank",
                "title": "Bad Request",
                "status": 400,
                "code": "request.invalid",
                "detail": "limit: must be in 1..=100",
                "instance": "/v1/memories/speakers",
                "trace_id": "trace-1",
            },
            {"content-type": "application/problem+json"},
        ),
    ]

    page = client.list_memory_speakers(limit=2, cursor="ff00")
    assert page.data == [MemorySpeaker("Ada"), MemorySpeaker("Grace Hopper")]
    assert page.meta.next_cursor == "0a1b"
    last = client.list_memory_speakers()
    assert last.data == []
    assert last.meta.next_cursor is None
    with pytest.raises(BrainHttpError) as exc:
        client.list_memory_speakers(limit=0)
    assert (exc.value.status, exc.value.code) == (400, "request.invalid")

    assert [(r["method"], r["path"]) for r in rec.requests] == [
        ("GET", "/v1/memories/speakers?limit=2&cursor=ff00"),
        ("GET", "/v1/memories/speakers"),
        ("GET", "/v1/memories/speakers?limit=0"),
    ]
    assert all(r["idempotency_key"] is None for r in rec.requests)


_SESSION_ROW = {
    "session_id": "7",
    "created_at_unix_nanos": 1,
    "last_active_unix_nanos": 2,
    "title": None,
    "memory_count": 3,
}
_SPACE_ROW = {
    "space_id": "s",
    "created_at_unix_nanos": 1,
    "last_active_unix_nanos": 2,
    "memory_count": 3,
    "session_count": 4,
}
_ENTITY_TYPE_ROW = {
    "entity_type_id": 1,
    "type_qname": "org:Person",
    "declared": True,
    "created_at_unix_nanos": 5,
}
_EXTRACTOR_ROW = {
    "extractor_id": 7,
    "namespace": "org",
    "name": "org.default",
    "kind": "llm",
    "schema_version": 1,
    "created_at_unix_nanos": 5,
}


@pytest.mark.parametrize(
    ("method", "path", "row", "meta"),
    [
        ("list_sessions", "/v1/sessions", _SESSION_ROW, {"space_id": "s"}),
        ("list_spaces", "/v1/spaces", _SPACE_ROW, {"cross_shard_complete": False}),
        ("list_entity_types", "/v1/entity-types", _ENTITY_TYPE_ROW, {}),
        ("list_extractors", "/v1/extractors", _EXTRACTOR_ROW, {}),
    ],
)
def test_list_routes_page_by_cursor(edge, method, path, row, meta) -> None:
    client, rec = edge
    rec.responses = [
        (200, {"data": [row], "meta": {**meta, "next_cursor": "0a1b"}}, {}),
        (200, {"data": [], "meta": meta}, {}),
    ]
    page = getattr(client, method)(limit=1, cursor="ff00")
    assert len(page.data) == 1
    assert page.meta.next_cursor == "0a1b"
    last = getattr(client, method)()
    assert last.data == []
    assert last.meta.next_cursor is None
    assert [(r["method"], r["path"]) for r in rec.requests] == [
        ("GET", f"{path}?limit=1&cursor=ff00"),
        ("GET", path),
    ]
    assert all(r["idempotency_key"] is None for r in rec.requests)


def test_list_spaces_filters_by_comma_joined_ids(edge) -> None:
    client, rec = edge
    page = {"data": [], "meta": {"cross_shard_complete": True}}
    rec.responses = [(200, page, {}), (200, page, {})]
    client.list_spaces(limit=2, cursor="ff", ids=["a", "b"])
    client.list_spaces(limit=2, ids=[])
    assert [(r["method"], r["path"]) for r in rec.requests] == [
        ("GET", "/v1/spaces?limit=2&cursor=ff&ids=a%2Cb"),
        ("GET", "/v1/spaces?limit=2"),
    ]
    with pytest.raises(BrainHttpError, match="at most 200 space IDs"):
        client.list_spaces(ids=[f"s{i}" for i in range(201)])
    assert len(rec.requests) == 2


def test_list_route_rows_and_meta_decode() -> None:
    sessions = ListSessionsResult.from_dict({"data": [_SESSION_ROW], "meta": {"space_id": "s"}})
    assert (sessions.data[0].session_id, sessions.data[0].memory_count) == (7, 3)
    assert sessions.meta == ListSessionsMeta(space_id="s", next_cursor=None)
    spaces = ListSpacesResult.from_dict(
        {"data": [_SPACE_ROW], "meta": {"next_cursor": "ab", "cross_shard_complete": True}}
    )
    assert spaces.data[0].session_count == 4
    assert spaces.meta == ListSpacesMeta(next_cursor="ab", cross_shard_complete=True)
    types = ListEntityTypesResult.from_dict({"data": [_ENTITY_TYPE_ROW], "meta": {}})
    assert types.data[0].type_qname == "org:Person"
    assert types.meta == ListEntityTypesMeta(next_cursor=None)
    extractors = ListExtractorsResult.from_dict(
        {"data": [_EXTRACTOR_ROW], "meta": {"next_cursor": "01"}}
    )
    assert extractors.data[0].kind == "llm"
    assert extractors.meta == ListExtractorsMeta(next_cursor="01")


@pytest.mark.parametrize(
    ("result", "body", "field"),
    [
        (ListSessionsResult, {"data": [], "meta": {}}, "meta.space_id"),
        (ListSessionsResult, {"sessions": [], "space_id": "s"}, "meta"),
        (
            ListSpacesResult,
            {"data": [], "meta": {"next_cursor": "ab"}},
            "meta.cross_shard_complete",
        ),
        (ListSpacesResult, {"spaces": [], "cross_shard_complete": True}, "meta"),
        (ListEntityTypesResult, {"data": [], "meta": {"next_cursor": 5}}, "meta.next_cursor"),
        (ListEntityTypesResult, {"items": [], "total": 0}, "meta"),
        (ListExtractorsResult, {"data": {}, "meta": {}}, "data"),
        (ListExtractorsResult, {"data": [], "meta": []}, "meta"),
    ],
)
def test_list_route_malformed_page_is_refused(result, body, field) -> None:
    with pytest.raises(ValueError, match=field):
        result.from_dict(body)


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
        session=9007199254740993,
        source_context=SourceContext(creator="Ada"),
        client_request_id="request-1",
    )
    assert rec.requests[0]["method"] == "POST"
    assert rec.requests[0]["path"] == "/v1/memories/42%2F43/supersede"
    assert rec.requests[0]["body"] == {
        "text": "replacement",
        "session": "9007199254740993",
        "source_context": {"creator": "Ada"},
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
    assert detail.pipeline.halted is True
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
    assert (group.count, group.count_exact) == (2, True)
    assert group.next_cursor == "next/related+"
    assert group.items[0].session_id == 9007199254740993
    assert group.items[0].via == ["entity-1", "pair-2"]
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


def test_relation_list_rows_share_one_shape(edge) -> None:
    """A directly written relation and one projected from assertions decode
    from one row shape: identity, evidence and record are always present."""
    client, rec = edge
    record = {
        "confidence": 0.5,
        "valid_from_unix_nanos": 0,
        "valid_to_unix_nanos": 0,
        "tombstoned": False,
        "properties": None,
        "version": 1,
        "superseded_by": None,
        "supersedes": None,
        "chain_root": "rel-1",
        "extractor_id": 0,
        "extracted_at_unix_nanos": 1,
        "tombstoned_at_unix_nanos": 0,
    }
    written = {
        "relation_id": "rel-1",
        "relation_type": "works_at",
        "open_label": None,
        "symmetric": False,
        "evidence": {
            "count": 1,
            "sources": [{"memory_id": "41", "assertion_id": None}],
            "assertion_times": [],
        },
        "from_entity": "ent-1",
        "from_name": "Ada Lovelace",
        "from_kind": "person",
        "to_entity": "ent-2",
        "to_name": "Analytical Engine",
        "to_kind": None,
        "polarity": "positive",
        "modality": "actual",
        "recurrence": "single",
        "record": record,
    }
    projected = {
        "relation_id": "rel-2",
        "relation_type": "brain:related_to",
        "open_label": {
            "text": "works alongside",
            "definition": "collaborate with on assigned work",
            "role": {"slot": "participant"},
            "predicate_id": 9,
        },
        "symmetric": True,
        "evidence": {
            "count": 4,
            "sources": [
                {
                    "memory_id": "42",
                    "assertion_id": {"memory_id": "42", "generation": "1", "ordinal": 2},
                },
                {"memory_id": "43", "assertion_id": None},
            ],
            "assertion_times": [],
        },
        "from_entity": "ent-1",
        "from_name": "Ada Lovelace",
        "from_kind": "person",
        "to_entity": "ent-3",
        "to_name": None,
        "to_kind": None,
        "polarity": "positive",
        "modality": "actual",
        "recurrence": "recurring",
        "record": record | {"chain_root": "rel-2"},
    }
    assert written.keys() == projected.keys()
    rec.responses = [(200, {"relations": [written, projected], "count": 2}, {})]
    stored, open_relation = client.list_relations("ent-1").relations
    assert (stored.to_name, stored.to_kind) == ("Analytical Engine", None)
    assert (open_relation.from_name, open_relation.to_name) == ("Ada Lovelace", None)
    assert stored.record.chain_root == "rel-1" and stored.symmetric is False
    assert open_relation.symmetric is True
    assert open_relation.open_label == OpenRelationLabel(
        "works alongside", "collaborate with on assigned work", RelationRole("participant"), 9
    )
    assert open_relation.evidence.count == 4
    assert [source.assertion_id for source in open_relation.evidence.sources] == [
        AssertionId("42", 1, 2),
        None,
    ]

    rec.responses = [(200, {"relations": [projected | {"record": None}], "count": 1}, {})]
    with pytest.raises((TypeError, AttributeError, KeyError)):
        client.list_relations("ent-1")


def test_http_inspected_question_carries_asked_and_how_each_referent_was_decided() -> None:
    def filler(reference: object) -> dict:
        return {
            "slot": "subject",
            "value": {"literal": "she"},
            "citation": {"span": {"start": 0, "end": 3}},
            "schema_role": None,
            "reference": reference,
        }

    references = [
        {
            "span": {"start": 0, "end": 1},
            "label": "speaker",
            "resolution": {"basis": "declared", "agent": "creator"},
        },
        {"span": None, "label": "named", "resolution": {"basis": "composer"}},
        {
            "span": {"start": 0, "end": 3},
            "label": "named",
            "resolution": {"basis": "identity", "rule": "short_form"},
        },
        {
            "span": {"start": 0, "end": 3},
            "label": "described",
            "resolution": {"basis": "generic"},
        },
        {"span": None, "label": "a_future_label", "resolution": {"basis": "composer"}},
        None,
    ]
    row = AssertionInspectRow.from_dict(
        {
            "assertion_id": {"memory_id": "9", "generation": "1", "ordinal": 0},
            "schema_generation_id": "00" * 32,
            "text": "Did she adopt the dog?",
            "span": {"start": 0, "end": 22},
            "kind": "event",
            "predicate": None,
            "roles": [filler(reference) for reference in references],
            "circumstances": [],
            "polarity": "positive",
            "modality": "asked",
            "recurrence": "single",
            "attribution": [],
            "links": [],
            "nested": False,
            "fallback": "open",
        }
    )
    assert row.modality is Modality.ASKED
    assert [role.reference for role in row.roles] == [
        FillerReference(Span(0, 1), "speaker", {"basis": "declared", "agent": "creator"}),
        FillerReference(None, "named", {"basis": "composer"}),
        FillerReference(Span(0, 3), "named", {"basis": "identity", "rule": "short_form"}),
        FillerReference(Span(0, 3), "described", {"basis": "generic"}),
        FillerReference(None, "unknown", {"basis": "composer"}),
        None,
    ]


def test_a_filler_reference_with_an_unrecognised_basis_is_refused() -> None:
    with pytest.raises(ValueError, match="a_future_basis"):
        FillerReference.from_dict(
            {"span": None, "label": "named", "resolution": {"basis": "a_future_basis"}}
        )
