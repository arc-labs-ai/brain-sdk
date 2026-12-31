"""Native space refusal classification through the ERROR payload codec."""

import pytest

from brain_db_sdk import is_unsupported_on_exact_space
from brain_db_sdk.errors import ServerError
from brain_db_sdk.wire.types import (
    ErrorCategory,
    ErrorCode,
    ErrorResponse,
    decode_payload,
    encode_payload,
)


@pytest.mark.parametrize(
    ("wire_code", "declared_code", "message", "expected"),
    [
        pytest.param(
            0x004E,
            ErrorCode.EXACT_SPACE_UNSUPPORTED,
            "Operation refused.",
            True,
            id="exact-space-unsupported",
        ),
        pytest.param(
            0x0040,
            ErrorCode.INVALID_ARGUMENT,
            "Verb is not supported on an exact space.",
            False,
            id="generic-validation",
        ),
        pytest.param(
            0x004D,
            ErrorCode.SPACE_REQUIRED,
            "Verb is not supported on an exact space.",
            False,
            id="space-required",
        ),
    ],
)
def test_exact_space_refusal_uses_native_code(
    wire_code: int, declared_code: int, message: str, expected: bool
) -> None:
    payload = encode_payload(
        ErrorResponse(wire_code, ErrorCategory.VALIDATION, message, None, None)
    )
    error = ServerError.from_response(decode_payload(ErrorResponse, payload))

    assert error.code == wire_code == declared_code
    assert is_unsupported_on_exact_space(error) is expected
