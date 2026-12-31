/**
 * Memory ids in evidence form.
 *
 * ENCODE, MEMORY_LIST and RECALL report a memory id as a u128 (`bigint`).
 * Relation and statement `evidence` names a memory by the same id as 16
 * big-endian bytes. These two functions convert between the forms.
 */

/** One past the largest memory id: 2^128. */
const MEMORY_ID_LIMIT = 1n << 128n;

/** The byte length of a memory id in evidence form. */
export const MEMORY_ID_BYTES = 16;

/**
 * The 16 big-endian bytes that relation and statement `evidence` uses for the
 * memory id an ENCODE, MEMORY_LIST or RECALL result reported.
 *
 * @throws TypeError when `memoryId` is not a `bigint`.
 * @throws RangeError when `memoryId` is negative or not below 2^128.
 */
export function memoryIdBytes(memoryId: bigint): Uint8Array {
  if (typeof memoryId !== "bigint") {
    throw new TypeError(`memory id must be a bigint, got ${typeof memoryId}`);
  }
  if (memoryId < 0n || memoryId >= MEMORY_ID_LIMIT) {
    throw new RangeError(`memory id ${memoryId} is outside the u128 range`);
  }
  const out = new Uint8Array(MEMORY_ID_BYTES);
  let v = memoryId;
  for (let i = MEMORY_ID_BYTES - 1; i >= 0; i--) {
    out[i] = Number(v & 0xffn);
    v >>= 8n;
  }
  return out;
}

/**
 * The memory id that 16 big-endian evidence bytes name, as ENCODE,
 * MEMORY_LIST and RECALL report it. The inverse of {@link memoryIdBytes}.
 *
 * @throws TypeError when `bytes` is not a `Uint8Array`.
 * @throws RangeError when `bytes` is not exactly 16 bytes long.
 */
export function memoryIdFromBytes(bytes: Uint8Array): bigint {
  if (!(bytes instanceof Uint8Array)) {
    throw new TypeError("memory id bytes must be a Uint8Array");
  }
  if (bytes.length !== MEMORY_ID_BYTES) {
    throw new RangeError(
      `memory id bytes must be ${MEMORY_ID_BYTES} bytes long, got ${bytes.length}`,
    );
  }
  let v = 0n;
  for (const b of bytes) v = (v << 8n) | BigInt(b);
  return v;
}
