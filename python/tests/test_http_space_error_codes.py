"""Exact-space refusal classification for HTTP responses."""

import io
import json
from email.message import Message
from unittest.mock import patch
from urllib.error import HTTPError

import pytest

from brain_db_sdk.http import BrainHttpClient, BrainHttpError, is_unsupported_on_exact_space


@pytest.mark.parametrize(
    ("engine_code", "message", "expected"),
    [
        pytest.param(
            "exact_space_unsupported", "Planning is unavailable.", True, id="typed-refusal"
        ),
        pytest.param(
            "invalid_argument",
            "PLAN is not supported on an exact space.",
            False,
            id="generic-validation",
        ),
    ],
)
def test_exact_space_refusal_uses_engine_code(
    engine_code: str, message: str, expected: bool
) -> None:
    base_url = "https://brain.example"
    client = BrainHttpClient("brain_test", base_url, space="test-space")
    body = {
        "type": "https://errors.arc-labs.ai/request/invalid",
        "code": "request.invalid",
        "engine_code": engine_code,
        "detail": message,
    }
    headers = Message()
    headers["Content-Type"] = "application/json"
    response = HTTPError(
        f"{base_url}/v1/plan", 400, "Bad Request", headers, io.BytesIO(json.dumps(body).encode())
    )

    with (
        patch.object(client._opener, "open", side_effect=response),
        pytest.raises(BrainHttpError) as excinfo,
    ):
        client.plan({"text": "start"}, {"text": "goal"})

    assert excinfo.value.status == 400
    assert excinfo.value.code == "request.invalid"
    assert is_unsupported_on_exact_space(excinfo.value) is expected
