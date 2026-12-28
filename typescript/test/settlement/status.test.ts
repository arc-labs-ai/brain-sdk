import * as net from "node:net";
import { setTimeout as delay } from "node:timers/promises";
import { expect, it } from "vitest";
import { BrainClient, SettlementCancelled } from "../../src/client.js";
import { BrainTimeout, isActAsDenied } from "../../src/errors.js";
import { BrainHttpClient } from "../../src/http/index.js";
import type { Subscription } from "../../src/mux.js";
import { EncodeBuilder } from "../../src/verbs.js";
import { FLAG_EOS } from "../../src/wire/frame.js";
import { Opcode } from "../../src/wire/opcode.js";
import {
  decodeHello,
  encodeWelcome,
  encodeAuthOk,
  encodeSpaceStatusResponse,
  encodeError,
  decodeSubscribe,
  encodeSubscriptionEvent,
  EventType,
  type SpaceStatusResponse,
  type LifecycleState,
} from "../../src/wire/types.js";
import { SERVER_AGENT_ID, TEST_AUTH } from "../common/_auth.js";
import { connectAs, connectFresh, itTarget } from "../common/harness.js";
import { MockFrames } from "../common/mock-frames.js";

const nativeCursor = { generation: new Uint8Array(16).fill(7), position: 0xffff_ffff_ffff_fffen };
const TARGET = 0xffff_ffff_ffff_fffen;
const SCHEMA_COUNTER = 1n << 53n;
const failure = { writeLsn: TARGET, member: 1, stage: 0, cause: 0 } as const;

async function* settlementEvents(stream: Subscription) {
  const timer = setTimeout(() => stream.close(), 30_000);
  try {
    for (;;) {
      const frame = await stream.next();
      if (frame.done) return;
      const journal = frame.value.journal;
      if (journal?.type === "lifecycle") yield journal.data;
    }
  } finally {
    clearTimeout(timer);
  }
}

function snapshot(poll: number, failed = false): SpaceStatusResponse {
  return {
    acceptedWriteLsn: poll === 1 ? TARGET : TARGET + 1n,
    settledThroughLsn: poll === 1 ? TARGET - 1n : TARGET,
    settled: false,
    quiescent: false,
    embeddingPending: failed ? 0n : 1n,
    extractionPending: failed ? 0n : 1n,
    entityResolutionPending: 0n,
    statementIndexingPending: 0n,
    lexicalPublicationPending: 0n,
    statementVectorsQueued: 0n,
    statementVectorsInFlight: 0n,
    linksPending: 0n,
    autoEdgesPending: 0n,
    temporalEdgesPending: 0n,
    consolidationPending: 0n,
    failedWrites: failed ? 1n : 0n,
    firstFailure: failed ? failure : null,
    latestFailure: failed ? failure : null,
    schemaRederivation: {
      schemaGenerationId: new Uint8Array(32).fill(0xab),
      state: "running",
      scanComplete: true,
      examined: 4n * SCHEMA_COUNTER + 18n,
      replaced: SCHEMA_COUNTER + 1n,
      skipped: SCHEMA_COUNTER + 3n,
      pending: SCHEMA_COUNTER + 5n,
      failed: SCHEMA_COUNTER + 9n,
    },
    processingLag: failed ? 0n : 1n,
    processingLagBudget: 1_024n,
  };
}

const DECIMAL_LSN_FIELDS = new Set(["acceptedWriteLsn", "settledThroughLsn", "writeLsn"]);
const DECIMAL_FIELDS = new Set([
  ...DECIMAL_LSN_FIELDS,
  "examined",
  "replaced",
  "skipped",
  "pending",
  "failed",
]);

const HTTP_FAILURE_NAMES: Record<string, readonly string[]> = {
  stage: [
    "extraction",
    "entity_resolution",
    "statement_indexing",
    "lexical_publication",
    "statement_vectors",
    "auto_edges",
    "temporal_edges",
  ],
  cause: ["permanent_provider_failure", "retry_exhausted", "publication_failed", "invalid_data"],
};

/** The status fields brain-edge serves: the native quiescence verdict and its
 * link and consolidation backlogs are not on the HTTP surface. */
function edgeFields(status: SpaceStatusResponse) {
  const { quiescent, linksPending, consolidationPending, ...served } = status;
  return served;
}

function statusJson(status: SpaceStatusResponse): string {
  const jsonStatus = {
    ...edgeFields(status),
    schemaRederivation: { ...status.schemaRederivation, schemaGenerationId: "ab".repeat(32) },
  };
  return JSON.stringify(jsonStatus, (key, value) => {
    const names = HTTP_FAILURE_NAMES[key];
    if (names && typeof value === "number") return names[value];
    if (typeof value !== "bigint") return value;
    return DECIMAL_FIELDS.has(key) ? value.toString() : Number(value);
  }).replace(/[A-Z]/g, (letter) => `_${letter.toLowerCase()}`);
}

