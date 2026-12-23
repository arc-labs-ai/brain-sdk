"""Wire-protocol opcodes (u16, big-endian on the wire).

High byte is the namespace (0x00 substrate / connection / admin, 0x01
typed-graph). Within a namespace the low byte's high bit selects
direction: < 0x80 server-bound request, >= 0x80 client-bound response.
Covers the handshake, keepalive, the cognitive verbs, subscriptions,
transactions, capability introspection, ERROR, and the full typed-graph
op surface (schema, entity, statement, relation, and query families).
"""

from __future__ import annotations

from enum import IntEnum


class Opcode(IntEnum):
    """Every wire opcode, with the value the protocol assigns it.

    Request opcodes are low; the matching response is the request with the
    high bit of the second nibble set (ENCODE_REQ ``0x0020`` ->
    ENCODE_RESP ``0x00A0``). `conformance/protocol.json` is the source of
    truth, and `tests/test_corpus_coverage.py` fails if a value here drifts
    from it.
    """

    # Connection management.
    HELLO = 0x0001
    WELCOME = 0x0081
    AUTH = 0x0002
    AUTH_OK = 0x0082
    BYE = 0x001F

    # Keepalive. SERVER_PING is the server's idle-timer heartbeat; the client
    # MUST answer it with CLIENT_PONG or the server closes the connection.
    PING = 0x0010
    PONG = 0x0090
    CLIENT_PONG = 0x0011
    SERVER_PING = 0x0091

    # Stream control. CANCEL_STREAM names an in-flight stream in its body and
    # travels on its own stream id; the server answers CANCEL_STREAM_ACK.
    CANCEL_STREAM = 0x0050
    CANCEL_STREAM_ACK = 0x00D0

    # cognitive verbs.
    ENCODE_REQ = 0x0020
    ENCODE_RESP = 0x00A0
    RECALL_REQ = 0x0021
    RECALL_RESP = 0x00A1
    PLAN_REQ = 0x0022
    PLAN_RESP = 0x00A2
    REASON_REQ = 0x0023
    REASON_RESP = 0x00A3
    FORGET_REQ = 0x0024
    FORGET_RESP = 0x00A4
    LINK_REQ = 0x0025
    LINK_RESP = 0x00A5
    UNLINK_REQ = 0x0026
    UNLINK_RESP = 0x00A6
    MEMORY_LIST_REQ = 0x0027
    MEMORY_LIST_RESP = 0x00A7
    MEMORY_INSPECT_REQ = 0x0028
    MEMORY_INSPECT_RESP = 0x00A8
    MEMORY_FEEDBACK_REQ = 0x0029
    MEMORY_FEEDBACK_RESP = 0x00A9
    ENCODE_VECTOR_DIRECT_REQ = 0x002A
    ENCODE_VECTOR_DIRECT_RESP = 0x00AA
    MEMORY_GET_REQ = 0x002B
    MEMORY_GET_RESP = 0x00AB
    SESSION_GET_REQ = 0x002C
    SESSION_GET_RESP = 0x00AC
    MEMORY_SIMILAR_REQ = 0x002D
    MEMORY_SIMILAR_RESP = 0x00AD
    MEMORY_SPEAKERS_REQ = 0x002E
    MEMORY_SPEAKERS_RESP = 0x00AE

    # Subscriptions (server push).
    SUBSCRIBE_REQ = 0x0030
    SUBSCRIBE_EVENT = 0x00B0
    UNSUBSCRIBE_REQ = 0x0031
    UNSUBSCRIBE_RESP = 0x00B1

    # Capability introspection.
    GET_CAPABILITIES_REQ = 0x0032
    GET_CAPABILITIES_RESP = 0x00B2

    # Memory lifecycle.
    MEMORY_HISTORY_REQ = 0x0035
    MEMORY_HISTORY_RESP = 0x00B5
    MEMORY_RELATED_REQ = 0x0036
    MEMORY_RELATED_RESP = 0x00B6
    MEMORY_SUPERSEDE_REQ = 0x0037
    MEMORY_SUPERSEDE_RESP = 0x00B7
    RESTORE_REQ = 0x0038
    RESTORE_RESP = 0x00B8
    REEXTRACT_REQ = 0x0039
    REEXTRACT_RESP = 0x00B9

    # Space registry (per-request isolation unit within a namespace).
    SPACE_CREATE_REQ = 0x0070
    SPACE_CREATE_RESP = 0x00F0
    SPACE_LIST_REQ = 0x0071
    SPACE_LIST_RESP = 0x00F1
    SPACE_DELETE_REQ = 0x0072
    SPACE_DELETE_RESP = 0x00F2

    # Session registry (conversation/run grouping within a space).
    SESSION_CREATE_REQ = 0x0073
    SESSION_CREATE_RESP = 0x00F3
    SESSION_LIST_REQ = 0x0074
    SESSION_LIST_RESP = 0x00F4
    SESSION_DELETE_REQ = 0x0075
    SESSION_DELETE_RESP = 0x00F5

    # Tenant LLM provider credentials. These sit with spaces and sessions
    # rather than in the typed-graph namespace: a key is registered on a fresh
    # deployment, before any schema has been declared.
    LLM_CREDENTIAL_PUT_REQ = 0x0076
    LLM_CREDENTIAL_PUT_RESP = 0x00F6
    LLM_CREDENTIAL_GET_REQ = 0x0077
    LLM_CREDENTIAL_GET_RESP = 0x00F7
    LLM_CREDENTIAL_DELETE_REQ = 0x0078
    LLM_CREDENTIAL_DELETE_RESP = 0x00F8
    LLM_CREDENTIAL_VERIFY_REQ = 0x0079
    LLM_CREDENTIAL_VERIFY_RESP = 0x00F9

    # Tenant embedding provider credentials. Separate from the LLM family
    # above because an embedding key is constrained by the shard it runs on:
    # a shard's HNSW indexes hold vectors from exactly one model, so the
    # tenant brings a key and the operator's registry fixes the model.
    EMBED_CREDENTIAL_PUT_REQ = 0x007A
    EMBED_CREDENTIAL_PUT_RESP = 0x00FA
    EMBED_CREDENTIAL_GET_REQ = 0x007B
    EMBED_CREDENTIAL_GET_RESP = 0x00FB
    EMBED_CREDENTIAL_DELETE_REQ = 0x007C
    EMBED_CREDENTIAL_DELETE_RESP = 0x00FC

    # Transactions.
    TXN_BEGIN = 0x0040
    TXN_BEGIN_RESP = 0x00C0
    TXN_COMMIT = 0x0041
    TXN_COMMIT_RESP = 0x00C1
    TXN_ABORT = 0x0042
    TXN_ABORT_RESP = 0x00C2

    # Error.
    SPACE_STATUS_REQ = 0x0060
    SPACE_STATUS_RESP = 0x00E0
    SPACE_STATE_REQ = 0x007D
    SPACE_STATE_RESP = 0x00FD
    RECEIPT_LOOKUP_REQ = 0x007E
    RECEIPT_LOOKUP_RESP = 0x00FE

    ERROR = 0x00FF

    # Typed-graph ops exercised by the corpus.
    SCHEMA_UPLOAD_REQ = 0x0120
    SCHEMA_UPLOAD_RESP = 0x01A0
    SCHEMA_GET_REQ = 0x0121
    SCHEMA_GET_RESP = 0x01A1
    SCHEMA_LIST_REQ = 0x0122
    SCHEMA_LIST_RESP = 0x01A2
    SCHEMA_VALIDATE_REQ = 0x0123
    SCHEMA_VALIDATE_RESP = 0x01A3
    # Surgical narrow of a single declared predicate / relation_type — the
    # per-type counterpart to the namespace-wide SCHEMA_REPLACE. Brain §03.05.
    SCHEMA_DROP_REQ = 0x0125
    SCHEMA_DROP_RESP = 0x01A5
    # Destructive namespace swap — drops every declared row before the new
    # document lands. Distinct from SCHEMA_UPLOAD, which merges. Brain §03.05.
    SCHEMA_REPLACE_REQ = 0x0127
    SCHEMA_REPLACE_RESP = 0x01A7
    # Extractor introspection. Read-only: extraction is always-on, so the
    # only extractor wire op lists the registered (always-on) extractors.
    EXTRACTOR_LIST_REQ = 0x0124
    EXTRACTOR_LIST_RESP = 0x01A4
    ENTITY_CREATE_REQ = 0x0130
    ENTITY_CREATE_RESP = 0x01B0
    ENTITY_GET_REQ = 0x0131
    ENTITY_GET_RESP = 0x01B1
    ENTITY_RESOLVE_REQ = 0x0136
    ENTITY_RESOLVE_RESP = 0x01B6
    ENTITY_LIST_REQ = 0x0137
    ENTITY_LIST_RESP = 0x01B7
    ENTITY_UPDATE_REQ = 0x0132
    ENTITY_UPDATE_RESP = 0x01B2
    ENTITY_RENAME_REQ = 0x0133
    ENTITY_RENAME_RESP = 0x01B3
    ENTITY_MERGE_REQ = 0x0134
    ENTITY_MERGE_RESP = 0x01B4
    ENTITY_UNMERGE_REQ = 0x0135
    ENTITY_UNMERGE_RESP = 0x01B5
    ENTITY_TOMBSTONE_REQ = 0x0138
    ENTITY_TOMBSTONE_RESP = 0x01B8
    ENTITY_TYPE_LIST_REQ = 0x0139
    ENTITY_TYPE_LIST_RESP = 0x01B9
    STATEMENT_CREATE_REQ = 0x0140
    STATEMENT_CREATE_RESP = 0x01C0
    STATEMENT_GET_REQ = 0x0141
    STATEMENT_GET_RESP = 0x01C1
    STATEMENT_LIST_REQ = 0x0146
    STATEMENT_LIST_RESP = 0x01C6
    STATEMENT_SUPERSEDE_REQ = 0x0142
    STATEMENT_SUPERSEDE_RESP = 0x01C2
    STATEMENT_TOMBSTONE_REQ = 0x0143
    STATEMENT_TOMBSTONE_RESP = 0x01C3
    STATEMENT_RETRACT_REQ = 0x0144
    STATEMENT_RETRACT_RESP = 0x01C4
    STATEMENT_HISTORY_REQ = 0x0145
    STATEMENT_HISTORY_RESP = 0x01C5
    # The currency-moving operations. Each one changes which claim a cell
    # reads as current, so all three ride RESOLVE rather than ENCODE, and
    # each is additionally gated on the highest trust tier in the contest.
    STATEMENT_RESOLVE_CONFLICT_REQ = 0x0147
    STATEMENT_RESOLVE_CONFLICT_RESP = 0x01C7
    STATEMENT_VOID_REQ = 0x0148
    STATEMENT_VOID_RESP = 0x01C8
    STATEMENT_RETIER_REQ = 0x0149
    STATEMENT_RETIER_RESP = 0x01C9
    RELATION_CREATE_REQ = 0x0150
    RELATION_CREATE_RESP = 0x01D0
    RELATION_LIST_FROM_REQ = 0x0154
    RELATION_LIST_FROM_RESP = 0x01D4
    RELATION_LIST_TO_REQ = 0x0155
    RELATION_LIST_TO_RESP = 0x01D5
    # Relation lifecycle + traversal: fetch one (get), revise (supersede),
    # retire (tombstone), or walk the graph from an entity (traverse).
    RELATION_GET_REQ = 0x0151
    RELATION_GET_RESP = 0x01D1
    RELATION_SUPERSEDE_REQ = 0x0152
    RELATION_SUPERSEDE_RESP = 0x01D2
    RELATION_TOMBSTONE_REQ = 0x0153
    RELATION_TOMBSTONE_RESP = 0x01D3
    RELATION_TRAVERSE_REQ = 0x0156
    RELATION_TRAVERSE_RESP = 0x01D6
    # Query introspection: the plan (explain) and execution trace, a debug
    # surface. RECALL is the sole primary read verb.
    QUERY_EXPLAIN_REQ = 0x0161
    QUERY_EXPLAIN_RESP = 0x01E1
    QUERY_TRACE_REQ = 0x0162
    QUERY_TRACE_RESP = 0x01E2
    # Full-agent typed-graph export (paginated, streamed like MEMORY_LIST).
    GRAPH_FETCH_REQ = 0x0163
    GRAPH_FETCH_RESP = 0x01E3
    MATERIALIZE_PROCEDURAL_REQ = 0x0164
    MATERIALIZE_PROCEDURAL_RESP = 0x01E4
    # Operator review queues. Requires can_admin on the connection principal.
    ADMIN_LIST_MERGE_PROPOSALS_REQ = 0x0170
    ADMIN_LIST_MERGE_PROPOSALS_RESP = 0x01F0
    ADMIN_APPROVE_MERGE_REQ = 0x0171
    ADMIN_APPROVE_MERGE_RESP = 0x01F1
    ADMIN_REJECT_MERGE_REQ = 0x0172
    ADMIN_REJECT_MERGE_RESP = 0x01F2
    ADMIN_LIST_PENDING_CONTRADICTIONS_REQ = 0x0178
    ADMIN_LIST_PENDING_CONTRADICTIONS_RESP = 0x01F8
