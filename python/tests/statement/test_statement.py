"""Feature: typed-graph STATEMENT verbs on a created space — create with
evidence and supersede an existing claim (integration, real server).

A space statement is a claim citing 1-8 memory ids active in the caller's
space, each ``memory_id_bytes`` of the ``memory_id`` ENCODE returned.

Gated on ``BRAIN_SDK_IT_DATA`` via the ``it`` fixture; skips offline. Each test
mints a fresh, isolated agent and its own subject entity.
"""

from __future__ import annotations

import uuid
from uuid import uuid4

import pytest

from brain_db_sdk import memory_id_bytes
from brain_db_sdk.errors import ServerError, is_unsupported_on_exact_space
from brain_db_sdk.verbs import EncodeBuilder
from brain_db_sdk.wire.types import (
    EntityCreateRequest,
    EvidenceRef,
    StatementCreateRequest,
    StatementKind,
    StatementObject,
    StatementRetractRequest,
    StatementSupersedeRequest,
    StatementTombstoneRequest,
    StatementValue,
)


def _subject(client) -> bytes:
    return client.create_entity(
        EntityCreateRequest(
            entity_type_id=1,
            canonical_name=f"Ada {uuid4().hex[:12]}",
            aliases=[],
            attributes_blob=[],
            session_id=0,
        )
    ).value.entity_id


def _evidence(client) -> bytes:
    written = client.encode(EncodeBuilder(f"Ada works on the engine, note {uuid4()}").build()).value
    return memory_id_bytes(written.memory_id)


def _fact(subject: bytes, obj: str, evidence: bytes) -> StatementCreateRequest:
    # Predicates must be namespaced ("namespace:name"); reason codes are 1..=4.
    return StatementCreateRequest(
        kind=StatementKind.FACT,
        subject=subject,
        predicate="org:works_on",
        object=StatementObject("Value", StatementValue("Text", obj)),
        confidence=0.9,
        evidence=EvidenceRef.inline([evidence]),
        extractor_id=0,
        valid_from_unix_nanos=0,
        valid_to_unix_nanos=(1 << 64) - 1,
        event_at_unix_nanos=0,
        schema_version=1,
        session_id=0,
    )


def _refused(call) -> None:
    with pytest.raises(ServerError) as caught:
        call()
    assert is_unsupported_on_exact_space(caught.value), caught.value


def test_supersede_creates_a_new_statement_version(it):
    client, _agent = it.connect_fresh()
    try:
        subject = _subject(client)
        evidence = _evidence(client)
        first = client.create_statement(_fact(subject, "brain", evidence)).value

        superseded = client.supersede_statement(
            StatementSupersedeRequest(
                old_statement_id=first.statement_id,
                new_statement=_fact(subject, "brain-db", evidence),
            )
        ).value
        assert len(superseded.new_statement_id) == 16 and any(superseded.new_statement_id)
        assert superseded.new_statement_id != first.statement_id
        assert superseded.version == 2
        assert superseded.chain_root == first.chain_root
    finally:
        client.close()


def test_tombstone_and_retract_are_refused(it):
    client, _agent = it.connect_fresh()
    try:
        subject = _subject(client)
        evidence = _evidence(client)
        first = client.create_statement(_fact(subject, "brain", evidence)).value
        _refused(
            lambda: client.tombstone_statement(
                StatementTombstoneRequest(
                    statement_id=first.statement_id,
                    reason=1,
                    reason_message="superseded by hand",
                )
            )
        )
        _refused(
            lambda: client.retract_statement(
                StatementRetractRequest(
                    statement_id=first.statement_id,
                    reason=1,
                    reason_message="was wrong",
                )
            )
        )
    finally:
        client.close()


def test_a_correction_is_a_new_statement(it):
    client, _agent = it.connect_fresh()
    try:
        subject = _subject(client)
        first = client.create_statement(_fact(subject, "one", _evidence(client))).value
        second = client.create_statement(_fact(subject, "two", _evidence(client))).value
        assert second.statement_id != first.statement_id
    finally:
        client.close()
