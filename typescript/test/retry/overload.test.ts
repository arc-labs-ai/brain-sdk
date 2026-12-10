import { Socket } from "node:net";
import { afterEach, expect, it, vi } from "vitest";
import { ServerError } from "../../src/errors.js";
import { BrainHttpClient } from "../../src/http/index.js";
import { MuxConnection } from "../../src/mux.js";
import { decodeRequest, encodeRequest } from "../../src/wire/envelope.js";
import { FLAG_EOS } from "../../src/wire/frame.js";
import { Opcode } from "../../src/wire/opcode.js";
import { ErrorCategoryWire, WireErrorCode } from "../../src/wire/types.js";

afterEach(() => {
  vi.restoreAllMocks();
  vi.useRealTimers();
});

const cases = [
  { name: "success", keyed: true, refusals: 1, budget: 10_000, attempts: 2 },
  { name: "attempt limit", keyed: true, refusals: 3, budget: 10_000, attempts: 3 },
  { name: "wait limit", keyed: true, refusals: 3, budget: 1500, attempts: 2 },
  { name: "keyless write", keyed: false, refusals: 1, budget: 10_000, attempts: 1 },
];

it.each(cases)("native overload handles $name", async ({ keyed, refusals, budget, attempts }) => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0.5);
  const socket = new Socket();
  const mux = MuxConnection.overSocket(socket);
  Object.assign(mux, {
    retry: { maxAttempts: 3, maxTotalWaitMs: budget, baseDelayMs: 5, maxDelayMs: 10 },
  });
  const error = new ServerError({
    code: WireErrorCode.Overloaded,
    category: ErrorCategoryWire.Unavailable,
    message: "busy",
    details: null,
    retryAfterMs: 1000,
  });
  const frame = {
    opcode: Opcode.EncodeResp,
    flags: FLAG_EOS,
    streamId: 3,
    payload: new Uint8Array(),
  };
  const keys: (Uint8Array | undefined)[] = [];
  const times: number[] = [];
  Object.assign(mux, {
    requestAttempt: async (_opcode: number, payload: Uint8Array) => {
      keys.push(decodeRequest(payload).options.idempotencyKey);
      times.push(Date.now());
      if (keys.length <= refusals) throw error;
      return [frame];
    },
  });
  const opcode = Opcode.EncodeReq;
  const payload = keyed
    ? encodeRequest(opcode, Uint8Array.of(0xa0), {})
    : Uint8Array.of(0xa0, 0xa0);
  try {
    const op = mux.request(opcode, payload);
    const outcome =
      attempts > refusals ? expect(op).resolves.toEqual([frame]) : expect(op).rejects.toBe(error);
    await vi.runAllTimersAsync();
    await outcome;
    expect(keys).toHaveLength(attempts);
    expect(keys[0] !== undefined).toBe(keyed);
    expect(keys.every((key) => key === undefined || key.join() === keys[0]?.join())).toBe(true);
    for (let index = 1; index < times.length; index++) {
      expect(times[index]! - times[index - 1]!).toBe(1100);
    }
  } finally {
    socket.destroy();
  }
});

it.each(cases)("HTTP overload handles $name", async ({ keyed, refusals, budget, attempts }) => {
  vi.useFakeTimers();
  vi.spyOn(Math, "random").mockReturnValue(0.5);
  const keys: (string | null)[] = [];
  const times: number[] = [];
  const client = new BrainHttpClient({
    apiKey: "brain_test",
    baseUrl: "http://127.0.0.1:8080",
    retry: { maxAttempts: 3, maxTotalWaitMs: budget, maxDelayMs: 10 },
    fetch: async (_url, init) => {
      keys.push(new Headers(init?.headers).get("idempotency-key"));
      times.push(Date.now());
      if (keys.length <= refusals) {
        return Response.json(
          { engine_code: "overloaded", detail: "busy" },
          {
            status: 503,
            headers: { "retry-after": "1" },
          },
        );
      }
      return Response.json({ memory_id: "42", was_deduplicated: false });
    },
  });
  if (!keyed) Object.assign(client, { options: { idempotencyKey: "" } });
  const op = client.encode({ text: "fact" });
  const outcome =
    attempts > refusals
      ? expect(op).resolves.toMatchObject({ memoryId: "42" })
      : expect(op).rejects.toMatchObject({ status: 503, engineCode: "overloaded" });
  await vi.runAllTimersAsync();
  await outcome;
  expect(keys).toHaveLength(attempts);
  expect(Boolean(keys[0])).toBe(keyed);
  expect(keys.every((key) => key === keys[0])).toBe(true);
  for (let index = 1; index < times.length; index++) {
    expect(times[index]! - times[index - 1]!).toBe(1100);
  }
});
