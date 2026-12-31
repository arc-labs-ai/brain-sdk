"""Settlement contract over scripted native frames and HTTP responses."""

import asyncio
import io
import json
import os
import urllib.error
from dataclasses import asdict
from email.message import Message
from types import SimpleNamespace
from typing import ClassVar

import pytest
from aio_harness import MockBrain

from brain_db_sdk import Auth, BrainClient, EncodeBuilder
from brain_db_sdk.aio import AsyncBrainClient
from brain_db_sdk.client import ClientConfig
from brain_db_sdk.errors import ActAsDenied, BrainTimeout, ProtocolError, ServerError
from brain_db_sdk.http import (
    BrainHttpClient,
    BrainHttpError,
    SpaceStatus,
)
from brain_db_sdk.http import (
    LifecycleEvent as HttpLifecycleEvent,
)
from brain_db_sdk.http import (
    SchemaRederivationState as HttpSchemaRederivationState,
)
from brain_db_sdk.http import (
    SchemaRederivationStatus as HttpSchemaRederivationStatus,
)
from brain_db_sdk.http import (
    SpaceStatusFailure as HttpSpaceStatusFailure,
)
from brain_db_sdk.http import client as http_client
from brain_db_sdk.wire.cbor import to_cbor
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import (
    ActAs,
    ErrorCategory,
    EventType,
    LifecycleEvent,
    LifecycleFailureCause,
    LifecycleStage,
    LifecycleState,
    Permissions,
    SchemaRederivationStatus,
    SpaceStatusFailure,
    SpaceStatusRequest,
    SpaceStatusResponse,
    SubscribeRequest,
    SubscriptionCursor,
    SubscriptionEvent,
    SubscriptionFilter,
    UnsubscribeResponse,
    decode_payload,
    encode_payload,
)

TARGET = 2**64 - 2
SCHEMA_COUNTER = 2**53
SCHEMA_PROGRESS = SchemaRederivationStatus(
    schema_generation_id=b"\xab" * 32,
    state="running",
    scan_complete=True,
    examined=4 * SCHEMA_COUNTER + 18,
    replaced=SCHEMA_COUNTER + 1,
    skipped=SCHEMA_COUNTER + 3,
    pending=SCHEMA_COUNTER + 5,
    failed=SCHEMA_COUNTER + 9,
)
HTTP_SCHEMA_PROGRESS = HttpSchemaRederivationStatus(
    **{**asdict(SCHEMA_PROGRESS), "state": HttpSchemaRederivationState.RUNNING}
)
FAILURE = SpaceStatusFailure(
    TARGET, 1, LifecycleStage.EXTRACTION, LifecycleFailureCause.PERMANENT_PROVIDER_FAILURE
)


def snapshot(accepted=TARGET, frontier=TARGET - 1, failure=None):
    pending = int(accepted != frontier and failure is None)
    failure_fields = (
        {}
        if failure is None
        else {
            "first_failure": failure,
            "latest_failure": failure,
        }
    )
    return SpaceStatusResponse(
        accepted_write_lsn=accepted,
        settled_through_lsn=frontier,
        settled=accepted == frontier,
        quiescent=False,
        embedding_pending=pending,
        extraction_pending=pending,
        entity_resolution_pending=0,
        statement_indexing_pending=0,
        lexical_publication_pending=0,
        statement_vectors_queued=0,
        statement_vectors_in_flight=0,
        links_pending=0,
        auto_edges_pending=0,
        temporal_edges_pending=0,
        consolidation_pending=0,
        failed_writes=int(failure is not None),
        open_references=0,
        ambiguous_references=0,
        unkeyed_references=0,
        refused_facts=0,
        schema_rederivation=SCHEMA_PROGRESS,
        processing_lag=pending,
        processing_lag_budget=1_024,
        **failure_fields,
    )


