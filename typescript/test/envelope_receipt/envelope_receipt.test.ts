import { createConnection, Socket } from "node:net";
import { createTraceState, trace } from "@opentelemetry/api";
import { afterEach, expect, it, vi } from "vitest";
import { BrainHttpClient, BrainHttpError } from "../../src/http/index.js";
import { BrainClient, EncodeBuilder, ServerError } from "../../src/index.js";
import { decodeRequest, encodeResponse, type CallOptions } from "../../src/wire/envelope.js";
import { decodeFrame, encodeFrame, FLAG_EOS } from "../../src/wire/frame.js";
import { Opcode } from "../../src/wire/opcode.js";
import { TEST_AUTH } from "../common/_auth.js";
import { readBin } from "../common/_corpus.js";

vi.mock("node:net", async (importOriginal) => ({
  ...(await importOriginal<typeof import("node:net")>()),
  createConnection: vi.fn(),
}));

afterEach(() => vi.restoreAllMocks());

it.each([false, true])("envelope_receipt with active span %s", async (activeSpan) => {
  const traceId = "11".repeat(16);
  const spanId = "22".repeat(8);
  vi.spyOn(trace, "getActiveSpan").mockReturnValue(
    activeSpan
      ? trace.wrapSpanContext({
          traceId,
          spanId,
          traceFlags: 1,
          traceState: createTraceState("vendor=sample"),
        })
      : undefined,
  );

  const socket = new Socket();
  const key = new Uint8Array(16).fill(7);
  const sent: CallOptions[] = [];
  const successId = 0x5eed000100030000000000000000002an;
  const errorId = successId + 1n;
  const receipt = {
    op: Opcode.EncodeReq,
    replayed: false,
    stagesUs: new Map([[9, 3n]]),
    totalUs: 7n,
    serverRequestId: successId,
    outcome: { kind: "ok" as const },
  };
  const refused = {
    ...receipt,
    serverRequestId: errorId,
    outcome: { kind: "refused" as const, code: 51 },
  };

  vi.spyOn(socket, "write").mockImplementation((data: string | Uint8Array, encoding, callback) => {
    const { frame } = decodeFrame(typeof data === "string" ? Buffer.from(data) : data);
    let reply: Uint8Array | undefined;
    if (frame.opcode === Opcode.Hello) {
      reply = encodeFrame(Opcode.Welcome, 0, FLAG_EOS, readBin("resp_welcome"));
    } else if (frame.opcode === Opcode.Auth) {
      reply = encodeFrame(Opcode.AuthOk, 0, FLAG_EOS, readBin("resp_auth_ok"));
    } else if (frame.opcode === Opcode.EncodeReq) {
      sent.push(decodeRequest(frame.payload).options);
      const success = sent.length === 1;
      const metadata = success ? receipt : refused;
      reply = encodeFrame(
        success ? Opcode.EncodeResp : Opcode.Error,
        frame.streamId,
        FLAG_EOS,
        encodeResponse(
          { serverRequestId: metadata.serverRequestId, receipt: metadata },
          readBin(success ? "resp_encode" : "resp_error_act_as_denied"),
        ),
      );
    }
    if (reply) socket.emit("data", Buffer.from(reply));
    const done = typeof encoding === "function" ? encoding : callback;
    done?.();
    return true;
  });

  vi.mocked(createConnection).mockReturnValueOnce(socket);
  const connecting = BrainClient.connect("localhost", 18080, { auth: TEST_AUTH });
  socket.emit("connect");
  const client = await connecting;
  try {
    const request = new EncodeBuilder("example").build();
    const result = await client.encode(request, { idempotencyKey: key });
    expect(result.serverRequestId).toBe(successId);
    expect(result.receipt).toEqual(receipt);
    const refusal = client.encode(request, { idempotencyKey: key });
    await expect(refusal).rejects.toBeInstanceOf(ServerError);
    await expect(refusal).rejects.toMatchObject({ serverRequestId: errorId, receipt: refused });
    expect(sent).toHaveLength(2);
    for (const options of sent) {
      expect(options.idempotencyKey).toEqual(key);
      expect(options.traceContext).toEqual(
        activeSpan
          ? { traceparent: `00-${traceId}-${spanId}-01`, tracestate: "vendor=sample" }
          : undefined,
      );
    }
  } finally {
    await client.close();
  }
});

it("HTTP envelope_receipt exposes edge metadata and omits it for a gateway error", async () => {
  const requestId = "5eed000100030000000000000000002a";
  const headers = { "brain-server-request-id": requestId };
  const receipt = {
    op: "entity_create",
    server_request_id: requestId,
    replayed: false,
    stages_us: { apply: 3 },
    total_us: 7,
    outcome: { kind: "ok" },
  };
  const refused = { kind: "refused", code: "permission_denied" };
  vi.spyOn(trace, "getActiveSpan").mockReturnValue(
    trace.wrapSpanContext({
      traceId: "11".repeat(16),
      spanId: "22".repeat(8),
      traceFlags: 1,
      traceState: createTraceState("vendor=sample"),
    }),
  );
  const fetch = vi
    .fn<typeof globalThis.fetch>()
    .mockResolvedValueOnce(Response.json({ entity_id: "42", receipt }, { headers }))
    .mockResolvedValueOnce(
      Response.json({ receipt: { ...receipt, outcome: refused } }, { status: 403, headers }),
    )
    .mockResolvedValueOnce(Response.json({ detail: "gateway unavailable" }, { status: 503 }));
  const client = new BrainHttpClient({
    apiKey: "brain_test",
    baseUrl: "https://edge.example",
    retry: { maxAttempts: 1 },
    fetch,
  });
  const request = { entityTypeId: 1, canonicalName: "example" };
  const serverRequestId = BigInt(`0x${requestId}`);
  const expectedReceipt = {
    op: "entity_create",
    serverRequestId: requestId,
    replayed: false,
    stagesUs: { apply: 3 },
    totalUs: 7,
    providerUsage: [],
    outcome: { kind: "ok" },
  };
  const result = await client.createEntity(request);
  expect(result.serverRequestId).toBe(serverRequestId);
  expect(result.receipt).toEqual(expectedReceipt);

  const refusal = client.createEntity(request);
  await expect(refusal).rejects.toBeInstanceOf(BrainHttpError);
  await expect(refusal).rejects.toMatchObject({ status: 403, serverRequestId });
  await expect(refusal.catch((error: BrainHttpError) => error.receipt)).resolves.toEqual({
    ...expectedReceipt,
    outcome: refused,
  });

  await expect(client.createEntity(request)).rejects.toMatchObject({
    status: 503,
    serverRequestId: undefined,
    receipt: undefined,
  });
  expect(fetch).toHaveBeenCalledTimes(3);
  for (const [, init] of fetch.mock.calls) {
    const sent = new Headers(init?.headers);
    expect(sent.get("traceparent")).toBe("00-11111111111111111111111111111111-2222222222222222-01");
    expect(sent.get("tracestate")).toBe("vendor=sample");
  }
});
