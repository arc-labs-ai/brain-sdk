"""Feature: ENCODE — write episodic memory (integration, real server).

Gated on ``BRAIN_SDK_IT_DATA`` via the ``it`` fixture; skips offline. Each test
mints a fresh, isolated agent.
"""

from __future__ import annotations

from brain_db_sdk import EncodeBuilder
from brain_db_sdk.wire.types import CreatedAt, SourceContext


def test_encode_returns_a_durable_id(it):
    client, _agent = it.connect_fresh()
    try:
        resp = client.encode(EncodeBuilder("The Eiffel Tower is in Paris.").build()).value
        # WAL-before-ack: a returned response means the write was durably
        # logged, so the log sequence number is assigned and non-zero.
        assert resp.lsn > 0
        assert resp.salience >= 0.0
    finally:
        client.close()


def test_encode_carries_session_and_source_time(it):
    client, _agent = it.connect_fresh()
    try:
        req = (
            EncodeBuilder("We shipped v1 on launch day.")
            .session(42)
            .source(
                SourceContext(
                    created_at=CreatedAt({"Instant": 1_700_000_000_000_000_000}, "Second")
                )
            )
            .build()
        )
        resp = client.encode(req).value
        assert resp.lsn > 0
    finally:
        client.close()


def test_encode_is_idempotent_on_identical_text(it):
    client, _agent = it.connect_fresh()
    try:
        req = EncodeBuilder("A fact I might repeat verbatim.").build()
        first = client.encode(req).value
        second = client.encode(req).value
        assert first.lsn > 0
        assert not first.was_deduplicated
        assert second.memory_id == first.memory_id
        assert second.was_deduplicated
        assert second.lsn == 0
    finally:
        client.close()
