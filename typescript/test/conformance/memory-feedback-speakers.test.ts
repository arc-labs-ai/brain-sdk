/**
 * MEMORY_FEEDBACK and MEMORY_SPEAKERS codecs. The hex pins are the bytes the
 * Rust SDK (`memory_feedback_tests`) and the Python SDK encode for the same
 * values, so the three mirrors put identical bytes on the wire.
 */

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { describe, expect, it, vi } from "vitest";

import { BrainClient } from "../../src/client.js";

import { toCbor } from "../../src/wire/cbor.js";
import { decodeRequest, encodeRequest } from "../../src/wire/envelope.js";
import { Opcode } from "../../src/wire/opcode.js";
import {
  FeedbackVerdict,
  MEMORY_FEEDBACK_MAX_ITEMS,
  MEMORY_SPEAKERS_MAX_LIMIT,
  MemoryFeedbackBoundError,
  type MemoryFeedbackItem,
  decodeMemoryFeedback,
  decodeMemoryFeedbackResponse,
  decodeMemorySpeakers,
  decodeMemorySpeakersResponse,
  encodeMemoryFeedback,
  encodeMemoryFeedbackResponse,
  encodeMemorySpeakers,
  encodeMemorySpeakersResponse,
} from "../../src/wire/types.js";

const FEEDBACK_REQUEST_HEX =
  "a271726563616c6c5f726571756573745f69645007070707070707070707070707070707656974656d7382" +
  "a2696d656d6f72795f69640b677665726469637400a3696d656d6f72795f69640c6776657264696374026c" +
  "73746174656d656e745f69645009090909090909090909090909090909";
const FEEDBACK_RESPONSE_HEX =
  "a4687265636f726465640167756e6b6e6f776e8118636c77726f6e675f636c61696d7381500303030303" +
  "0303030303030303030303767265636f726465645f61745f756e69785f6e616e6f731906a4";
const SPEAKERS_REQUEST_HEX = "a2656c696d6974183266637572736f72820102";
const SPEAKERS_RESPONSE_HEX = "a268737065616b65727381634164616b6e6578745f637572736f7280";

const envelopeVectors = JSON.parse(
  readFileSync(
    join(__dirname, "..", "..", "..", "conformance", "c1-envelope-vectors.json"),
    "utf8",
  ),
) as Record<string, string>;

const hex = (bytes: Uint8Array): string => Buffer.from(bytes).toString("hex");
const unhex = (text: string): Uint8Array => new Uint8Array(Buffer.from(text, "hex"));
const id16 = (byte: number): Uint8Array => new Uint8Array(16).fill(byte);
const keyed = (opcode: number, body: Uint8Array): boolean =>
  decodeRequest(encodeRequest(opcode, body, {})).options.idempotencyKey !== undefined;

function items(count: number): MemoryFeedbackItem[] {
  return Array.from({ length: count }, (_, i) => ({
    memoryId: 1000n + BigInt(i),
    verdict: FeedbackVerdict.Used,
  }));
}

function bound(run: () => unknown): string {
  try {
    run();
  } catch (error) {
    expect(error).toBeInstanceOf(MemoryFeedbackBoundError);
    return (error as MemoryFeedbackBoundError).bound;
  }
  throw new Error("expected a MemoryFeedbackBoundError");
}

describe("MEMORY_FEEDBACK wire", () => {
  it("encodes the bytes the Rust and Python SDKs pin, and decodes them back", () => {
    const request = {
      recallRequestId: id16(7),
      items: [
        { memoryId: 11n, verdict: FeedbackVerdict.Used },
        { memoryId: 12n, verdict: FeedbackVerdict.Wrong, statementId: id16(9) },
      ],
    };
    expect(hex(encodeMemoryFeedback(request))).toBe(FEEDBACK_REQUEST_HEX);
    expect(decodeMemoryFeedback(unhex(FEEDBACK_REQUEST_HEX))).toEqual(request);

    const response = {
      recorded: 1,
      unknown: [99n],
      wrongClaims: [id16(3)],
      recordedAtUnixNanos: 1700n,
    };
    expect(hex(encodeMemoryFeedbackResponse(response))).toBe(FEEDBACK_RESPONSE_HEX);
    expect(decodeMemoryFeedbackResponse(unhex(FEEDBACK_RESPONSE_HEX))).toEqual(response);
  });

  it("carries act_as and u128 memory ids", () => {
    const request = {
      items: [{ memoryId: 1n << 100n, verdict: FeedbackVerdict.NotUsed }],
      actAs: { namespace: "tenant", space: "main" },
    };
    const decoded = decodeMemoryFeedback(encodeMemoryFeedback(request));
    expect(decoded.items).toEqual(request.items);
    expect(decoded.actAs?.namespace).toBe("tenant");
    expect(decoded.recallRequestId).toBeUndefined();
  });

  it("refuses frames outside the bounds at encode and at decode", () => {
    expect(() => encodeMemoryFeedback({ items: items(MEMORY_FEEDBACK_MAX_ITEMS) })).not.toThrow();
    expect(bound(() => encodeMemoryFeedback({ items: [] }))).toBe("NoItems");
    expect(bound(() => encodeMemoryFeedback({ items: items(MEMORY_FEEDBACK_MAX_ITEMS + 1) }))).toBe(
      "TooManyItems",
    );
    const duplicate = [
      { memoryId: 5n, verdict: FeedbackVerdict.Used },
      { memoryId: 5n, verdict: FeedbackVerdict.Wrong },
    ];
    expect(bound(() => encodeMemoryFeedback({ items: duplicate }))).toBe("DuplicateMemory");

    const item = new Map<string, unknown>([
      ["memory_id", 5n],
      ["verdict", 0],
    ]);
    const frame = (entries: [string, unknown][]) => toCbor(new Map(entries));
    expect(bound(() => decodeMemoryFeedback(frame([["items", []]])))).toBe("NoItems");
    expect(bound(() => decodeMemoryFeedback(frame([["items", [item, item]]])))).toBe(
      "DuplicateMemory",
    );
    expect(() =>
      decodeMemoryFeedback(
        frame([
          ["items", [item]],
          ["future", true],
        ]),
      ),
    ).toThrow(/unknown field/);
    expect(() =>
      decodeMemoryFeedback(
        frame([
          [
            "items",
            [
              new Map<string, unknown>([
                ["memory_id", 5n],
                ["verdict", 3],
              ]),
            ],
          ],
        ]),
      ),
    ).toThrow(/discriminant/);

    expect(
      bound(() =>
        encodeMemoryFeedbackResponse({
          recorded: 64,
          unknown: [1n],
          wrongClaims: [],
          recordedAtUnixNanos: 0n,
        }),
      ),
    ).toBe("TooManyOutcomes");
    expect(() =>
      decodeMemoryFeedbackResponse(
        frame([
          ["recorded", 0],
          ["unknown", []],
          ["wrong_claims", Array.from({ length: 33 }, () => id16(0))],
          ["recorded_at_unix_nanos", 0],
        ]),
      ),
    ).toThrow();
  });

  it("is a write that gets an idempotency key; speakers is a read", () => {
    expect(Opcode.MemoryFeedbackReq).toBe(0x0029);
    expect(Opcode.MemoryFeedbackResp).toBe(0x00a9);
    expect(keyed(Opcode.MemoryFeedbackReq, encodeMemoryFeedback({ items: items(1) }))).toBe(true);
    const speakers = encodeMemorySpeakers({ limit: 1, cursor: new Uint8Array() });
    expect(keyed(Opcode.MemorySpeakersReq, speakers)).toBe(false);
  });
});

