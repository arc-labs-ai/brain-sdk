/**
 * Delegation parity: the delegable set this SDK reports must be the engine's.
 *
 * The engine decides which capability bits may cross a delegation hop; this SDK
 * only reports that decision. A disagreement is this SDK being wrong, and it is
 * not a quiet wrongness: the engine refuses a grant naming a non-delegable bit
 * outright, so an SDK that over-reports turns every delegated op into a denial,
 * and one that under-reports silently drops a capability the caller asked for.
 *
 * The engine's values are transcribed below from
 * `brain/crates/brain-metadata/src/tables/api_keys.rs` (`pub mod permissions`)
 * rather than imported, because no JavaScript process can load the engine. They
 * are pinned literals on purpose: deriving both sides from the same expression
 * would agree with itself no matter which side moved.
 */

import { describe, expect, it } from "vitest";
import { Permissions, delegatedPermissions } from "../../src/wire/types.js";

const ENGINE_ENCODE = 1 << 0;
const ENGINE_RECALL = 1 << 1;
const ENGINE_FORGET = 1 << 2;
const ENGINE_LINK = 1 << 3;
const ENGINE_SCHEMA_UPLOAD = 1 << 4;
const ENGINE_ADMIN = 1 << 5;
const ENGINE_ACT_AS = 1 << 6;
const ENGINE_LLM_CREDENTIAL = 1 << 7;
const ENGINE_RESOLVE = 1 << 8;

const ENGINE_ALL =
  ENGINE_ENCODE |
  ENGINE_RECALL |
  ENGINE_FORGET |
  ENGINE_LINK |
  ENGINE_SCHEMA_UPLOAD |
  ENGINE_ADMIN |
  ENGINE_ACT_AS |
  ENGINE_LLM_CREDENTIAL |
  ENGINE_RESOLVE;
const ENGINE_NON_DELEGABLE = ENGINE_ADMIN | ENGINE_ACT_AS | ENGINE_LLM_CREDENTIAL;
const ENGINE_DELEGABLE =
  ENGINE_ENCODE |
  ENGINE_RECALL |
  ENGINE_FORGET |
  ENGINE_LINK |
  ENGINE_SCHEMA_UPLOAD |
  ENGINE_RESOLVE;

describe("permission bits", () => {
  it("matches the engine bit for bit", () => {
    expect(Permissions.Encode).toBe(ENGINE_ENCODE);
    expect(Permissions.Recall).toBe(ENGINE_RECALL);
    expect(Permissions.Forget).toBe(ENGINE_FORGET);
    expect(Permissions.Link).toBe(ENGINE_LINK);
    expect(Permissions.SchemaUpload).toBe(ENGINE_SCHEMA_UPLOAD);
    expect(Permissions.Admin).toBe(ENGINE_ADMIN);
    expect(Permissions.ActAs).toBe(ENGINE_ACT_AS);
    expect(Permissions.LlmCredential).toBe(ENGINE_LLM_CREDENTIAL);
    expect(Permissions.Resolve).toBe(ENGINE_RESOLVE);
  });

  it("declares All as the union of every bit", () => {
    expect(Permissions.All).toBe(ENGINE_ALL);
  });
});

describe("delegation", () => {
  it("withholds exactly the bits the engine withholds", () => {
    expect(Permissions.NonDelegable).toBe(ENGINE_NON_DELEGABLE);
    expect(Permissions.Delegable).toBe(ENGINE_DELEGABLE);
    expect(Permissions.Delegable & Permissions.NonDelegable).toBe(0);
    expect(Permissions.Delegable | Permissions.NonDelegable).toBe(Permissions.All);
  });

  it("gives nothing to a delegation that names nothing", () => {
    expect(delegatedPermissions(Permissions.All, 0)).toBe(0);
  });

  it("never exceeds the delegator", () => {
    expect(delegatedPermissions(Permissions.StandardSpace, Permissions.All)).toBe(
      Permissions.StandardSpace,
    );
    expect(delegatedPermissions(0, Permissions.All)).toBe(0);
  });

  it("drops a non-delegable bit at every hop", () => {
    const hop1 = delegatedPermissions(Permissions.All, Permissions.All);
    expect(hop1 & Permissions.NonDelegable).toBe(0);
    expect(delegatedPermissions(hop1, Permissions.All) & Permissions.NonDelegable).toBe(0);
  });

  it("conveys the standard space set in full when it is named", () => {
    expect(Permissions.StandardSpace & ~Permissions.Delegable).toBe(0);
    expect(delegatedPermissions(Permissions.All, Permissions.StandardSpace)).toBe(
      Permissions.StandardSpace,
    );
  });
});
