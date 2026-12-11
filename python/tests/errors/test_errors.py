"""The space refusal predicates, on both tiers (offline).

A never-created space uses the InvalidArgument code and the space-not-found
message prefix. Exact-space refusals use the native code or HTTP engine code
regardless of message text.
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
    "Operation refused.",
]


def _server(message: str, code: int = ErrorCode.INVALID_ARGUMENT) -> ServerError:
    return ServerError.from_response(
        ErrorResponse(code, ErrorCategory.VALIDATION, message, None, None)
    )


def _http(
    message: str, engine_code: str | None = "invalid_argument", *, status: int = 400
) -> BrainHttpError:
    return BrainHttpError(status, "request.invalid", message, (), engine_code)


def test_a_never_created_space_is_recognised() -> None:
    err = _server(NOT_CREATED)
    assert is_space_not_found(err)
    assert not is_unsupported_on_exact_space(err)
    assert invalid_field(err) is None
    assert not is_retryable(err)


@pytest.mark.parametrize("message", UNSUPPORTED)
def test_an_exact_space_refusal_is_recognised(message: str) -> None:
    err = _server(message, code=ErrorCode.EXACT_SPACE_UNSUPPORTED)
    assert is_unsupported_on_exact_space(err)
    assert not is_space_not_found(err)
    assert not is_retryable(err)


@pytest.mark.parametrize(
    "message",
    [
        "evidence decode: bad id",
        "the space not found was a typo",  # substring, not the prefix
        "RELATION_CREATE properties are not supported",
        *UNSUPPORTED[:-1],
    ],
)
def test_other_invalid_argument_messages_match_neither(message: str) -> None:
    err = _server(message)
    assert not is_space_not_found(err)
    assert not is_unsupported_on_exact_space(err)


@pytest.mark.parametrize("code", [ErrorCode.PERMISSION_DENIED, ErrorCode.SPACE_REQUIRED])
def test_other_native_codes_match_neither(code: int) -> None:
    for message in [NOT_CREATED, UNSUPPORTED[0]]:
        err = _server(message, code=code)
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
        err = _http(message, engine_code="exact_space_unsupported")
        assert http_entry.is_unsupported_on_exact_space(err)
        assert not http_entry.is_space_not_found(err)


def test_http_other_engine_codes_and_status_alone_do_not_classify() -> None:
    for engine_code in [None, "not_found", "conflict", "space_required"]:
        assert not http_entry.is_space_not_found(_http(NOT_CREATED, engine_code))
        assert not http_entry.is_unsupported_on_exact_space(_http(UNSUPPORTED[0], engine_code))
    for message in UNSUPPORTED[:-1]:
        assert not http_entry.is_unsupported_on_exact_space(_http(message))
    assert not http_entry.is_unsupported_on_exact_space(_http(UNSUPPORTED[0], None, status=404))
    assert not http_entry.is_space_not_found(_server(NOT_CREATED))


def test_both_entries_export_the_predicates() -> None:
    assert entry.is_space_not_found is is_space_not_found
    assert entry.is_unsupported_on_exact_space is is_unsupported_on_exact_space
    assert "is_space_not_found" in entry.__all__
    assert "is_unsupported_on_exact_space" in entry.__all__
    assert "is_space_not_found" in http_entry.__all__
    assert "is_unsupported_on_exact_space" in http_entry.__all__
