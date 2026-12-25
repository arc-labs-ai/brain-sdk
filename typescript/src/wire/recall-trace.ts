/** The recall lane a trace row names, shared by native and HTTP clients. */
export type RecallTraceLane =
  | "semantic"
  | "memory_lexical"
  | "statement_lexical"
  | "statement_vector"
  | "hype"
  | "statement_subject"
  | "reverse_index"
  | "typed_graph"
  | "occurrence_walk"
  | "coverage"
  | "hydration";
