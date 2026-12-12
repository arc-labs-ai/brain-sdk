"""Operator payloads, credentials, and review calls over the BRN0 wire."""

from __future__ import annotations

import asyncio
import inspect

import cbor2
import pytest
from aio_harness import MockBrain, MockSession

from brain_db_sdk import (
    AdminPermissionRequired,
    AsyncOperatorClient,
    Auth,
    BrainClient,
    ClientConfig,
    OperatorClient,
    OperatorCredentials,
    ProtocolError,
    ServerError,
    is_retryable,
)
from brain_db_sdk.aio import AsyncBrainClient
from brain_db_sdk.wire.opcode import Opcode
from brain_db_sdk.wire.types import (
    AdminApproveMergeRequest,
    AdminApproveMergeResponse,
    AdminListMergeProposalsRequest,
    AdminListMergeProposalsResponse,
    AdminListPendingContradictionsRequest,
    AdminListPendingContradictionsResponse,
    AdminRejectMergeRequest,
    AdminRejectMergeResponse,
    AuthOkPayload,
    AuthPayload,
    ContradictionAuditView,
    ErrorCategory,
    ErrorCode,
    ErrorDetails,
    ErrorResponse,
    HelloPayload,
    MergeProposalView,
    ServerFeatures,
    SpacePermissions,
    WelcomePayload,
    decode_payload,
    encode_payload,
)

TOKEN = b"operator-secret"
CREDENTIALS = OperatorCredentials.token(TOKEN)
ID1, ID2, ID3, ID4, ID5 = (bytes([i]) * 16 for i in range(1, 6))


def _engine_map(fields: list[tuple[str, bytes]]) -> bytes:
    assert len(fields) < 24
    return bytes([0xA0 + len(fields)]) + b"".join(cbor2.dumps(key) + value for key, value in fields)


# Field order from brain/crates/brain-protocol/src/ops/admin.rs.
# Build engine-layout bytes without SDK encoders; floats are literal CBOR halves.
PROPOSAL_BYTES = _engine_map(
    [
        ("proposal_id", cbor2.dumps(ID1)),
        ("source_entity", cbor2.dumps(ID2)),
        ("candidate_entity", cbor2.dumps(ID3)),
        ("confidence", b"\xf9\x3a\x00"),
        ("tier_that_proposed", b"\x02"),
        ("status", b"\x00"),
        ("proposed_at_unix_nanos", cbor2.dumps(101)),
        ("last_recheck_confidence", b"\xf9\x38\x00"),
        ("last_recheck_unix_nanos", cbor2.dumps(202)),
        ("resolved_at_unix_nanos", b"\x00"),
    ]
)
CONTRADICTION_BYTES = _engine_map(
    [
        ("audit_id", cbor2.dumps(b"\x06" * 16)),
        ("subject_id", cbor2.dumps(b"\x07" * 16)),
        ("predicate_id", cbor2.dumps(513)),
        (
            "contradicting_statement_ids",
            b"\x82" + cbor2.dumps(b"\x08" * 16) + cbor2.dumps(b"\x09" * 16),
        ),
        ("detected_at_unix_nanos", cbor2.dumps(1_800_000_000_000_000_123)),
        ("outcome", b"\x00"),
    ]
)
LIST_BYTES = _engine_map([("proposals", b"\x81" + PROPOSAL_BYTES)])
APPROVE_BYTES = _engine_map([("proposal_id", cbor2.dumps(ID1)), ("audit_id", cbor2.dumps(ID5))])
REJECT_BYTES = _engine_map([("proposal_id", cbor2.dumps(ID3))])
PENDING_BYTES = _engine_map([("contradictions", b"\x81" + CONTRADICTION_BYTES)])

