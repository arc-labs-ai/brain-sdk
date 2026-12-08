"""Feature: typed-graph RELATION verbs on a created space — create with
evidence, get and traverse are served; supersede, tombstone and a create
carrying properties are refused (integration, real server).

A space relation cites 1-8 memory ids active in the caller's space as its
evidence, each ``memory_id_bytes`` of the ``memory_id`` ENCODE returned. Each test uses its own entity names.

Gated on ``BRAIN_SDK_IT_DATA`` via the ``it`` fixture.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from brain_db_sdk import memory_id_bytes, new_id
from brain_db_sdk.errors import ServerError, is_unsupported_on_exact_space
from brain_db_sdk.verbs import EncodeBuilder
from brain_db_sdk.wire.types import (
    EntityCreateRequest,
    EvidenceRef,
    RelationCreateRequest,
    RelationGetRequest,
    RelationSupersedeRequest,
    RelationTombstoneRequest,
    RelationTraverseRequest,
)

# 2^64 - 1: "no end", the open-ended upper bound of a bitemporal validity range.
FOREVER = (1 << 64) - 1
RELATION_TYPE = "org:collaborated_with"


def _entity(client, label: str) -> bytes:
    return client.create_entity(
        EntityCreateRequest(
            entity_type_id=1,
            canonical_name=f"{label} {uuid4().hex[:12]}",
            aliases=[],
            attributes_blob=[],
            session_id=0,
            request_id=new_id(),
        )
    ).entity_id


def _evidence(client, count: int = 2) -> list[bytes]:
    """Encode ``count`` memories and return their ids in evidence form."""
    return [
        memory_id_bytes(
            client.encode(
                EncodeBuilder(f"Ada and Babbage worked together, note {i} {uuid4()}").build()
            ).memory_id
        )
        for i in range(count)
    ]


def _relation(
    from_entity: bytes, to_entity: bytes, evidence: list[bytes], properties: bytes = b""
) -> RelationCreateRequest:
    return RelationCreateRequest(
        relation_type=RELATION_TYPE,
        from_entity=from_entity,
        to_entity=to_entity,
        properties_blob=list(properties),
        evidence=EvidenceRef.inline(evidence),
        extractor_id=0,
        confidence=0.8,
        valid_from_unix_nanos=0,
        valid_to_unix_nanos=FOREVER,
        session_id=0,
        request_id=new_id(),
    )


def _refused(call) -> None:
    with pytest.raises(ServerError) as caught:
        call()
    assert is_unsupported_on_exact_space(caught.value), caught.value


def test_create_with_evidence_then_get(it):
    client, _space = it.connect_fresh()
    try:
        a = _entity(client, "Ada")
        b = _entity(client, "Babbage")

        created = client.create_relation(_relation(a, b, _evidence(client)))

        got = client.get_relation(
            RelationGetRequest(relation_id=created.relation_id, follow_supersession=False)
        )
        assert got.relation.relation_id == created.relation_id
        assert got.relation.relation_type == RELATION_TYPE
        assert got.relation.from_entity == a
        assert got.relation.to_entity == b
    finally:
        client.close()


def test_a_create_without_evidence_is_refused(it):
    client, _space = it.connect_fresh()
    try:
        a = _entity(client, "Ada")
        b = _entity(client, "Babbage")
        with pytest.raises(ServerError):
            client.create_relation(_relation(a, b, []))
    finally:
        client.close()


def test_supersede_tombstone_and_properties_are_refused(it):
    client, _space = it.connect_fresh()
    try:
        a = _entity(client, "Ada")
        b = _entity(client, "Babbage")
        evidence = _evidence(client)
        created = client.create_relation(_relation(a, b, evidence))

        _refused(
            lambda: client.supersede_relation(
                RelationSupersedeRequest(
                    old_relation_id=created.relation_id,
                    new_relation=_relation(a, b, evidence),
                    request_id=new_id(),
                )
            )
        )
        _refused(
            lambda: client.tombstone_relation(
                RelationTombstoneRequest(
                    relation_id=created.relation_id,
                    reason=2,
                    reason_message="merged duplicate",
                    request_id=new_id(),
                )
            )
        )
        _refused(lambda: client.create_relation(_relation(a, b, evidence, b"since=1833")))
    finally:
        client.close()


def test_traverse_finds_the_created_relation(it):
    client, _space = it.connect_fresh()
    try:
        a = _entity(client, "Ada")
        b = _entity(client, "Babbage")
        created = client.create_relation(_relation(a, b, _evidence(client, count=1)))

        paths = client.traverse_relations(
            RelationTraverseRequest(
                start_entity=a,
                relation_types=[RELATION_TYPE],
                direction=0,  # outgoing
                max_depth=2,
                max_nodes=100,
                time_at_unix_nanos=0,
                include_superseded=False,
                request_id=new_id(),
            )
        )
        for path in paths:
            assert path.steps, "a returned path carries at least one hop"
            for depth, step in enumerate(path.steps, start=1):
                assert step.depth == depth, "hops are depth-ordered from the anchor"
                assert step.relation_type == RELATION_TYPE
        first_hops = [path.steps[0] for path in paths]
        assert any(
            step.relation_id == created.relation_id and step.from_ == a and step.to == b
            for step in first_hops
        ), "the relation just created is the first hop out of its anchor"
    finally:
        client.close()
