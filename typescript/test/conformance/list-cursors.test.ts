/**
 * SESSION_LIST, SPACE_LIST, ENTITY_TYPE_LIST and EXTRACTOR_LIST page by
 * cursor. The hex pins are the bytes the Rust and Python SDKs encode for the
 * same values, so the three mirrors put identical bytes on the wire.
 */

import { describe, expect, it } from "vitest";

import {
  decodeEntityTypeList,
  decodeEntityTypeListResponse,
  decodeExtractorList,
  decodeExtractorListResponse,
  decodeSessionList,
  decodeSessionListResponse,
  decodeSpaceList,
  decodeSpaceListResponse,
  ENTITY_TYPE_LIST_MAX_LIMIT,
  EXTRACTOR_LIST_MAX_LIMIT,
  encodeEntityTypeList,
  encodeEntityTypeListResponse,
  encodeExtractorList,
  encodeExtractorListResponse,
  encodeSessionList,
  encodeSessionListResponse,
  encodeSpaceList,
  encodeSpaceListResponse,
  SESSION_LIST_MAX_LIMIT,
  SPACE_LIST_MAX_LIMIT,
  SPACE_LIST_MAX_SPACES,
} from "../../src/wire/types.js";

const SESSION_LIST_REQUEST_HEX = "a2656c696d6974183266637572736f72820102";
const SPACE_LIST_REQUEST_HEX = "a2656c696d69741903e866637572736f728118ff";
const SPACE_LIST_FILTERED_REQUEST_HEX =
  "a3656c696d69740266637572736f72806673706163657382627331627332";
const ENTITY_TYPE_LIST_REQUEST_HEX = "a2656c696d69740766637572736f7283186f18721867";
const EXTRACTOR_LIST_REQUEST_HEX = "a2656c696d69740166637572736f7280";
const SESSION_LIST_RESPONSE_HEX =
  "a36873706163655f696450222222222222222222222222222222226873657373696f6e7381a56a73657373696f6e5f69640775637265617465645f61745f756e69785f6e616e6f7301766c6173745f6163746976655f756e69785f6e616e6f7302657469746c6561746c6d656d6f72795f636f756e74036b6e6578745f637572736f72820102";
const SPACE_LIST_RESPONSE_HEX =
  "a36673706163657381a5657370616365617375637265617465645f61745f756e69785f6e616e6f7301766c6173745f6163746976655f756e69785f6e616e6f73026c6d656d6f72795f636f756e74036d73657373696f6e5f636f756e74046b6e6578745f637572736f72807463726f73735f73686172645f636f6d706c657465f5";
const ENTITY_TYPE_LIST_RESPONSE_HEX =
  "a2656974656d7381a46e656e746974795f747970655f6964016a747970655f716e616d656a6f72673a506572736f6e686465636c61726564f575637265617465645f61745f756e69785f6e616e6f73056b6e6578745f637572736f7281186f";
const EXTRACTOR_LIST_RESPONSE_HEX =
  "a2656974656d7381a66c657874726163746f725f696407696e616d657370616365636f7267646e616d656b6f72672e64656661756c74646b696e64026e736368656d615f76657273696f6e0175637265617465645f61745f756e69785f6e616e6f73056b6e6578745f637572736f7280";

const hex = (data: Uint8Array): string => Buffer.from(data).toString("hex");
const unhex = (text: string): Uint8Array => new Uint8Array(Buffer.from(text, "hex"));
const bytes = (...values: number[]): Uint8Array => new Uint8Array(values);

