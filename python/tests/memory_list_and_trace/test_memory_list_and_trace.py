"""MEMORY_LIST + opt-in ENCODE/RECALL trace coverage.

MEMORY_LIST coverage exercises a wire round trip and two unary page requests.
The trace cases cover builder options and hand-built trace records.
"""

from __future__ import annotations

import socket
import threading

from mock_frames import read_frame, write_frame

from brain_db_sdk import Auth, BrainClient, EncodeBuilder, RecallBuilder
from brain_db_sdk.wire.cbor import from_cbor
from brain_db_sdk.wire.frame import FLAG_EOS, Frame
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import (
    AnswerShapeWire,
    AuthOkPayload,
    AuthPayload,
    EncodeTrace,
    EncodeTraceArtifacts,
    EncodeTraceDedup,
    EncodeTraceEntity,
    EncodeTraceIndex,
    EncodeTraceRelation,
    EncodeTraceStage,
    EncodeTraceStageStatus,
    EncodeTraceStatement,
    HelloPayload,
    Known,
    MemoryLifecycle,
    MemoryLifecycleState,
    MemoryListDir,
    MemoryListItem,
    MemoryListRequest,
    MemoryListResponseFrame,
    MemoryListSort,
    MemoryListTotal,
    MemoryPipeline,
    MemoryRowCounts,
    RecallResponseFrame,
    RecallTrace,
    RecallTraceAssembly,
    RecallTraceDiagnostics,
    RecallTraceDroppedId,
    RecallTraceDropReason,
    RecallTraceEmbed,
    RecallTraceFilterChain,
    RecallTraceGap,
    RecallTraceHop,
    RecallTraceHopPath,
    RecallTraceOccurrence,
    RecallTraceRerank,
    RecallTraceResolution,
    RecallTraceResolutionOutcome,
    RecallTraceRetriever,
    RecallTraceRetrieverStatus,
    ServerFeatures,
    SpacePermissions,
    WaitMode,
    WelcomePayload,
    decode_payload,
    encode_payload,
)


def _sample_request(cursor: bytes = b"") -> MemoryListRequest:
    return MemoryListRequest(
        sort=MemoryListSort.CREATED,
        dir=MemoryListDir.DESC,
        limit=50,
        cursor=cursor,
        kinds=[0, 1],
        q="kettle",
        speaker="operator",
        ingested_from=1,
        ingested_to=10,
    )


def _sample_item(byte: int, text: str) -> MemoryListItem:
    return MemoryListItem(
        memory_id=int.from_bytes(bytes([byte]) * 16, "big"),
        space_id=bytes([byte ^ 0x55]) * 16,
        session_id=1,
        session_ordinal=2,
        speaker="operator",
        text=text,
        kind=0,
        lifecycle=MemoryLifecycle(MemoryLifecycleState.CURRENT),
        ingested_at=1700000000000000000,
        created_at=None,
        salience_now=0.5,
        salience_initial=0.75,
        counts=Known.exact(MemoryRowCounts(2, 1, people=1, relations=0, links_in=0, links_out=0)),
        pipeline=MemoryPipeline("settled"),
    )


def test_memory_list_request_round_trips() -> None:
    req = _sample_request(cursor=b"\x01\x02\x03")
    assert decode_payload(MemoryListRequest, encode_payload(req)) == req


def test_memory_list_frame_round_trips() -> None:
    frame = MemoryListResponseFrame(
        items=[_sample_item(0xAA, "one"), _sample_item(0xBB, "two")],
        next_cursor=b"\x09\x08",
        total=MemoryListTotal("exact", 2),
    )
    decoded = decode_payload(MemoryListResponseFrame, encode_payload(frame))
    assert [item.counts.value.people for item in decoded.items] == [1, 1]
    assert decoded == frame


def test_memory_list_cursor_is_a_cbor_array_not_a_byte_string() -> None:
    # Vec<u8> without serde_bytes on the server -> CBOR array of ints. A byte
    # string (major type 2) would drift from the Rust reference bytes.
    payload = encode_payload(_sample_request(cursor=b"\x01\x02"))
    decoded_map = from_cbor(payload)
    assert isinstance(decoded_map, dict)
    assert decoded_map["cursor"] == [1, 2]
    decoded = decode_payload(MemoryListRequest, payload)
    assert decoded.cursor == b"\x01\x02"