@pytest.mark.parametrize(
    "case", ["capture", "explicit", "settled_with_failure", "refusal", "deadline", "cancel"]
)
@pytest.mark.parametrize("binding", ["async", "sync"])
async def test_status_wait_contract_native(case, binding):
    if binding == "sync" and case == "cancel":
        pytest.skip("synchronous native waits expose a timeout; cancellation is async")
    requested = asyncio.Event()
    release = asyncio.Event()
    polls = []

    async def peer(session):
        await session.handshake()
        while True:
            frame = await session.read()
            if frame.opcode == Opcode.BYE:
                return
            # An active poll can be dropped while its peer is still working.
            if frame.opcode == Opcode.CANCEL_STREAM:
                continue
            assert frame.opcode == 0x0060
            polls.append(frame.stream_id)
            requested.set()
            if case == "cancel":
                await release.wait()
            if case == "refusal":
                await session.error(
                    frame.stream_id, 64, ErrorCategory.VALIDATION, "space not found"
                )
                continue
            value = snapshot(TARGET + 1) if case == "explicit" else snapshot()
            if case == "settled_with_failure":
                value = (
                    snapshot(TARGET + 1, TARGET, FAILURE)
                    if len(polls) > 1
                    else snapshot(failure=FAILURE)
                )
            elif len(polls) > 1:
                value = snapshot(TARGET + 1, TARGET)
            await session.write(Opcode.SPACE_STATUS_RESP, frame.stream_id, encode_payload(value))

    async with MockBrain(peer) as server:
        config = ClientConfig(auth=Auth.token(b"brain_test"))
        if binding == "sync":
            client = await asyncio.to_thread(
                BrainClient.connect_with, server.host, server.port, config
            )

            async def wait(
                request: SpaceStatusRequest, timeout: float, *, target_lsn: int | None = None
            ):
                return await asyncio.to_thread(
                    client.wait_settled, request, timeout, target_lsn=target_lsn
                )

            async def close():
                await asyncio.to_thread(client.close)
        else:
            client = await AsyncBrainClient.connect_with(server.host, server.port, config)
            wait = client.wait_settled
            close = client.aclose
        try:
            request = SpaceStatusRequest()
            if case == "cancel":
                task = asyncio.create_task(wait(request, 2))
                await asyncio.wait_for(requested.wait(), 1)
                task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await asyncio.wait_for(task, 0.5)
                release.set()
                await asyncio.sleep(0.06)
            elif case == "settled_with_failure":
                # A terminal failure below the target does not fail the wait; the
                # wait returns the failures the space reports.
                answer = await wait(request, 1)
                assert answer.value == snapshot(TARGET + 1, TARGET, FAILURE)
                assert (answer.value.first_failure, answer.value.latest_failure) == (
                    FAILURE,
                    FAILURE,
                )
            elif case == "refusal":
                with pytest.raises(ServerError) as caught:
                    await wait(request, 1)
                assert (caught.value.code, caught.value.message) == (64, "space not found")
            elif case == "deadline":
                with pytest.raises(BrainTimeout):
                    await wait(request, 0.015)
            else:
                answer = await wait(request, 1, target_lsn=TARGET if case == "explicit" else None)
                assert answer.value == snapshot(TARGET + 1, TARGET)
                assert answer.receipt is not None
            assert len(polls) == (
                2 if case in ("capture", "explicit", "settled_with_failure") else 1
            )
        finally:
            release.set()
            await close()


def http_snapshot(accepted=TARGET, frontier=TARGET - 1, failure=None):
    progress = SCHEMA_PROGRESS
    return {
        "accepted_write_lsn": str(accepted),
        "settled_through_lsn": str(frontier),
        "settled": accepted == frontier,
        "quiescent": False,
        "embedding_pending": int(accepted != frontier and failure is None),
        "extraction_pending": int(accepted != frontier and failure is None),
        "processing_lag": int(accepted != frontier and failure is None),
        "processing_lag_budget": 1_024,
        "entity_resolution_pending": 0,
        "statement_indexing_pending": 0,
        "lexical_publication_pending": 0,
        "statement_vectors_queued": 0,
        "statement_vectors_in_flight": 0,
        "links_pending": 3,
        "auto_edges_pending": 0,
        "temporal_edges_pending": 0,
        "consolidation_pending": 5,
        "failed_writes": int(failure is not None),
        "open_references": 2,
        "ambiguous_references": 1,
        "unkeyed_references": 1,
        "refused_facts": 3,
        "first_failure": failure,
        "latest_failure": failure,
        "schema_rederivation": {
            "schema_generation_id": progress.schema_generation_id.hex(),
            "state": progress.state,
            "scan_complete": progress.scan_complete,
            "examined": str(progress.examined),
            "replaced": str(progress.replaced),
            "skipped": str(progress.skipped),
            "pending": str(progress.pending),
            "failed": str(progress.failed),
        },
    }


def http_failure(lsn):
    return {
        "write_lsn": str(lsn),
        "member": FAILURE.member,
        "stage": "extraction",
        "cause": "permanent_provider_failure",
    }


