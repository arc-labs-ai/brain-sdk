"""Memory ids in evidence form.

ENCODE, MEMORY_LIST and RECALL report a memory id as an unsigned 128-bit
integer. Relation and statement evidence (:meth:`EvidenceRef.inline
<brain_db_sdk.wire.types.EvidenceRef.inline>`) names the same memory as its 16
big-endian bytes. These two functions convert between the forms and refuse
anything that is not a u128 or exactly 16 bytes.
"""

from __future__ import annotations

MEMORY_ID_BYTES = 16
_MEMORY_ID_LIMIT = 1 << (8 * MEMORY_ID_BYTES)


def memory_id_bytes(memory_id: int) -> bytes:
    """The 16 big-endian bytes relation and statement evidence expects for a
    memory id that ENCODE, MEMORY_LIST or RECALL reported.

    Raises :class:`TypeError` when ``memory_id`` is not an ``int`` (a ``bool``
    is refused), and :class:`ValueError` when it is outside the u128 range.
    """
    if not isinstance(memory_id, int) or isinstance(memory_id, bool):
        raise TypeError(f"memory id must be an int, got {type(memory_id).__name__}")
    if memory_id < 0 or memory_id >= _MEMORY_ID_LIMIT:
        raise ValueError(f"memory id {memory_id} is outside the u128 range")
    return memory_id.to_bytes(MEMORY_ID_BYTES, "big")


def memory_id_from_bytes(data: bytes) -> int:
    """The memory id that 16 big-endian evidence bytes name, as ENCODE,
    MEMORY_LIST and RECALL report it. The inverse of :func:`memory_id_bytes`.

    Raises :class:`TypeError` when ``data`` is not ``bytes`` or ``bytearray``,
    and :class:`ValueError` when it is not exactly 16 bytes long.
    """
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError(f"memory id bytes must be bytes, got {type(data).__name__}")
    if len(data) != MEMORY_ID_BYTES:
        raise ValueError(f"memory id bytes must be {MEMORY_ID_BYTES} bytes long, got {len(data)}")
    return int.from_bytes(data, "big")


__all__ = ["MEMORY_ID_BYTES", "memory_id_bytes", "memory_id_from_bytes"]