def _serve_memory_list(sock: socket.socket) -> None:
    buf = bytearray()
    hello = read_frame(sock, buf)
    assert hello.opcode == Opcode.HELLO
    h = decode_payload(HelloPayload, hello.payload)
    welcome = WelcomePayload(
        server_id="mock",
        connection_id=b"\x00" * 16,
        capabilities=h.capabilities,
        server_features=ServerFeatures(
            max_payload_size=1 << 20,
            max_concurrent_streams=256,
            idle_timeout_seconds=60,
            auth_methods=[0],
        ),
    )
    write_frame(
        sock,
        Frame(
            opcode=int(Opcode.WELCOME),
            flags=FLAG_EOS,
            stream_id=hello.stream_id,
            payload=encode_payload(welcome),
        ),
    )

    auth = read_frame(sock, buf)
    assert auth.opcode == Opcode.AUTH
    decode_payload(AuthPayload, auth.payload)
    auth_ok = AuthOkPayload(
        space_id=b"\x01" * 16,
        bound_shard_id=0,
        permissions=SpacePermissions(True, True, True, True, True, False, False),
        namespace="",
        server_time_unix_nanos=1700000000000000000,
    )
    write_frame(
        sock,
        Frame(
            opcode=int(Opcode.AUTH_OK),
            flags=FLAG_EOS,
            stream_id=auth.stream_id,
            payload=encode_payload(auth_ok),
        ),
    )

    for cursor, item, next_cursor in [
        (b"", _sample_item(0xAA, "one"), b"\x01"),
        (b"\x01", _sample_item(0xBB, "two"), b""),
    ]:
        req = read_frame(sock, buf)
        assert req.opcode == Opcode.MEMORY_LIST_REQ
        assert decode_payload(MemoryListRequest, req.payload) == _sample_request(cursor)
        page = MemoryListResponseFrame([item], next_cursor, MemoryListTotal("exact", 2))
        write_frame(
            sock,
            Frame(
                opcode=int(Opcode.MEMORY_LIST_RESP),
                flags=FLAG_EOS,
                stream_id=req.stream_id,
                payload=encode_payload(page),
            ),
        )


def test_memory_list_returns_one_page_per_call() -> None:
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    listener.bind(("127.0.0.1", 0))
    listener.listen(1)
    host, port = listener.getsockname()

    def run() -> None:
        conn, _peer = listener.accept()
        with conn:
            _serve_memory_list(conn)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    try:
        client = BrainClient.connect(host, port, Auth.token(b"tok"))
        first = client.memory_list(_sample_request()).value
        assert [item.text for item in first.items] == ["one"]
        assert [item.counts.value.people for item in first.items] == [1]
        assert first.next_cursor == b"\x01"
        assert first.total == MemoryListTotal("exact", 2)

        second = client.memory_list(_sample_request(first.next_cursor)).value
        assert [item.text for item in second.items] == ["two"]
        assert [item.counts.value.people for item in second.items] == [1]
        assert second.next_cursor == b""
        client.close()
        thread.join(timeout=5)
    finally:
        listener.close()


def test_encode_builder_wait_mode() -> None:
    assert EncodeBuilder("x").build().wait == WaitMode.ACK
    assert EncodeBuilder("x").wait(WaitMode.DERIVED).build().wait == WaitMode.DERIVED
    assert EncodeBuilder("x").derived().build().wait == WaitMode.DERIVED
    assert EncodeBuilder("x").wait(WaitMode.ACK).build().wait == WaitMode.ACK


def test_recall_builder_trace_flag() -> None:
    assert RecallBuilder("x").build().trace is False
    assert RecallBuilder("x").trace().build().trace is True


def test_encode_trace_round_trips_via_response() -> None:
    from brain_db_sdk.wire.types import EncodeResponse

    trace = EncodeTrace(
        stages=[
            EncodeTraceStage("validate", EncodeTraceStageStatus.OK, 3, ""),
            EncodeTraceStage("auto_edge", EncodeTraceStageStatus.TIMEOUT, 0, "did not complete"),
        ],
        artifacts=EncodeTraceArtifacts(
            entities=[EncodeTraceEntity(b"\x44" * 16, "brain", "org:project")],
            statements=[EncodeTraceStatement(b"\x01" * 16, "niraj", "org:works_on", "brain", 0.9)],
            relations=[
                EncodeTraceRelation(
                    "niraj", "org:member_of", "arc-labs", polarity="affirmed", modality="actual"
                )
            ],
            indexes=[EncodeTraceIndex("memory_hnsw", EncodeTraceStageStatus.OK)],
            dedup=EncodeTraceDedup(False, None),
        ),
        total_latency_us=44010,
    )
    resp = EncodeResponse(
        memory_id=1,
        was_deduplicated=False,
        salience=0.5,
        auto_edges_added=1,
        lsn=42,
        space_id=b"\x22" * 16,
        session_id=1,
        kind=0,
        ingested_at=1700000000000000000,
        edges_out_count=1,
        embedding_model_fp=b"\x33" * 16,
        pending_stages=[0],
        has_active_schema=True,
        trace=trace,
    )
    # Byte-level round trip (f32 confidence 0.9 isn't bit-exact through a
    # single-precision round, so compare the stable wire bytes, not the value).
    wire = encode_payload(resp)
    assert encode_payload(decode_payload(EncodeResponse, wire)) == wire
    decoded = decode_payload(EncodeResponse, wire)
    assert decoded.trace is not None
    assert decoded.trace.artifacts.dedup.matched_memory_id is None
    assert decoded.trace.artifacts.relations == trace.artifacts.relations
    assert decoded.trace.stages[1].status == EncodeTraceStageStatus.TIMEOUT
    # Without a trace the field is absent from the wire and decodes to None.
    resp.trace = None
    assert decode_payload(EncodeResponse, encode_payload(resp)).trace is None


