"""Native wire integers: a float is never an integer, even when whole.

brain-db refuses a float header wherever its type holds an integer, so the
SDK decoders refuse one too instead of truncating it.
"""

from __future__ import annotations

from typing import Any

import pytest

from brain_db_sdk.wire.types import (
    ActAs,
    AuthCredentials,
    InspectComposeUsage,
    InspectDerivationStage,
    StatementKind,
)

_USAGE = {"input": 3, "cached_input": 1, "output": 2, "reasoning": 0}


@pytest.mark.parametrize("bad", [3.0, 1.7])
def test_auth_token_byte_float_is_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="Token byte"):
        AuthCredentials.from_cbor_value({"Token": [1, bad]})


def test_auth_token_bytes_are_accepted() -> None:
    assert AuthCredentials.from_cbor_value({"Token": [1, 255]}).value == [1, 255]


def test_auth_token_byte_outside_u8_is_refused() -> None:
    with pytest.raises(ValueError, match="Token byte"):
        AuthCredentials.from_cbor_value({"Token": [256]})


@pytest.mark.parametrize("bad", [3.0, 1.7])
def test_act_as_grant_float_is_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="grant"):
        ActAs.from_map({"namespace": "ns", "space": "sp", "grant": bad})


def test_act_as_grant_integer_is_accepted() -> None:
    assert ActAs.from_map({"namespace": "ns", "space": "sp", "grant": 7}).grant == 7
    assert ActAs.from_map({"namespace": "ns", "space": "sp"}).grant == 0


@pytest.mark.parametrize("bad", [3.0, 1.7])
def test_custom_statement_kind_float_is_refused(bad: float) -> None:
    with pytest.raises(ValueError, match="Custom statement kind"):
        StatementKind.to_storage_byte({"Custom": bad})


def test_custom_statement_kind_integer_is_accepted() -> None:
    assert StatementKind.to_storage_byte({"Custom": 200}) == 200


@pytest.mark.parametrize("bad", [3.0, 1.7])
def test_derivation_stage_elapsed_float_is_refused(bad: float) -> None:
    stage = {"stage": "end_to_end", "outcome": "success", "elapsed_ns": bad}
    with pytest.raises(ValueError, match="elapsed_ns"):
        InspectDerivationStage.from_map(stage)


def test_derivation_stage_elapsed_integer_is_accepted() -> None:
    stage = {"stage": "end_to_end", "outcome": "success", "elapsed_ns": 42}
    assert InspectDerivationStage.from_map(stage).elapsed_ns == 42


@pytest.mark.parametrize("field", list(_USAGE))
@pytest.mark.parametrize("bad", [3.0, 1.7])
def test_compose_usage_float_is_refused(field: str, bad: float) -> None:
    usage: dict[str, Any] = {**_USAGE, field: bad}
    with pytest.raises(ValueError, match=field):
        InspectComposeUsage.from_map(usage)


def test_compose_usage_integers_are_accepted() -> None:
    assert InspectComposeUsage.from_map(_USAGE) == InspectComposeUsage(3, 1, 2, 0)
