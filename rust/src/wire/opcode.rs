//! Wire-protocol opcodes (u16, big-endian on the wire).
//!
//! High byte is the namespace (`0x00` substrate / connection / admin,
//! `0x01` typed-graph). Within a namespace the low byte's high bit
//! selects direction: `< 0x80` server-bound request, `>= 0x80`
//! client-bound response. The table is the full opcode set: the handshake
//! (HELLO/WELCOME/AUTH/AUTH_OK/BYE), keepalive (PING/PONG + server
//! heartbeat), the cognitive verbs (ENCODE/RECALL/PLAN/REASON/FORGET/LINK
//! and friends), server-push subscriptions, transactions, capability
//! introspection, ERROR, and the `0x01xx` typed-graph ops the conformance
//! corpus exercises (entity / statement / relation / schema CRUD, history,
//! and traversal).

// The types below mirror the server's wire structs one-for-one: same names,
// same field names, same order. Their documentation is the protocol itself —
// `conformance/protocol.json` carries every field's type and serde attributes,
// and the corpus pins the bytes. A doc comment on each of ~2000 fields would
// restate the field name and nothing more, and the ones that DO carry meaning
// beyond their name (written below) would be lost in the noise.
#![allow(missing_docs)]

/// Wire-protocol opcode.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Hash)]
#[repr(u16)]
pub enum Opcode {
    // Connection management.
    Hello = 0x0001,
    Welcome = 0x0081,
    Auth = 0x0002,
    AuthOk = 0x0082,
    Bye = 0x001F,

    // Keepalive. PING/PONG are client-initiated RTT probes; SERVER_PING is
    // the server's idle-timer heartbeat that the client MUST answer with
    // CLIENT_PONG or the server closes the connection.
    Ping = 0x0010,
    Pong = 0x0090,
    ClientPong = 0x0011,
    ServerPing = 0x0091,
    // Stream control. CANCEL_STREAM targets an in-flight stream by id; the
    // server answers CANCEL_STREAM_ACK on the SAME stream and stops emitting.
    CancelStream = 0x0050,
    CancelStreamAck = 0x00D0,

    // cognitive verbs.
    EncodeReq = 0x0020,
    EncodeResp = 0x00A0,
    RecallReq = 0x0021,
    RecallResp = 0x00A1,
    PlanReq = 0x0022,
    PlanResp = 0x00A2,
    ReasonReq = 0x0023,
    ReasonResp = 0x00A3,
    ForgetReq = 0x0024,
    ForgetResp = 0x00A4,
    LinkReq = 0x0025,
    LinkResp = 0x00A5,
    UnlinkReq = 0x0026,
    UnlinkResp = 0x00A6,
    MemoryListReq = 0x0027,
    MemoryListResp = 0x00A7,
    MemoryInspectReq = 0x0028,
    MemoryInspectResp = 0x00A8,
    MemoryFeedbackReq = 0x0029,
    MemoryFeedbackResp = 0x00A9,
    EncodeVectorDirectReq = 0x002A,
    EncodeVectorDirectResp = 0x00AA,

    MemoryGetReq = 0x002B,
    MemoryGetResp = 0x00AB,
    SessionGetReq = 0x002C,
    SessionGetResp = 0x00AC,
    MemorySimilarReq = 0x002D,
    MemorySimilarResp = 0x00AD,
    MemorySpeakersReq = 0x002E,
    MemorySpeakersResp = 0x00AE,

    // Subscriptions (server push).
    SubscribeReq = 0x0030,
    SubscribeEvent = 0x00B0,
    UnsubscribeReq = 0x0031,
    UnsubscribeResp = 0x00B1,

    // Memory lifecycle (0x0035–0x0039 / 0x00B5–0x00B9)
    MemoryHistoryReq = 0x0035,
    MemoryHistoryResp = 0x00B5,
    MemoryRelatedReq = 0x0036,
    MemoryRelatedResp = 0x00B6,
    MemorySupersedeReq = 0x0037,
    MemorySupersedeResp = 0x00B7,
    RestoreReq = 0x0038,
    RestoreResp = 0x00B8,
    ReextractReq = 0x0039,
    ReextractResp = 0x00B9,

