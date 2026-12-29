"""What the HTTP client puts on the wire for a request's scope and its entity
type filter, and how it reads a recall hit's scores (offline, in-process
server)."""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from http_responses import memory_hit, put_llm_credential_response, recall_response

import brain_db_sdk
from brain_db_sdk.http import (
    BrainHttpClient,
    BrainHttpError,
    KnownExact,
    KnownUnknown,
    MemoryKindCounts,
    MemoryResult,
    SpaceCounts,
    SpaceState,
    StoreClassBytes,
    is_space_forbidden,
    is_space_invalid,
    is_space_limit_reached,
    is_space_not_applicable,
    is_space_not_found,
    is_space_required,
)
from brain_db_sdk.wire.types import LifecycleFailureCause, LifecycleStage

EMPTY_RECALL = recall_response()


class _Recorder:
    def __init__(self) -> None:
        self.requests: list[dict] = []
        self.reply: dict = {}


@pytest.fixture
def served() -> Iterator[tuple[_Recorder, str]]:
    rec = _Recorder()

    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *_args) -> None:
            pass

        def _handle(self) -> None:
            length = int(self.headers.get("content-length") or 0)
            raw = self.rfile.read(length) if length else b""
            rec.requests.append(
                {
                    "path": self.path,
                    "headers": {k.lower(): v for k, v in self.headers.items()},
                    "body": json.loads(raw) if raw else None,
                }
            )
            payload = json.dumps(rec.reply).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        do_GET = do_POST = do_PUT = do_DELETE = _handle

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield rec, f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


# --- entity type filter ---------------------------------------------------


def test_list_entities_sends_type_id(served: tuple[_Recorder, str]) -> None:
    rec, base = served
    rec.reply = {"entities": [], "count": 0}
    BrainHttpClient("brain_test", base).list_entities(type_id=7, limit=2)
    assert rec.requests[0]["path"] == "/v1/entities?type_id=7&limit=2"


def test_create_entity_sends_entity_type_id(served: tuple[_Recorder, str]) -> None:
    rec, base = served
    rec.reply = {"entity_id": "1", "created": True}
    BrainHttpClient("brain_test", base).create_entity(entity_type_id=7, canonical_name="Ada")
    body = rec.requests[0]["body"]
    assert body["entity_type_id"] == 7
    assert "type_id" not in body


def test_create_entity_sends_aliases_and_names_no_subject(
    served: tuple[_Recorder, str],
) -> None:
    rec, base = served
    rec.reply = {"entity_id": "1"}
    BrainHttpClient("brain_test", base).create_entity(
        entity_type_id=1,
        canonical_name="Grace Hopper",
        aliases=["Amazing Grace", "Grandma COBOL"],
    )
    sent = rec.requests[0]
    assert sent["body"] == {
        "entity_type_id": 1,
        "canonical_name": "Grace Hopper",
        "aliases": ["Amazing Grace", "Grandma COBOL"],
    }
    assert "x-brain-subject" not in sent["headers"]


# --- client name ----------------------------------------------------------


def test_every_request_names_the_sdk_in_x_brain_client(
    served: tuple[_Recorder, str],
) -> None:
    rec, base = served
    client = BrainHttpClient("brain_test", base, space="notes", subject="user-1")
    rec.reply = {"entities": [], "count": 0}
    client.list_entities()
    rec.reply = {"openai": "o", "anthropic": "a"}
    client.get_llm_credential_defaults()
    rec.reply = {"entities": [], "count": 0}
    client.with_space("other").with_subject("user-2").list_entities()
    expected = f"brain-sdk-python/{brain_db_sdk.__version__}"
    assert [r["headers"].get("x-brain-client") for r in rec.requests] == [expected] * 3
    assert len(expected) <= 64
    assert all(0x20 <= ord(ch) <= 0x7E for ch in expected)


# --- recall scores --------------------------------------------------------


def _hit(**scores: object) -> dict:
    unscored = {
        k: v
        for k, v in memory_hit().items()
        if k not in ("similarity_score", "fused_score", "rerank_score")
    }
    return {**unscored, **scores}


def test_a_recall_hit_decodes_fused_and_rerank_scores() -> None:
    hit = MemoryResult.from_dict(_hit(similarity_score=0.0, fused_score=0.031, rerank_score=0.88))
    assert (hit.similarity_score, hit.fused_score, hit.rerank_score) == (0.0, 0.031, 0.88)