describe("MEMORY_SPEAKERS wire", () => {
  it("encodes the bytes the Rust and Python SDKs pin, and decodes them back", () => {
    const request = { limit: 50, cursor: new Uint8Array([1, 2]) };
    expect(hex(encodeMemorySpeakers(request))).toBe(SPEAKERS_REQUEST_HEX);
    expect(decodeMemorySpeakers(unhex(SPEAKERS_REQUEST_HEX))).toEqual(request);
    const page = { speakers: ["Ada"], nextCursor: new Uint8Array() };
    expect(hex(encodeMemorySpeakersResponse(page))).toBe(SPEAKERS_RESPONSE_HEX);
    expect(decodeMemorySpeakersResponse(unhex(SPEAKERS_RESPONSE_HEX))).toEqual(page);
  });

  it("carries act_as and refuses unknown request fields", () => {
    const request = {
      limit: MEMORY_SPEAKERS_MAX_LIMIT,
      cursor: new Uint8Array(),
      actAs: { namespace: "n", space: "s" },
    };
    expect(decodeMemorySpeakers(encodeMemorySpeakers(request)).actAs?.space).toBe("s");
    expect(() =>
      decodeMemorySpeakers(
        toCbor(
          new Map<string, unknown>([
            ["limit", 1],
            ["cursor", []],
            ["page", 2],
          ]),
        ),
      ),
    ).toThrow(/unknown field/);
    expect(Opcode.MemorySpeakersReq).toBe(0x002e);
    expect(Opcode.MemorySpeakersResp).toBe(0x00ae);
  });
});

describe("native client verbs", () => {
  function client(responses: { opcode: number; body: Uint8Array }[]) {
    const queue = [...responses];
    const requestOne = vi.fn(async () => {
      const next = queue.shift()!;
      const envelope = Buffer.from(envelopeVectors.success!, "hex");
      return { opcode: next.opcode, payload: Buffer.concat([envelope, next.body]) };
    });
    const brain: BrainClient = Object.assign(Object.create(BrainClient.prototype), {
      conn: { requestOne },
    });
    return { brain, requestOne };
  }

  it("memoryFeedback sends the verdicts with an idempotency key and decodes the reply", async () => {
    const { brain, requestOne } = client([
      { opcode: Opcode.MemoryFeedbackResp, body: unhex(FEEDBACK_RESPONSE_HEX) },
    ]);
    const answered = await brain.memoryFeedback(decodeMemoryFeedback(unhex(FEEDBACK_REQUEST_HEX)));
    expect(answered.value.unknown).toEqual([99n]);
    const [opcode, payload] = requestOne.mock.lastCall! as unknown as [number, Uint8Array];
    expect(opcode).toBe(Opcode.MemoryFeedbackReq);
    const { options, body } = decodeRequest(payload);
    expect(hex(body)).toBe(FEEDBACK_REQUEST_HEX);
    expect(options.idempotencyKey).toHaveLength(16);
  });

  it("memorySpeakers sends the cursor it is given and decodes the page", async () => {
    const { brain, requestOne } = client([
      { opcode: Opcode.MemorySpeakersResp, body: unhex(SPEAKERS_RESPONSE_HEX) },
    ]);
    const answered = await brain.memorySpeakers({ limit: 50, cursor: new Uint8Array([1, 2]) });
    expect(answered.value.speakers).toEqual(["Ada"]);
    const [opcode, payload] = requestOne.mock.lastCall! as unknown as [number, Uint8Array];
    expect(opcode).toBe(Opcode.MemorySpeakersReq);
    const { options, body } = decodeRequest(payload);
    expect(hex(body)).toBe(SPEAKERS_REQUEST_HEX);
    expect(options.idempotencyKey).toBeUndefined();
  });
});
