"""Verb round-trip tests: RECALL streaming and FORGET against an in-process
mock server, plus the ergonomic builders' defaults.

RECALL is the streaming case: the mock server replies with two ``RECALL_RESP``
frames on the request's stream, the first without EOS and the second with it,
and the client must collect both and flatten their results.
"""

from __future__ import annotations

import socket
import threading

import pytest
from mock_frames import read_frame, write_frame

from brain_db_sdk import Auth, BrainClient, ForgetBuilder, RecallBuilder
from brain_db_sdk.wire.frame import FLAG_EOS, Frame
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import (
    AnswerShapeWire,
    AuthOkPayload,
    AuthPayload,
    ExchangeMember,
    ForgetMode,
    ForgetRequest,
    ForgetResponse,
    HelloPayload,
    InspectTextRange,
    Known,
    MatchedQuestion,
    MemoryKind,
    MemoryLifecycle,
    MemoryLifecycleState,
    MemoryPipeline,
    MemoryResult,
    MemoryRowCounts,
    RecallRequest,
    RecallResponseFrame,
    ResolvedCell,
    ServerFeatures,
    SpacePermissions,
    WantWire,
    WelcomePayload,
    decode_payload,
    encode_payload,
)


def test_memory_lifecycle_decodes_known_state_and_rejects_unknown_state() -> None:
    assert MemoryLifecycle.from_map({"state": "current"}).state is MemoryLifecycleState.CURRENT
    with pytest.raises(ValueError, match="not a valid MemoryLifecycleState"):
        MemoryLifecycle.from_map({"state": "archived"})


def _write(
    sock: socket.socket, opcode: Opcode, stream_id: int, payload: bytes, eos: bool = True
) -> None:
    flags = FLAG_EOS if eos else 0
    write_frame(sock, Frame(opcode=int(opcode), flags=flags, stream_id=stream_id, payload=payload))


# The server assigns the agent id from the credential; the client never sends one.
SERVER_AGENT_ID = b"\x22" * 16


def _sample_result(tag: int, text: str) -> MemoryResult:
    return MemoryResult(
        memory_id=tag,
        text=text,
        similarity_score=0.9,
        confidence=0.8,
        salience_now=0.5,
        kind=MemoryKind.SEMANTIC,
        space_id=bytes([tag]) * 16,
        session_id=0,
        session_ordinal=None,
        lifecycle=MemoryLifecycle(MemoryLifecycleState.CURRENT),
        counts=Known.exact(MemoryRowCounts(0, 3, people=3, relations=0, links_in=0, links_out=0)),
        pipeline=MemoryPipeline("settled"),
        ingested_at=1,
        edges=None,
        contributing_retrievers=[],
        matched_statements=[],
        matched_question=MatchedQuestion(0, "hyde", "What changed?", InspectTextRange(0, 12)),
        exchange=[
            ExchangeMember(
                memory_id=tag,
                text=text,
                created_at=None,
                ingested_at=1,
                speaker=None,
                matched=True,
            )
        ],
        fused_score=0.7,
        rerank_score=None,
        salience_initial=0.5,
        lsn=1,
        flags=0,
        consolidated_at_unix_nanos=None,
        created_at=None,
        edges_out_count=0,
        edges_in_count=0,
        graph=None,
    )