@pytest.fixture
def settlement_http(monkeypatch):
    client = BrainHttpClient("brain_test", "http://127.0.0.1:1", space="selected")
    requests = []
    responses = []
    now = 0.0

    class Response(io.BytesIO):
        headers: ClassVar = {"brain-server-request-id": "0" * 31 + "7"}

    def open_status(request, *, timeout):
        assert request.full_url == "http://127.0.0.1:1/v1/spaces/selected%2Fspace/status"
        assert request.get_method() == "GET"
        assert request.get_header("X-brain-space") == "selected"
        assert request.get_header("Authorization") == "Bearer brain_test"
        requests.append(timeout)
        result = responses.pop(0)
        if isinstance(result, BaseException):
            raise result
        return Response(json.dumps(result).encode())

    def sleep(seconds):
        nonlocal now
        now += seconds

    monkeypatch.setattr(http_client, "time", SimpleNamespace(monotonic=lambda: now, sleep=sleep))
    monkeypatch.setattr(client._opener, "open", open_status)
    return client, requests, responses


def test_space_status_http_decodes_snapshot(settlement_http):
    client, requests, responses = settlement_http
    responses.append(http_snapshot())
    status = client.space_status("selected/space")
    assert status == SpaceStatus(
        TARGET,
        TARGET - 1,
        False,
        False,
        1,
        1,
        0,
        0,
        0,
        0,
        0,
        3,
        0,
        0,
        5,
        0,
        2,
        1,
        1,
        3,
        None,
        None,
        schema_rederivation=HTTP_SCHEMA_PROGRESS,
        processing_lag=1,
        processing_lag_budget=1_024,
        server_request_id=7,
    )
    assert len(requests) == 1


@pytest.mark.parametrize("target", [None, TARGET], ids=["capture", "explicit"])
def test_wait_settled_http_uses_target_frontier(settlement_http, target):
    client, requests, responses = settlement_http
    responses.extend(
        [
            http_snapshot(TARGET if target is None else TARGET + 1),
            http_snapshot(TARGET + 1, TARGET, http_failure(TARGET + 1)),
        ]
    )
    status = client.wait_settled("selected/space", 1, target_lsn=target)
    assert (status.accepted_write_lsn, status.settled_through_lsn, status.settled) == (
        TARGET + 1,
        TARGET,
        False,
    )
    assert status.latest_failure is not None
    assert status.latest_failure.write_lsn == TARGET + 1
    assert status.schema_rederivation == HTTP_SCHEMA_PROGRESS
    assert requests == [1, 0.975]


def test_a_terminal_failure_below_the_target_does_not_fail_the_http_wait(settlement_http):
    client, requests, responses = settlement_http
    responses.extend(
        [
            http_snapshot(failure=http_failure(TARGET)),
            http_snapshot(TARGET, TARGET, http_failure(TARGET)),
        ]
    )
    status = client.wait_settled("selected/space", 1)
    assert status.settled_through_lsn == TARGET
    expected = HttpSpaceStatusFailure(TARGET, FAILURE.member, FAILURE.stage, FAILURE.cause)
    assert (status.failed_writes, status.first_failure, status.latest_failure) == (
        1,
        expected,
        expected,
    )
    assert len(requests) == 2


@pytest.mark.parametrize(
    "change",
    [
        {"accepted_write_lsn": TARGET},
        {"settled_through_lsn": str(2**64)},
        {"settled": 1},
        {"quiescent": 0},
        {"first_failure": {**http_failure(TARGET), "stage": True}},
        {"latest_failure": {**http_failure(TARGET), "member": 2**32}},
        {},
    ],
    ids=[
        "numeric-lsn",
        "overflow",
        "non-boolean",
        "non-boolean-quiescent",
        "bad-stage",
        "bad-member",
        "absent-failure",
    ],
)
def test_wait_settled_http_rejects_malformed_snapshot(settlement_http, change):
    client, requests, responses = settlement_http
    payload = http_snapshot()
    if not change:
        del payload["first_failure"]
    responses.append({**payload, **change})
    with pytest.raises(BrainHttpError) as caught:
        client.wait_settled("selected/space", 1)
    assert caught.value.code == "protocol"
    assert len(requests) == 1