CASES = [
    (
        "list_merge_proposals",
        0x0170,
        0x01F0,
        AdminListMergeProposalsRequest(37),
        AdminListMergeProposalsResponse(
            [
                MergeProposalView(ID1, ID2, ID3, 0.75, 2, 0, 101, 0.5, 202, 0),
            ]
        ),
        LIST_BYTES,
    ),
    (
        "approve_merge",
        0x0171,
        0x01F1,
        AdminApproveMergeRequest(ID1),
        AdminApproveMergeResponse(ID1, ID5),
        APPROVE_BYTES,
    ),
    (
        "reject_merge",
        0x0172,
        0x01F2,
        AdminRejectMergeRequest(ID3),
        AdminRejectMergeResponse(ID3),
        REJECT_BYTES,
    ),
    (
        "list_pending_contradictions",
        0x0178,
        0x01F8,
        AdminListPendingContradictionsRequest(37),
        AdminListPendingContradictionsResponse(
            [
                ContradictionAuditView(
                    b"\x06" * 16,
                    b"\x07" * 16,
                    513,
                    [b"\x08" * 16, b"\x09" * 16],
                    1_800_000_000_000_000_123,
                    0,
                ),
            ]
        ),
        PENDING_BYTES,
    ),
]


@pytest.mark.parametrize(
    ("_method", "_req_op", "_resp_op", "payload", "_response", "_fixture"), CASES
)
def test_request_round_trip(_method, _req_op, _resp_op, payload, _response, _fixture):
    encoded = encode_payload(payload)
    assert decode_payload(type(payload), encoded) == payload
    if hasattr(payload, "limit"):
        expected = {"limit": 37}
    else:
        expected = {"proposal_id": payload.proposal_id}
    assert encoded == cbor2.dumps(expected)


@pytest.mark.parametrize(
    "request_type", [AdminListMergeProposalsRequest, AdminListPendingContradictionsRequest]
)
@pytest.mark.parametrize("limit", [0, 0xFFFFFFFF])
def test_limit_boundaries(request_type, limit):
    request = request_type(limit)
    assert decode_payload(request_type, encode_payload(request)) == request
    assert encode_payload(request) == cbor2.dumps({"limit": limit})


@pytest.mark.parametrize(
    ("_method", "_req_op", "_resp_op", "_request", "response", "fixture"), CASES
)
def test_response_matches_engine_field_order(
    _method, _req_op, _resp_op, _request, response, fixture
):
    assert decode_payload(type(response), fixture) == response
    assert encode_payload(response) == fixture


@pytest.mark.parametrize(
    ("response_type", "field"),
    [
        (AdminListMergeProposalsResponse, "proposals"),
        (AdminListPendingContradictionsResponse, "contradictions"),
    ],
)
def test_empty_queues(response_type, field):
    fixture = cbor2.dumps({field: []})
    response = decode_payload(response_type, fixture)
    assert getattr(response, field) == []
    assert encode_payload(response) == fixture


def test_opcode_numbers_and_only_four_admin_operations():
    expected = {
        "ADMIN_LIST_MERGE_PROPOSALS_REQ": 0x0170,
        "ADMIN_LIST_MERGE_PROPOSALS_RESP": 0x01F0,
        "ADMIN_APPROVE_MERGE_REQ": 0x0171,
        "ADMIN_APPROVE_MERGE_RESP": 0x01F1,
        "ADMIN_REJECT_MERGE_REQ": 0x0172,
        "ADMIN_REJECT_MERGE_RESP": 0x01F2,
        "ADMIN_LIST_PENDING_CONTRADICTIONS_REQ": 0x0178,
        "ADMIN_LIST_PENDING_CONTRADICTIONS_RESP": 0x01F8,
    }
    actual = {name: int(op) for name, op in Opcode.__members__.items() if name.startswith("ADMIN_")}
    assert actual == expected
    assert ErrorCode.ADMIN_PERMISSION_REQUIRED == 0x0031


@pytest.mark.parametrize(
    ("ordinary", "operator"),
    [
        (BrainClient, OperatorClient),
        (AsyncBrainClient, AsyncOperatorClient),
    ],
)
def test_operator_surface_is_separate(ordinary, operator):
    assert not issubclass(operator, ordinary)
    assert not issubclass(ordinary, operator)
    instance = ordinary.__new__(ordinary)
    for method, *_rest in CASES:
        assert not hasattr(ordinary, method)
        assert not hasattr(instance, method)
        assert hasattr(operator, method)
        assert inspect.iscoroutinefunction(getattr(operator, method)) == (
            operator is AsyncOperatorClient
        )
    assert not any("operator" in name.lower() for name in dir(ordinary))
    public_methods = {
        name
        for name, value in inspect.getmembers(operator)
        if not name.startswith("_") and callable(value)
    }
    assert public_methods == {case[0] for case in CASES} | {
        "connect",
        "connect_with",
        "aclose" if operator is AsyncOperatorClient else "close",
    }
    with pytest.raises(TypeError):
        operator(instance)


