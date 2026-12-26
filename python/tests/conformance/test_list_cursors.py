"""SESSION_LIST, SPACE_LIST, ENTITY_TYPE_LIST and EXTRACTOR_LIST cursor pages.

The hex pins are the bytes the Rust and TypeScript SDKs encode for the same
values, so the three mirrors put identical bytes on the wire: ``limit`` and an
opaque ``cursor`` on every request, ``next_cursor`` on every page.
"""

from __future__ import annotations

import pytest

from brain_db_sdk.wire import types as t
from brain_db_sdk.wire.cbor import to_cbor
from brain_db_sdk.wire.opcode import Opcode

_SESSION_LIST_REQUEST_HEX = "a2656c696d6974183266637572736f72820102"
_SPACE_LIST_REQUEST_HEX = "a2656c696d69741903e866637572736f728118ff"
_SPACE_LIST_FILTERED_REQUEST_HEX = "a3656c696d69740266637572736f72806673706163657382627331627332"
_ENTITY_TYPE_LIST_REQUEST_HEX = "a2656c696d69740766637572736f7283186f18721867"
_EXTRACTOR_LIST_REQUEST_HEX = "a2656c696d69740166637572736f7280"
_SESSION_LIST_RESPONSE_HEX = (
    "a36873706163655f696450222222222222222222222222222222226873657373696f6e7381a56a7365"
    "7373696f6e5f69640775637265617465645f61745f756e69785f6e616e6f7301766c6173745f61637469"
    "76655f756e69785f6e616e6f7302657469746c6561746c6d656d6f72795f636f756e74036b6e6578745f"
    "637572736f72820102"
)
_SPACE_LIST_RESPONSE_HEX = (
    "a36673706163657381a5657370616365617375637265617465645f61745f756e69785f6e616e6f730176"
    "6c6173745f6163746976655f756e69785f6e616e6f73026c6d656d6f72795f636f756e74036d73657373"
    "696f6e5f636f756e74046b6e6578745f637572736f72807463726f73735f73686172645f636f6d706c65"
    "7465f5"
)
_ENTITY_TYPE_LIST_RESPONSE_HEX = (
    "a2656974656d7381a46e656e746974795f747970655f6964016a747970655f716e616d656a6f72673a50"
    "6572736f6e686465636c61726564f575637265617465645f61745f756e69785f6e616e6f73056b6e6578"
    "745f637572736f7281186f"
)
_EXTRACTOR_LIST_RESPONSE_HEX = (
    "a2656974656d7381a66c657874726163746f725f696407696e616d657370616365636f7267646e616d65"
    "6b6f72672e64656661756c74646b696e64026e736368656d615f76657273696f6e017563726561746564"
    "5f61745f756e69785f6e616e6f73056b6e6578745f637572736f7280"
)

_CASES = [
    pytest.param(
        t.SessionListRequest(50, b"\x01\x02"), _SESSION_LIST_REQUEST_HEX, id="session-request"
    ),
    pytest.param(t.SpaceListRequest(1000, b"\xff"), _SPACE_LIST_REQUEST_HEX, id="space-request"),
    pytest.param(
        t.SpaceListRequest(2, b"", spaces=["s1", "s2"]),
        _SPACE_LIST_FILTERED_REQUEST_HEX,
        id="space-request-filtered",
    ),
    pytest.param(
        t.EntityTypeListRequest(7, b"org"), _ENTITY_TYPE_LIST_REQUEST_HEX, id="entity-type-request"
    ),
    pytest.param(
        t.ExtractorListRequest(1, b""), _EXTRACTOR_LIST_REQUEST_HEX, id="extractor-request"
    ),
    pytest.param(
        t.SessionListResponse(
            b"\x22" * 16,
            [
                t.SessionView(
                    session_id=7,
                    created_at_unix_nanos=1,
                    last_active_unix_nanos=2,
                    title="t",
                    memory_count=3,
                )
            ],
            b"\x01\x02",
        ),
        _SESSION_LIST_RESPONSE_HEX,
        id="session-page-with-cursor",
    ),
    pytest.param(
        t.SpaceListResponse([t.SpaceView("s", 1, 2, 3, 4)], b"", cross_shard_complete=True),
        _SPACE_LIST_RESPONSE_HEX,
        id="space-last-page",
    ),
    pytest.param(
        t.EntityTypeListResponseFrame([t.EntityTypeListItem(1, "org:Person", True, 5)], b"o"),
        _ENTITY_TYPE_LIST_RESPONSE_HEX,
        id="entity-type-page-with-cursor",
    ),
    pytest.param(
        t.ExtractorListResponseFrame([t.ExtractorListItem(7, "org", "org.default", 2, 1, 5)], b""),
        _EXTRACTOR_LIST_RESPONSE_HEX,
        id="extractor-last-page",
    ),
]