function httpStatus(status: SpaceStatusResponse): Record<string, unknown> {
  return Object.fromEntries(
    Object.entries(edgeFields(status)).map(([key, value]) => [
      key,
      typeof value === "bigint" && !DECIMAL_LSN_FIELDS.has(key) ? Number(value) : value,
    ]),
  );
}

it.each([
  "capture",
  "explicit",
  "settled with failure",
  "refusal",
  "deadline",
  "cancel",
  "malformed",
])("status_wait_contract HTTP %s", async (mode) => {
  let polls = 0;
  const cancellation = new AbortController();
  const client = new BrainHttpClient({
    apiKey: "brain_test",
    baseUrl: "http://127.0.0.1:1",
    fetch: async (url, init) => {
      expect(String(url)).toBe("http://127.0.0.1:1/v1/spaces/notes/status");
      polls++;
      if (mode === "refusal") {
        return Response.json(
          { code: "invalid_argument", message: "space not found" },
          { status: 400 },
        );
      }
      if (mode === "cancel" || mode === "deadline") {
        const signal = init?.signal;
        expect(signal).toBeDefined();
        return new Promise<Response>((_, reject) => {
          signal!.addEventListener("abort", () => reject(signal!.reason), { once: true });
          if (mode === "cancel") cancellation.abort("stop");
        });
      }
      const json = statusJson({
        ...snapshot(polls, mode === "settled with failure"),
        ...(mode === "explicit" ? { acceptedWriteLsn: TARGET + 1n } : {}),
      });
      return new Response(mode === "malformed" ? json.replace(`"${TARGET}"`, "42") : json);
    },
  });
  const wait = client.waitSettled("notes", {
    timeoutMs: mode === "deadline" ? 15 : 1000,
    ...(mode === "explicit" ? { acceptedWriteLsn: TARGET } : {}),
    signal: cancellation.signal,
  });
  if (mode === "settled with failure") {
    // A terminal failure below the target does not fail the wait; the wait
    // returns the failures the space reports.
    await expect(wait).resolves.toMatchObject(httpStatus(snapshot(2, true)));
  } else if (mode === "refusal") {
    await expect(wait).rejects.toMatchObject({ status: 400 });
  } else if (mode === "deadline" || mode === "malformed" || mode === "cancel") {
    await expect(wait).rejects.toMatchObject({
      code: { deadline: "timeout", malformed: "protocol", cancel: "aborted" }[mode],
    });
  } else {
    await expect(wait).resolves.toMatchObject(httpStatus(snapshot(2)));
  }
  expect(polls).toBe(["capture", "explicit", "settled with failure"].includes(mode) ? 2 : 1);
});

