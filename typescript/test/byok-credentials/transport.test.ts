import { createConnection, Socket } from "node:net";
import { connect as connectTls, TLSSocket } from "node:tls";
import { describe, expect, it, vi } from "vitest";

import { BrainClient, BrainError, InsecureTransport, Opcode, withRetry } from "../../src/index.js";
import { decodeRequest, encodeResponse } from "../../src/wire/envelope.js";
import { decodeFrame, encodeFrame, FLAG_EOS } from "../../src/wire/frame.js";
import { decodeEmbedCredentialPut, decodeLlmCredentialPut } from "../../src/wire/types.js";
import { TEST_AUTH } from "../common/_auth.js";
import { readBin } from "../common/_corpus.js";

vi.mock("node:net", async (importOriginal) => ({
  ...(await importOriginal<typeof import("node:net")>()),
  createConnection: vi.fn(),
}));

vi.mock("node:tls", async (importOriginal) => ({
  ...(await importOriginal<typeof import("node:tls")>()),
  connect: vi.fn(),
}));

const apiKey = "provider-test-key";
const message =
  "refusing to send a provider key over a plaintext connection to a non-loopback host; connect with TLS";

const wireCalls = [
  {
    name: "putLlmCredential",
    opcode: Opcode.LlmCredentialPutReq,
    decode: decodeLlmCredentialPut,
    call: (client: BrainClient) =>
      client.putLlmCredential({
        provider: "openai",
        kind: "openai",
        baseUrl: "https://provider.example",
        model: "model",
        apiKey,
      }),
  },
  {
    name: "putEmbedCredential",
    opcode: Opcode.EmbedCredentialPutReq,
    decode: decodeEmbedCredentialPut,
    call: (client: BrainClient) => client.putEmbedCredential({ provider: "openai", apiKey }),
  },
];

const wireReplies = new Map<number, { opcode: Opcode; fixture: string }>([
  [Opcode.Hello, { opcode: Opcode.Welcome, fixture: "resp_welcome" }],
  [Opcode.Auth, { opcode: Opcode.AuthOk, fixture: "resp_auth_ok" }],
  [
    Opcode.LlmCredentialPutReq,
    { opcode: Opcode.LlmCredentialPutResp, fixture: "resp_llm_credential_put" },
  ],
  [
    Opcode.EmbedCredentialPutReq,
    { opcode: Opcode.EmbedCredentialPutResp, fixture: "resp_embed_credential_put" },
  ],
]);

async function connectWire(host: string, peer: string, tls: boolean) {
  const socket = tls ? new TLSSocket(new Socket()) : new Socket();
  Object.defineProperty(socket, "remoteAddress", { value: peer, configurable: true });
  const frames: ReturnType<typeof decodeFrame>["frame"][] = [];
  const write = vi
    .spyOn(socket, "write")
    .mockImplementation((data: string | Uint8Array, encodingOrCallback, callback) => {
      const { frame } = decodeFrame(typeof data === "string" ? Buffer.from(data) : data);
      frames.push(frame);
      const reply = wireReplies.get(frame.opcode);
      if (reply) {
        let payload = readBin(reply.fixture);
        if (frame.streamId !== 0) {
          const serverRequestId = BigInt(frame.streamId);
          payload = encodeResponse(
            {
              serverRequestId,
              receipt: {
                op: frame.opcode,
                serverRequestId,
                replayed: false,
                stagesUs: new Map(),
                totalUs: 1n,
                outcome: { kind: "ok" },
              },
            },
            payload,
          );
        }
        const bytes = encodeFrame(reply.opcode, frame.streamId, FLAG_EOS, payload);
        socket.emit("data", Buffer.from(bytes));
      }
      const done = typeof encodingOrCallback === "function" ? encodingOrCallback : callback;
      done?.();
      return true;
    });

  if (socket instanceof TLSSocket) {
    vi.mocked(connectTls).mockReturnValueOnce(socket);
  } else {
    vi.mocked(createConnection).mockReturnValueOnce(socket);
  }
  const connecting = BrainClient.connect(host, 18080, {
    auth: TEST_AUTH,
    ...(tls ? { tls: {} } : {}),
  });
  socket.emit(tls ? "secureConnect" : "connect");
  const client = await connecting;
  expect(frames.map((frame) => frame.opcode)).toEqual([Opcode.Hello, Opcode.Auth]);
  frames.length = 0;
  write.mockClear();
  return { client, socket, write, frames };
}

describe.each(wireCalls)("wire $name", ({ call, opcode, decode }) => {
  it.each(["192.0.2.1", "::ffff:192.0.2.1"])(
    "refuses plaintext to %s even when dialed as localhost",
    async (peer) => {
      const { client, socket, write } = await connectWire("localhost", peer, false);
      try {
        // The decision was captured at connect time.
        Object.defineProperty(socket, "remoteAddress", { value: "127.0.0.1" });
        const attempt = vi.fn(async () => {
          await call(client);
        });
        const result = withRetry(attempt, { maxAttempts: 3, baseDelayMs: 0, maxDelayMs: 0 });
        await expect(result).rejects.toBeInstanceOf(BrainError);
        await expect(result).rejects.toBeInstanceOf(InsecureTransport);
        await expect(result).rejects.toMatchObject({ message });
        expect(attempt).toHaveBeenCalledTimes(1);
        expect(write).not.toHaveBeenCalled();
      } finally {
        await client.close();
      }
    },
  );

  it.each([
    { peer: "127.23.4.5", tls: false },
    { peer: "::1", tls: false },
    { peer: "::ffff:127.83.4.5", tls: false },
    { peer: "::ffff:7f53:405", tls: false },
    { peer: "192.0.2.1", tls: true },
  ])("sends on peer $peer with TLS=$tls", async ({ peer, tls }) => {
    const { client, write, frames } = await connectWire("brain.example", peer, tls);
    try {
      await call(client);
      expect(write).toHaveBeenCalledTimes(1);
      expect(frames[0]?.opcode).toBe(opcode);
      const { options, body } = decodeRequest(frames[0]!.payload);
      expect(options.idempotencyKey).toHaveLength(16);
      expect(decode(body).apiKey).toBe(apiKey);
    } finally {
      await client.close();
    }
  });
});
