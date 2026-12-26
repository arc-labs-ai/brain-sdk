"""SPACE_STATE and RECEIPT_LOOKUP invariants the corpus cannot show.

The corpus pins the bytes of valid values; these pin what a caller may not
build: a statistic both exact and unknown, and a lookup with no selector or two.
"""

from __future__ import annotations

import pytest

from brain_db_sdk.wire.types import (
    Count,
    Known,
    ReceiptLookupBy,
    ReceiptLookupRequest,
    ReceiptLookupResponse,
    SpaceCounts,
    UnknownReason,
    decode_payload,
    encode_payload,
)


def test_known_is_exact_or_unknown_never_both() -> None:
    counts = SpaceCounts(
        memories=Count("exact", 1),
        entities=Count("exact", 2),
        relations=Count("exact", 3),
        sessions=Count("exact", 4),
        statements=Count("exact", 5),
        forgotten=Count("exact", 0),
    )
    assert Known.exact(counts).value == counts
    assert Known.unknown(UnknownReason.REBUILDING).reason == "rebuilding"
    with pytest.raises(ValueError, match="exact statistic"):
        Known("exact", value=counts, reason=UnknownReason.UNAVAILABLE)
    with pytest.raises(ValueError, match="unknown statistic"):
        Known("unknown", reason="stale")


@pytest.mark.parametrize("selectors", [{}, {"idempotency_key": bytes(16), "server_request_id": 1}])
def test_receipt_lookup_takes_exactly_one_selector(selectors: dict) -> None:
    with pytest.raises(ValueError, match="exactly one selector"):
        ReceiptLookupBy(**selectors)


def test_receipt_lookup_by_request_id_round_trips() -> None:
    request = ReceiptLookupRequest(ReceiptLookupBy(server_request_id=(1 << 128) - 1))
    assert decode_payload(ReceiptLookupRequest, encode_payload(request)) == request


def test_only_a_found_lookup_carries_a_receipt() -> None:
    with pytest.raises(ValueError, match="exactly when"):
        ReceiptLookupResponse("found")