    // Transactions.
    TxnBegin = 0x0040,
    TxnBeginResp = 0x00C0,
    TxnCommit = 0x0041,
    TxnCommitResp = 0x00C1,
    TxnAbort = 0x0042,
    TxnAbortResp = 0x00C2,

    // Space registry (per-tenant isolation unit).
    SpaceCreateReq = 0x0070,
    SpaceCreateResp = 0x00F0,
    SpaceListReq = 0x0071,
    SpaceListResp = 0x00F1,
    SpaceDeleteReq = 0x0072,
    SpaceDeleteResp = 0x00F2,

    // Session registry (conversation/run grouping within a space).
    SessionCreateReq = 0x0073,
    SessionCreateResp = 0x00F3,
    SessionListReq = 0x0074,
    SessionListResp = 0x00F4,
    SessionDeleteReq = 0x0075,
    SessionDeleteResp = 0x00F5,

    // Tenant LLM provider credentials. These sit with spaces and sessions
    // rather than in the typed-graph namespace: a key is registered on a
    // fresh deployment, before any schema has been declared.
    LlmCredentialPutReq = 0x0076,
    LlmCredentialPutResp = 0x00F6,
    LlmCredentialGetReq = 0x0077,
    LlmCredentialGetResp = 0x00F7,
    LlmCredentialDeleteReq = 0x0078,
    LlmCredentialDeleteResp = 0x00F8,
    LlmCredentialVerifyReq = 0x0079,
    LlmCredentialVerifyResp = 0x00F9,
    // Tenant embedding credentials — a separate key from the LLM one, billed
    // by every write and every semantic read rather than only by extraction.
    EmbedCredentialPutReq = 0x007A,
    EmbedCredentialPutResp = 0x00FA,
    EmbedCredentialGetReq = 0x007B,
    EmbedCredentialGetResp = 0x00FB,
    EmbedCredentialDeleteReq = 0x007C,
    EmbedCredentialDeleteResp = 0x00FC,

    // Error.
    SpaceStatusReq = 0x0060,
    SpaceStatusResp = 0x00E0,
    SpaceStateReq = 0x007D,
    SpaceStateResp = 0x00FD,
    ReceiptLookupReq = 0x007E,
    ReceiptLookupResp = 0x00FE,
    Error = 0x00FF,

    // Capability introspection.
    GetCapabilitiesReq = 0x0032,
    GetCapabilitiesResp = 0x00B2,