describe("list cursor requests", () => {
  it("encode the pinned bytes and decode them back", () => {
    const session = { limit: 50, cursor: bytes(1, 2), actAs: null };
    expect(hex(encodeSessionList(session))).toBe(SESSION_LIST_REQUEST_HEX);
    expect(decodeSessionList(unhex(SESSION_LIST_REQUEST_HEX))).toEqual(session);

    const space = { limit: 1000, cursor: bytes(255), spaces: [], actAs: null };
    expect(hex(encodeSpaceList(space))).toBe(SPACE_LIST_REQUEST_HEX);
    expect(hex(encodeSpaceList({ limit: 1000, cursor: bytes(255) }))).toBe(SPACE_LIST_REQUEST_HEX);
    expect(decodeSpaceList(unhex(SPACE_LIST_REQUEST_HEX))).toEqual(space);

    const entityTypes = { limit: 7, cursor: bytes(111, 114, 103), actAs: null };
    expect(hex(encodeEntityTypeList(entityTypes))).toBe(ENTITY_TYPE_LIST_REQUEST_HEX);
    expect(decodeEntityTypeList(unhex(ENTITY_TYPE_LIST_REQUEST_HEX))).toEqual(entityTypes);

    const extractors = { limit: 1, cursor: bytes(), actAs: null };
    expect(hex(encodeExtractorList(extractors))).toBe(EXTRACTOR_LIST_REQUEST_HEX);
    expect(decodeExtractorList(unhex(EXTRACTOR_LIST_REQUEST_HEX))).toEqual(extractors);
  });

  it("carry act_as after the cursor", () => {
    const actAs = { namespace: "tenant", space: "main" };
    const request = { limit: SESSION_LIST_MAX_LIMIT, cursor: bytes(9), actAs };
    const encoded = encodeSessionList(request);
    expect(hex(encoded).startsWith("a3656c696d69741903e866637572736f728109666163745f6173")).toBe(
      true,
    );
    const decoded = decodeSessionList(encoded);
    expect(decoded.cursor).toEqual(bytes(9));
    expect(decoded.actAs?.namespace).toBe("tenant");
    expect(decoded.actAs?.space).toBe("main");
  });

  it("carry a space filter between the cursor and act_as", () => {
    const filtered = { limit: 2, cursor: bytes(), spaces: ["s1", "s2"], actAs: null };
    expect(hex(encodeSpaceList(filtered))).toBe(SPACE_LIST_FILTERED_REQUEST_HEX);
    expect(decodeSpaceList(unhex(SPACE_LIST_FILTERED_REQUEST_HEX))).toEqual(filtered);

    const actAs = { namespace: "tenant", space: "main" };
    const encoded = encodeSpaceList({ ...filtered, actAs });
    // a4 map; limit, cursor, spaces, then act_as.
    expect(
      hex(encoded).startsWith(
        "a4656c696d69740266637572736f72806673706163657382627331627332666163745f6173",
      ),
    ).toBe(true);
    const decoded = decodeSpaceList(encoded);
    expect(decoded.spaces).toEqual(["s1", "s2"]);
    expect(decoded.actAs).toEqual(actAs);
  });

  it("name at most SPACE_LIST_MAX_SPACES spaces", () => {
    expect(SPACE_LIST_MAX_SPACES).toBe(200);
  });

  it("share one page ceiling", () => {
    expect([
      SESSION_LIST_MAX_LIMIT,
      SPACE_LIST_MAX_LIMIT,
      ENTITY_TYPE_LIST_MAX_LIMIT,
      EXTRACTOR_LIST_MAX_LIMIT,
    ]).toEqual([1000, 1000, 1000, 1000]);
  });
});

describe("list cursor responses", () => {
  it("encode the pinned bytes and decode them back", () => {
    const sessions = {
      spaceId: new Uint8Array(16).fill(0x22),
      sessions: [
        {
          sessionId: 7n,
          createdAtUnixNanos: 1n,
          lastActiveUnixNanos: 2n,
          title: "t",
          memoryCount: 3,
        },
      ],
      nextCursor: bytes(1, 2),
    };
    expect(hex(encodeSessionListResponse(sessions))).toBe(SESSION_LIST_RESPONSE_HEX);
    const decodedSessions = decodeSessionListResponse(unhex(SESSION_LIST_RESPONSE_HEX));
    expect(decodedSessions.nextCursor).toEqual(bytes(1, 2));
    expect(decodedSessions.sessions).toHaveLength(1);
    expect(decodedSessions.sessions[0]?.title).toBe("t");

    const spaces = {
      spaces: [
        {
          space: "s",
          createdAtUnixNanos: 1n,
          lastActiveUnixNanos: 2n,
          memoryCount: 3n,
          sessionCount: 4,
        },
      ],
      nextCursor: bytes(),
      crossShardComplete: true,
    };
    expect(hex(encodeSpaceListResponse(spaces))).toBe(SPACE_LIST_RESPONSE_HEX);
    const decodedSpaces = decodeSpaceListResponse(unhex(SPACE_LIST_RESPONSE_HEX));
    expect(decodedSpaces.nextCursor).toEqual(bytes());
    expect(decodedSpaces.crossShardComplete).toBe(true);
    expect(decodedSpaces.spaces[0]?.space).toBe("s");

    const entityTypes = {
      items: [{ entityTypeId: 1, typeQname: "org:Person", declared: true, createdAtUnixNanos: 5n }],
      nextCursor: bytes(111),
    };
    expect(hex(encodeEntityTypeListResponse(entityTypes))).toBe(ENTITY_TYPE_LIST_RESPONSE_HEX);
    expect(decodeEntityTypeListResponse(unhex(ENTITY_TYPE_LIST_RESPONSE_HEX))).toEqual(entityTypes);

    const extractors = {
      items: [
        {
          extractorId: 7,
          namespace: "org",
          name: "org.default",
          kind: 2,
          schemaVersion: 1,
          createdAtUnixNanos: 5n,
        },
      ],
      nextCursor: bytes(),
    };
    expect(hex(encodeExtractorListResponse(extractors))).toBe(EXTRACTOR_LIST_RESPONSE_HEX);
    expect(decodeExtractorListResponse(unhex(EXTRACTOR_LIST_RESPONSE_HEX))).toEqual(extractors);
  });

  it("decode a last page and a continuing page alike", () => {
    const page = (nextCursor: Uint8Array) =>
      decodeExtractorListResponse(encodeExtractorListResponse({ items: [], nextCursor }));
    expect(page(bytes()).nextCursor).toEqual(bytes());
    expect(page(bytes(0, 255)).nextCursor).toEqual(bytes(0, 255));
  });

  it("refuse a page without next_cursor", () => {
    const withoutCursor = unhex("a1656974656d7380");
    expect(() => decodeEntityTypeListResponse(withoutCursor)).toThrow();
    expect(() => decodeExtractorListResponse(withoutCursor)).toThrow();
  });
});
