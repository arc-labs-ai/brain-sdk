import * as net from "node:net";
import { inspect } from "node:util";
import { describe, expect, it } from "vitest";

import {
  AdminPermissionRequired,
  BrainClient,
  OperatorClient,
  OperatorCredentials,
  ServerError,
  isRetryable,
} from "../../src/index.js";
import type { Auth } from "../../src/client.js";
import { MockFrames as FrameChannel } from "../common/mock-frames.js";
import { FLAG_EOS } from "../../src/wire/frame.js";
import { Opcode } from "../../src/wire/opcode.js";
import * as wire from "../../src/wire/types.js";

const id = (byte: number): Uint8Array => new Uint8Array(16).fill(byte);
const hex = (value: string): Uint8Array => Uint8Array.from(Buffer.from(value, "hex"));
const list = { limit: 37 };
const approve = { proposalId: id(1) };
const reject = { proposalId: id(3) };
const proposal: wire.MergeProposalView = {
  proposalId: id(1),
  sourceEntity: id(2),
  candidateEntity: id(3),
  confidence: 0.75,
  tierThatProposed: 2,
  status: 0,
  proposedAtUnixNanos: 1_800_000_000_000_000_123n,
  lastRecheckConfidence: 0.5,
  lastRecheckUnixNanos: 202n,
  resolvedAtUnixNanos: 0n,
};
const contradiction: wire.ContradictionAuditView = {
  auditId: id(6),
  subjectId: id(7),
  predicateId: 513,
  contradictingStatementIds: [id(8), id(9)],
  detectedAtUnixNanos: 1_800_000_000_000_000_123n,
  outcome: 0,
};

// Literal CBOR maps in the field order of rust/src/wire/types.rs.
const listRequestBytes = hex("a1656c696d69741825");
const approveRequestBytes = hex("a16b70726f706f73616c5f69645001010101010101010101010101010101");
const rejectRequestBytes = hex("a16b70726f706f73616c5f69645003030303030303030303030303030303");
const proposalsBytes = hex(
  "a16970726f706f73616c7381aa6b70726f706f73616c5f696450010101010101010101010101010101016d736f757263" +
    "655f656e7469747950020202020202020202020202020202027063616e6469646174655f656e74697479500303030303" +
    "03030303030303030303036a636f6e666964656e6365f93a0072746965725f746861745f70726f706f73656402667374" +
    "61747573007670726f706f7365645f61745f756e69785f6e616e6f731b18fae27693b4007b776c6173745f7265636865" +
    "636b5f636f6e666964656e6365f93800776c6173745f7265636865636b5f756e69785f6e616e6f7318ca767265736f6c" +
    "7665645f61745f756e69785f6e616e6f7300",
);
const approvedBytes = hex(
  "a26b70726f706f73616c5f696450010101010101010101010101010101016861756469745f6964500505050505050505" +
    "0505050505050505",
);
const rejectedBytes = hex("a16b70726f706f73616c5f69645003030303030303030303030303030303");
const contradictionsBytes = hex(
  "a16e636f6e74726164696374696f6e7381a66861756469745f696450060606060606060606060606060606066a737562" +
    "6a6563745f696450070707070707070707070707070707076c7072656469636174655f6964190201781b636f6e747261" +
    "64696374696e675f73746174656d656e745f696473825008080808080808080808080808080808500909090909090909" +
    "09090909090909097664657465637465645f61745f756e69785f6e616e6f731b18fae27693b4007b676f7574636f6d65" +
    "00",
);
const emptyProposalsBytes = hex("a16970726f706f73616c7380");
const emptyContradictionsBytes = hex("a16e636f6e74726164696374696f6e7380");

// Checked when this test source is type-checked; never executed by Vitest.
function ordinarySurface(client: BrainClient, auth: Auth): void {
  // @ts-expect-error Ordinary clients have no operator list method.
  void client.listMergeProposals(list);
  // @ts-expect-error Ordinary clients have no operator approval method.
  void client.approveMerge(approve);
  // @ts-expect-error Ordinary clients have no operator rejection method.
  void client.rejectMerge(reject);
  // @ts-expect-error Ordinary clients have no contradiction queue method.
  void client.listPendingContradictions(list);
  // @ts-expect-error Ordinary auth is not an explicit operator credential.
  void OperatorClient.connect("127.0.0.1", 9000, auth);
  // @ts-expect-error An ordinary client is not an operator client.
  const operator: OperatorClient = client;
  void operator;
}
void ordinarySurface;