def test_a_recall_hit_reads_its_salience_at_the_read_time() -> None:
    hit = MemoryResult.from_dict({**memory_hit(), "salience_now": 0.25, "salience_initial": 0.5})
    assert (hit.salience_now, hit.salience_initial) == (0.25, 0.5)
    assert not hasattr(hit, "access_count")
    assert not hasattr(hit, "last_accessed_at_unix_nanos")


def test_a_recall_hit_without_salience_now_is_refused() -> None:
    body = {k: v for k, v in memory_hit().items() if k != "salience_now"}
    with pytest.raises(KeyError, match="salience_now"):
        MemoryResult.from_dict(body)


def test_a_null_rerank_score_decodes_to_none() -> None:
    hit = MemoryResult.from_dict(_hit(similarity_score=0.7, fused_score=0.5, rerank_score=None))
    assert hit.fused_score == 0.5
    assert hit.rerank_score is None


def test_a_recall_hit_without_fused_score_is_refused() -> None:
    with pytest.raises(KeyError):
        MemoryResult.from_dict(_hit(similarity_score=0.7, rerank_score=None))


def test_recall_returns_the_scores(served: tuple[_Recorder, str]) -> None:
    rec, base = served
    rec.reply = {
        **EMPTY_RECALL,
        "memories": [_hit(similarity_score=0.0, fused_score=0.2, rerank_score=None)],
    }
    out = BrainHttpClient("brain_test", base).recall("q")
    assert out.memories[0].fused_score == 0.2
    assert out.memories[0].rerank_score is None


# --- space and subject headers --------------------------------------------


def test_client_level_space_and_subject_ride_every_request(
    served: tuple[_Recorder, str],
) -> None:
    rec, base = served
    rec.reply = EMPTY_RECALL
    client = BrainHttpClient("brain_test", base, space="work-notes", subject="user-42")
    client.recall("q")
    rec.reply = {"entities": [], "count": 0}
    client.list_entities(type_id=1)
    assert len(rec.requests) == 2
    for request in rec.requests:
        assert request["headers"]["x-brain-space"] == "work-notes"
        assert request["headers"]["x-brain-subject"] == "user-42"
        assert "x-brain-agent" not in request["headers"]


def test_with_space_scopes_one_request_and_leaves_the_base_client(
    served: tuple[_Recorder, str],
) -> None:
    rec, base = served
    rec.reply = EMPTY_RECALL
    client = BrainHttpClient("brain_test", base)
    space_id = "0190a8b2-7c3d-7e4f-8a1b-2c3d4e5f6a7b"
    client.with_space(space_id).with_subject("user-42").recall("q")
    client.recall("q")
    assert rec.requests[0]["headers"]["x-brain-space"] == space_id
    assert rec.requests[0]["headers"]["x-brain-subject"] == "user-42"
    assert "x-brain-space" not in rec.requests[1]["headers"]
    assert "x-brain-subject" not in rec.requests[1]["headers"]


def test_provider_credential_calls_never_send_the_space(
    served: tuple[_Recorder, str],
) -> None:
    rec, base = served
    rec.reply = {
        **put_llm_credential_response(),
        "created_at_unix_nanos": 1,
        "base_url_allowed": True,
        "deleted": True,
        "status": "ok",
    }
    client = BrainHttpClient("brain_test", base, space="work-notes", subject="user-42")
    client.put_llm_credential("openai", "sk-test", model="m")
    client.get_llm_credential()
    client.delete_llm_credential()
    client.verify_llm_credential()
    rec.reply = {"entities": [], "count": 0}
    client.list_entities(type_id=1)
    assert len(rec.requests) == 5
    for request in rec.requests[:4]:
        assert request["path"].startswith("/v1/llm-credential")
        assert "x-brain-space" not in request["headers"], request["path"]
        assert request["headers"]["x-brain-subject"] == "user-42"
    assert rec.requests[4]["headers"]["x-brain-space"] == "work-notes"


@pytest.fixture
def status_counts() -> dict[str, int]:
    return {
        "extraction_pending": 1,
        "entity_resolution_pending": 2,
        "statement_indexing_pending": 3,
        "lexical_publication_pending": 4,
        "statement_vectors_queued": 5,
        "statement_vectors_in_flight": 6,
        "links_pending": 10,
        "auto_edges_pending": 7,
        "temporal_edges_pending": 0,
        "consolidation_pending": 11,
        "failed_writes": 1,
        "open_references": 12,
        "ambiguous_references": 13,
        "unkeyed_references": 13,
        "refused_facts": 14,
        "embedding_pending": 8,
        "processing_lag": 9,
        "processing_lag_budget": 1_000_000,
    }


