"""Feature: typed-graph ENTITY verbs on a created space — create, get, list
and resolve are served; update, rename, merge, unmerge and tombstone are
refused (integration, real server).

A space's graph is written by extraction, ENTITY_CREATE and RELATION_CREATE
only, so every edit verb answers InvalidArgument (``0x0040``) with a message
containing "not supported on an exact space". Each test uses its own entity
names, so a same-name create from another test cannot answer for it.

Gated on ``BRAIN_SDK_IT_DATA`` via the ``it`` fixture; skips offline.
"""

from __future__ import annotations

from uuid import uuid4

import pytest

from brain_db_sdk import new_id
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
            request_id=new_id(),
        )
    ).entity_id


def _refused(call) -> None:
    with pytest.raises(ServerError) as caught:
        call()
    assert is_unsupported_on_exact_space(caught.value), caught.value


def test_create_get_list_and_resolve(it):
    client, _agent = it.connect_fresh()
    try:
        name = _name("Ada")
        entity_id = _create(client, name)

        got = client.get_entity(EntityGetRequest(entity_id=entity_id))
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
        )
        assert entity_id in [item.entity.entity_id for item in listed]

        resolved = client.resolve_entity(
            EntityResolveRequest(
                candidate_name=name,
                resolution_context="",
                entity_type_hint=PERSON,
                allow_create=False,
                request_id=new_id(),
            )
        )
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


def test_update_rename_and_tombstone_are_refused(it):
    client, _agent = it.connect_fresh()
    try:
        entity_id = _create(client, _name("Lovelace"))

        _refused(
            lambda: client.update_entity(
                EntityUpdateRequest(
                    entity_id=entity_id,
                    canonical_name=_name("Ada Lovelace"),
                    aliases=[],
                    attributes_blob=list(b"role=mathematician"),
                    request_id=new_id(),
                )
            )
        )
        _refused(
            lambda: client.rename_entity(
                EntityRenameRequest(
                    entity_id=entity_id,
                    new_canonical_name=_name("Countess Lovelace"),
                    move_to_alias=True,
                    request_id=new_id(),
                )
            )
        )
        _refused(
            lambda: client.tombstone_entity(
                EntityTombstoneRequest(
                    entity_id=entity_id, reason="test cleanup", request_id=new_id()
                )
            )
        )
    finally:
        client.close()


def test_merge_and_unmerge_are_refused(it):
    client, _agent = it.connect_fresh()
    try:
        survivor = _create(client, _name("NYC"))
        merged = _create(client, _name("New York City"))

        _refused(
            lambda: client.merge_entities(
                EntityMergeRequest(
                    survivor=survivor,
                    merged=merged,
                    confidence=0.95,
                    reason="same city",
                    request_id=new_id(),
                )
            )
        )
        _refused(
            lambda: client.unmerge_entity(
                EntityUnmergeRequest(merged_entity=merged, request_id=new_id())
            )
        )
    finally:
        client.close()