    // Typed-graph ops exercised by the corpus.
    SchemaUploadReq = 0x0120,
    SchemaUploadResp = 0x01A0,
    SchemaGetReq = 0x0121,
    SchemaGetResp = 0x01A1,
    SchemaListReq = 0x0122,
    SchemaListResp = 0x01A2,
    SchemaValidateReq = 0x0123,
    SchemaValidateResp = 0x01A3,
    // Surgical narrow of a single declared predicate / relation_type. The
    // per-type counterpart to the namespace-wide SCHEMA_REPLACE; see Brain
    // spec §03.05.
    SchemaDropReq = 0x0125,
    SchemaDropResp = 0x01A5,
    // Destructive namespace swap. Separate from SCHEMA_UPLOAD because it drops
    // every declared row in the namespace before the new document lands; see
    // Brain spec §03.05.
    SchemaReplaceReq = 0x0127,
    SchemaReplaceResp = 0x01A7,
    // Extractor introspection (read-only; extraction is always-on).
    ExtractorListReq = 0x0124,
    ExtractorListResp = 0x01A4,
    EntityCreateReq = 0x0130,
    EntityCreateResp = 0x01B0,
    EntityGetReq = 0x0131,
    EntityGetResp = 0x01B1,
    EntityResolveReq = 0x0136,
    EntityResolveResp = 0x01B6,
    EntityListReq = 0x0137,
    EntityListResp = 0x01B7,
    // Entity mutation: an entity accretes detail (update/rename), consolidates
    // duplicates (merge/unmerge), and retires (tombstone) over its lifetime.
    EntityUpdateReq = 0x0132,
    EntityUpdateResp = 0x01B2,
    EntityRenameReq = 0x0133,
    EntityRenameResp = 0x01B3,
    EntityMergeReq = 0x0134,
    EntityMergeResp = 0x01B4,
    EntityUnmergeReq = 0x0135,
    EntityUnmergeResp = 0x01B5,
    EntityTombstoneReq = 0x0138,
    EntityTombstoneResp = 0x01B8,
    EntityTypeListReq = 0x0139,
    EntityTypeListResp = 0x01B9,
    StatementCreateReq = 0x0140,
    StatementCreateResp = 0x01C0,
    StatementGetReq = 0x0141,
    StatementGetResp = 0x01C1,
    StatementListReq = 0x0146,
    StatementListResp = 0x01C6,
    // Statement lifecycle: a claim is revised (supersede), walked back
    // (retract), retired (tombstone), or inspected across versions (history).
    StatementSupersedeReq = 0x0142,
    StatementSupersedeResp = 0x01C2,
    StatementTombstoneReq = 0x0143,
    StatementTombstoneResp = 0x01C3,
    StatementRetractReq = 0x0144,
    StatementRetractResp = 0x01C4,
    StatementHistoryReq = 0x0145,
    StatementHistoryResp = 0x01C5,
    // Currency-moving operations: which claim in a contested cell stands
    // (resolve-conflict), that a claim's interval was never valid (void), and
    // what provenance tier a claim carries (retier). All three need RESOLVE
    // plus the highest trust tier present in the contest.
    StatementResolveConflictReq = 0x0147,
    StatementResolveConflictResp = 0x01C7,
    StatementVoidReq = 0x0148,
    StatementVoidResp = 0x01C8,
    StatementRetierReq = 0x0149,
    StatementRetierResp = 0x01C9,
    RelationCreateReq = 0x0150,
    RelationCreateResp = 0x01D0,
    RelationListFromReq = 0x0154,
    RelationListFromResp = 0x01D4,
    RelationListToReq = 0x0155,
    RelationListToResp = 0x01D5,
    // Relation lifecycle + traversal: fetch one (get), revise (supersede),
    // retire (tombstone), or walk the graph from an entity (traverse).
    RelationGetReq = 0x0151,
    RelationGetResp = 0x01D1,
    RelationSupersedeReq = 0x0152,
    RelationSupersedeResp = 0x01D2,
    RelationTombstoneReq = 0x0153,
    RelationTombstoneResp = 0x01D3,
    RelationTraverseReq = 0x0156,
    RelationTraverseResp = 0x01D6,
    // Query introspection debug surface: the plan (explain) and execution trace.
    QueryExplainReq = 0x0161,
    QueryExplainResp = 0x01E1,
    QueryTraceReq = 0x0162,
    QueryTraceResp = 0x01E2,
    GraphFetchReq = 0x0163,
    GraphFetchResp = 0x01E3,
    MaterializeProceduralReq = 0x0164,
    MaterializeProceduralResp = 0x01E4,
    // Operator review queues. These wire operations require `can_admin`.
    AdminListMergeProposalsReq = 0x0170,
    AdminListMergeProposalsResp = 0x01F0,
    AdminApproveMergeReq = 0x0171,
    AdminApproveMergeResp = 0x01F1,
    AdminRejectMergeReq = 0x0172,
    AdminRejectMergeResp = 0x01F2,
    AdminListPendingContradictionsReq = 0x0178,
    AdminListPendingContradictionsResp = 0x01F8,
}

