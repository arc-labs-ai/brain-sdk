"""The space refusal predicates, on both tiers (offline).

Brain refuses a read or write in a space that was never created, and a verb a
created space does not serve, with the same code -- ``InvalidArgument``
(``0x0040``) -- and no ``details``. The message is the only thing that tells
them apart from each other and from every other validation refusal, so these
pin which messages each predicate accepts and which it does not.
"""

from __future__ import annotations

import pytest

import brain_db_sdk as entry
from brain_db_sdk import http as http_entry
from brain_db_sdk.errors import (
    ServerError,
    invalid_field,
    is_retryable,
    is_space_not_found,
    is_unsupported_on_exact_space,
)
from brain_db_sdk.http.errors import BrainHttpError
from brain_db_sdk.wire.types import ErrorCategory, ErrorCode, ErrorResponse

NOT_CREATED = "space not found: this space was never created; create it with SPACE_CREATE first"
UNSUPPORTED = [
    "ENTITY_UPDATE is not supported on an exact space: its graph is written by extraction, "
    + "ENTITY_CREATE and RELATION_CREATE",
    "STATEMENT_TOMBSTONE is not supported on an exact space: its claims are read through "
    + "STATEMENT_GET, STATEMENT_LIST, STATEMENT_HISTORY and RECALL",
    "RELATION_CREATE properties are not supported on an exact space",
]


def _server(message: str, code: int = ErrorCode.INVALID_ARGUMENT) -> ServerError:
    return ServerError.from_response(
        ErrorResponse(code, ErrorCategory.VALIDATION, message, None, None)
    )


def _http(message: str, engine_code: str | None = "invalid_argument") -> BrainHttpError:
    return BrainHttpError(400, "bad_request", message, (), engine_code)


def test_a_never_created_space_is_recognised() -> None:
    err = _server(NOT_CREATED)
    assert is_space_not_found(err)
    assert not is_unsupported_on_exact_space(err)
    assert invalid_field(err) is None
    assert not is_retryable(err)


@pytest.mark.parametrize("message", UNSUPPORTED)
def test_a_verb_a_created_space_does_not_serve_is_recognised(message: str) -> None:
    err = _server(message)
    assert is_unsupported_on_exact_space(err)
    assert not is_space_not_found(err)
    assert not is_retryable(err)


@pytest.mark.parametrize(
    "message",
    [
        "evidence decode: bad id",
        "the space not found was a typo",  # substring, not the prefix
        "RELATION_CREATE properties are not supported",
    ],
)
def test_other_invalid_argument_messages_match_neither(message: str) -> None:
    err = _server(message)
    assert not is_space_not_found(err)
    assert not is_unsupported_on_exact_space(err)


def test_the_code_must_be_invalid_argument() -> None:
    # Same text under another code is some other refusal.
    for message in [NOT_CREATED, UNSUPPORTED[0]]:
        err = _server(message, code=ErrorCode.PERMISSION_DENIED)
        assert not is_space_not_found(err)
        assert not is_unsupported_on_exact_space(err)


def test_non_server_errors_match_neither() -> None:
    for err in [ValueError(NOT_CREATED), ConnectionError(UNSUPPORTED[0]), _http(NOT_CREATED)]:
        assert not is_space_not_found(err)
        assert not is_unsupported_on_exact_space(err)


def test_the_http_tier_recognises_both_from_the_engine_code() -> None:
    assert http_entry.is_space_not_found(_http(NOT_CREATED))
    assert not http_entry.is_unsupported_on_exact_space(_http(NOT_CREATED))
    for message in UNSUPPORTED:
        assert http_entry.is_unsupported_on_exact_space(_http(message))
        assert not http_entry.is_space_not_found(_http(message))


def test_the_http_tier_requires_the_invalid_argument_engine_code() -> None:
    for engine_code in [None, "not_found", "conflict"]:
        assert not http_entry.is_space_not_found(_http(NOT_CREATED, engine_code))
        assert not http_entry.is_unsupported_on_exact_space(_http(UNSUPPORTED[0], engine_code))
    assert not http_entry.is_space_not_found(_server(NOT_CREATED))


def test_both_entries_export_the_predicates() -> None:
    assert entry.is_space_not_found is is_space_not_found
    assert entry.is_unsupported_on_exact_space is is_unsupported_on_exact_space
    assert "is_space_not_found" in entry.__all__
    assert "is_unsupported_on_exact_space" in entry.__all__
    assert "is_space_not_found" in http_entry.__all__
    assert "is_unsupported_on_exact_space" in http_entry.__all__
