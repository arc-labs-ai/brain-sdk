"""Live REASON refusals on exact spaces."""

from __future__ import annotations

import pytest

from brain_db_sdk import EncodeBuilder
from brain_db_sdk.errors import ServerError
from brain_db_sdk.wire.types import ObservationInput, ReasonRequest

MAX_INFERENCES = 32


def _request(observation: ObservationInput) -> ReasonRequest:
    return ReasonRequest(
        observation=observation,
        depth=4,
        confidence_threshold=0.6,
        session_filter=None,
        max_inferences=MAX_INFERENCES,
        budget_wall_time_ms=2_000,
        txn_id=None,
        trace=False,
    )


def test_reason_from_a_text_observation_is_refused(it):
    client, _space = it.connect_fresh()
    try:
        with pytest.raises(ServerError, match="REASON") as excinfo:
            client.reason(_request(ObservationInput.by_text("the lights are off")))
        assert excinfo.value.code == 0x004E
    finally:
        client.close()


def test_reason_from_a_memory_observation_is_refused(it):
    client, _space = it.connect_fresh()
    try:
        memory_id = client.encode(
            EncodeBuilder("The server room lost power at 3am.").build()
        ).value.memory_id

        with pytest.raises(ServerError, match="REASON") as excinfo:
            client.reason(_request(ObservationInput.by_memory_id(memory_id)))
        assert excinfo.value.code == 0x004E
    finally:
        client.close()
