import json
from http.client import HTTPResponse
from unittest.mock import Mock

import pytest

from brain_db_sdk.http.sse import Subscription, SubscriptionDecodeError
from brain_db_sdk.http.types import LiveLaggedEvent

U64_MAX = (1 << 64) - 1


def subscription(body: dict[str, object], cursor: str = "journal:44") -> Subscription:
    response = Mock(spec=HTTPResponse)
    response.headers = {}
    response.read1.side_effect = [
        f"event: live_lagged\nid: {cursor}\ndata: {json.dumps(body)}\n\n".encode(),
        b"",
    ]
    return Subscription(response)


@pytest.mark.parametrize("missed", [0, U64_MAX])
def test_sse_live_loss_preserves_exact_unsigned_count_and_cursor(missed: int) -> None:
    with subscription({"missed": str(missed), "additional": [1, 2]}) as feed:
        assert next(feed) == LiveLaggedEvent("journal:44", missed)
        assert feed.last_event_id == "journal:44"


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"missed": None},
        {"missed": ""},
        {"missed": 0},
        {"missed": "-1"},
        {"missed": str(U64_MAX + 1)},
    ],
)
def test_sse_live_loss_requires_an_unsigned_decimal_count(body: dict[str, object]) -> None:
    with subscription(body) as feed, pytest.raises(SubscriptionDecodeError, match="missed"):
        next(feed)


def test_sse_live_loss_requires_a_cursor() -> None:
    with subscription({"missed": "0"}, "") as feed:
        with pytest.raises(SubscriptionDecodeError, match="cursor"):
            next(feed)
        assert feed.last_event_id is None
