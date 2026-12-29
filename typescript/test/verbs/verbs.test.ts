/**
 * Verb round-trip tests: RECALL streaming and FORGET against an in-process
 * mock server, plus the ergonomic builders' defaults.
 *
 * RECALL is the streaming case: the mock server replies with two `RECALL_RESP`
 * frames on the request's stream, the first without EOS and the second with it,
 * and the client must collect both and flatten their results.
 */

import { describe, expect, it } from "vitest";
import * as net from "node:net";

import { BrainClient } from "../../src/client.js";
import { SERVER_AGENT_ID, TEST_AUTH } from "../common/_auth.js";
import { EncodeBuilder, ForgetBuilder, RecallBuilder } from "../../src/verbs.js";
import { MockFrames as FrameChannel } from "../common/mock-frames.js";
import { FLAG_EOS } from "../../src/wire/frame.js";
import { Opcode } from "../../src/wire/opcode.js";
import {
  AnswerShapeWire,
  type AuthOkPayload,
  ForgetMode,
  Permissions,
  delegatedPermissions,
  type ForgetResponse,
  type HitClaim,
  MemoryKindWire,
  type MemoryResult,
  type RecallResponseFrame,
  RecallRelevanceWire,
  ShapeDispositionWire,
  type WelcomePayload,
  decodeAuth,
  decodeForget,
  decodeHello,
  decodeRecall,
  encodeAuthOk,
  encodeForgetResponse,
  encodeRecallResponse,
  encodeWelcome,
} from "../../src/wire/types.js";

function sampleClaim(tag: number): HitClaim {
  return {
    holder: null,
    subjectText: "Alice",
    relation: { label: "visited", class: { kind: "sense" } },
    value: { kind: "literal", text: "the museum" },
    polarity: "positive",
    modality: "actual",
    kind: "event",
    eventAtUnixNanos: 1_700_000_000_000_000_000n,
    currency: "current",
    sources: { count: 1, first: [{ memoryId: BigInt(tag), sessionOrdinal: null }] },
  };
}

function sampleResult(tag: number, text: string): MemoryResult {
  return {
    memoryId: BigInt(tag),
    text,
    attachments: [],
    similarityScore: 0.9,
    confidence: 0.8,
    salienceNow: 0.5,
    kind: MemoryKindWire.Semantic,
    spaceId: new Uint8Array(16).fill(tag),
    sessionId: 0n,
    sessionOrdinal: null,
    lifecycle: { state: "current" },
    counts: {
      state: "exact",
      value: { statements: 0n, entities: 0n, people: 0n, relations: 0n, linksIn: 0n, linksOut: 0n },
    },
    pipeline: { state: "settled" },
    matchedQuestion: null,
    ingestedAt: 1n,
    edges: null,
    contributingRetrievers: [],
    speaker: null,
    claims: [sampleClaim(tag)],
    exchange: [
      {
        memoryId: BigInt(tag),
        text,
        createdAt: null,
        ingestedAt: 1n,
        speaker: null,
        attachments: [],
        matched: true,
      },
    ],
    fusedScore: 0.7,
    rerankScore: null,
    salienceInitial: 0.5,
    lsn: 1n,
    flags: 0,
    consolidatedAtUnixNanos: null,
    createdAt: null,
    edgesOutCount: 0,
    edgesInCount: 0,
    graph: null,
  };
}

