/** The declared kinds of a memory's source, shared by native and HTTP clients. */
export const sourceKinds = [
  "conversation_turn",
  "document",
  "email",
  "note",
  "log",
  "tool_output",
  "instructions",
  "narrative",
  "form",
] as const;

/** What kind of content a memory is, as the writer declares it. */
export type SourceKindWire = (typeof sourceKinds)[number];

export const agentKinds = ["person", "agent", "service", "tool", "device"] as const;

/** What kind of agent produced a memory. */
export type AgentKindWire = (typeof agentKinds)[number];