describe("operator wire payloads", () => {
  it("pins all eight opcode identities", () => {
    expect([
      Opcode.AdminListMergeProposalsReq,
      Opcode.AdminListMergeProposalsResp,
      Opcode.AdminApproveMergeReq,
      Opcode.AdminApproveMergeResp,
      Opcode.AdminRejectMergeReq,
      Opcode.AdminRejectMergeResp,
      Opcode.AdminListPendingContradictionsReq,
      Opcode.AdminListPendingContradictionsResp,
    ]).toEqual([0x0170, 0x01f0, 0x0171, 0x01f1, 0x0172, 0x01f2, 0x0178, 0x01f8]);
  });

  it.each([0, 37, 0xffffffff])("round-trips both list requests with limit %i", (limit) => {
    const value = { limit };
    expect(wire.decodeAdminListMergeProposals(wire.encodeAdminListMergeProposals(value))).toEqual(
      value,
    );
    expect(
      wire.decodeAdminListPendingContradictions(wire.encodeAdminListPendingContradictions(value)),
    ).toEqual(value);
  });

  it("round-trips approval and rejection requests in engine field order", () => {
    expect(wire.decodeAdminApproveMerge(wire.encodeAdminApproveMerge(approve))).toEqual(approve);
    expect(wire.decodeAdminRejectMerge(wire.encodeAdminRejectMerge(reject))).toEqual(reject);
    expect(wire.encodeAdminApproveMerge(approve)).toEqual(approveRequestBytes);
    expect(wire.encodeAdminRejectMerge(reject)).toEqual(rejectRequestBytes);
    expect(wire.encodeAdminListMergeProposals(list)).toEqual(listRequestBytes);
    expect(wire.encodeAdminListPendingContradictions(list)).toEqual(listRequestBytes);
  });

  it("decodes merge proposals from independent engine bytes with exact u64 timestamps", () => {
    const value = { proposals: [proposal] };
    expect(wire.decodeAdminListMergeProposalsResponse(proposalsBytes)).toEqual(value);
    expect(wire.encodeAdminListMergeProposalsResponse(value)).toEqual(proposalsBytes);
    expect(wire.decodeAdminListMergeProposalsResponse(emptyProposalsBytes)).toEqual({
      proposals: [],
    });
  });

  it("decodes approval and rejection from independent engine bytes", () => {
    const approved = { proposalId: id(1), auditId: id(5) };
    const rejected = { proposalId: id(3) };
    expect(wire.decodeAdminApproveMergeResponse(approvedBytes)).toEqual(approved);
    expect(wire.encodeAdminApproveMergeResponse(approved)).toEqual(approvedBytes);
    expect(wire.decodeAdminRejectMergeResponse(rejectedBytes)).toEqual(rejected);
    expect(wire.encodeAdminRejectMergeResponse(rejected)).toEqual(rejectedBytes);
  });

  it("decodes contradictions from independent engine bytes with exact u64 timestamps", () => {
    const value = { contradictions: [contradiction] };
    expect(wire.decodeAdminListPendingContradictionsResponse(contradictionsBytes)).toEqual(value);
    expect(wire.encodeAdminListPendingContradictionsResponse(value)).toEqual(contradictionsBytes);
    expect(wire.decodeAdminListPendingContradictionsResponse(emptyContradictionsBytes)).toEqual({
      contradictions: [],
    });
  });

  it("keeps every operator method off the ordinary client prototype", () => {
    for (const method of [
      "listMergeProposals",
      "approveMerge",
      "rejectMerge",
      "listPendingContradictions",
    ]) {
      expect(method in BrainClient.prototype).toBe(false);
      expect(method in OperatorClient.prototype).toBe(true);
    }
  });

  it("redacts operator credentials in string, JSON, and debug representations", () => {
    const credentials = OperatorCredentials.token(new TextEncoder().encode("operator-secret"));
    expect(String(credentials)).toBe("OperatorCredentials([redacted])");
    expect(JSON.stringify(credentials)).toBe('"OperatorCredentials([redacted])"');
    expect(inspect(credentials)).toBe("OperatorCredentials([redacted])");
    expect(inspect(credentials, { showHidden: true, customInspect: false })).not.toContain(
      "operator-secret",
    );
    expect(Object.keys(credentials)).toEqual([]);
  });

  it("refuses ordinary auth at runtime before opening a connection", async () => {
    const auth: Auth = { kind: "token", token: id(1) };
    await expect(
      OperatorClient.connect("127.0.0.1", 0, auth as unknown as OperatorCredentials),
    ).rejects.toThrow("operator credentials required");
  });
});

