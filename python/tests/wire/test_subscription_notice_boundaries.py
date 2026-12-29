from pathlib import Path

import cbor2
import pytest
from corpus_fixtures import read_body_fixture

from brain_db_sdk.errors import ProtocolError
from brain_db_sdk.wire.types import LiveLaggedEvent, SubscriptionEvent, decode_payload

CORPUS = Path(__file__).resolve().parents[3] / "conformance/corpus"
U64_MAX = (1 << 64) - 1


def live_notice() -> dict:
    return cbor2.loads(read_body_fixture(CORPUS, "resp_memory_live_lagged_event"))


@pytest.mark.parametrize("missed", [0, U64_MAX])
def test_native_live_loss_preserves_count_and_cursor_with_extra_fields(missed: int) -> None:
    raw = live_notice()
    raw["journal"]["data"].update(missed=missed, extra={"position": 0})
    event = decode_payload(SubscriptionEvent, cbor2.dumps(raw))
    assert event.memory_id is None
    assert isinstance(event.journal, LiveLaggedEvent)
    assert event.journal.cursor.position == raw["journal"]["data"]["cursor"]["position"]
    assert event.journal.missed == missed


@pytest.mark.parametrize("bad", [{}, {"missed": None}, {"missed": -1}, {"missed": U64_MAX + 1}])
def test_native_live_loss_requires_an_unsigned_64_bit_count(bad: dict) -> None:
    raw = live_notice()
    del raw["journal"]["data"]["missed"]
    raw["journal"]["data"].update(bad)
    with pytest.raises(ProtocolError, match="invalid SubscriptionEvent body"):
        decode_payload(SubscriptionEvent, cbor2.dumps(raw))


def test_native_stage_completed_discriminant_is_reserved() -> None:
    raw = live_notice()
    raw.pop("journal")
    raw["event_type"] = 27
    raw.update(stage_kind=0, stage_outcome=0, stage_payload=None)
    with pytest.raises(ProtocolError, match="invalid SubscriptionEvent body"):
        decode_payload(SubscriptionEvent, cbor2.dumps(raw))


def test_native_live_loss_refuses_unknown_cursor_fields() -> None:
    raw = live_notice()
    raw["journal"]["data"]["cursor"]["extra"] = None
    with pytest.raises(ProtocolError, match="invalid SubscriptionEvent body"):
        decode_payload(SubscriptionEvent, cbor2.dumps(raw))