def test_credentials_redact():
    assert TOKEN.decode() not in repr(CREDENTIALS)
    assert TOKEN.decode() not in str(CREDENTIALS)
    assert "redacted" in repr(CREDENTIALS)
    assert TOKEN.decode() not in repr([CREDENTIALS])
    authentication = CREDENTIALS.authentication()
    assert TOKEN.decode() not in repr(authentication)
    assert TOKEN.decode() not in str(authentication)


async def _call(async_mode, call, *args):
    if async_mode:
        return await call(*args)
    return await asyncio.to_thread(call, *args)


@pytest.mark.parametrize("async_mode", [False, True])
@pytest.mark.parametrize("credentials", [Auth.token(TOKEN), TOKEN, None])
async def test_requires_explicit_operator_credentials(async_mode, credentials):
    operator = AsyncOperatorClient if async_mode else OperatorClient
    config = ClientConfig(auth=Auth.token(b"ordinary"))
    for method, args in [
        ("connect", ("127.0.0.1", 0, credentials)),
        ("connect_with", ("127.0.0.1", 0, config, credentials)),
    ]:
        call = getattr(operator, method)
        with pytest.raises(TypeError, match="OperatorCredentials"):
            await _call(async_mode, call, *args)


async def _operator_handshake(session: MockSession):
    hello_frame = await session.read()
    assert hello_frame.opcode == Opcode.HELLO
    session.hello = decode_payload(HelloPayload, hello_frame.payload)
    await session.write(
        Opcode.WELCOME,
        0,
        encode_payload(
            WelcomePayload(
                "operator-test",
                1,
                b"\xab" * 16,
                session.hello.capabilities,
                ServerFeatures(1 << 20, 16, 300, []),
            )
        ),
    )
    auth_frame = await session.read()
    assert auth_frame.opcode == Opcode.AUTH
    session.auth = decode_payload(AuthPayload, auth_frame.payload)
    await session.write(
        Opcode.AUTH_OK,
        0,
        encode_payload(
            AuthOkPayload(
                b"\x22" * 16,
                0,
                SpacePermissions(False, False, False, False, False, True),
                "",
                1,
            )
        ),
    )


def test_permission_mapping_preserves_full_response():
    response = ErrorResponse(
        0x0031,
        ErrorCategory.AUTHORIZATION,
        "denied",
        ErrorDetails("can_admin", "true", "false"),
        17,
    )
    error = ServerError.from_response(response)
    assert isinstance(error, AdminPermissionRequired)
    assert error.response is response
    assert error.code == 0x0031
    assert error.category == ErrorCategory.AUTHORIZATION
    assert error.retry_after_ms == 17
    assert error.message == "denied"
    assert error.permission == "can_admin"
    assert "can_admin" in str(error)
    assert not is_retryable(error)
    generic = ErrorResponse(0x0030, ErrorCategory.AUTHORIZATION, "denied", None, None)
    assert type(ServerError.from_response(generic)) is ServerError