@pytest.mark.parametrize("outcome", ["recover", "exhaust", "refuse"])
def test_wait_settled_http_retries_only_transient_errors(settlement_http, outcome):
    client, requests, responses = settlement_http

    def problem(status, code, engine_code):
        body = json.dumps({"code": code, "engine_code": engine_code}).encode()
        return urllib.error.HTTPError(
            "http://127.0.0.1:1", status, code, Message(), io.BytesIO(body)
        )

    if outcome == "recover":
        responses.extend(
            [
                urllib.error.URLError("connection reset"),
                problem(503, "unavailable", "overloaded"),
                http_snapshot(TARGET, TARGET),
            ]
        )
        assert client.wait_settled("selected/space", 1).settled
        assert len(requests) == 3
    elif outcome == "exhaust":
        responses.extend(urllib.error.URLError("connection reset") for _ in range(4))
        with pytest.raises(BrainHttpError) as caught:
            client.wait_settled("selected/space", 1)
        assert caught.value.code == "transport"
        assert len(requests) == 4
    else:
        responses.append(problem(404, "resource.not_found", "invalid_argument"))
        with pytest.raises(BrainHttpError) as caught:
            client.wait_settled("selected/space", 1)
        assert (caught.value.status, caught.value.code) == (404, "resource.not_found")
        assert len(requests) == 1


def test_wait_settled_http_clips_request_and_sleep_to_deadline(settlement_http):
    client, requests, responses = settlement_http
    responses.append(http_snapshot())
    with pytest.raises(BrainHttpError) as caught:
        client.wait_settled("selected/space", 0.015)
    assert caught.value.code == "timeout"
    assert requests == [0.015]
    assert http_client.time.monotonic() == 0.015


@pytest.mark.parametrize(
    ("timeout", "target", "message"),
    [
        (float("inf"), None, "timeout must be finite and nonnegative"),
        (-1, None, "timeout must be finite and nonnegative"),
        (1, True, "target_lsn must be an unsigned 64-bit integer"),
        (1, -1, "target_lsn must be an unsigned 64-bit integer"),
        (1, 2**64, "target_lsn must be an unsigned 64-bit integer"),
    ],
)
def test_wait_settled_http_refuses_invalid_inputs_before_request(
    settlement_http, timeout, target, message
):
    client, requests, _ = settlement_http
    with pytest.raises(ValueError, match=rf"\A{message}\Z"):
        client.wait_settled("selected/space", timeout, target_lsn=target)
    assert requests == []


@pytest.mark.parametrize("omit", [False, True], ids=["null", "omitted"])
def test_native_optional_status_and_subscription_fields(omit):
    def check(value, *keys):
        payload = value.to_map()
        for key in keys:
            if omit:
                payload.pop(key, None)
            else:
                payload[key] = None
        assert decode_payload(type(value), to_cbor(payload)) == value

    check(SpaceStatusRequest(), "act_as")
    check(snapshot(), "first_failure", "latest_failure")
    check(
        SubscribeRequest(SubscriptionFilter(None, None, None, None), False, 8),
        "from_cursor",
    )
    check(
        SubscriptionEvent(EventType.ENCODED, 1, 0, "memory", 0, 0.0, 1, TARGET, None, None),
        "journal",
    )
    check(UnsubscribeResponse(1), "final_cursor")


async def test_live_cross_principal_settlement(it):
    async def exercise():
        writer, space = await it.connect_fresh_async()
        try:
            reader = await it.connect_as_async(space, create=False)
            try:
                request = SubscribeRequest(
                    SubscriptionFilter(None, None, None, [space]), False, 128
                )
                sub = (await reader.subscribe(request)).value
                try:
                    write = (
                        await writer.encode(EncodeBuilder("Settlement integration").build())
                    ).value
                    states = []
                    terminal_event = None
                    async for event in sub:
                        journal = event.journal
                        if (
                            not isinstance(journal, LifecycleEvent)
                            or journal.write_lsn != write.lsn
                        ):
                            continue
                        states.append(journal.state.state)
                        if states[-1] in ("settled", "halted"):
                            terminal_event = journal
                            break
                    assert terminal_event is not None
                    assert states[0] == "accepted"
                    if os.environ.get("BRAIN_SDK_SETTLEMENT_EXPECT_FAILURE") == "1":
                        assert states[-1] == "halted"
                        status = (
                            await reader.wait_settled(SpaceStatusRequest(), 5, target_lsn=write.lsn)
                        ).value
                        assert status.settled_through_lsn >= write.lsn
                        failed = status.latest_failure
                        assert failed is not None
                        assert (failed.write_lsn, failed.member, failed.stage, failed.cause) == (
                            write.lsn,
                            terminal_event.member,
                            terminal_event.state.stage,
                            terminal_event.state.cause,
                        )
                    else:
                        assert states[-1] == "settled"
                        status = (
                            await reader.wait_settled(SpaceStatusRequest(), 5, target_lsn=write.lsn)
                        ).value
                        assert status.settled_through_lsn >= write.lsn
                    delegated = ActAs(
                        f"{it.namespace}-ungranted", "settlement:other", grant=Permissions.RECALL
                    )
                    with pytest.raises(ActAsDenied):
                        await reader.space_status(SpaceStatusRequest(delegated))
                finally:
                    await sub.unsubscribe()
            finally:
                await reader.aclose()
        finally:
            await writer.aclose()

    await asyncio.wait_for(exercise(), 20)


