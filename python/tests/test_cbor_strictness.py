"""Native CBOR strictness: repeated map keys and whole-number floats.

A map that repeats a key is invalid CBOR (RFC 8949 §5.6,
https://www.rfc-editor.org/rfc/rfc8949.html#section-5.6) and is refused whole.
A float is never an integer, even when its value is whole.
"""

from __future__ import annotations

import pytest

from brain_db_sdk.wire.cbor import (
    CborError,
    DuplicateKeyError,
    from_cbor,
    from_cbor_prefix,
    to_cbor,
)
from brain_db_sdk.wire.types import _decode_span


def _hex(text: str) -> bytes:
    return bytes.fromhex(text.replace(" ", ""))


# --- repeated map keys ------------------------------------------------------


@pytest.mark.parametrize(
    "payload",
    [
        pytest.param("a2 6161 01 6161 02", id="text key repeated"),
        pytest.param("bf 6161 01 6161 02 ff", id="indefinite-length map"),
        pytest.param("a2 01 01 1801 02", id="one integer in a short and a long head"),
        pytest.param("a2 6161 01 7f 6161 ff 02", id="definite and indefinite text of one value"),
        pytest.param("a2 01 01 f93c00 02", id="integer 1 and float 1.0 land on one dict entry"),
        pytest.param("a2 01 01 f5 02", id="integer 1 and true land on one dict entry"),
        pytest.param("a2 f93c00 01 fa3f800000 02", id="float 1.0 as a half and a single"),
        pytest.param(
            "a2 fa3f800000 01 fb3ff0000000000000 02", id="float 1.0 as a single and a double"
        ),
        pytest.param(
            "a2 1a00000001 01 1b0000000000000001 02", id="integer 1 in a 4-byte and an 8-byte head"
        ),
        pytest.param("a2 20 01 3800 02", id="integer -1 in a short and a long head"),
        pytest.param("a2 8101 01 8101 02", id="array key repeated"),
        pytest.param("a1 6178 a2 6161 01 6161 02", id="nested map"),
        pytest.param("82 00 a2 6161 01 6161 02", id="map inside an array"),
    ],
)
def test_map_with_a_repeated_key_is_refused(payload: str) -> None:
    with pytest.raises(DuplicateKeyError):
        from_cbor(_hex(payload))


def test_repeated_key_is_a_cbor_error() -> None:
    with pytest.raises(CborError):
        from_cbor(_hex("a2 6161 01 6161 02"))


def test_repeated_key_is_refused_before_a_trailing_section() -> None:
    with pytest.raises(DuplicateKeyError):
        from_cbor_prefix(_hex("a2 6161 01 6161 02") + b"\x00\x00\x80\x3f")


def test_map_with_distinct_keys_decodes_every_entry() -> None:
    assert from_cbor(_hex("a3 01 6161 02 6162 03 6163")) == {1: "a", 2: "b", 3: "c"}
    assert from_cbor(_hex("bf 6161 01 6162 02 ff")) == {"a": 1, "b": 2}


def test_keys_of_distinct_values_are_not_a_repeat() -> None:
    assert from_cbor(_hex("a4 6161 01 4161 02 01 03 02 04")) == {"a": 1, b"a": 2, 1: 3, 2: 4}
    assert from_cbor(_hex("a2 f93c00 01 f94000 02")) == {1.0: 1, 2.0: 2}


def test_indefinite_text_key_is_refused() -> None:
    with pytest.raises(CborError, match="indefinite-length map key at offset 1"):
        from_cbor(_hex("a1 7f 6161 ff 01"))


def test_indefinite_value_is_accepted() -> None:
    assert from_cbor(_hex("a1 6161 7f 6162 ff")) == {"a": "b"}


def test_one_key_in_sibling_maps_is_not_a_repeat() -> None:
    payload = to_cbor([{"a": 1}, {"a": 2}, {"x": {"a": 3}, "a": 4}])
    assert from_cbor(payload) == [{"a": 1}, {"a": 2}, {"x": {"a": 3}, "a": 4}]


def test_prefix_decode_with_distinct_keys_reports_the_consumed_length() -> None:
    body = to_cbor({"a": 1, "b": 2})
    value, consumed = from_cbor_prefix(body + b"\x00\x00\x80\x3f")
    assert value == {"a": 1, "b": 2}
    assert consumed == len(body)


# --- whole-number floats where an integer is expected -----------------------


def test_decoder_keeps_a_whole_number_float_a_float() -> None:
    value = from_cbor(_hex("a2 6573746172 74 f93c00 63656e64 02"))
    assert value == {"start": 1.0, "end": 2}
    assert type(value["start"]) is float


@pytest.mark.parametrize("encoded_start", ["f93c00", "fa3f800000", "fb3ff0000000000000"])
def test_whole_number_float_for_an_integer_field_is_refused(encoded_start: str) -> None:
    span = from_cbor(_hex(f"a2 6573746172 74 {encoded_start} 63656e64 02"))
    with pytest.raises(ValueError, match="start must be an unsigned 32-bit integer"):
        _decode_span(span)


def test_integer_for_an_integer_field_is_accepted() -> None:
    span = _decode_span(from_cbor(_hex("a2 6573746172 74 01 63656e64 02")))
    assert span == {"start": 1, "end": 2}
    assert type(span["start"]) is int