def test_recall_trace_round_trips_via_frame() -> None:
    trace = RecallTrace(
        occurrence=RecallTraceOccurrence(
            2,
            1,
            3,
            9,
            "peers",
            RecallTraceHop(
                4,
                0,
                1,
                [RecallTraceHopPath(7, bytes([7] * 16), bytes([8] * 16), None, 8, 0.25, 2, True)],
            ),
        ),
        space_reads=[],
        fusion=None,
        diagnostics=RecallTraceDiagnostics(["kettl"], [], [], [7], [9], 1),
        retrievers=[
            RecallTraceRetriever(0, "semantic", RecallTraceRetrieverStatus.SUCCESS, "", 1.5, 12),
            RecallTraceRetriever(
                2, "typed_graph", RecallTraceRetrieverStatus.SKIPPED, "no anchor", 0.0, 0
            ),
        ],
        filter_chain=RecallTraceFilterChain(13, 12, 12, 10, 8, 8, 7, 7, 6, 5),
        rerank=RecallTraceRerank(True, 5, 2.25),
        total_latency_ms=4.75,
        assembly=RecallTraceAssembly(
            graph_only=[7],
            statement_sourced=[],
            projector_dropped=[],
            order_into_resolution=[7, 9],
        ),
        resolution=RecallTraceResolution(
            outcome=RecallTraceResolutionOutcome.NOT_DECLARED,
            gaps=[
                RecallTraceGap(RecallTraceDroppedId(0, 9), RecallTraceDropReason.BUDGET),
                RecallTraceGap(RecallTraceDroppedId(0, 11), None),
            ],
        ),
        embed=RecallTraceEmbed(1.25, 0.0, True),
    )
    frame = RecallResponseFrame(
        shape=AnswerShapeWire.PASSAGES,
        memories=[],
        is_final=True,
        cumulative_count=0,
        estimated_remaining=0,
        trace=trace,
    )
    wire = encode_payload(frame)
    assert encode_payload(decode_payload(RecallResponseFrame, wire)) == wire
    decoded = decode_payload(RecallResponseFrame, wire)
    assert decoded.trace is not None
    assert decoded.trace.occurrence == trace.occurrence
    assert decoded.trace.filter_chain.after_limit == 5
    assert len(decoded.trace.retrievers) == 2
    assert decoded.trace.assembly.order_into_resolution == [7, 9]
    assert decoded.trace.embed.query_reused_cue is True
    # A gap with no reason means no stage recorded the removal: the lanes never
    # surfaced that row. It must survive the round trip as null, not collapse
    # to a reason the engine did not report.
    assert decoded.trace.resolution.gaps[0].reason == RecallTraceDropReason.BUDGET
    assert decoded.trace.resolution.gaps[1].reason is None
    # rerank is Optional and encodes as null when absent.
    trace.rerank = None
    decoded = decode_payload(RecallResponseFrame, encode_payload(frame))
    assert decoded.trace is not None
    assert decoded.trace.rerank is None


def test_trace_embed_hedge_flags_are_absent_when_false_and_round_trip_when_set() -> None:
    quiet = RecallTraceEmbed(1.25, 0.0, True)
    assert "query_hedge_fired" not in quiet.to_map()
    assert "query_hedge_won" not in quiet.to_map()
    decoded = RecallTraceEmbed.from_map(quiet.to_map())
    assert (decoded.query_hedge_fired, decoded.query_hedge_won) == (False, False)

    hedged = RecallTraceEmbed(1.25, 3.5, False, query_hedge_fired=True, query_hedge_won=True)
    m = hedged.to_map()
    assert (m["query_hedge_fired"], m["query_hedge_won"]) == (True, True)
    assert RecallTraceEmbed.from_map(m) == hedged