@pytest.mark.parametrize(("value", "pinned"), _CASES)
def test_list_cursor_pages_encode_the_pinned_bytes_and_decode_them_back(value, pinned):
    assert t.encode_payload(value).hex() == pinned
    assert t.decode_payload(type(value), bytes.fromhex(pinned)) == value


@pytest.mark.parametrize(
    "request_type",
    [t.SessionListRequest, t.SpaceListRequest, t.EntityTypeListRequest, t.ExtractorListRequest],
)
def test_list_request_carries_act_as_and_starts_on_an_empty_cursor(request_type):
    first = request_type(10)
    assert first.cursor == b""
    assert t.encode_payload(first) == to_cbor({"limit": 10, "cursor": []})
    resumed = request_type(
        10, b"\x09\x08", t.ActAs.from_map({"namespace": "tenant", "space": "main"})
    )
    back = t.decode_payload(request_type, t.encode_payload(resumed))
    assert back == resumed
    assert back.act_as is not None
    assert (back.act_as.namespace, back.act_as.space) == ("tenant", "main")


def test_space_list_filter_sits_between_cursor_and_act_as():
    request = t.SpaceListRequest(
        2,
        b"",
        t.ActAs.from_map({"namespace": "tenant", "space": "main"}),
        spaces=["s1", "s2"],
    )
    encoded = t.encode_payload(request)
    assert encoded.hex().startswith(
        "a4656c696d69740266637572736f72806673706163657382627331627332666163745f6173"
    )
    assert list(request.to_map()) == ["limit", "cursor", "spaces", "act_as"]
    assert t.decode_payload(t.SpaceListRequest, encoded) == request
    assert t.decode_payload(t.SpaceListRequest, bytes.fromhex(_SPACE_LIST_REQUEST_HEX)).spaces == []
    assert t.SPACE_LIST_MAX_SPACES == 200


@pytest.mark.parametrize(
    "request_type",
    [t.SessionListRequest, t.SpaceListRequest, t.EntityTypeListRequest, t.ExtractorListRequest],
)
@pytest.mark.parametrize("body", [{"limit": 1}, {"cursor": []}], ids=["no-cursor", "no-limit"])
def test_list_request_without_limit_or_cursor_is_refused(request_type, body):
    with pytest.raises(KeyError):
        t.decode_payload(request_type, to_cbor(body))


@pytest.mark.parametrize(
    ("response_type", "body"),
    [
        (t.SessionListResponse, {"space_id": b"\x00" * 16, "sessions": []}),
        (t.SpaceListResponse, {"spaces": [], "cross_shard_complete": True}),
        (t.EntityTypeListResponseFrame, {"items": [], "total": 0}),
        (t.ExtractorListResponseFrame, {"items": [], "total": 0, "is_final": True}),
    ],
)
def test_a_page_without_next_cursor_is_refused(response_type, body):
    with pytest.raises(KeyError):
        t.decode_payload(response_type, to_cbor(body))


def test_list_maxima_and_opcodes():
    assert t.SESSION_LIST_MAX_LIMIT == 1000
    assert t.SPACE_LIST_MAX_LIMIT == 1000
    assert t.ENTITY_TYPE_LIST_MAX_LIMIT == 1000
    assert t.EXTRACTOR_LIST_MAX_LIMIT == 1000
    assert (Opcode.SESSION_LIST_REQ, Opcode.SESSION_LIST_RESP) == (0x0074, 0x00F4)
    assert (Opcode.SPACE_LIST_REQ, Opcode.SPACE_LIST_RESP) == (0x0071, 0x00F1)
    assert (Opcode.ENTITY_TYPE_LIST_REQ, Opcode.ENTITY_TYPE_LIST_RESP) == (0x0139, 0x01B9)
    assert (Opcode.EXTRACTOR_LIST_REQ, Opcode.EXTRACTOR_LIST_RESP) == (0x0124, 0x01A4)