@pytest.mark.parametrize("async_mode", [False, True])
@pytest.mark.parametrize("configured", [False, True])
async def test_operator_calls_and_permission_refusals_over_wire(
    async_mode, configured, monkeypatch
):
    def refuse_ordinary_connection(*_args, **_kwargs):
        pytest.fail(
            "operator clients must connect through the mux, independently of ordinary clients"
        )

    monkeypatch.setattr(BrainClient, "connect_with", refuse_ordinary_connection)
    monkeypatch.setattr(AsyncBrainClient, "connect_with", refuse_ordinary_connection)
    done = asyncio.get_running_loop().create_future()

    async def serve(session: MockSession):
        try:
            await _operator_handshake(session)
            assert session.auth.credentials.variant == "Token"
            assert session.auth.credentials.value == list(TOKEN)
            for _method, req_op, resp_op, request, _response, fixture in CASES:
                frame = await session.read()
                assert frame.opcode == req_op
                assert decode_payload(type(request), frame.payload) == request
                key = session.frames.options[frame.stream_id].idempotency_key
                if req_op in (0x0171, 0x0172):
                    assert key is not None and len(key) == 16
                else:
                    assert key is None
                await session.write(Opcode(resp_op), frame.stream_id, fixture)
            for message in ("operator token lacks can_admin", ""):
                frame = await session.read()
                assert frame.opcode == 0x0178
                await session.error(
                    frame.stream_id,
                    code=0x0031,
                    category=ErrorCategory.AUTHORIZATION,
                    message=message,
                )
            assert (await session.read()).opcode == Opcode.BYE
            done.set_result(None)
        except Exception as exc:
            done.set_exception(exc)
            raise

    config = ClientConfig(
        auth=Auth.token(b"ordinary"), request_timeout=2.0, client_id="operator-test"
    )
    async with MockBrain(serve) as server:
        operator = AsyncOperatorClient if async_mode else OperatorClient
        connect = operator.connect_with if configured else operator.connect
        args = (
            (server.host, server.port, config, CREDENTIALS)
            if configured
            else (server.host, server.port, CREDENTIALS)
        )
        client = await connect(*args) if async_mode else await asyncio.to_thread(connect, *args)
        try:
            assert TOKEN.decode() not in repr(client)
            assert TOKEN.decode() not in str(client)
            assert client.connection.namespace == ""
            assert client.connection.permissions.can_admin
            if configured:
                assert server.sessions[0].hello.client_id == "operator-test"
                assert config.auth.credentials.value == list(b"ordinary")
            for method, _req_op, _resp_op, request, response, _fixture in CASES:
                call = getattr(client, method)
                actual = (
                    await call(request) if async_mode else await asyncio.to_thread(call, request)
                )
                assert actual.value == response
                assert actual.receipt.op == _req_op
                assert actual.server_request_id == actual.receipt.server_request_id
            for message in ("operator token lacks can_admin", ""):
                payload = AdminListPendingContradictionsRequest(0)
                with pytest.raises(AdminPermissionRequired, match="can_admin") as caught:
                    await _call(async_mode, client.list_pending_contradictions, payload)
                error = caught.value
                assert isinstance(error, ServerError)
                assert error.permission == "can_admin"
                assert error.message == message
                assert error.response == ErrorResponse(
                    0x0031,
                    ErrorCategory.AUTHORIZATION,
                    message,
                    None,
                    None,
                )
                assert not is_retryable(error)
        finally:
            if async_mode:
                await client.aclose()
            else:
                await asyncio.to_thread(client.close)
        await asyncio.wait_for(done, timeout=2)


@pytest.mark.parametrize("async_mode", [False, True])
@pytest.mark.parametrize("multiple_frames", [False, True])
async def test_operator_refuses_invalid_unary_response(async_mode, multiple_frames):
    async def serve(session: MockSession):
        await _operator_handshake(session)
        frame = await session.read()
        if multiple_frames:
            await session.write(
                Opcode.ADMIN_LIST_MERGE_PROPOSALS_RESP, frame.stream_id, LIST_BYTES, flags=0
            )
            await session.write(Opcode.ADMIN_LIST_MERGE_PROPOSALS_RESP, frame.stream_id, LIST_BYTES)
        else:
            await session.write(Opcode.ADMIN_REJECT_MERGE_RESP, frame.stream_id, REJECT_BYTES)
        assert (await session.read()).opcode == Opcode.BYE

    expected_error = (
        "single response frame" if multiple_frames else "ADMIN_LIST_MERGE_PROPOSALS_RESP"
    )
    async with MockBrain(serve) as server:
        if async_mode:
            async with await AsyncOperatorClient.connect(
                server.host, server.port, CREDENTIALS
            ) as client:
                with pytest.raises(ProtocolError, match=expected_error):
                    await client.list_merge_proposals(AdminListMergeProposalsRequest(0))
        else:

            def run():
                with (
                    OperatorClient.connect(server.host, server.port, CREDENTIALS) as client,
                    pytest.raises(ProtocolError, match=expected_error),
                ):
                    client.list_merge_proposals(AdminListMergeProposalsRequest(0))

            await asyncio.to_thread(run)