async function serve(socket: net.Socket): Promise<void> {
  const channel = new FrameChannel(socket);
  const hello = await channel.read();
  expect(hello.opcode).toBe(Opcode.Hello);
  const capabilities = wire.decodeHello(hello.payload).capabilities;
  await channel.write({
    opcode: Opcode.Welcome,
    flags: FLAG_EOS,
    streamId: 0,
    payload: wire.encodeWelcome({
      serverId: "operator-test",
      chosenVersion: 1,
      connectionId: id(0),
      capabilities,
      serverFeatures: {
        maxPayloadSize: 1 << 20,
        maxConcurrentStreams: 16,
        idleTimeoutSeconds: 300,
        authMethods: [],
      },
    }),
  });
  const auth = await channel.read();
  expect(auth.opcode).toBe(Opcode.Auth);
  expect(wire.decodeAuth(auth.payload).credentials).toEqual({
    kind: "Token",
    token: new TextEncoder().encode("operator-token"),
  });
  await channel.write({
    opcode: Opcode.AuthOk,
    flags: FLAG_EOS,
    streamId: 0,
    payload: wire.encodeAuthOk({
      spaceId: id(0),
      spaceName: null,
      boundShardId: 0,
      namespace: "",
      serverTimeUnixNanos: 1n,
      permissions: {
        canActAs: false,
        canResolve: false,
        canEncode: false,
        canRecall: false,
        canPlan: false,
        canReason: false,
        canForget: false,
        canAdmin: true,
      },
    }),
  });
  const refusal = wire.encodeError({
    code: 0x0031,
    category: wire.ErrorCategoryWire.Authorization,
    message: "operator token required",
    details: null,
    retryAfterMs: null,
  });
  const cases: Array<[number, number, Uint8Array, Uint8Array]> = [
    [0x0170, 0x01f0, listRequestBytes, proposalsBytes],
    [0x0171, 0x01f1, approveRequestBytes, approvedBytes],
    [0x0172, 0x01f2, rejectRequestBytes, rejectedBytes],
    [0x0178, 0x01f8, listRequestBytes, contradictionsBytes],
    [0x0170, 0x00ff, listRequestBytes, refusal],
    [0x0171, 0x00ff, approveRequestBytes, refusal],
    [0x0172, 0x00ff, rejectRequestBytes, refusal],
    [0x0178, 0x00ff, listRequestBytes, refusal],
  ];
  let previousStream = 0;
  for (const [requestOpcode, responseOpcode, requestBytes, responseBytes] of cases) {
    const request = await channel.read();
    expect(request.opcode).toBe(requestOpcode);
    expect(request.payload).toEqual(requestBytes);
    if (
      requestOpcode === Opcode.AdminApproveMergeReq ||
      requestOpcode === Opcode.AdminRejectMergeReq
    )
      expect(request.options?.idempotencyKey).toHaveLength(16);
    expect(request.streamId).toBeGreaterThan(previousStream);
    previousStream = request.streamId;
    await channel.write({
      opcode: responseOpcode,
      flags: FLAG_EOS,
      streamId: request.streamId,
      payload: responseBytes,
    });
  }
  expect((await channel.read()).opcode).toBe(Opcode.Bye);
}

it("authenticates with operator credentials, serves four calls, and types permission refusals", async () => {
  let socket: net.Socket | undefined;
  let resolveServed!: () => void;
  let rejectServed!: (error: unknown) => void;
  const served = new Promise<void>((resolveOnce, rejectOnce) => {
    resolveServed = resolveOnce;
    rejectServed = rejectOnce;
  });
  // Attach rejection handling before the server can report an assertion failure.
  void served.catch(() => undefined);
  const server = net.createServer((peer) => {
    socket = peer;
    void serve(peer).then(resolveServed, (error: unknown) => {
      peer.destroy();
      rejectServed(error);
    });
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const port = (server.address() as net.AddressInfo).port;
  let client: OperatorClient | undefined;
  try {
    const token = new TextEncoder().encode("operator-token");
    const credentials = OperatorCredentials.token(token);
    token.fill(0);
    client = await OperatorClient.connect("127.0.0.1", port, credentials);
    expect(client.connection.permissions.canAdmin).toBe(true);
    expect((await client.listMergeProposals(list)).value).toEqual({ proposals: [proposal] });
    expect((await client.approveMerge(approve)).value).toEqual({
      proposalId: id(1),
      auditId: id(5),
    });
    expect((await client.rejectMerge(reject)).value).toEqual({ proposalId: id(3) });
    expect((await client.listPendingContradictions(list)).value).toEqual({
      contradictions: [contradiction],
    });
    for (const call of [
      () => client!.listMergeProposals(list),
      () => client!.approveMerge(approve),
      () => client!.rejectMerge(reject),
      () => client!.listPendingContradictions(list),
    ]) {
      const error: unknown = await call().catch((err: unknown) => err);
      expect(error).toBeInstanceOf(AdminPermissionRequired);
      expect(error).toBeInstanceOf(ServerError);
      expect(String(error)).toContain("can_admin");
      expect(isRetryable(error)).toBe(false);
      expect((error as AdminPermissionRequired).response).toEqual({
        code: 0x0031,
        category: wire.ErrorCategoryWire.Authorization,
        message: "operator token required",
        details: null,
        retryAfterMs: null,
      });
    }
    await client.close();
    client = undefined;
    await served;
  } finally {
    socket?.destroy();
    if (client) await client.close().catch(() => undefined);
    await new Promise<void>((done, fail) =>
      server.close((error) => (error ? fail(error) : done())),
    );
  }
});
