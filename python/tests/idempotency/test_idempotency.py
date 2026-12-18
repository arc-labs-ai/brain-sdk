"""Native write idempotency against a live Brain.

Integration only, gated on ``BRAIN_SDK_IT_DATA`` via the ``it`` fixture.
"""

from __future__ import annotations

import uuid

import pytest

from brain_db_sdk import CallOptions, EncodeBuilder
from brain_db_sdk.errors import ServerError
from brain_db_sdk.wire.types import EntityCreateRequest, ErrorCategory


def test_repeated_encode_is_idempotent(it):
    client, _space = it.connect_fresh()
    try:
        req = EncodeBuilder("A memory that must not double on retry.").build()
        options = CallOptions(idempotency_key=uuid.uuid4().bytes)
        first = client.encode(req, options).value
        second = client.encode(req, options).value

        assert first.memory_id == second.memory_id, (
            "the same idempotency key must return the original memory"
        )
        assert first.lsn == second.lsn, "the retry replays the cached response"
    finally:
        client.close()


def test_repeated_create_entity_is_idempotent(it):
    client, _space = it.connect_fresh()
    try:
        req = EntityCreateRequest(
            entity_type_id=1,
            canonical_name="Idempotent Ada",
            aliases=[],
            attributes_blob=[],
            session_id=0,
        )
        options = CallOptions(idempotency_key=uuid.uuid4().bytes)
        first = client.create_entity(req, options)
        assert first.value.entity_id
        assert not first.receipt.replayed

        with pytest.raises(ServerError) as caught:
            client.create_entity(req, options)

        assert caught.value.code == 0x0060  # IdempotencyConflict
        assert caught.value.category == ErrorCategory.CONFLICT
        assert caught.value.receipt is not None
        assert caught.value.receipt.replayed
        assert caught.value.receipt.server_request_id == first.server_request_id
        assert caught.value.receipt.outcome == first.receipt.outcome
    finally:
        client.close()
