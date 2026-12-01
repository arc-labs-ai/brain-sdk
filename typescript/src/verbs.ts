/**
 * Ergonomic request builders for the v1 verbs.
 *
 * The wire interfaces in `./wire/types` mirror the protocol exactly — every
 * field present, in wire order. That is what the codec needs but a poor calling
 * convention: most fields have an obvious default and only a few matter per
 * call. These builders fill the defaults, mint a `requestId`, and expose just
 * the knobs a caller tunes. The verbs on `BrainClient` accept either a builder
 * (via `.build()`) or a hand-built wire object.
 */

import { newId } from "./client.js";
import {
  type ActAs,
  type EncodeRequest,
  ForgetMode,
  type ForgetRequest,
  type MemoryKindWire,
  Permissions,
  type RecallRequest,
  type RecallScopeWire,
  type ResolvedCell,
  WaitMode,
  type WantWire,
  type WireUuid,
} from "./wire/types.js";

/** Builder for an ENCODE request (defaults: session 0). */
export class EncodeBuilder {
  private sessionId = 0n;
  private occurredAtUnixNanos: bigint | null = null;
  private actAsIdentity: ActAs | null = null;
  private waitMode: WaitMode = WaitMode.Ack;
  private allowDups = false;

  constructor(private readonly text: string) {}

  session(sessionId: bigint): this {
    this.sessionId = sessionId;
    return this;
  }

  /** Stamp the wall-clock time the remembered event occurred. */
  occurredAt(unixNanos: bigint): this {
    this.occurredAtUnixNanos = unixNanos;
    return this;
  }

  /** Set the write-completion mode. `Derived` (the default when called) blocks
   * until async derivation completes and the ENCODE response carries the full
   * synchronous write-analysis trace; `Ack` returns after the durable ack. */
  wait(mode: WaitMode = WaitMode.Derived): this {
    this.waitMode = mode;
    return this;
  }

  /** Run this encode as an effective `(namespace, space)` on behalf of the
   * connection principal. `space` is the human-readable structured space
   * string (empty selects the key-bound space). Per-request, so one pooled
   * service key can serve many tenants. Requires the connection's `canActAs`
   * grant server-side.
   *
   * The grant carries {@link Permissions.Encode} and nothing else, because a
   * delegated identity receives exactly `grant & delegator & Delegable` and
   * there is no floor: a delegation that names no bit is refused every
   * capability, including the one this verb needs. The bit is still bounded by
   * the principal's own — naming it here can never widen what the connection
   * may do. A delegation that needs a different set builds {@link ActAs}
   * directly.
   *
   * The op's rows name no subject, so nothing can later erase them by end
   * user; use {@link actAsForSubject} when the rows belong to one. */
  actAs(namespace: string, space: string): this {
    this.actAsIdentity = { namespace, space, subject: "", grant: Permissions.Encode };
    return this;
  }

  /** Run this encode as `(namespace, space)` for one named end user within
   * that space.
   *
   * The subject is opaque and is interpreted only inside the effective space,
   * so it need only be unique among that space's own end users. Its rows are
   * sealed beneath that subject's own data key, which is what makes erasing
   * the subject reach them.
   *
   * The grant carries {@link Permissions.Encode}, on the same terms as
   * {@link actAs}. A subject is a partitioning claim and never an authority
   * one: it chooses the sealing key and widens no capability. */
  actAsForSubject(namespace: string, space: string, subject: string): this {
    this.actAsIdentity = { namespace, space, subject, grant: Permissions.Encode };
    return this;
  }

  /** Opt out of content dedup and force a distinct memory. By default Brain
   * dedupes byte-identical text on `(space, sessionId, BLAKE3(text))` and
   * returns the existing memory (`wasDeduplicated = true`) without writing.
   * Call this when the same text is a genuinely distinct observation that must
   * coexist (e.g. the same fact re-stated at a different `occurredAt`). */
  allowDuplicates(allow = true): this {
    this.allowDups = allow;
    return this;
  }

  /** Finish into a wire `EncodeRequest`, minting a fresh `requestId`. */
  build(): EncodeRequest {
    return {
      text: this.text,
      sessionId: this.sessionId,
      requestId: newId(),
      txnId: null,
      occurredAtUnixNanos: this.occurredAtUnixNanos,
      actAs: this.actAsIdentity,
      wait: this.waitMode,
      allowDuplicates: this.allowDups,
    };
  }
}

