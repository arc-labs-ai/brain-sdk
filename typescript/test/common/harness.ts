/**
 * Shared integration-test harness: attach to a real `brain-server` and mint
 * per-test data-plane keys.
 *
 * These helpers back the feature-folder integration suites (`test/encode/`,
 * `test/recall/` …). They are **gated on the environment** so the default
 * offline `vitest` run (no server) still passes: when `BRAIN_SDK_IT_DATA` is
 * unset, {@link itTarget} returns `null` and each suite uses
 * `describe.skipIf(...)`. Boot a server and export the vars with
 * `scripts/it-server.sh up` (see that script's header), then re-run.
 *
 * Auth is mandatory and the credential is the whole identity: every test mints
 * a fresh `brain_` token bound to `(namespace, spaceId)` via the admin plane
 * (`POST /v1/api-keys`) and connects with it, so isolation is real.
 *
 * Brain refuses every read and write in a space that was never created, so
 * {@link connectAs} runs SPACE_CREATE once for each agent it has not seen. A
 * suite that exercises the never-created state passes `{ createSpace: false }`.
 */

import { BrainClient } from "../../src/client.js";
import type { Auth } from "../../src/client.js";
import type { RecallAnswer, RecallRequest } from "../../src/wire/types.js";

/** How long {@link recallUntil} polls before giving up. ENCODE is durable on
 * ack and already in the semantic index, but the lexical entry commits later
 * and until it does RRF fusion can rank the new memory out of the result
 * set. */
export const VISIBILITY_TIMEOUT_MS = 5000;

export interface ItTarget {
  dataHost: string;
  dataPort: number;
  adminHost: string;
  adminPort: number;
  adminSecret: string;
  namespace: string;
}

/** Read the integration target from the environment, or `null` when it is not
 * configured (so the suite skips cleanly offline). */
export function itTarget(): ItTarget | null {
  const data = process.env.BRAIN_SDK_IT_DATA;
  if (!data) {
    // A skipped integration suite and a passing one look nearly identical in
    // CI output, so a misconfigured server would read as green. CI sets
    // BRAIN_SDK_IT_REQUIRED=1 wherever a server is supposed to be reachable;
    // the default keeps `vitest` working offline.
    if (process.env.BRAIN_SDK_IT_REQUIRED === "1") {
      throw new Error(
        "BRAIN_SDK_IT_REQUIRED=1 but BRAIN_SDK_IT_DATA is unset — the integration " +
          "server was expected to be reachable. Unset the flag to allow skipping, " +
          "or boot one with scripts/it-server.sh.",
      );
    }
    return null;
  }
  const [dataHost, dataPort] = splitHostPort(data);
  const [adminHost, adminPort] = splitHostPort(process.env.BRAIN_SDK_IT_ADMIN ?? "127.0.0.1:19092");
  return {
    dataHost,
    dataPort,
    adminHost,
    adminPort,
    adminSecret: process.env.BRAIN_SDK_IT_ADMIN_SECRET ?? "sdk-it-admin-secret",
    namespace: process.env.BRAIN_SDK_IT_NAMESPACE ?? "sdk-it",
  };
}

/** Enable tests that send plaintext provider keys only when the runner shares
 * the engine's network namespace, so the server observes a loopback peer. */
export function itLoopbackEnabled(): boolean {
  return process.env.BRAIN_SDK_IT_LOOPBACK === "1";
}

function splitHostPort(s: string): [string, number] {
  const i = s.lastIndexOf(":");
  return [s.slice(0, i), Number(s.slice(i + 1))];
}

function hex(id: Uint8Array): string {
  return Array.from(id, (b) => b.toString(16).padStart(2, "0")).join("");
}

/** Mint a FULL data-plane token bound to `(namespace, spaceId)`. */
export async function mint(
  t: ItTarget,
  spaceId: Uint8Array,
  namespace = t.namespace,
): Promise<string> {
  const res = await fetch(`http://${t.adminHost}:${t.adminPort}/v1/api-keys`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${t.adminSecret}`,
      "Content-Type": "application/json",
    },
    body: JSON.stringify({
      space_id_hex: hex(spaceId),
      namespace,
      permissions: ["FULL"],
    }),
  });
  const text = await res.text();
  if (res.status !== 201) throw new Error(`admin mint failed (${res.status}): ${text}`);
  const secret = JSON.parse(text).secret as string | undefined;
  if (!secret) throw new Error(`mint response carries no secret: ${text}`);
  return secret;
}

/** How an agent connection is set up. */
export interface ConnectOptions {
  /** Run SPACE_CREATE for the agent's space on its first connection. Default
   * `true`; `false` leaves the space never-created. */
  createSpace?: boolean;
}

/** The `namespace/space` pairs this process has already created. */
const createdSpaces = new Set<string>();

/** Mint a token for `spaceId` and connect a client as that agent, creating
 * the agent's space on its first connection unless `createSpace` is false. */
export async function connectAs(
  t: ItTarget,
  spaceId: Uint8Array,
  namespace = t.namespace,
  options: ConnectOptions = {},
): Promise<BrainClient> {
  const token = await mint(t, spaceId, namespace);
  const auth: Auth = { kind: "token", token: new TextEncoder().encode(token) };
  const client = await BrainClient.connect(t.dataHost, t.dataPort, { auth });
  const key = `${namespace}/${hex(spaceId)}`;
  if ((options.createSpace ?? true) && !createdSpaces.has(key)) {
    try {
      (await client.createSpace({ metadata: null, actAs: null })).value;
    } catch (err) {
      await client.close();
      throw err;
    }
    createdSpaces.add(key);
  }
  return client;
}

/** Mint + connect as a brand-new random agent. */
export async function connectFresh(
  t: ItTarget,
  namespace = t.namespace,
  options: ConnectOptions = {},
): Promise<{ client: BrainClient; spaceId: Uint8Array }> {
  const spaceId = crypto.getRandomValues(new Uint8Array(16));
  return { client: await connectAs(t, spaceId, namespace, options), spaceId };
}

/** A name no other test or run has used, so ENTITY_CREATE's same-name
 * convergence never hands one test another's entity. */
export function uniqueName(base: string): string {
  return `${base} ${hex(crypto.getRandomValues(new Uint8Array(16))).slice(0, 12)}`;
}

/**
 * Poll RECALL until `pred` holds or `timeoutMs` elapses, returning the final
 * answer. ENCODE is durable the instant it acks and the memory is already in
 * the semantic index, but the lexical entry commits later and until it does
 * RRF fusion can rank the new memory out of the result set. Read-your-writes
 * against the retrieval path therefore needs a short poll — centralized here
 * so a visibility lag never shows up as a flaky assertion.
 */
export async function recallUntil(
  client: BrainClient,
  req: RecallRequest,
  pred: (a: RecallAnswer) => boolean,
  timeoutMs = VISIBILITY_TIMEOUT_MS,
): Promise<RecallAnswer> {
  const deadline = Date.now() + timeoutMs;
  for (;;) {
    const answer = (await client.recall(req)).value;
    if (pred(answer) || Date.now() >= deadline) return answer;
    await new Promise((r) => setTimeout(r, 150));
  }
}

/** The error `call` rejected with; fails the test when it resolved instead. */
export async function rejectionOf(call: Promise<unknown>): Promise<unknown> {
  try {
    await call;
  } catch (err) {
    return err;
  }
  throw new Error("expected the call to be refused, but it succeeded");
}