async function serveRecallForget(sock: net.Socket): Promise<void> {
  const chan = new FrameChannel(sock);

  // Handshake.
  const helloFrame = await chan.read();
  const hello = decodeHello(helloFrame.payload);
  const welcome: WelcomePayload = {
    serverId: "mock-brain",
    connectionId: new Uint8Array(16).fill(0xcd),
    capabilities: hello.capabilities,
    serverFeatures: {
      maxPayloadSize: 1 << 20,
      maxConcurrentStreams: 64,
      idleTimeoutSeconds: 300,
      authMethods: [],
    },
  };
  await chan.write({
    opcode: Opcode.Welcome,
    flags: FLAG_EOS,
    streamId: 0,
    payload: encodeWelcome(welcome),
  });

  const authFrame = await chan.read();
  decodeAuth(authFrame.payload);
  const authOk: AuthOkPayload = {
    spaceId: SERVER_AGENT_ID,
    spaceName: null,
    boundShardId: 0,
    permissions: {
      canEncode: true,
      canRecall: true,
      canPlan: true,
      canReason: true,
      canForget: true,
      canAdmin: false,
      canActAs: false,
      canResolve: false,
    },
    namespace: "",
    serverTimeUnixNanos: 1n,
  };
  await chan.write({
    opcode: Opcode.AuthOk,
    flags: FLAG_EOS,
    streamId: 0,
    payload: encodeAuthOk(authOk),
  });

  // RECALL: two streamed frames, EOS only on the second.
  const recallFrame = await chan.read();
  expect(recallFrame.opcode).toBe(Opcode.RecallReq);
  const recall = decodeRecall(recallFrame.payload);
  expect(recall.cueText).toBe("dark mode");
  const sid = recallFrame.streamId;

  const first: RecallResponseFrame = {
    shape: AnswerShapeWire.Passages,
    shapeDisposition: ShapeDispositionWire.NotDeclared,
    emptyReason: null,
    emptiedByState: null,
    cell: null,
    claims: [],
    claimsNextCursor: new Uint8Array(),
    evidenceComplete: true,
    relevance: RecallRelevanceWire.Unjudged,
    memories: [sampleResult(0xaa, "first hit")],
    sets: [],
    paths: [],
    isFinal: false,
    cumulativeCount: 1,
    estimatedRemaining: 1,
    settledThroughLsn: 40n,
    acceptedWriteLsn: 42n,
  };
  await chan.write({
    opcode: Opcode.RecallResp,
    flags: 0,
    streamId: sid,
    payload: encodeRecallResponse(first),
  });

  const second: RecallResponseFrame = {
    shape: AnswerShapeWire.Passages,
    shapeDisposition: ShapeDispositionWire.NotDeclared,
    emptyReason: null,
    emptiedByState: null,
    cell: null,
    claims: [],
    claimsNextCursor: new Uint8Array(),
    evidenceComplete: true,
    relevance: RecallRelevanceWire.Unjudged,
    memories: [sampleResult(0xbb, "second hit")],
    sets: [
      {
        holder: { id: new Uint8Array(16).fill(10), name: "Ana", kind: "person" },
        spans: [{ readings: [{ label: "topic", kind: "class" }], relaxed: false }],
        members: [],
        total: 1,
        truncation: "budget",
      },
    ],
    paths: [],
    isFinal: true,
    cumulativeCount: 2,
    estimatedRemaining: 0,
    settledThroughLsn: 40n,
    acceptedWriteLsn: 42n,
  };
  await chan.write({
    opcode: Opcode.RecallResp,
    flags: FLAG_EOS,
    streamId: sid,
    payload: encodeRecallResponse(second),
  });

  // FORGET: single frame.
  const forgetFrame = await chan.read();
  expect(forgetFrame.opcode).toBe(Opcode.ForgetReq);
  const forget = decodeForget(forgetFrame.payload);
  const resp: ForgetResponse = {
    memoryId: forget.memoryId,
    wasAlreadyForgotten: false,
    edgesRemoved: 3,
    restoreUntil: 123n,
  };
  await chan.write({
    opcode: Opcode.ForgetResp,
    flags: FLAG_EOS,
    streamId: forgetFrame.streamId,
    payload: encodeForgetResponse(resp),
  });

  // BYE.
  const bye = await chan.read();
  expect(bye.opcode).toBe(Opcode.Bye);
  sock.end();
}

function startServer(
  handler: (sock: net.Socket) => Promise<void>,
): Promise<{ server: net.Server; port: number }> {
  return new Promise((resolve) => {
    const server = net.createServer((sock) => void handler(sock));
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address() as net.AddressInfo;
      resolve({ server, port: addr.port });
    });
  });
}

