"""Live PLAN round trips on exact spaces."""

from __future__ import annotations

from brain_db_sdk import EncodeBuilder
from brain_db_sdk.wire.types import PlanBudget, PlanRequest, PlanState, PlanStrategy

# The server caps `budget.max_steps` at its configured max_traversal_depth (10
# by default) and rejects anything larger with a validation error, so a
# realistic budget stays at or under that bound.
MAX_STEPS = 8


def _budget() -> PlanBudget:
    return PlanBudget(max_steps=MAX_STEPS, max_wall_time_ms=5_000, max_branches_explored=32)


def test_plan_between_two_memories_round_trips(it):
    client, _space = it.connect_fresh()
    try:
        start = client.encode(EncodeBuilder("Start: I am in Paris.").build()).value.memory_id
        goal = client.encode(EncodeBuilder("Goal: I want to reach Rome.").build()).value.memory_id

        steps = client.plan(
            PlanRequest(
                start=PlanState.by_memory_id(start),
                goal=PlanState.by_memory_id(goal),
                budget=_budget(),
                strategy_hint=PlanStrategy.AUTO,
                session_filter=None,
                txn_id=None,
                trace=False,
            )
        ).value
        assert [step.step_index for step in steps] == list(range(len(steps)))
    finally:
        client.close()


def test_plan_to_a_text_goal_round_trips(it):
    client, _space = it.connect_fresh()
    try:
        start = client.encode(
            EncodeBuilder("The project kicked off in January.").build()
        ).value.memory_id

        steps = client.plan(
            PlanRequest(
                start=PlanState.by_memory_id(start),
                goal=PlanState.by_text("the project shipped"),
                budget=_budget(),
                strategy_hint=PlanStrategy.A_STAR,
                session_filter=None,
                txn_id=None,
                trace=False,
            )
        ).value
        assert [step.step_index for step in steps] == list(range(len(steps)))
    finally:
        client.close()
