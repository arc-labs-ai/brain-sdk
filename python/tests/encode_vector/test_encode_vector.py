"""Live ENCODE_VECTOR_DIRECT refusals on exact spaces."""

from __future__ import annotations

import math
import struct
import uuid

import pytest

from brain_db_sdk import EncodeBuilder
from brain_db_sdk.errors import ServerError
from brain_db_sdk.wire.types import EncodeVectorDirectRequest, MemoryKind


def _unit_vector(dim: int) -> list[float]:
    """A normalized constant vector — a valid unit embedding of `dim` floats."""
    return [1.0 / math.sqrt(dim)] * dim


def _request(fingerprint: bytes, *, vector: list[float], label: str) -> EncodeVectorDirectRequest:
    return EncodeVectorDirectRequest(
        text=f"{label} {uuid.uuid4()}",
        model_fingerprint=fingerprint,
        session_id=0,
        kind=MemoryKind.EPISODIC,
        salience_hint=0.5,
        edges=[],
        txn_id=None,
        deduplicate=False,
        vector=vector,
    )


@pytest.fixture
def fingerprint(it):
    """The server's embedding-model fingerprint.

    A direct-vector write must carry it, so the server knows the pre-computed
    vector came from the same model it would have used. A normal ENCODE response
    reports it, so learn it rather than hard-coding a value that changes with the
    model.
    """
    client, _space = it.connect_fresh()
    try:
        return client.encode(EncodeBuilder("fingerprint probe").build()).value.embedding_model_fp
    finally:
        client.close()


@pytest.fixture
def vector_dim(it) -> int:
    """The vector width advertised by the server."""
    client, _space = it.connect_fresh()
    try:
        return client.capabilities().value.capabilities.vector_dim
    finally:
        client.close()


def test_encode_vector_direct_is_refused(it, fingerprint, vector_dim) -> None:
    client, _space = it.connect_fresh()
    try:
        with pytest.raises(ServerError, match="ENCODE_VECTOR_DIRECT") as excinfo:
            client.encode_vector_direct(
                _request(
                    fingerprint, vector=_unit_vector(vector_dim), label="client-supplied vector"
                )
            )
        assert excinfo.value.code == 0x004E
    finally:
        client.close()


@pytest.mark.parametrize("offset", [-1, 1, None], ids=["one-short", "one-long", "way-off"])
def test_encode_vector_direct_with_wrong_length_is_refused(
    it, fingerprint, vector_dim, offset
) -> None:
    dim = 8 if offset is None else vector_dim + offset
    client, _space = it.connect_fresh()
    try:
        with pytest.raises(ServerError, match="ENCODE_VECTOR_DIRECT") as excinfo:
            client.encode_vector_direct(
                _request(fingerprint, vector=_unit_vector(dim), label=f"dim {dim}")
            )
        assert excinfo.value.code == 0x004E
    finally:
        client.close()


def test_encode_vector_direct_with_byte_swapped_vector_is_refused(
    it, fingerprint, vector_dim
) -> None:
    client, _space = it.connect_fresh()
    try:
        swapped = [struct.unpack("<f", struct.pack(">f", x))[0] for x in _unit_vector(vector_dim)]
        with pytest.raises(ServerError, match="ENCODE_VECTOR_DIRECT") as excinfo:
            client.encode_vector_direct(_request(fingerprint, vector=swapped, label="byte-swapped"))
        assert excinfo.value.code == 0x004E
    finally:
        client.close()


def test_encode_vector_direct_with_wrong_fingerprint_is_refused(it, vector_dim) -> None:
    client, _space = it.connect_fresh()
    try:
        with pytest.raises(ServerError, match="ENCODE_VECTOR_DIRECT") as excinfo:
            client.encode_vector_direct(
                _request(b"\x00" * 16, vector=_unit_vector(vector_dim), label="wrong fingerprint")
            )
        assert excinfo.value.code == 0x004E
    finally:
        client.close()
