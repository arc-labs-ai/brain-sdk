/**
 * The recall trace vocabulary, shared by native and HTTP clients.
 *
 * Types only: the wire tier decodes these from CBOR in `types.ts`, the HTTP
 * tier from JSON in `../http/types.ts`. Nothing here may import, so both tiers
 * can reach it without pulling in the other.
 */

/** The recall lane a trace row names. */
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

export type RecallTraceClauseOccurrence = "required" | "optional" | "excluded";

export type RecallTraceClauseKind =
  | { kind: "term" }
  | { kind: "phrase"; slop: number }
  | { kind: "filter" };

export type RecallTraceWork =
  | "candidates"
  | "posting_visits"
  | "evidence_lookups"
  | "decoded_citations"
  | "edge_visits"
  | "windows"
  | "tokens";

export type RecallTraceStatementBucket =
  | "facts"
  | "occurrence_and_relationship_documents"
  | "generated_questions";

export type RecallTraceLexicalFallback =
  | "no_reader"
  | "search_failed"
  | "query_rejected"
  | "search_timed_out"
  | "unproven_frontier"
  | "records_frontier_unavailable"
  | "wrong_generation"
  | "ahead_of_records"
  | "regressed"
  | "malformed_hits"
  | "inconsistent_covered_hit"
  | "shortlist_limit"
  | "missing_covered_match";

export type RecallTraceStop =
  | "work_limit"
  | "candidate_limit"
  | "evidence_limit"
  | "window_limit"
  | "token_limit"
  | "deadline"
  | "cancelled";

export type TraceDocumentKind = "occurrence" | "relationship" | "generated_question";

export type RecallTraceRefusal =
  | "unresolved_slot"
  | "subject_mismatch"
  | "relation_mismatch"
  | "missing_evidence"
  | "not_visible"
  | "not_live"
  | "outside_time"
  | "duplicate"
  | "work_limit"
  | "deadline";

export type RecallTraceAdmission =
  | { status: "admitted" }
  | { status: "refused"; reason: RecallTraceRefusal };

export type RecallTraceCoverageDecision =
  | "adds_evidence"
  | "fills_remaining_slot"
  | "repeated_window"
  | "no_new_evidence"
  | "outside_limit"
  | "unrenderable";

export type RecallTraceHydrationOutcome =
  | "returned"
  | "trimmed_for_budget"
  | "duplicate"
  | "not_visible"
  | "not_live"
  | "missing"
  | "deadline";

export type TracePostingField =
  | "body"
  | "keyword"
  | "memory_kind"
  | "speaker"
  | "session"
  | "record_time"
  | "event_time"
  | "entity"
  | "subject"
  | "predicate"
  | "object"
  | "role"
  | "question";

export type TraceReadBackend = "records" | "native_postings" | "tantivy";

export interface TraceSpan {
  start: number;
  end: number;
}

export interface RecallTraceClause {
  lane: RecallTraceLane;
  field: TracePostingField;
  occurrence: RecallTraceClauseOccurrence;
  kind: RecallTraceClauseKind;
  label?: string | null;
}

export interface RecallTraceLaneBudget {
  lane: RecallTraceLane;
  statementBucket?: RecallTraceStatementBucket | null;
  backend?: TraceReadBackend | null;
  lexicalFallback?: RecallTraceLexicalFallback | null;
  work: RecallTraceWork;
  ceiling: bigint;
  consumed: bigint;
  firstStop?: RecallTraceStop | null;
}