describe("verbs", () => {
  it("recall streams and flattens, then forget", async () => {
    const { server, port } = await startServer(serveRecallForget);
    try {
      const client = await BrainClient.connect("127.0.0.1", port, { auth: TEST_AUTH });

      const answer = (await client.recall(new RecallBuilder("dark mode").maxResults(5).build()))
        .value;
      // The shape comes from the FINAL frame; `memories` is concatenated
      // across every frame.
      expect(answer.shape).toBe(AnswerShapeWire.Passages);
      expect(answer.claims).toEqual([]);
      expect([answer.settledThroughLsn, answer.acceptedWriteLsn]).toEqual([40n, 42n]);
      expect(answer.memories.length).toBe(2);
      expect(answer.memories[0]!.text).toBe("first hit");
      expect(answer.memories[1]!.text).toBe("second hit");
      expect(answer.memories.map((memory) => memory.counts)).toMatchObject([
        { state: "exact", value: { people: 0n } },
        { state: "exact", value: { people: 0n } },
      ]);
      expect(answer.memories[0]!.claims).toEqual([sampleClaim(0xaa)]);
      expect(answer.sets).toMatchObject([
        { holder: { name: "Ana" }, total: 1, truncation: "budget" },
      ]);
      expect(answer.memories.map((memory) => memory.exchange[0]?.memoryId)).toEqual(
        answer.memories.map((memory) => memory.memoryId),
      );

      const resp = (await client.forget(new ForgetBuilder(0xaan).build())).value;
      expect(resp.memoryId).toBe(0xaan);
      expect(resp.edgesRemoved).toBe(3);
      expect(resp.restoreUntil).toBe(123n);

      await client.close();
    } finally {
      server.close();
    }
  });

  it("builder defaults are sane", () => {
    const recall = new RecallBuilder("hi").build();
    expect(recall.maxResults).toBe(10);
    expect(recall.includeText).toBe(true);
    expect(recall.includeEdges).toBe(true);
    expect(recall.txnId).toBeNull();

    const forget = new ForgetBuilder(7n).build();
    expect(forget.memoryId).toBe(7n);
    expect(forget.mode).toBe(ForgetMode.Soft);
    expect(new ForgetBuilder(7n).hard().build().mode).toBe(ForgetMode.Hard);
  });

  it("names the bit its verb needs when delegating", () => {
    // A delegated op is granted exactly `grant & delegator & Delegable`, with
    // no floor, so a builder that left the grant empty produced a request the
    // server refused every capability — including the one the verb itself
    // needs. Each builder names its own bit, and names nothing else.
    const encode = new EncodeBuilder("x").actAs("acme", "bot:u1", "u").build();
    const recall = new RecallBuilder("q").actAs("acme", "bot:u1").build();
    const forget = new ForgetBuilder(7n).actAs("acme", "bot:u1").build();

    expect(encode.actAs?.grant).toBe(Permissions.Encode);
    expect(recall.actAs?.grant).toBe(Permissions.Recall);
    expect(recall.actAs?.subject).toBe("");
    expect(forget.actAs?.grant).toBe(Permissions.Forget);

    // The bit is delegable and survives a principal that holds it, which is
    // what makes the request permitted rather than merely well-formed.
    const delegator = Permissions.StandardSpace | Permissions.ActAs;
    expect(delegatedPermissions(delegator, encode.actAs?.grant ?? 0)).toBe(Permissions.Encode);
    expect(delegatedPermissions(delegator, recall.actAs?.grant ?? 0)).toBe(Permissions.Recall);
    expect(delegatedPermissions(delegator, forget.actAs?.grant ?? 0)).toBe(Permissions.Forget);

    // Naming the bit can never widen what the connection itself may do.
    expect(delegatedPermissions(Permissions.Recall, encode.actAs?.grant ?? 0)).toBe(0);
  });

  it("names the end user for delegated encode", () => {
    const named = new EncodeBuilder("x").actAs("acme", "bot:u1", "end-user-42").build();
    expect(named.actAs?.subject).toBe("end-user-42");
    expect(named.actAs?.grant).toBe(Permissions.Encode);
    expect(named.actAs?.namespace).toBe("acme");
    expect(named.actAs?.space).toBe("bot:u1");

    expect(new RecallBuilder("q").actAsForSubject("a", "s", "u").build().actAs?.subject).toBe("u");
    expect(new ForgetBuilder(7n).actAsForSubject("a", "s", "u").build().actAs?.subject).toBe("u");
  });
});
