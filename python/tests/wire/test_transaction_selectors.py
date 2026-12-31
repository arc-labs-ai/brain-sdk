import cbor2
import pytest

from brain_db_sdk.wire.types import (
    ActAs,
    TxnAbortRequest,
    TxnBeginRequest,
    TxnCommitRequest,
    decode_payload,
    encode_payload,
)

ID = bytes(range(16))
CASES = [
    (TxnBeginRequest, {"timeout_seconds": 7}),
    (TxnCommitRequest, {}),
    (TxnAbortRequest, {}),
]


@pytest.mark.parametrize(("typ", "fields"), CASES)
def test_transaction_selector_preserves_the_engine_map_shape(typ: type, fields: dict) -> None:
    base = {"txn_id": ID, **fields}
    for selector, typed, encoded in [
        (None, None, {}),
        ({"namespace": "team", "space": ""}, ActAs("team", ""), {"namespace": "team", "space": ""}),
        (
            {"namespace": "team", "space": "team:notes", "subject": "member", "grant": 6},
            ActAs("team", "team:notes", 6, "member"),
            {"namespace": "team", "space": "team:notes", "subject": "member", "grant": 6},
        ),
    ]:
        expected = base if typed is None else {**base, "act_as": encoded}
        assert encode_payload(typ(**base, act_as=typed)) == cbor2.dumps(expected)
        assert decode_payload(typ, cbor2.dumps(expected)).act_as == typed
        assert decode_payload(typ, cbor2.dumps({**base, "act_as": selector})).act_as == typed


@pytest.mark.parametrize(("typ", "fields"), CASES)
@pytest.mark.parametrize(
    "extra",
    [
        {"selector": None},
        {"act_as": {"namespace": "team"}},
        {"act_as": {"namespace": "team", "space": "", "space_id": ID}},
        {"act_as": {"namespace": "team", "space": ID}},
        {"act_as": {"namespace": "team", "space": "", "grant": 1 << 32}},
        {"act_as": []},
    ],
)
def test_transaction_requests_refuse_unknown_fields_and_malformed_selectors(
    typ: type,
    fields: dict,
    extra: dict,
) -> None:
    with pytest.raises((KeyError, TypeError, ValueError)):
        decode_payload(typ, cbor2.dumps({"txn_id": ID, **fields, **extra}))
