"""Memory ids in evidence form: 16 big-endian bytes, and back (offline).

Mirrors `typescript/test/memory-id`: the same vector and the same refusals.
"""

from __future__ import annotations

import pytest

import brain_db_sdk as entry
from brain_db_sdk import memory_id_bytes, memory_id_from_bytes

U128_MAX = (1 << 128) - 1


def test_a_fixed_vector_is_big_endian() -> None:
    memory_id = 0x0102030405060708090A0B0C0D0E0F10
    expected = bytes(range(1, 17))
    assert memory_id_bytes(memory_id) == expected
    assert memory_id_from_bytes(expected) == memory_id
    assert memory_id_bytes(1) == b"\x00" * 15 + b"\x01"


@pytest.mark.parametrize("memory_id", [0, 1, 255, 256, 1 << 64, (1 << 127) + 5, U128_MAX])
def test_round_trip(memory_id: int) -> None:
    data = memory_id_bytes(memory_id)
    assert isinstance(data, bytes)
    assert len(data) == 16
    assert memory_id_from_bytes(data) == memory_id
    assert memory_id_from_bytes(bytearray(data)) == memory_id


@pytest.mark.parametrize("memory_id", [-1, 1 << 128])
def test_an_id_outside_u128_is_refused(memory_id: int) -> None:
    with pytest.raises(ValueError, match="u128"):
        memory_id_bytes(memory_id)


@pytest.mark.parametrize("memory_id", [True, 1.0, "1", b"\x01", None])
def test_a_non_int_id_is_refused(memory_id: object) -> None:
    with pytest.raises(TypeError):
        memory_id_bytes(memory_id)  # type: ignore[arg-type]


@pytest.mark.parametrize("length", [0, 15, 17, 32])
def test_bytes_of_the_wrong_length_are_refused(length: int) -> None:
    with pytest.raises(ValueError, match="16 bytes"):
        memory_id_from_bytes(b"\x00" * length)


@pytest.mark.parametrize("data", ["0" * 16, list(range(16)), 7, None])
def test_non_bytes_are_refused(data: object) -> None:
    with pytest.raises(TypeError):
        memory_id_from_bytes(data)  # type: ignore[arg-type]


def test_the_entry_exports_both() -> None:
    assert "memory_id_bytes" in entry.__all__
    assert "memory_id_from_bytes" in entry.__all__