def _serve_recall_forget(sock: socket.socket) -> None:
    buf = bytearray()

    # Handshake.
    hello_frame = read_frame(sock, buf)
    hello = decode_payload(HelloPayload, hello_frame.payload)
    welcome = WelcomePayload(
        server_id="mock-brain",
        connection_id=b"\xcd" * 16,
        capabilities=hello.capabilities,
        server_features=ServerFeatures(
            max_payload_size=1 << 20,
            max_concurrent_streams=64,
            idle_timeout_seconds=300,
            auth_methods=[],
        ),
    )
    _write(sock, Opcode.WELCOME, 0, encode_payload(welcome))

    auth_frame = read_frame(sock, buf)
    decode_payload(AuthPayload, auth_frame.payload)
    auth_ok = AuthOkPayload(
        space_id=SERVER_AGENT_ID,
        bound_shard_id=0,
        permissions=SpacePermissions(
            can_encode=True,
            can_recall=True,
            can_plan=True,
            can_reason=True,
            can_forget=True,
            can_admin=False,
        ),
        namespace="",
        server_time_unix_nanos=1,
    )
    _write(sock, Opcode.AUTH_OK, 0, encode_payload(auth_ok))

    # RECALL: two streamed frames, EOS only on the second.
    recall_frame = read_frame(sock, buf)
    assert recall_frame.opcode == Opcode.RECALL_REQ
    recall = decode_payload(RecallRequest, recall_frame.payload)
    assert recall.cue_text == "dark mode"
    sid = recall_frame.stream_id

    first = RecallResponseFrame(
        shape=AnswerShapeWire.PASSAGES,
        memories=[_sample_result(0xAA, "first hit")],
        is_final=False,
        cumulative_count=1,
        estimated_remaining=1,
        settled_through_lsn=40,
        accepted_write_lsn=42,
    )
    _write(sock, Opcode.RECALL_RESP, sid, encode_payload(first), eos=False)

    second = RecallResponseFrame(
        shape=AnswerShapeWire.PASSAGES,
        memories=[_sample_result(0xBB, "second hit")],
        is_final=True,
        cumulative_count=2,
        estimated_remaining=0,
        settled_through_lsn=40,
        accepted_write_lsn=42,
    )
    _write(sock, Opcode.RECALL_RESP, sid, encode_payload(second), eos=True)

    # FORGET: single frame.
    forget_frame = read_frame(sock, buf)
    assert forget_frame.opcode == Opcode.FORGET_REQ
    forget = decode_payload(ForgetRequest, forget_frame.payload)
    resp = ForgetResponse(memory_id=forget.memory_id, was_already_forgotten=False, edges_removed=3)
    _write(sock, Opcode.FORGET_RESP, forget_frame.stream_id, encode_payload(resp))

    # BYE.
    bye = read_frame(sock, buf)
    assert bye.opcode == Opcode.BYE


def _spawn_server(handler) -> tuple[str, int, threading.Thread, socket.socket]:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    host, port = listener.getsockname()

    def run() -> None:
        conn, _peer = listener.accept()
        with conn:
            handler(conn)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return host, port, thread, listener


def test_recall_streams_and_flattens_then_forget() -> None:
    host, port, thread, listener = _spawn_server(_serve_recall_forget)
    try:
        client = BrainClient.connect(host, port, Auth.token(b"opaque-token"))

        answer = client.recall(RecallBuilder("dark mode").limit(5).build()).value
        assert answer.shape == AnswerShapeWire.PASSAGES
        assert (answer.settled_through_lsn, answer.accepted_write_lsn) == (40, 42)
        assert len(answer.memories) == 2
        assert [m.counts.value.people for m in answer.memories] == [3, 3]
        assert answer.memories[0].text == "first hit"
        assert answer.memories[1].text == "second hit"
        assert answer.memories[0].matched_question == MatchedQuestion(
            0, "hyde", "What changed?", InspectTextRange(0, 12)
        )

        resp = client.forget(ForgetBuilder(0xAA).build()).value
        assert resp.memory_id == 0xAA
        assert resp.edges_removed == 3

        client.close()
        thread.join(timeout=5)
        assert not thread.is_alive()
    finally:
        listener.close()


def test_builder_defaults_are_sane() -> None:
    recall = RecallBuilder("hi").build()
    assert recall.max_results == 10
    assert recall.subject_name == ""
    assert recall.include_text
    assert recall.include_edges
    # No shape declared and no cell: the answer is PASSAGES by the omission
    # rule, which the response reports as not-declared.
    assert recall.want is None
    assert recall.resolved_cell is None
    assert recall.claims_cursor == []


def test_recall_builder_declares_a_shape_and_the_cell_it_is_about() -> None:
    """``want`` and ``cell`` are the truth-side half of a recall: the cell
    names the claim whose value is the answer, and ``subject`` does not —
    it only seeds a rank lane. A typo in either wire key is silent, so the
    built request is checked field by field."""
    subject = bytes([0x44]) * 16
    request = (
        RecallBuilder("what colour is the sky")
        .subject("sky")
        .want(WantWire.SET)
        .cell(subject, "acme:sky_color")
        .claims_page([1, 2, 3])
        .build()
    )
    assert request.want == WantWire.SET
    assert request.resolved_cell is not None
    assert request.resolved_cell == ResolvedCell(subject=subject, predicate="acme:sky_color")
    assert request.resolved_cell.addresses_a_cell()
    assert request.claims_cursor == [1, 2, 3]
    assert request.subject_name == "sky"

    # The declaration survives the codec under the server's own keys.
    decoded = decode_payload(RecallRequest, encode_payload(request))
    assert decoded.want == WantWire.SET
    assert decoded.resolved_cell == request.resolved_cell
    assert decoded.claims_cursor == [1, 2, 3]