def test_status_wait_contract_http_resume(monkeypatch):
    from brain_db_sdk.http.sse import SubscriptionDecodeError

    cursor = f"07070707-0707-0707-0707-070707070707:{TARGET}"

    class Response(io.BytesIO):
        headers: ClassVar = {"content-type": "text/event-stream"}

    requests = []
    responses = []

    def open_stream(request):
        requests.append(request.get_header("Last-event-id"))
        valid = len(requests) == 1
        event_id = cursor if valid else cursor.replace(str(TARGET), str(TARGET + 1))
        payload = {
            "position": str(TARGET) if valid else TARGET,
            "write_lsn": str(TARGET),
            "member": 0,
            "attempt": "1",
            "state": {"state": "settled"},
        }
        response = Response(
            f"id: {event_id}\nevent: lifecycle\ndata: {json.dumps(payload)}\n\n".encode()
        )
        responses.append(response)
        return response

    client = BrainHttpClient("brain_test", "http://127.0.0.1:1")
    monkeypatch.setattr(client._opener, "open", open_stream)
    with client.subscribe() as first:
        event = next(first)
        assert isinstance(event, HttpLifecycleEvent)
        assert (event.position, event.write_lsn) == (TARGET, TARGET)
        assert first.last_event_id == cursor
    assert responses[0].closed
    with client.subscribe(last_event_id=first.last_event_id) as resumed:
        with pytest.raises(SubscriptionDecodeError):
            next(resumed)
        assert resumed.last_event_id is None
        assert responses[1].closed
    assert requests == [None, cursor]


async def test_status_wait_contract_native_resume():
    await asyncio.wait_for(_native_resume(), 2)


async def _native_resume():
    cursor = SubscriptionCursor(bytes([7]) * 16, TARGET)
    filter_ = SubscriptionFilter(None, None, None, [bytes([0x22]) * 16])
    event = SubscriptionEvent(
        EventType.LIFECYCLE,
        0,
        0,
        "",
        0,
        0.0,
        1,
        TARGET,
        None,
        None,
        LifecycleEvent(cursor, TARGET, 0, 1, LifecycleState("settled")),
    )

    async def peer(session):
        await session.handshake()
        initial = await session.read()
        assert decode_payload(SubscribeRequest, initial.payload).from_cursor is None
        await session.write(
            Opcode.SUBSCRIBE_EVENT, initial.stream_id, encode_payload(event), flags=0
        )
        await session.write(Opcode.SUBSCRIBE_EVENT, initial.stream_id)
        resumed = await session.read()
        assert decode_payload(SubscribeRequest, resumed.payload).from_cursor == cursor
        await session.write(Opcode.SUBSCRIBE_EVENT, resumed.stream_id, b"\xff")
        assert (await session.read()).opcode == Opcode.BYE

    async with MockBrain(peer) as server:
        client = await AsyncBrainClient.connect_with(
            server.host, server.port, ClientConfig(auth=Auth.token(b"brain_test"))
        )
        try:
            stream = (await client.subscribe(SubscribeRequest(filter_, False, 8))).value
            assert await stream.next() == event
            assert await stream.next() is None
            assert stream.last_cursor == cursor
            resumed = (
                await client.subscribe(
                    SubscribeRequest(filter_, False, 8, from_cursor=stream.last_cursor)
                )
            ).value
            with pytest.raises(ProtocolError):
                await resumed.next()
            assert resumed.last_cursor == cursor
        finally:
            await client.aclose()
