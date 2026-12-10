"""Live REASON round trips on exact spaces."""

from __future__ import annotations

from brain_db_sdk import EncodeBuilder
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


def test_reason_from_a_text_observation_round_trips(it):
    client, _space = it.connect_fresh()
    try:
        inferences = client.reason(_request(ObservationInput.by_text("the lights are off"))).value
        assert len(inferences) <= MAX_INFERENCES
        assert [step.step_index for step in inferences] == list(range(len(inferences)))
    finally:
        client.close()


def test_reason_from_a_memory_observation_round_trips(it):
    client, _space = it.connect_fresh()
    try:
        memory_id = client.encode(
            EncodeBuilder("The server room lost power at 3am.").build()
        ).value.memory_id

        inferences = client.reason(_request(ObservationInput.by_memory_id(memory_id))).value
        assert len(inferences) <= MAX_INFERENCES
        assert [step.step_index for step in inferences] == list(range(len(inferences)))
    finally:
        client.close()