/** Builder for a RECALL request (defaults: 10 results). */
export class RecallBuilder {
  private subjectName = "";
  private maxResultsValue = 10;
  private confidenceThreshold = 0;
  private sessionFilter: bigint[] | null = null;
  private ageBoundUnixNanos: bigint | null = null;
  private asOfRecordTimeUnixNanos: bigint | null = null;
  private kindFilter: MemoryKindWire[] | null = null;
  private salienceFloor = 0;
  private includeEdges = true;
  private includeGraph = false;
  private includeText = true;
  private traceEnabled = false;
  private actAsIdentity: ActAs | null = null;
  private scopeValue: RecallScopeWire = "Space";
  private wantShape: WantWire | null = null;
  private cellValue: ResolvedCell | null = null;
  private claimsCursorValue: Uint8Array = new Uint8Array();

  constructor(private readonly cueText: string) {}

  /** Name the subject to resolve facts about. */
  subject(name: string): this {
    this.subjectName = name;
    return this;
  }

  maxResults(maxResults: number): this {
    this.maxResultsValue = maxResults;
    return this;
  }

  /** Resolve against record-time state as of this instant (bi-temporal). */
  asOf(recordTimeUnixNanos: bigint): this {
    this.asOfRecordTimeUnixNanos = recordTimeUnixNanos;
    return this;
  }

  confidence(threshold: number): this {
    this.confidenceThreshold = threshold;
    return this;
  }

  sessions(sessions: bigint[]): this {
    this.sessionFilter = sessions;
    return this;
  }

  kinds(kinds: MemoryKindWire[]): this {
    this.kindFilter = kinds;
    return this;
  }

  salience(floor: number): this {
    this.salienceFloor = floor;
    return this;
  }

  edges(include: boolean): this {
    this.includeEdges = include;
    return this;
  }

  graph(include: boolean): this {
    this.includeGraph = include;
    return this;
  }

  text(include: boolean): this {
    this.includeText = include;
    return this;
  }

  /** Opt into the per-stage read-pipeline trace on the final RECALL response. */
  trace(enable = true): this {
    this.traceEnabled = enable;
    return this;
  }

  /** Run this recall as an effective `(namespace, space)` on behalf of the
   * connection principal. `space` is the human-readable structured space
   * string (empty selects the key-bound space). Per-request, so one pooled
   * service key can serve many tenants. Requires the connection's `canActAs`
   * grant server-side.
   *
   * The grant carries {@link Permissions.Recall} and nothing else, because a
   * delegated identity receives exactly `grant & delegator & Delegable` and
   * there is no floor: a delegation that names no bit is refused every
   * capability, including the one this verb needs. The bit is still bounded by
   * the principal's own — naming it here can never widen what the connection
   * may do. A delegation that needs a different set builds {@link ActAs}
   * directly.
   *
   * The op's rows name no subject, so nothing can later erase them by end
   * user; use {@link actAsForSubject} when the rows belong to one. */
  actAs(namespace: string, space: string): this {
    this.actAsIdentity = { namespace, space, subject: "", grant: Permissions.Recall };
    return this;
  }

  /** Run this recall as `(namespace, space)` for one named end user within
   * that space.
   *
   * The subject is opaque and is interpreted only inside the effective space,
   * so it need only be unique among that space's own end users. Its rows are
   * sealed beneath that subject's own data key, which is what makes erasing
   * the subject reach them.
   *
   * The grant carries {@link Permissions.Recall}, on the same terms as
   * {@link actAs}. A subject is a partitioning claim and never an authority
   * one: it chooses the sealing key and widens no capability. */
  actAsForSubject(namespace: string, space: string, subject: string): this {
    this.actAsIdentity = { namespace, space, subject, grant: Permissions.Recall };
    return this;
  }

  /** Set the recall scope. `"Space"` (default) searches the caller's own space;
   * `"Namespace"` fans out across every space in the caller's namespace (never
   * crossing namespaces). */
  scope(scope: RecallScopeWire): this {
    this.scopeValue = scope;
    return this;
  }