impl Opcode {
    /// Numeric value as it appears in the frame header.
    #[inline]
    #[must_use]
    pub fn as_u16(self) -> u16 {
        self as u16
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn spec_pinned_values() {
        assert_eq!(Opcode::Hello.as_u16(), 0x0001);
        assert_eq!(Opcode::Welcome.as_u16(), 0x0081);
        assert_eq!(Opcode::Auth.as_u16(), 0x0002);
        assert_eq!(Opcode::AuthOk.as_u16(), 0x0082);
        assert_eq!(Opcode::Bye.as_u16(), 0x001F);
        assert_eq!(Opcode::Ping.as_u16(), 0x0010);
        assert_eq!(Opcode::Pong.as_u16(), 0x0090);
        assert_eq!(Opcode::ClientPong.as_u16(), 0x0011);
        assert_eq!(Opcode::ServerPing.as_u16(), 0x0091);
        assert_eq!(Opcode::EncodeReq.as_u16(), 0x0020);
        assert_eq!(Opcode::EncodeResp.as_u16(), 0x00A0);
        assert_eq!(Opcode::RecallReq.as_u16(), 0x0021);
        assert_eq!(Opcode::RecallResp.as_u16(), 0x00A1);
        assert_eq!(Opcode::PlanReq.as_u16(), 0x0022);
        assert_eq!(Opcode::PlanResp.as_u16(), 0x00A2);
        assert_eq!(Opcode::ReasonReq.as_u16(), 0x0023);
        assert_eq!(Opcode::ReasonResp.as_u16(), 0x00A3);
        assert_eq!(Opcode::ForgetReq.as_u16(), 0x0024);
        assert_eq!(Opcode::ForgetResp.as_u16(), 0x00A4);
        assert_eq!(Opcode::LinkReq.as_u16(), 0x0025);
        assert_eq!(Opcode::LinkResp.as_u16(), 0x00A5);
        assert_eq!(Opcode::UnlinkReq.as_u16(), 0x0026);
        assert_eq!(Opcode::UnlinkResp.as_u16(), 0x00A6);
        assert_eq!(Opcode::MemoryFeedbackReq.as_u16(), 0x0029);
        assert_eq!(Opcode::MemoryFeedbackResp.as_u16(), 0x00A9);
        assert_eq!(Opcode::MemorySpeakersReq.as_u16(), 0x002E);
        assert_eq!(Opcode::MemorySpeakersResp.as_u16(), 0x00AE);
        assert_eq!(Opcode::MemoryListReq.as_u16(), 0x0027);
        assert_eq!(Opcode::MemoryListResp.as_u16(), 0x00A7);
        assert_eq!(Opcode::EncodeVectorDirectReq.as_u16(), 0x002A);
        assert_eq!(Opcode::Error.as_u16(), 0x00FF);
        assert_eq!(Opcode::MaterializeProceduralReq.as_u16(), 0x0164);
        assert_eq!(Opcode::AdminListPendingContradictionsReq.as_u16(), 0x0178);
        assert_eq!(Opcode::AdminListPendingContradictionsResp.as_u16(), 0x01F8);

        // Space + session registry.
        assert_eq!(Opcode::SpaceCreateReq.as_u16(), 0x0070);
        assert_eq!(Opcode::SpaceCreateResp.as_u16(), 0x00F0);
        assert_eq!(Opcode::SpaceListReq.as_u16(), 0x0071);
        assert_eq!(Opcode::SpaceListResp.as_u16(), 0x00F1);
        assert_eq!(Opcode::SpaceDeleteReq.as_u16(), 0x0072);
        assert_eq!(Opcode::SpaceDeleteResp.as_u16(), 0x00F2);
        assert_eq!(Opcode::SessionCreateReq.as_u16(), 0x0073);
        assert_eq!(Opcode::SessionCreateResp.as_u16(), 0x00F3);
        assert_eq!(Opcode::SessionListReq.as_u16(), 0x0074);
        assert_eq!(Opcode::SessionListResp.as_u16(), 0x00F4);
        assert_eq!(Opcode::SessionDeleteReq.as_u16(), 0x0075);
        assert_eq!(Opcode::SessionDeleteResp.as_u16(), 0x00F5);

        // Tenant provider credentials.
        assert_eq!(Opcode::EmbedCredentialPutReq.as_u16(), 0x007A);
        assert_eq!(Opcode::EmbedCredentialPutResp.as_u16(), 0x00FA);
        assert_eq!(Opcode::EmbedCredentialGetReq.as_u16(), 0x007B);
        assert_eq!(Opcode::EmbedCredentialGetResp.as_u16(), 0x00FB);
        assert_eq!(Opcode::EmbedCredentialDeleteReq.as_u16(), 0x007C);
        assert_eq!(Opcode::EmbedCredentialDeleteResp.as_u16(), 0x00FC);

        // Subscriptions.
        assert_eq!(Opcode::SubscribeReq.as_u16(), 0x0030);
        assert_eq!(Opcode::SubscribeEvent.as_u16(), 0x00B0);
        assert_eq!(Opcode::UnsubscribeReq.as_u16(), 0x0031);
        assert_eq!(Opcode::UnsubscribeResp.as_u16(), 0x00B1);

        // Transactions.
        assert_eq!(Opcode::TxnBegin.as_u16(), 0x0040);
        assert_eq!(Opcode::TxnBeginResp.as_u16(), 0x00C0);
        assert_eq!(Opcode::TxnCommit.as_u16(), 0x0041);
        assert_eq!(Opcode::TxnCommitResp.as_u16(), 0x00C1);
        assert_eq!(Opcode::TxnAbort.as_u16(), 0x0042);
        assert_eq!(Opcode::TxnAbortResp.as_u16(), 0x00C2);

        // Read-side typed-graph + capability ops.
        assert_eq!(Opcode::GetCapabilitiesReq.as_u16(), 0x0032);
        assert_eq!(Opcode::GetCapabilitiesResp.as_u16(), 0x00B2);
        assert_eq!(Opcode::SchemaGetReq.as_u16(), 0x0121);
        assert_eq!(Opcode::SchemaGetResp.as_u16(), 0x01A1);
        assert_eq!(Opcode::SchemaListReq.as_u16(), 0x0122);
        assert_eq!(Opcode::SchemaListResp.as_u16(), 0x01A2);
        assert_eq!(Opcode::SchemaValidateReq.as_u16(), 0x0123);
        assert_eq!(Opcode::SchemaValidateResp.as_u16(), 0x01A3);
        assert_eq!(Opcode::ExtractorListReq.as_u16(), 0x0124);
        assert_eq!(Opcode::ExtractorListResp.as_u16(), 0x01A4);
        assert_eq!(Opcode::EntityGetReq.as_u16(), 0x0131);
        assert_eq!(Opcode::EntityGetResp.as_u16(), 0x01B1);
        assert_eq!(Opcode::EntityResolveReq.as_u16(), 0x0136);
        assert_eq!(Opcode::EntityResolveResp.as_u16(), 0x01B6);
        assert_eq!(Opcode::EntityListReq.as_u16(), 0x0137);
        assert_eq!(Opcode::EntityListResp.as_u16(), 0x01B7);
        assert_eq!(Opcode::StatementGetReq.as_u16(), 0x0141);
        assert_eq!(Opcode::StatementGetResp.as_u16(), 0x01C1);
        assert_eq!(Opcode::StatementListReq.as_u16(), 0x0146);
        assert_eq!(Opcode::StatementListResp.as_u16(), 0x01C6);
        assert_eq!(Opcode::StatementResolveConflictReq.as_u16(), 0x0147);
        assert_eq!(Opcode::StatementResolveConflictResp.as_u16(), 0x01C7);
        assert_eq!(Opcode::StatementVoidReq.as_u16(), 0x0148);
        assert_eq!(Opcode::StatementVoidResp.as_u16(), 0x01C8);
        assert_eq!(Opcode::StatementRetierReq.as_u16(), 0x0149);
        assert_eq!(Opcode::StatementRetierResp.as_u16(), 0x01C9);
        assert_eq!(Opcode::RelationListFromReq.as_u16(), 0x0154);
        assert_eq!(Opcode::RelationListFromResp.as_u16(), 0x01D4);
        assert_eq!(Opcode::RelationListToReq.as_u16(), 0x0155);
        assert_eq!(Opcode::RelationListToResp.as_u16(), 0x01D5);
    }
}