@pytest.fixture
def status_reply(status_counts: dict[str, int]) -> dict:
    failure = {
        "write_lsn": "9007199254740993",
        "member": 0,
        "stage": "extraction",
        "cause": "permanent_provider_failure",
    }
    return {
        **status_counts,
        "accepted_write_lsn": "9007199254740994",
        "settled_through_lsn": "9007199254740992",
        "settled": False,
        "quiescent": False,
        "first_failure": failure,
        "latest_failure": failure,
        "schema_rederivation": {
            "schema_generation_id": bytes(range(32)).hex(),
            "state": "complete",
            "scan_complete": True,
            "examined": "0",
            "replaced": "0",
            "skipped": "0",
            "pending": "0",
            "failed": "0",
        },
    }


def test_space_status_decodes_numeric_counts_and_decimal_lsns(
    served: tuple[_Recorder, str], status_reply: dict, status_counts: dict[str, int]
) -> None:
    rec, base = served
    rec.reply = status_reply
    status = BrainHttpClient("brain_test", base).space_status("work-notes")

    assert rec.requests[0]["path"] == "/v1/spaces/work-notes/status"
    for field, expected in status_counts.items():
        count = getattr(status, field)
        assert type(count) is int
        assert count == expected
    assert status.accepted_write_lsn == 9007199254740994
    assert status.settled_through_lsn == 9007199254740992
    for failure in (status.first_failure, status.latest_failure):
        assert failure is not None
        assert failure.write_lsn == 9007199254740993
        assert failure.stage is LifecycleStage.EXTRACTION
        assert failure.cause is LifecycleFailureCause.PERMANENT_PROVIDER_FAILURE


@pytest.mark.parametrize("failure_key", ["first_failure", "latest_failure"])
@pytest.mark.parametrize("field", ["stage", "cause"])
@pytest.mark.parametrize("invalid", [0, "unknown_name"])
def test_space_status_rejects_invalid_failure_names(
    served: tuple[_Recorder, str], status_reply: dict, failure_key: str, field: str, invalid: object
) -> None:
    rec, base = served
    rec.reply = {**status_reply, failure_key: {**status_reply[failure_key], field: invalid}}

    with pytest.raises(BrainHttpError) as caught:
        BrainHttpClient("brain_test", base).space_status("work-notes")

    assert (caught.value.status, caught.value.code) == (0, "protocol")
    assert isinstance(caught.value.__cause__, ValueError)
    assert str(caught.value.__cause__) == f"{field} must be a known lifecycle name"


@pytest.mark.parametrize("invalid", ["1", True, 1.0, -1, 1 << 64])
def test_space_status_rejects_invalid_count(
    served: tuple[_Recorder, str], status_reply: dict, invalid: object
) -> None:
    rec, base = served
    rec.reply = {**status_reply, "extraction_pending": invalid}

    with pytest.raises(BrainHttpError) as caught:
        BrainHttpClient("brain_test", base).space_status("work-notes")

    assert (caught.value.status, caught.value.code) == (0, "protocol")
    assert isinstance(caught.value.__cause__, ValueError)
    assert str(caught.value.__cause__) == "extraction_pending must be an unsigned 64-bit integer"


# --- space state ----------------------------------------------------------


def test_space_state_addresses_the_named_space_and_decodes_exact_figures(
    served: tuple[_Recorder, str],
) -> None:
    rec, base = served
    rec.reply = {
        "counts": {
            "state": "exact",
            "value": {
                "memories": {"exactness": "exact", "value": 12},
                "entities": {"exactness": "exact", "value": 3},
                "relations": {"exactness": "exact", "value": 2},
                "sessions": {"exactness": "exact", "value": 1},
                "statements": {"exactness": "exact", "value": 4},
                "forgotten": {"exactness": "exact", "value": 0},
            },
        },
        "by_kind": {
            "state": "exact",
            "value": {
                "episodic": {"exactness": "exact", "value": 10},
                "semantic": {"exactness": "exact", "value": 2},
                "consolidated": {"exactness": "exact", "value": 0},
            },
        },
        "stored_bytes": {
            "state": "exact",
            "value": {"records": 400, "vectors": 6144, "lexical": 90, "graph": 30},
        },
        "stats_epoch": 5,
        "extraction": "enabled",
    }
    state = BrainHttpClient("brain_test", base, space="work-notes").space_state("work-notes")

    sent = rec.requests[0]
    assert sent["path"] == "/v1/spaces/work-notes/state"
    assert sent["headers"]["x-brain-space"] == "work-notes"
    assert sent["body"] is None
    assert state.counts == KnownExact(
        SpaceCounts(
            memories=KnownExact(12),
            entities=KnownExact(3),
            relations=KnownExact(2),
            sessions=KnownExact(1),
            statements=KnownExact(4),
            forgotten=KnownExact(0),
        )
    )
    assert state.by_kind == KnownExact(
        MemoryKindCounts(KnownExact(10), KnownExact(2), KnownExact(0))
    )
    assert state.stored_bytes == KnownExact(
        StoreClassBytes(records=400, vectors=6144, lexical=90, graph=30)
    )
    assert state.stats_epoch == 5


