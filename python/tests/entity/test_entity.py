"""Feature: typed-graph ENTITY verbs on a created space — create, get, list
and resolve entities, update their attributes and merge duplicates
(integration, real server). Each test uses unique entity names.

Gated on ``BRAIN_SDK_IT_DATA`` via the ``it`` fixture; skips offline.
"""

from __future__ import annotations

import uuid
from uuid import uuid4

import pytest

from brain_db_sdk.errors import ServerError, is_unsupported_on_exact_space
from brain_db_sdk.wire.types import (
    EntityCreateRequest,
    EntityGetRequest,
    EntityListRequest,
    EntityMergeRequest,
    EntityRenameRequest,
    EntityResolveRequest,
    EntityTombstoneRequest,
    EntityUnmergeRequest,
    EntityUpdateRequest,
    ResolutionOutcome,
)

PERSON = 1


def _name(label: str) -> str:
    return f"{label} {uuid4().hex[:12]}"


def _create(client, name: str) -> bytes:
    return client.create_entity(
        EntityCreateRequest(
            entity_type_id=PERSON,
            canonical_name=name,
            aliases=[],
            attributes_blob=[],
            session_id=0,
        )
    ).value.entity_id


def _refused(call) -> None:
    with pytest.raises(ServerError) as caught:
        call()
    assert is_unsupported_on_exact_space(caught.value), caught.value


def test_create_get_list_and_resolve(it):
    client, _agent = it.connect_fresh()
    try:
        name = _name("Ada")
        entity_id = _create(client, name)

        got = client.get_entity(EntityGetRequest(entity_id=entity_id)).value
        assert got.entity.entity_id == entity_id
        assert got.entity.canonical_name == name

        listed = client.list_entities(
            EntityListRequest(
                entity_type_id=PERSON,
                name_prefix="",
                mention_count_min=0,
                include_tombstoned=False,
                include_merged=False,
                limit=100,
                cursor=[],
            )
        ).value
        assert entity_id in [item.entity.entity_id for item in listed]

        resolved = client.resolve_entity(
            EntityResolveRequest(
                candidate_name=name,
                resolution_context="",
                entity_type_hint=PERSON,
                allow_create=False,
            )
        ).value
        assert resolved.outcome == ResolutionOutcome.RESOLVED
        assert resolved.resolved_entity == entity_id
    finally:
        client.close()


def test_a_same_name_create_returns_the_existing_entity(it):
    client, _agent = it.connect_fresh()
    try:
        name = _name("Babbage")
        first = _create(client, name)
        assert _create(client, name) == first, "a same-name create is not a conflict"
    finally:
        client.close()


def test_update_adds_an_alias_and_replaces_attributes(it):
    client, _agent = it.connect_fresh()
    try:
        canonical = _name("Lovelace")
        entity_id = _create(client, canonical)

        name = _name("Ada Lovelace")
        attributes = list(b"role=mathematician")
        updated = client.update_entity(
            EntityUpdateRequest(
                entity_id=entity_id,
                canonical_name=name,
                aliases=[],
                attributes_blob=attributes,
            )
        ).value.entity
        assert updated.entity_id == entity_id
        assert updated.canonical_name == canonical
        assert name in updated.aliases
        assert updated.attributes_blob == attributes
    finally:
        client.close()


def test_rename_and_tombstone_are_refused(it):
    client, _agent = it.connect_fresh()
    try:
        entity_id = _create(client, _name("Lovelace"))
        _refused(
            lambda: client.rename_entity(
                EntityRenameRequest(
                    entity_id=entity_id,
                    new_canonical_name=_name("Countess Lovelace"),
                    move_to_alias=True,
                )
            )
        )
        _refused(
            lambda: client.tombstone_entity(
                EntityTombstoneRequest(entity_id=entity_id, reason="test cleanup")
            )
        )
    finally:
        client.close()


def test_merge_returns_an_audit_id(it):
    client, _agent = it.connect_fresh()
    try:
        survivor = _create(client, _name("NYC"))
        merged = _create(client, _name("New York City"))

        result = client.merge_entities(
            EntityMergeRequest(
                survivor=survivor,
                merged=merged,
                confidence=0.95,
                reason="same city",
            )
        ).value
        assert len(result.audit_id) == 16 and any(result.audit_id)
        assert result.grace_period_seconds > 0
    finally:
        client.close()


def test_unmerge_is_refused(it):
    client, _agent = it.connect_fresh()
    try:
        survivor = _create(client, _name("NYC"))
        merged = _create(client, _name("New York City"))

        client.merge_entities(
            EntityMergeRequest(
                survivor=survivor,
                merged=merged,
                confidence=0.95,
                reason="same city",
            )
        )
        _refused(lambda: client.unmerge_entity(EntityUnmergeRequest(merged_entity=merged)))
    finally:
        client.close()