it.each([
  "capture",
  "explicit",
  "settled with failure",
  "refusal",
  "deadline",
  "cancel",
  "resume",
  "delayed terminals",
])(
  "status_wait_contract native %s",
  async (mode) => {
    let polls = 0;
    const cancellation = new AbortController();
    let socket: net.Socket | undefined;
    const server = net.createServer((connected) => {
      socket = connected;
    });
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const peer = new Promise<void>((resolve, reject) => {
      server.once("connection", (connected) => {
        (async () => {
          const channel = new MockFrames(connected);
          const hello = decodeHello((await channel.read()).payload);
          await channel.write({
            opcode: Opcode.Welcome,
            streamId: 0,
            flags: FLAG_EOS,
            payload: encodeWelcome({
              serverId: "settlement-fixture",
              connectionId: new Uint8Array(16),
              capabilities: hello.capabilities,
              serverFeatures: {
                maxPayloadSize: 1 << 20,
                maxConcurrentStreams: 16,
                idleTimeoutSeconds: 30,
                authMethods: [],
              },
            }),
          });
          expect((await channel.read()).opcode).toBe(Opcode.Auth);
          await channel.write({
            opcode: Opcode.AuthOk,
            streamId: 0,
            flags: FLAG_EOS,
            payload: encodeAuthOk({
              spaceId: SERVER_AGENT_ID,
              spaceName: null,
              boundShardId: 0,
              permissions: {
                canEncode: false,
                canRecall: true,
                canPlan: false,
                canReason: false,
                canForget: false,
                canAdmin: false,
                canActAs: false,
                canResolve: false,
              },
              namespace: "fixture",
              serverTimeUnixNanos: 1n,
            }),
          });
          for (;;) {
            const frame = await channel.read();
            if (frame.opcode === Opcode.Bye) return;
            if (frame.opcode === Opcode.CancelStream) continue;
            if (mode === "resume" || mode === "delayed terminals") {
              expect(frame.opcode).toBe(Opcode.SubscribeReq);
              const resume = polls++ > 0;
              expect(decodeSubscribe(frame.payload).fromCursor).toEqual(
                resume ? nativeCursor : null,
              );
              const events: LifecycleState[] =
                mode === "resume"
                  ? [{ state: "settled" }]
                  : [
                      { state: "accepted" },
                      { state: "repair_started" },
                      { state: "failed", stage: failure.stage, cause: failure.cause },
                      { state: "settled" },
                    ];
              for (const [index, state] of events.entries()) {
                if (mode === "delayed terminals" && index === 2) await delay(11_000);
                const writeLsn = index === 3 ? TARGET + 1n : TARGET;
                await channel.write({
                  opcode: Opcode.SubscribeEvent,
                  streamId: frame.streamId,
                  flags: index === events.length - 1 ? FLAG_EOS : 0,
                  payload: resume
                    ? Uint8Array.of(0xff)
                    : encodeSubscriptionEvent({
                        eventType: EventType.Lifecycle,
                        memoryId: 0n,
                        sessionId: 0n,
                        text: "",
                        kind: 0,
                        salience: 0,
                        timestampUnixNanos: 1n,
                        lsn: writeLsn,
                        graphPayload: null,
                        edgePayload: null,
                        journal: {
                          type: "lifecycle",
                          data: {
                            cursor: {
                              ...nativeCursor,
                              position:
                                mode === "resume"
                                  ? nativeCursor.position
                                  : nativeCursor.position - 3n + BigInt(index),
                            },
                            writeLsn,
                            member: 0,
                            attempt: 1n,
                            state,
                          },
                        },
                      }),
                });
              }
              continue;
            }
            expect(frame.opcode).toBe(0x0060);
            polls++;
            if (mode === "cancel") {
              cancellation.abort("stop");
              continue;
            }
            if (mode === "deadline") continue;
            await channel.write({
              opcode: mode === "refusal" ? Opcode.Error : Opcode.SpaceStatusResp,
              streamId: frame.streamId,
              flags: FLAG_EOS,
              payload:
                mode === "refusal"
                  ? encodeError({
                      code: 64,
                      category: 3,
                      message: "space not found",
                      details: null,
                      retryAfterMs: null,
                    })
                  : encodeSpaceStatusResponse({
                      ...snapshot(polls, mode === "settled with failure"),
                      ...(mode === "explicit" ? { acceptedWriteLsn: TARGET + 1n } : {}),
                    }),
            });
          }
        })().then(resolve, reject);
      });
    });
    const observedPeer = Promise.allSettled([peer]);
    const client = await BrainClient.connect(
      "127.0.0.1",
      (server.address() as net.AddressInfo).port,
      { auth: TEST_AUTH },
    );
    try {
      if (mode === "resume" || mode === "delayed terminals") {
        const request = {
          filter: {
            spaces: [SERVER_AGENT_ID],
            sessionFilter: null,
            kinds: null,
            similarTo: null,
            memoryIds: null,
          },
          includeHistory: false,
          fromCursor: null,
          maxInflight: 8,
        };
        const first = (await client.subscribe(request)).value;
        if (mode === "delayed terminals") {
          const seen = [];
          for await (const { state, writeLsn } of settlementEvents(first)) {
            seen.push({ state, writeLsn });
          }
          expect(seen).toEqual([
            { state: { state: "accepted" }, writeLsn: TARGET },
            { state: { state: "repair_started" }, writeLsn: TARGET },
            {
              state: { state: "failed", stage: failure.stage, cause: failure.cause },
              writeLsn: TARGET,
            },
            { state: { state: "settled" }, writeLsn: TARGET + 1n },
          ]);
        } else {
          expect(await first.next()).toMatchObject({
            value: { journal: { data: { cursor: nativeCursor, writeLsn: TARGET } } },
          });
          expect((await first.next()).done).toBe(true);
          expect(first.lastCursor).toEqual(nativeCursor);
          const resumed = (await client.subscribe({ ...request, fromCursor: first.lastCursor }))
            .value;
          await expect(resumed.next()).rejects.toThrow();
          expect(resumed.lastCursor).toEqual(nativeCursor);
        }
      } else {
        const wait = client.waitSettled(
          {},
          {
            timeoutMs: mode === "deadline" ? 15 : 1000,
            signal: cancellation.signal,
            ...(mode === "explicit" ? { acceptedWriteLsn: TARGET } : {}),
          },
        );
        if (mode === "capture" || mode === "explicit") {
          await expect(wait).resolves.toMatchObject({
            value: snapshot(2),
            receipt: { op: 0x0060 },
          });
        } else if (mode === "settled with failure") {
          // A terminal failure below the target does not fail the wait.
          await expect(wait).resolves.toMatchObject({
            value: { ...snapshot(2, true), firstFailure: failure, latestFailure: failure },
          });
        } else if (mode === "refusal") {
          await expect(wait).rejects.toMatchObject({
            code: 64,
            message: expect.stringContaining("space not found"),
          });
        } else {
          await expect(wait).rejects.toBeInstanceOf(
            mode === "cancel" ? SettlementCancelled : BrainTimeout,
          );
        }
      }
      await client.close();
      const [result] = await observedPeer;
      if (result.status === "rejected") throw result.reason;
      expect(polls).toBe(
        ["capture", "explicit", "resume", "settled with failure"].includes(mode) ? 2 : 1,
      );
    } finally {
      socket?.destroy();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  },
  20_000,
);

const target = process.env.BRAIN_SDK_LIVE_SETTLEMENT ? itTarget() : null;
it.skipIf(target === null)(
  "live cross-principal settlement",
  async () => {
    const live = target!;
    const { client: writer, spaceId } = await connectFresh(live);
    try {
      const reader = await connectAs(live, spaceId, live.namespace, { createSpace: false });
      try {
        const stream = (
          await reader.subscribe({
            filter: {
              spaces: [spaceId],
              sessionFilter: null,
              kinds: null,
              similarTo: null,
              memoryIds: null,
            },
            includeHistory: false,
            fromCursor: null,
            maxInflight: 128,
          })
        ).value;
        try {
          const write = (await writer.encode(new EncodeBuilder("Settlement integration").build()))
            .value;
          const states: LifecycleState[] = [];
          for await (const { state, writeLsn } of settlementEvents(stream)) {
            if (writeLsn !== write.lsn) continue;
            states.push(state);
            if (state.state === "settled" || state.state === "halted") break;
          }
          expect(states[0]?.state).toBe("accepted");
          const terminal = states.at(-1);
          const options = { timeoutMs: 5000, acceptedWriteLsn: write.lsn };
          if (process.env.BRAIN_SDK_SETTLEMENT_EXPECT_FAILURE === "1") {
            expect(terminal?.state).toBe("halted");
            if (terminal?.state !== "halted") throw new Error("missing halted terminal event");
            const status = (await reader.waitSettled({}, options)).value;
            expect(status.settledThroughLsn).toBeGreaterThanOrEqual(write.lsn);
            expect(status.latestFailure).toMatchObject({
              writeLsn: write.lsn,
              stage: terminal.stage,
              cause: terminal.cause,
            });
          } else {
            expect(terminal?.state).toBe("settled");
            expect(
              (await reader.waitSettled({}, options)).value.settledThroughLsn,
            ).toBeGreaterThanOrEqual(write.lsn);
          }
          await expect(
            reader.spaceStatus({
              actAs: {
                namespace: `${live.namespace}-ungranted`,
                space: "settlement:other",
                grant: 2,
              },
            }),
          ).rejects.toSatisfy(isActAsDenied);
        } finally {
          await stream.unsubscribe();
        }
      } finally {
        await reader.close();
      }
    } finally {
      await writer.close();
    }
  },
  45_000,
);

it("status_wait_contract HTTP resume uses the last valid event ID", async () => {
  const cursor = `07070707-0707-0707-0707-070707070707:${TARGET}`;
  const valid = {
    position: TARGET.toString(),
    write_lsn: TARGET.toString(),
    member: 0,
    attempt: "1",
    state: { state: "settled" },
  };
  let requests = 0;
  const client = new BrainHttpClient({
    apiKey: "brain_test",
    baseUrl: "http://127.0.0.1:1",
    fetch: async (_url, init) => {
      requests++;
      expect(new Headers(init?.headers).get("Last-Event-ID")).toBe(requests === 1 ? null : cursor);
      const payload = requests === 1 ? valid : { ...valid, position: Number(TARGET) };
      const id = requests === 1 ? cursor : cursor.replace(String(TARGET), String(TARGET + 1n));
      return new Response(`id: ${id}\nevent: lifecycle\ndata: ${JSON.stringify(payload)}\n\n`, {
        headers: { "content-type": "text/event-stream" },
      });
    },
  });
  const first = await client.subscribe();
  const frames = first[Symbol.asyncIterator]();
  expect((await frames.next()).value).toMatchObject({
    kind: "lifecycle",
    event: { writeLsn: TARGET, position: TARGET },
  });
  await frames.return?.();
  expect(first.lastEventId).toBe(cursor);
  const resumed = await client.subscribe(undefined, { lastEventId: first.lastEventId! });
  await expect(resumed[Symbol.asyncIterator]().next()).rejects.toThrow();
  expect(resumed.lastEventId).toBeUndefined();
  expect(requests).toBe(2);
});