def test_space_state_reports_an_unknown_figure_as_unknown_not_zero(
    served: tuple[_Recorder, str],
) -> None:
    rec, base = served
    rec.reply = {
        "counts": {"state": "unknown", "reason": "rebuilding"},
        "by_kind": {"state": "unknown", "reason": "rebuilding"},
        "stored_bytes": {"state": "unknown", "reason": "unavailable"},
        "stats_epoch": 0,
        "extraction": "enabled",
    }
    state = BrainHttpClient("brain_test", base).space_state("a/b")

    assert rec.requests[0]["path"] == "/v1/spaces/a%2Fb/state"
    assert state.counts == KnownUnknown("rebuilding")
    assert state.by_kind == KnownUnknown("rebuilding")
    assert state.stored_bytes == KnownUnknown("unavailable")


def test_space_state_refuses_a_figure_state_it_cannot_name() -> None:
    with pytest.raises(ValueError, match="approximate"):
        SpaceState.from_dict(
            {
                "counts": {"state": "approximate", "value": {}},
                "by_kind": {"state": "unknown", "reason": "rebuilding"},
                "stored_bytes": {"state": "unknown", "reason": "rebuilding"},
                "stats_epoch": 0,
                "extraction": "enabled",
            }
        )


@pytest.mark.parametrize("space", ["a", "0", "my-space", "a.b_c-d", "a" * 63])
def test_a_slug_is_accepted(space: str) -> None:
    BrainHttpClient("brain_test").with_space(space)


@pytest.mark.parametrize("space", ["", "-a", ".a", "Work", "a b", "a/b", "ü", "a" * 64])
def test_a_space_outside_the_uuid_and_slug_grammar_is_refused(space: str) -> None:
    with pytest.raises(BrainHttpError) as caught:
        BrainHttpClient("brain_test").with_space(space)
    assert (caught.value.status, caught.value.code) == (0, "config")
    with pytest.raises(BrainHttpError):
        BrainHttpClient("brain_test", space=space)


@pytest.mark.parametrize("subject", ["", " user", "user ", "a\nb", "ü"])
def test_a_subject_outside_printable_ascii_is_refused(subject: str) -> None:
    with pytest.raises(BrainHttpError) as caught:
        BrainHttpClient("brain_test").with_subject(subject)
    assert (caught.value.status, caught.value.code) == (0, "config")


# --- space refusal predicates ---------------------------------------------

PREDICATES = [
    (400, "scope.space_required", is_space_required),
    (400, "scope.space_invalid", is_space_invalid),
    (400, "scope.space_not_applicable", is_space_not_applicable),
    (403, "scope.space_forbidden", is_space_forbidden),
    (403, "space.limit_reached", is_space_limit_reached),
    (404, "space.not_found", is_space_not_found),
]


@pytest.mark.parametrize(("status", "code", "predicate"), PREDICATES)
def test_each_scope_refusal_is_recognised_by_status_and_code(
    status: int, code: str, predicate
) -> None:
    err = BrainHttpError(status, code, "D")
    assert predicate(err)
    for _, _, other in PREDICATES:
        if other is not predicate:
            assert not other(err)
    assert not predicate(BrainHttpError(500, code, "D"))


def test_scope_predicates_refuse_other_errors() -> None:
    assert not is_space_invalid(BrainHttpError(400, "scope.space_unknown", "D"))
    assert not is_space_invalid(ValueError("scope.space_invalid"))
    assert not is_space_required(ValueError("scope.space_required"))
