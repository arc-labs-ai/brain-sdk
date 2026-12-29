import { expect, it } from "vitest";

import { toCbor } from "../../src/wire/cbor.js";
import {
  type ActAs,
  decodeTxnAbort,
  decodeTxnBegin,
  decodeTxnCommit,
  encodeTxnAbort,
  encodeTxnBegin,
  encodeTxnCommit,
} from "../../src/wire/types.js";

const txnId = Uint8Array.from({ length: 16 }, (_, index) => index);
const optional = (actAs: ActAs | null | undefined) => (actAs === undefined ? {} : { actAs });
const operations = [
  {
    name: "begin",
    wire: [["timeout_seconds", 7]] as [string, unknown][],
    encode: (actAs?: ActAs | null) =>
      encodeTxnBegin({ txnId, timeoutSeconds: 7, ...optional(actAs) }),
    decode: decodeTxnBegin,
  },
  {
    name: "commit",
    wire: [],
    encode: (actAs?: ActAs | null) => encodeTxnCommit({ txnId, ...optional(actAs) }),
    decode: decodeTxnCommit,
  },
  {
    name: "abort",
    wire: [],
    encode: (actAs?: ActAs | null) => encodeTxnAbort({ txnId, ...optional(actAs) }),
    decode: decodeTxnAbort,
  },
];

it.each(operations)("$name encodes the engine's optional act_as selector", (op) => {
  const base = new Map<string, unknown>([["txn_id", txnId], ...op.wire]);
  expect(op.encode()).toEqual(toCbor(base));
  expect(op.encode(null)).toEqual(toCbor(base));
  expect(op.decode(toCbor(base)).actAs ?? null).toBeNull();
  expect(op.decode(toCbor(new Map(base).set("act_as", null))).actAs ?? null).toBeNull();

  const defaults = { namespace: "team", space: "" };
  const full = { namespace: "team", space: "team:notes", subject: "member", grant: 6 };
  for (const selector of [defaults, full]) {
    const wire = toCbor(new Map(base).set("act_as", new Map(Object.entries(selector))));
    expect(op.encode(selector)).toEqual(wire);
    expect(op.decode(wire).actAs).toEqual(selector);
  }
  expect(op.encode({ ...defaults, subject: "", grant: 0 })).toEqual(op.encode(defaults));
});

it.each(operations)("$name refuses unknown keys and malformed selectors", (op) => {
  const base = new Map<string, unknown>([["txn_id", txnId], ...op.wire]);
  expect(() => op.decode(toCbor(new Map(base).set("selector", null)))).toThrow(/unknown field/);
  const complete = { namespace: "team", space: "" };
  for (const actAs of [
    new Map([["namespace", "team"]]),
    new Map(Object.entries({ ...complete, space_id: txnId })),
    new Map(Object.entries({ ...complete, space: txnId })),
    new Map(Object.entries({ ...complete, grant: 2 ** 32 })),
    [],
  ]) {
    expect(() => op.decode(toCbor(new Map(base).set("act_as", actAs)))).toThrow();
  }
});