  /**
   * Ask the answer to take a particular shape.
   *
   * Honoured, refused, or displaced by the truth state with that state named —
   * never approximated. Left unset the answer is `Passages`, and the response
   * reports that as not-declared rather than as something the engine worked out
   * about the cue.
   *
   * `WantWire.Singular` and `WantWire.Set` name a claim in a cell, so they also
   * need {@link cell}; asked for without one they are refused rather than
   * approximated with `Passages`.
   */
  want(want: WantWire): this {
    this.wantShape = want;
    return this;
  }

  /**
   * Declare the `(subject, predicate)` cell the question is about.
   *
   * This is the truth-side address — the pair names the claim whose value is
   * the answer — and is distinct from {@link subject}, which only seeds a rank
   * lane. Both halves or neither: a pair missing either half addresses nothing.
   */
  cell(subject: WireUuid, predicate: string): this {
    this.cellValue = { subject, predicate };
    return this;
  }

  /** Resume a `WantWire.Set` answer from the `claimsNextCursor` the previous
   * response carried. A set is complete and paged, never cut by a candidate
   * bound, and {@link maxResults} bounds the page. */
  claimsCursor(cursor: Uint8Array): this {
    this.claimsCursorValue = cursor;
    return this;
  }

  /** Finish into a wire `RecallRequest`, minting a fresh `requestId`. */
  build(): RecallRequest {
    return {
      cueText: this.cueText,
      subjectName: this.subjectName,
      maxResults: this.maxResultsValue,
      confidenceThreshold: this.confidenceThreshold,
      sessionFilter: this.sessionFilter,
      ageBoundUnixNanos: this.ageBoundUnixNanos,
      asOfRecordTimeUnixNanos: this.asOfRecordTimeUnixNanos,
      kindFilter: this.kindFilter,
      salienceFloor: this.salienceFloor,
      includeEdges: this.includeEdges,
      includeGraph: this.includeGraph,
      includeText: this.includeText,
      requestId: newId(),
      txnId: null,
      trace: this.traceEnabled,
      actAs: this.actAsIdentity,
      scope: this.scopeValue,
      want: this.wantShape,
      resolvedCell: this.cellValue,
      claimsCursor: this.claimsCursorValue,
    };
  }
}

/** Builder for a FORGET request (defaults to a soft forget; `.hard()` zeroes). */
export class ForgetBuilder {
  private mode: ForgetMode = ForgetMode.Soft;
  private actAsIdentity: ActAs | null = null;

  constructor(private readonly memoryId: bigint) {}

  hard(): this {
    this.mode = ForgetMode.Hard;
    return this;
  }

  withMode(mode: ForgetMode): this {
    this.mode = mode;
    return this;
  }

  /** Run this forget as an effective `(namespace, space)` on behalf of the
   * connection principal. `space` is the human-readable structured space
   * string (empty selects the key-bound space). Per-request, so one pooled
   * service key can serve many tenants. Requires the connection's `canActAs`
   * grant server-side.
   *
   * The grant carries {@link Permissions.Forget} and nothing else, because a
   * delegated identity receives exactly `grant & delegator & Delegable` and
   * there is no floor: a delegation that names no bit is refused every
   * capability, including the one this verb needs. The bit is still bounded by
   * the principal's own — naming it here can never widen what the connection
   * may do. A delegation that needs a different set builds {@link ActAs}
   * directly.
   *
   * The op's rows name no subject, so nothing can later erase them by end
   * user; use {@link actAsForSubject} when the rows belong to one. */
  actAs(namespace: string, space: string): this {
    this.actAsIdentity = { namespace, space, subject: "", grant: Permissions.Forget };
    return this;
  }

  /** Run this forget as `(namespace, space)` for one named end user within
   * that space.
   *
   * The subject is opaque and is interpreted only inside the effective space,
   * so it need only be unique among that space's own end users. Its rows are
   * sealed beneath that subject's own data key, which is what makes erasing
   * the subject reach them.
   *
   * The grant carries {@link Permissions.Forget}, on the same terms as
   * {@link actAs}. A subject is a partitioning claim and never an authority
   * one: it chooses the sealing key and widens no capability. */
  actAsForSubject(namespace: string, space: string, subject: string): this {
    this.actAsIdentity = { namespace, space, subject, grant: Permissions.Forget };
    return this;
  }

  /** Finish into a wire `ForgetRequest`, minting a fresh `requestId`. */
  build(): ForgetRequest {
    return {
      memoryId: this.memoryId,
      mode: this.mode,
      requestId: newId(),
      txnId: null,
      actAs: this.actAsIdentity,
    };
  }
}