def test_a_half_declared_cell_addresses_nothing() -> None:
    """Both halves or neither: the cell index is keyed on the pair, so a
    missing subject or predicate names no cell and a claim shape asked for
    against it is refused."""
    assert not ResolvedCell(subject=bytes(16), predicate="acme:sky_color").addresses_a_cell()
    assert not ResolvedCell(subject=bytes([0x44]) * 16, predicate="").addresses_a_cell()

    forget = ForgetBuilder(7).build()
    assert forget.memory_id == 7
    assert forget.mode == ForgetMode.SOFT
    assert ForgetBuilder(7).hard().build().mode == ForgetMode.HARD


def test_a_delegated_builder_names_the_bit_its_verb_needs() -> None:
    """A delegated op is granted exactly ``grant & delegator & DELEGABLE``, with
    no floor, so a builder that left the grant empty produced a request the
    server refused every capability — including the one the verb itself needs.
    Each builder therefore names its own bit, and names nothing else."""
    from brain_db_sdk import EncodeBuilder
    from brain_db_sdk.wire.types import Permissions

    encode = EncodeBuilder("x").act_as("acme", "bot:u1", "end-user-42").build()
    recall = RecallBuilder("q").act_as("acme", "bot:u1").build()
    forget = ForgetBuilder(7).act_as("acme", "bot:u1").build()

    assert encode.act_as is not None
    assert encode.act_as.grant == Permissions.ENCODE
    assert recall.act_as is not None
    assert recall.act_as.grant == Permissions.RECALL
    assert forget.act_as is not None
    assert forget.act_as.grant == Permissions.FORGET

    # The bit is delegable and survives a principal that holds it, which is
    # what makes the request permitted rather than merely well-formed.
    for req, bit in (
        (encode, Permissions.ENCODE),
        (recall, Permissions.RECALL),
        (forget, Permissions.FORGET),
    ):
        assert req.act_as is not None
        delegator = Permissions.STANDARD_SPACE | Permissions.ACT_AS
        assert Permissions.delegated(delegator, req.act_as.grant) == bit

    # Naming the bit can never widen what the connection itself may do.
    assert Permissions.delegated(Permissions.RECALL, encode.act_as.grant) == 0


def test_delegated_encode_carries_the_required_subject() -> None:
    from brain_db_sdk import EncodeBuilder
    from brain_db_sdk.wire.types import Permissions

    builder = EncodeBuilder("x")
    named = builder.act_as("acme", "bot:u1", "end-user-42").build()
    assert named.act_as is not None
    assert named.act_as.subject == "end-user-42"
    assert named.act_as.grant == Permissions.ENCODE
    assert named.act_as.namespace == "acme"
    assert named.act_as.space == "bot:u1"
    assert named.to_map()["act_as"]["subject"] == "end-user-42"
    assert not hasattr(builder, "act_as_for_subject")


def test_encode_builder_refuses_an_empty_delegated_subject() -> None:
    from brain_db_sdk import EncodeBuilder

    builder = EncodeBuilder("x")
    with pytest.raises(ValueError, match="encode delegation requires a subject"):
        builder.act_as("acme", "bot:u1", "")
    assert builder.build().act_as is None


def test_read_delegation_can_be_subjectless() -> None:
    act_as = RecallBuilder("q").act_as("acme", "s").build().act_as
    assert act_as is not None
    assert act_as.subject == ""


def test_recall_and_forget_can_name_a_subject() -> None:
    recall = RecallBuilder("q").act_as_for_subject("acme", "s", "u").build()
    forget = ForgetBuilder(7).act_as_for_subject("acme", "s", "u").build()
    assert recall.act_as is not None
    assert forget.act_as is not None
    assert recall.act_as.subject == "u"
    assert forget.act_as.subject == "u"
