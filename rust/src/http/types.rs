//! The Brain HTTP contract — request/response types for [`super::BrainHttpClient`].
//!
//! Field names are the JSON wire names (snake_case, Rust's default), identical
//! across the Rust, Python, and TypeScript SDKs. Optional request fields skip
//! when `None`.

// The types below mirror the server's wire structs one-for-one: same names,
// same field names, same order. Their documentation is the protocol itself —
// `conformance/protocol.json` carries every field's type and serde attributes,
// and the corpus pins the bytes. A doc comment on each of ~2000 fields would
// restate the field name and nothing more, and the ones that DO carry meaning
// beyond their name (written below) would be lost in the noise.
#![allow(missing_docs)]

use serde::{Deserialize as _, Serialize};

use std::collections::BTreeMap;

#[macro_use]
mod object_shape;

// `Deserialize` is not in scope here by name: a plain derive does not compile.
// Every type this module decodes is declared through `http_object!` or
// `validated_by!` (see `object_shape`), which apply the object rule.

pub use crate::wire::types::{
    AdmissionDiagnostic, AdmissionDiagnosticKind, AdmissionReason, AdmitFailure, AgentKindWire,
    AnchorOffsetView, AnchorRelation, AssertionKind, AssertionPredicateView, AssertionProperty,
    AssertionTimeAxis, AssertionTimeExplanation, AttributionBasis, CheckedStopWire, Citation,
    CivilDateTime, ComposeDisposition, ComposeFailure, ComposeReason, ComposeReceiptRowView,
    ComposeReceiptView, ComposeRefusal, DeclaredAgentView, DesignationFailure, DetectFailure,
    DetectReceiptView, DetectedSpanView, DowngradeReason, FactFieldPath, GenericRelationSlot,
    IdentityRuleView, LinkFailure, LinkKind, Modality, OpenedRoleView, PlacementFailure, Polarity,
    PredicateResolution, PropertyValues, QuantityBoundView, QuantitySpans, QuantityUnit,
    QuestionView, RecallTimeWindowWire, RecallTraceLane, ReceiptRows, Recurrence, ReferenceBasis,
    ReferenceLabelView, ReferenceResolutionView, ReferentKey, RefusalDetail, RefusalWords,
    RelationRole, RoleReferenceView, SchemaGenerationId, SchemaRederivationState,
    SlotDowngradeView, SourceKindWire, Span, StructuralSlot, Zone, ZoneOffset,
};
use crate::wire::types::{MAX_OCCURRENCE_QUOTE_BYTES, MAX_PARTICIPANTS};

fn deserialize_bounded_rows<'de, D, T, const LIMIT: usize>(decoder: D) -> Result<Vec<T>, D::Error>
where
    D: serde::Deserializer<'de>,
    T: serde::Deserialize<'de>,
{
    use serde::de::{self, IgnoredAny, SeqAccess, Visitor};
    use std::{fmt, marker::PhantomData};

    struct Rows<T, const LIMIT: usize>(PhantomData<T>);

    impl<'de, T: serde::Deserialize<'de>, const LIMIT: usize> Visitor<'de> for Rows<T, LIMIT> {
        type Value = Vec<T>;

        fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
            write!(formatter, "a list of at most {LIMIT} rows")
        }

        fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Self::Value, A::Error> {
            let mut rows = Vec::new();
            while rows.len() < LIMIT {
                let Some(row) = seq.next_element()? else {
                    return Ok(rows);
                };
                rows.push(row);
            }
            if seq.next_element::<IgnoredAny>()?.is_some() {
                return Err(de::Error::invalid_length(LIMIT + 1, &self));
            }
            Ok(rows)
        }
    }

    decoder.deserialize_seq(Rows::<T, LIMIT>(PhantomData))
}

/// `skip_serializing_if` hands serde a reference whatever the field type, so
/// the `&bool` is required by the signature serde expects, not a choice.
#[allow(clippy::trivially_copy_pass_by_ref)]
fn is_false(b: &bool) -> bool {
    !*b
}

/// `0` is the edge's "unset" for these, so an unset field is omitted rather
/// than sent as a zero the server then has to interpret.
#[allow(clippy::trivially_copy_pass_by_ref)]
fn is_zero_u64(n: &u64) -> bool {
    *n == 0
}

#[allow(clippy::trivially_copy_pass_by_ref)]
fn is_zero_u32(n: &u32) -> bool {
    *n == 0
}

// --- enumerated values -----------------------------------------------------
//
// Every enumeration on the HTTP contract is a lowercase snake_case name. A
// response may carry a name this build was not made with — Brain gains kinds,
// stages and states over time, and the edge itself sends `unknown` for a value
// it does not recognise — so every enum a response carries ends in `Unknown`,
// which any unrecognised name decodes to rather than failing the response.
// Enums only a request carries have no `Unknown`: the edge accepts exactly the
// names listed.

http_object! {
    /// A memory's kind.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryKind {
        Episodic,
        Semantic,
        Consolidated,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Whether a listed memory is live or tombstoned.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryState {
        Active,
        Tombstoned,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// A background stage a write queued.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum StageKind {
        AutoEdge,
        TemporalEdge,
        Extractor,
        /// The memory's embedding. Meaning (vector) reads and similarity edges see
        /// the memory once it completes.
        Embedding,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// How long an encode waits before answering.
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum WaitMode {
        /// Answer once the write is durable; derivation continues in the
        /// background.
        #[default]
        Ack,
        /// Answer once derivation finished, with its trace.
        Derived,
    }
}

impl WaitMode {
    /// Whether this is the default, which the request omits.
    #[must_use]
    #[allow(clippy::trivially_copy_pass_by_ref)]
    pub fn is_ack(&self) -> bool {
        matches!(self, Self::Ack)
    }
}

http_object! {
    /// The answer shape a recall asks for.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum Want {
        Singular,
        Set,
        Scalar,
        Passages,
    }
}

http_object! {
    /// The order key of a memory listing.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryListSort {
        Created,
    }
}

http_object! {
    /// The direction of a memory listing's creation order.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryListDir {
        Asc,
        Desc,
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryListState {
        Current,
        Superseded,
        Forgotten,
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryListPipeline {
        Settled,
        Processing,
        Failed,
    }
}

http_object! {
    /// The audit reason a caller gives for retiring a statement or relation.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum RetireReason {
        SourceMemoryForgotten,
        /// What the edge records when the request names no reason.
        UserRequest,
        SchemaInvalidation,
        ExtractorRetraction,
    }
}

http_object! {
    /// A claim's stored state.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum ClaimState {
        Current,
        Superseded,
        Contested,
        Stale,
        Unsupported,
        Retracted,
        Voided,
        Unspecified,
    }
}

http_object! {
    /// The trust tier a claim was written at.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum TrustTier {
        Reported,
        Observed,
        Asserted,
        Curated,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Why a declared cell answered `empty`.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum EmptyReason {
        NoCell,
        NoCurrentClaim,
        NotInForce,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// The part of the read pipeline a recall answered without.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallDegraded {
        /// The cue has no eligible cached query vector. Recall uses local term,
        /// entity and structured matches without the semantic lane.
        SemanticUnavailable,
        /// The walk of the query's chain of relations stopped at the deadline
        /// before its last relation: `paths` includes partial ones stopped at
        /// [`RecallPathStop::Deadline`]. A recall that also lost semantic
        /// information reports that value instead.
        GraphWalk,
        /// The semantic lane stopped at the end of its share of the deadline
        /// after scoring part of the space, so a memory it did not reach can be
        /// missing from the answer; every returned memory's rank and score are
        /// exact. Reported over `SemanticApproximate` and `GraphWalk`.
        SemanticPartial,
        /// The semantic lane's candidates came from the space's approximate
        /// index, so a memory the index did not offer can be missing from the
        /// answer; every returned memory was re-read and re-scored exactly.
        /// Reported over `GraphWalk`.
        SemanticApproximate,
        /// Binding the query's subject slots against the space's inventory
        /// stopped at its share of the deadline or its work allowance before
        /// every slot was bound, so a memory reached only through an unbound
        /// slot can be missing from the answer; every returned memory's rank and
        /// score are exact. Reported over `SemanticApproximate` and `GraphWalk`.
        SlotsPartial,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Whether a `passages` answer found anything that answers the query.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum Relevance {
        /// Not judged: a cell, event or scalar answer, or a space that measured
        /// no relevance populations. The memories are returned as ranked.
        Unjudged,
        /// At least one returned memory's `confidence` reaches 0.5.
        Matched,
        /// Nothing in the space answers the query; `memories` is empty.
        NoMatch,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Whether the entities a recall query names hold the facts that answer it,
    /// judged by entity id against the subjects of the matching facts, with the
    /// claims and memories the judgement rests on.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallPremise {
        pub state: PremiseState,
        /// The entity ids the query names, as the recall resolved them.
        pub asked: Vec<String>,
        /// For `supported`, the named entities that hold a matching fact; for
        /// `contradicted` by another subject, the other subjects that hold the
        /// fact the query asks about; for `contested`, the entities whose facts
        /// disagree; empty otherwise.
        pub found: Vec<String>,
        /// What contradicts the premise; present exactly when `state` is
        /// `contradicted`.
        #[serde(default)]
        pub contradiction: Option<PremiseContradiction>,
        /// Why the premise could not be judged; present exactly when `state` is
        /// `unknown`.
        #[serde(default)]
        pub unknown: Option<PremiseUnknownReason>,
        /// The claims the judgement rests on, each with how its subject was
        /// decided. Empty for `no_evidence` and `unknown`.
        pub claims: Vec<RecallPremiseClaim>,
        /// Each memory the judgement read, strongest first.
        pub memories: Vec<RecallPremiseMemory>,
    }
}

http_object! {
    /// The outcome of a recall's premise check.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum PremiseState {
        /// A matching fact has a named entity as its subject, bound by a declared
        /// or model-derived resolution.
        Supported,
        /// Corroborated evidence conflicts with the premise; `contradiction` says
        /// how.
        Contradicted,
        /// The memories read are settled and no fact matched the query. An
        /// intent or an arrangement never supports a premise: a premise held only
        /// as an intent has no evidence.
        NoEvidence,
        /// The answering memories hold facts that affirm the premise and facts
        /// that deny it, and nothing orders them in time. Every hit holding one of
        /// them carries the contested hit flag (`0x10`).
        Contested,
        /// The premise could not be judged: nothing bound supports or contradicts
        /// it and the memories read cannot show that nothing matches; `unknown`
        /// says why. Unknown is neither "no" nor "no evidence". A state this SDK
        /// does not know also reads as unknown, with no reason.
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// What contradicts a premise.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum PremiseContradiction {
        /// Another subject, and no named one, holds the fact the query asks
        /// about; `found` names it.
        OtherSubject,
        /// The named subject holds the asked relation with another value, and
        /// the relation holds one value at a time.
        Value,
        /// The named subjects' own claims deny the premise.
        Denied,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Why a premise could not be judged.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum PremiseUnknownReason {
        /// A memory read states a matching fact whose subject no reference
        /// resolved.
        Unresolved,
        /// A memory read ranking above every settled one has not finished
        /// extraction.
        ExtractionPending,
        /// A memory read ranking above every settled one failed extraction.
        ExtractionFailed,
        /// A memory read ranking above every settled one could not be read.
        ReadFault,
        /// No named subject holds a matching fact and other subjects do, under
        /// no relation that excludes the named one; `found` names them and
        /// `claims` lists their claims.
        OtherHolder,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// One claim a premise judgement rests on.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallPremiseClaim {
        /// The statement id.
        pub statement: String,
        /// Decimal id of the memory evidencing the claim.
        pub memory: String,
        /// The entity id the claim binds as its subject.
        pub subject: String,
        pub basis: PremiseBasis,
    }
}

http_object! {
    /// How a premise claim's subject was decided, as the memory's assertion
    /// records it.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(tag = "basis", rename_all = "snake_case")]
    pub enum PremiseBasis {
        /// The source context declares the agent the subject's words denote.
        Declared {
            #[serde(deserialize_with = "object_shape::wire")]
            agent: DeclaredAgentView,
        },
        /// The composer named or resolved the referent: model-derived. `label`
        /// is `None` when the role carries no reference label.
        Composer {
            #[serde(default, deserialize_with = "object_shape::wire")]
            label: Option<ReferenceLabelView>,
        },
        /// No assertion of the memory records how the subject was decided: the
        /// claim was written directly or projected from another memory.
        Unrecorded,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// One memory a premise judgement read.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallPremiseMemory {
        /// Decimal memory id.
        pub memory: String,
        pub extraction: PremiseExtraction,
        /// The memory's facts bearing on the premise whose subject no reference
        /// resolved; never evidence.
        pub unresolved: u32,
    }
}

http_object! {
    /// Whether a memory's claims could be read as complete.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum PremiseExtraction {
        /// Extraction ended: every claim of the memory is stored.
        Settled,
        /// Extraction has not ended, or no pipeline is recorded.
        Pending,
        /// Extraction failed: claims may be missing.
        Failed,
        /// The memory's claims or assertions could not be read.
        ReadFault,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Whether a declared answer shape was honoured, displaced, or never declared.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum ShapeDisposition {
        NotDeclared,
        Honoured,
        Displaced,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// A retriever lane.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum RetrieverName {
        Semantic,
        Lexical,
        Graph,
        Statement,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// A memory-to-memory edge kind.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum EdgeKind {
        Caused,
        FollowedBy,
        DerivedFrom,
        SimilarTo,
        Contradicts,
        Supports,
        References,
        PartOf,
        /// The source states a newer value of a fact the target stated.
        Supersedes,
        /// The target is the next memory of the source's thread.
        ContinuedBy,
    }
}

http_object! {
    /// The kind of a memory-graph edge event: a memory-to-memory link kind,
    /// a memory's mention of an entity, or a typed relation between entities
    /// whose type is the event's `relation_type_id`.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum EdgeEventKind {
        Caused,
        FollowedBy,
        DerivedFrom,
        SimilarTo,
        Contradicts,
        Supports,
        References,
        PartOf,
        /// The source states a newer value of a fact the target stated.
        Supersedes,
        /// The target is the next memory of the source's thread.
        ContinuedBy,
        /// A memory mentions an entity.
        Mentions,
        /// A typed relation between two entities.
        Relation,
    }
}

http_object! {
    /// The resolver tier that decided an entity resolve.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum ResolutionTier {
        /// No tier matched.
        None,
        Exact,
        Fuzzy,
        Embedding,
        Disambiguated,
        Created,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// How serious a schema finding is.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum SchemaSeverity {
        Info,
        Warning,
        Error,
    }
}

http_object! {
    /// How an extractor reads a memory.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum ExtractorKind {
        Pattern,
        Classifier,
        Llm,
    }
}

http_object! {
    /// The kind of declaration a schema drop named.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum SchemaDropTarget {
        Predicate,
        RelationType,
    }
}

http_object! {
    /// Why Brain tombstoned a statement; `None` while it is live.
    #[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum TombstoneReason {
        #[default]
        None,
        SourceMemoryForgotten,
        UserRequest,
        SchemaInvalidation,
        ExtractorRetraction,
        Retract,
        RetentionExpired,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// What an end of a memory-graph edge is.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum EdgeEndKind {
        Memory,
        Entity,
    }
}

http_object! {
    /// Who made a memory-graph edge.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum EdgeOrigin {
        Explicit,
        AutoDerived,
    }
}

http_object! {
    /// Why a space statistic is unknown.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum UnknownReason {
        Rebuilding,
        Unavailable,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// How a traced stage ended.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum TraceStatus {
        Ok,
        Skipped,
        Failed,
        Timeout,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// What a trace item id names.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum TraceItemKind {
        Memory,
        Statement,
        Entity,
        Relation,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// How a retriever lane ended.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum RetrieverStatus {
        Success,
        Skipped,
        Timeout,
        Failure,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// How much of a space a read's index covered.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum Coverage {
        Empty,
        Covered,
        Behind,
        Diverged,
        Unavailable,
    }
}

http_object! {
    /// How a planned memory-vector read takes rows from the space.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum VectorPath {
        /// Scores every row exactly: the estimate fits the share, or no cost is
        /// measured yet.
        Exact,
        /// Probes the approximate index and re-scores every candidate exactly.
        Ann,
        /// Scores rows exactly until the share ends, because the estimate does
        /// not fit it and no index is ready.
        ExactBounded,
        /// Probes lists in the disk IVF index and re-ranks candidates exactly.
        Ivf,
    }
}

http_object! {
    /// Which rows feed a planned memory-vector read and how its filter is applied.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum VectorRegime {
        /// The read admits every row of the path.
        Unfiltered,
        /// An exact scan whose filter drops excluded rows.
        ScanFiltered,
        /// Only the counted matches are read and scored exactly.
        OverMatches,
        /// The index probes only lists holding admitted rows and scores admitted keys.
        MatchAware,
        /// The index probe is deepened by the filter's inverse selectivity and its
        /// re-read is post-filtered.
        Deepened,
    }
}

http_object! {
    /// How a space read searched its vectors.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum ReadStrategy {
        Rescore,
        CodesThenRescore,
        ResidentHnsw,
        SharedHnsw,
        Mixed,
        DiskIvf,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Why the statement projector removed a candidate.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum ProjectorDropCause {
        NotMemoryBacked,
        StatementHasNoEvidenceMemory,
        DuplicateMemory,
        MemoryRowMissing,
        MemoryTombstoned,
        OutOfCallerScope,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// How resolution treated a declared answer shape.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum ResolutionOutcome {
        NotDeclared,
        Honoured,
        DisplacedContested,
        DisplacedEmptyNoCell,
        DisplacedEmptyNoCurrentClaim,
        DisplacedEmptyNotInForce,
        DisplacedOneCurrentClaim,
        DisplacedMultiValued,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Why an evidence item is missing from the answer.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum DropReason {
        Filter,
        Exclude,
        Budget,
        Diversity,
        LaneDeclined,
        /// A set the answer lists is not whole: its listing is short of the
        /// members and occurrences it counts (the read's budget or deadline, or
        /// the response payload, stopped it), or a member's identity is not yet
        /// known. The gap's item is the set's holder entity.
        SetIncomplete,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// What kind of schema declaration a receipt names.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum SchemaDeclKind {
        EntityType,
        Predicate,
        RelationType,
        #[serde(other)]
        Unknown,
    }
}

// --- receipt ---------------------------------------------------------------

http_object! {
    /// The receipt Brain attaches to an answer, as the HTTP surface reports it:
    /// which operation ran, where its time went, what it read and wrote, and how
    /// it ended. The identity it ran under is not repeated; `whoami` reports it.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct HttpReceipt {
        /// The operation, by name (`encode`, `recall`, ...); `unknown` for one the
        /// edge does not know.
        pub op: String,
        /// Brain's id for the request, 32 lowercase hex digits.
        pub server_request_id: String,
        /// Whether Brain answered from an earlier request with the same
        /// idempotency key rather than running the operation again.
        pub replayed: bool,
        /// Microseconds per pipeline stage, keyed by stage name.
        pub stages_us: BTreeMap<String, u64>,
        pub total_us: u64,
        #[serde(default)]
        pub memories_read: Option<u64>,
        #[serde(default)]
        pub memories_written: Option<u64>,
        #[serde(default)]
        pub rows_scanned: Option<u64>,
        #[serde(default)]
        pub bytes_read: Option<u64>,
        #[serde(default)]
        pub bytes_written: Option<u64>,
        #[serde(default)]
        pub provider_calls: Option<u64>,
        #[serde(default)]
        pub embed_tokens: Option<u64>,
        #[serde(default)]
        pub cache_hits: Option<u64>,
        #[serde(default)]
        pub cache_misses: Option<u64>,
        #[serde(default)]
        pub provider_usage: Vec<HttpProviderUsage>,
        #[serde(default)]
        pub schema_version: Option<u64>,
        #[serde(default)]
        pub schema_decl: Option<HttpSchemaDecl>,
        pub outcome: HttpReceiptOutcome,
    }
}

http_object! {
    /// One model's share of the provider calls an operation made.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct HttpProviderUsage {
        pub model: String,
        pub calls: u64,
        #[serde(default)]
        pub prompt_tokens: Option<u64>,
        #[serde(default)]
        pub completion_tokens: Option<u64>,
    }
}

http_object! {
    /// The schema declaration an operation touched.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct HttpSchemaDecl {
        pub kind: SchemaDeclKind,
        pub id: u64,
    }
}

http_object! {
    /// How the operation ended. A refusal or failure names Brain's error code.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "kind", rename_all = "snake_case")]
    pub enum HttpReceiptOutcome {
        Ok,
        Refused {
            code: String,
        },
        Failed {
            code: String,
        },
        #[serde(other)]
        Unknown,
    }
}

// --- traces ----------------------------------------------------------------

http_object! {
    /// An item a trace names: what it is and its id (a decimal memory id, or a
    /// UUID for a statement, entity or relation).
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct TraceItem {
        pub kind: TraceItemKind,
        pub id: String,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceDiagnostics {
        pub lexical_terms: Vec<String>,
        pub scorer_promotions: Vec<RecallTraceScorerPromotion>,
        pub scores: Vec<RecallTraceScore>,
        pub graph_seed_ids: Vec<String>,
        pub graph_peer_ids: Vec<String>,
        pub graph_truncations: u64,
        /// Bounded diagnostics for the multihop recall pipeline.
        #[serde(default)]
        pub multihop: Option<MultihopRecallTrace>,
        /// How a passage recall judged whether it found an answer.
        #[serde(default)]
        pub relevance: Option<RecallTraceRelevance>,
        /// Parts of the response's evidence a read fault left out; empty when it
        /// carries every claim and set the recall read.
        pub omitted_evidence: Vec<RecallTraceEvidencePart>,
    }
}

http_object! {
    /// Bounded observations from the multihop recall pipeline.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct MultihopRecallTrace {
        pub identity: RecallTraceIdentity,
        pub slots: Option<RecallTraceSection<RecallTraceSlot>>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub clauses: Option<RecallTraceSection<crate::wire::types::RecallTraceClause>>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub lanes: Option<RecallTraceSection<crate::wire::types::RecallTraceLaneBudget>>,
        pub dispositions: Option<RecallTraceSection<RecallTraceDisposition>>,
        pub ranks: Option<RecallTraceSection<RecallTraceRanks>>,
        pub coverage: Option<RecallTraceSection<RecallTraceCoverageRow>>,
        pub hydration: Option<RecallTraceSection<RecallTraceHydration>>,
    }
}

http_object! {
    /// The observations kept from one section and the total seen.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceSection<T> {
        pub observed: u64,
        pub rows: Vec<T>,
        pub truncated: bool,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceIdentity {
        pub build_id: String,
        pub query_id: String,
        pub namespace_id: String,
        pub space_id: String,
        pub generation_id: String,
        pub records_frontier: u64,
        pub overlay: Option<RecallTraceOverlay>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceOverlay {
        pub transaction_id: String,
        pub frontier: u64,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "kind", rename_all = "snake_case")]
    pub enum RecallTraceSlot {
        Subject {
            operand: u32,
            #[serde(default, deserialize_with = "object_shape::wire")]
            direction: Option<crate::wire::types::EdgeDirectionWire>,
            #[serde(deserialize_with = "object_shape::wire")]
            resolution: crate::wire::types::RecallTraceSlotResolution<String>,
        },
        Relation {
            #[serde(deserialize_with = "object_shape::wire")]
            resolution: crate::wire::types::RecallTraceSlotResolution<u32>,
        },
        AnswerType {
            #[serde(deserialize_with = "object_shape::wire")]
            resolution: crate::wire::types::RecallTraceSlotResolution<u32>,
        },
        Time {
            #[serde(deserialize_with = "object_shape::wire")]
            resolution: crate::wire::types::RecallTraceSlotResolution<crate::wire::types::TraceTimeBounds>,
        },
        Shape {
            #[serde(deserialize_with = "object_shape::wire")]
            resolution: crate::wire::types::RecallTraceSlotResolution<crate::wire::types::WantWire>,
        },
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallTraceEvidenceId {
        Memory(String),
        Fact(String),
        Event(String),
        Episode(String),
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceRanks {
        pub memory_id: String,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub backend: Option<crate::wire::types::TraceReadBackend>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub lane: Option<RecallTraceLane>,
        pub raw_rank: Option<u32>,
        pub fused_rank: Option<u32>,
        pub weighted_rank: Option<u32>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceCoverageRow {
        pub memory_id: String,
        pub window_anchor_id: String,
        #[serde(deserialize_with = "object_shape::wire")]
        pub decision: crate::wire::types::RecallTraceCoverageDecision,
        pub new_evidence: Option<RecallTraceSection<RecallTraceEvidenceId>>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceHydration {
        pub window_anchor_id: String,
        #[serde(deserialize_with = "object_shape::wire")]
        pub outcome: crate::wire::types::RecallTraceHydrationOutcome,
        pub tokens_used: u64,
        pub witnesses: Option<RecallTraceSection<RecallTraceCitation>>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceCitation {
        pub memory_id: String,
        #[serde(deserialize_with = "object_shape::wire")]
        pub span: crate::wire::types::TraceSpan,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceDisposition {
        #[serde(deserialize_with = "object_shape::wire")]
        pub lane: RecallTraceLane,
        #[serde(deserialize_with = "object_shape::wire")]
        pub admission: crate::wire::types::RecallTraceAdmission,
        pub count: u64,
        pub source_memory_id: Option<String>,
        pub document_id: Option<String>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub document_kind: Option<crate::wire::types::TraceDocumentKind>,
        pub evidence: Option<RecallTraceEvidenceId>,
    }
}

http_object! {
    /// The measured scales and the evidence of each judged candidate in rank order.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceRelevance {
        pub verdict: Relevance,
        pub memory_scale: Option<RecallTraceCosineScale>,
        pub question_scale: Option<RecallTraceCosineScale>,
        pub statement_scale: Option<RecallTraceCosineScale>,
        pub hits: Vec<RecallTraceHitEvidence>,
    }
}

http_object! {
    /// The cosine population sizes and the least cosine that reaches half confidence.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceCosineScale {
        pub answering: u32,
        pub other: u32,
        pub floor: Option<f32>,
    }
}

http_object! {
    /// The evidence for a judged candidate, identified by a decimal memory ID.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceHitEvidence {
        pub memory_id: String,
        pub cosine: Option<f32>,
        pub memory: Option<f32>,
        pub question_cosine: Option<f32>,
        pub question: Option<f32>,
        pub statement_cosine: Option<f32>,
        pub statement: Option<f32>,
        pub terms: Option<f32>,
        pub structured: bool,
        pub confidence: f32,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceScorerPromotion {
        pub scorer: String,
        pub memory_ids: Vec<String>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceScore {
        pub memory_id: String,
        pub before_weight: f64,
        pub after_weight: Option<f64>,
        pub rank_before_diversity: Option<u32>,
        pub rank_after_diversity: Option<u32>,
    }
}

http_object! {
    /// Work performed by the occurrence walk and the second hop.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceOccurrence {
        pub seeds: u64,
        /// Reached memories no direct lane found, admitted below every lane
        /// candidate.
        pub admissions: u64,
        /// Distinct memories the walk and the hop reached, lane-found ones
        /// included.
        pub reached: u64,
        pub visited: u64,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub cap: Option<crate::wire::types::RecallTraceOccurrenceCap>,
        pub hop: RecallTraceHop,
    }
}

http_object! {
    /// The second hop: seed memory, bridge entity, target memory.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceHop {
        /// Index reads spent; never more than the hop's fixed bound.
        pub reads: u64,
        /// Bridges skipped because more memories mention them than one bridge
        /// may reach.
        pub hubs_skipped: u64,
        /// Steps refused because the target's text does not witness a spelling
        /// consistent with the seed's.
        pub steps_rejected_by_witness: u64,
        /// One path per reached memory, strongest first.
        pub paths: Vec<RecallTraceHopPath>,
    }
}

http_object! {
    /// How one memory was reached: `seed -[r1]-> entity -[r2]-> target`.
    /// Memory ids are decimal strings; statement and entity ids are UUIDs.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceHopPath {
        pub seed: String,
        /// The seed's statement binding the entity; `None` when the seed binds it
        /// by mention only.
        pub r1: Option<String>,
        pub entity: String,
        /// The target's statement binding the entity; `None` when the target is
        /// reached through a mention or a witnessed spelling.
        pub r2: Option<String>,
        pub target: String,
        /// The seed's fused score times the cue's similarity to the target's
        /// evidence.
        pub path_score: f64,
        /// Edges from the seed: always 2.
        pub depth: u8,
        /// Whether the target entered the ranking through this path; `false`
        /// when a direct lane had already found it.
        pub admitted: bool,
    }
}

http_object! {
    /// The read-pipeline trace of one recall.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTrace {
        pub occurrence: RecallTraceOccurrence,
        pub diagnostics: RecallTraceDiagnostics,
        pub retrievers: Vec<RecallTraceRetriever>,
        pub space_reads: Vec<RecallTraceSpaceRead>,
        pub filter_chain: RecallTraceFilterChain,
        pub rerank: Option<RecallTraceRerank>,
        pub total_latency_ms: f64,
        pub fusion: Option<RecallTraceFusion>,
        pub assembly: RecallTraceAssembly,
        pub resolution: RecallTraceResolution,
        pub embed: RecallTraceEmbed,
        /// Discovery graph walk trace when one ran. Checked paths omit this trace.
        #[serde(default)]
        pub walk: Option<RecallTraceWalk>,
    }
}

http_object! {
    /// What a recall's graph walk did.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceWalk {
        /// One entry per depth the walk reached, in order.
        pub depths: Vec<RecallTraceWalkDepth>,
        pub refused: RecallTraceWalkRefusals,
        /// Edges skipped because their far entity was already on the path.
        pub cycles_skipped: u32,
        /// Steps refused because the bridge entity's spellings in the two edges'
        /// evidence do not nest.
        pub witness_rejects: u32,
        /// Why the walk stopped before every state took every relation; `None`
        /// when it ran out of states to expand.
        pub stop: Option<RecallTraceWalkStop>,
        /// Range reads, each one relation sense at one end of one entity.
        pub reads: u32,
        pub elapsed_us: u64,
        /// The slowest single range read.
        pub slowest_read_us: u64,
        /// One entry per path on the response, in response order.
        pub paths: Vec<RecallTraceWalkPath>,
    }
}

http_object! {
    /// One depth of a graph walk.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct RecallTraceWalkDepth {
        /// Index rows this depth was allowed.
        pub rows_allowed: u32,
        pub rows_read: u32,
        pub states_expanded: u32,
        /// States left unexpanded when the depth's allowance ran out.
        pub pruned: u32,
        /// Range reads that left rows past their share unread.
        pub truncated: u32,
    }
}

http_object! {
    /// Claims a graph walk read and did not step, by reason.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct RecallTraceWalkRefusals {
        pub superseded: u32,
        pub denied: u32,
        pub modality: u32,
        pub unbound: u32,
        pub not_admitted: u32,
        /// Terminal claims whose event falls outside the query's event window.
        pub out_of_window: u32,
    }
}

http_object! {
    /// Where and why a graph walk stopped.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct RecallTraceWalkStop {
        pub reason: RecallPathStop,
        /// The one-based depth whose read the walk did not make.
        pub depth: u8,
    }
}

http_object! {
    /// Whether one path on the response reserved a place on the page.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct RecallTraceWalkPath {
        pub complete: bool,
        /// Page places the path's evidence memories took that no lane had filled.
        pub reserved: u8,
    }
}

http_object! {
    /// One retriever lane's run.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceRetriever {
        pub name: RetrieverName,
        /// The lane this entry reports: several statement lanes share the
        /// `statement` name, and `hype` is the answered-question lane.
        #[serde(deserialize_with = "object_shape::wire")]
        pub lane: RecallTraceLane,
        pub status: RetrieverStatus,
        pub status_detail: String,
        pub latency_ms: f64,
        pub candidate_count: u32,
        pub candidates: Vec<RecallTraceCandidate>,
    }
}

http_object! {
    /// One candidate a lane considered.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceCandidate {
        pub kind: TraceItemKind,
        pub id: String,
        pub text: String,
        pub score: f32,
    }
}

/// One space's index read.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RecallTraceSpaceRead {
    /// The space, by the id the deployment names it with; `None` when it has
    /// no name the caller can use.
    pub space_id: Option<String>,
    pub tip: Option<RecallTraceSpaceTip>,
    pub coverage: Coverage,
    pub strategy: ReadStrategy,
    pub frames_opened: Option<u64>,
    /// Rows the read took from the space: every row an exact scan visited,
    /// or every candidate an index probe re-read; `None` without a scan
    /// report.
    pub rows_visited: Option<u64>,
    pub rows_scored: Option<u64>,
    pub rows_dropped_dead: Option<u64>,
    pub hits: u64,
    pub latency_micros: u64,
    /// The access path the plan chose for this read before it ran, beside
    /// what `strategy`, `coverage` and the counters report it carried out;
    /// `None` when the read was not planned from the space's statistics.
    pub planned: Option<RecallTraceVectorPlan>,
    /// Measured work of an executed disk IVF probe.
    pub disk_ivf: Option<RecallTraceDiskIvf>,
}

validated_by! { RecallTraceSpaceRead => RecallTraceSpaceReadFields }

impl TryFrom<RecallTraceSpaceReadFields> for RecallTraceSpaceRead {
    type Error = &'static str;

    fn try_from(fields: RecallTraceSpaceReadFields) -> Result<Self, Self::Error> {
        if (fields.strategy == ReadStrategy::DiskIvf) != fields.disk_ivf.is_some() {
            return Err("disk_ivf work must accompany exactly the disk IVF read strategy");
        }
        Ok(Self {
            space_id: fields.space_id,
            tip: fields.tip,
            coverage: fields.coverage,
            strategy: fields.strategy,
            frames_opened: fields.frames_opened,
            rows_visited: fields.rows_visited,
            rows_scored: fields.rows_scored,
            rows_dropped_dead: fields.rows_dropped_dead,
            hits: fields.hits,
            latency_micros: fields.latency_micros,
            planned: fields.planned,
            disk_ivf: fields.disk_ivf,
        })
    }
}

http_object! {
    struct RecallTraceSpaceReadFields {
        space_id: Option<String>,
        tip: Option<RecallTraceSpaceTip>,
        coverage: Coverage,
        strategy: ReadStrategy,
        frames_opened: Option<u64>,
        rows_visited: Option<u64>,
        rows_scored: Option<u64>,
        rows_dropped_dead: Option<u64>,
        hits: u64,
        latency_micros: u64,
        planned: Option<RecallTraceVectorPlan>,
        #[serde(default, deserialize_with = "deserialize_disk_ivf_work")]
        disk_ivf: Option<RecallTraceDiskIvf>,
    }
}

fn deserialize_disk_ivf_work<'de, D>(decoder: D) -> Result<Option<RecallTraceDiskIvf>, D::Error>
where
    D: serde::Deserializer<'de>,
{
    RecallTraceDiskIvf::deserialize(decoder).map(Some)
}

http_object! {
    /// Measured list and rerank work of a disk IVF probe.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct RecallTraceDiskIvf {
        pub planned_lists: u64,
        pub lists_read: u64,
        pub chunks_opened: u64,
        pub chunks_erased: u64,
        pub codes_scored: u64,
        pub rows_opened: u64,
        pub rows_reranked: u64,
        pub bytes_read: u64,
        pub cache_hits: u64,
        pub cache_temperature: IvfCacheTemperature,
        pub io_wait_us: u64,
        pub hop_us: u64,
        pub complete: bool,
    }
}

http_object! {
    /// The mix of cache lookups the disk IVF probe observed.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum IvfCacheTemperature {
        Unobserved,
        Cold,
        Mixed,
        Warm,
    }
}

/// The memory-vector access path a recall planned for one space. A decoded
/// plan carries a nonzero `ef` exactly when its path is `ann`.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct RecallTraceVectorPlan {
    pub path: VectorPath,
    /// Which rows feed the path and how the read's filter is applied.
    pub regime: VectorRegime,
    /// The probe beam of an `ann` path; `None` on every other path.
    pub ef: Option<u32>,
    /// Committed memory rows the plan counted: the counted matches for an
    /// `over_matches` or `match_aware` regime, else the space's rows. A
    /// transaction's own pending writes are scored beside them and not counted.
    /// `None` when the plan had no row count.
    pub rows: Option<u64>,
    /// The planned cost of the path in microseconds: the whole exact scan for
    /// `exact` and `exact_bounded`, one probe with its re-scores for `ann`;
    /// `None` while the shard has not measured that cost.
    pub estimate_micros: Option<u64>,
    /// The part of the request's remaining time the read may spend, in
    /// microseconds; `None` when the read runs to the request deadline.
    pub share_micros: Option<u64>,
    /// The plan asked for the space's approximate index to be built for later
    /// reads.
    pub index_wanted: bool,
}

validated_by! { RecallTraceVectorPlan => RecallTraceVectorPlanFields }

impl TryFrom<RecallTraceVectorPlanFields> for RecallTraceVectorPlan {
    type Error = &'static str;

    fn try_from(fields: RecallTraceVectorPlanFields) -> Result<Self, Self::Error> {
        match (fields.path, fields.ef) {
            (VectorPath::Ann, None) => return Err("an ann plan requires ef"),
            (VectorPath::Ann, Some(0)) => return Err("an ann plan requires a nonzero ef"),
            (VectorPath::Exact | VectorPath::ExactBounded, Some(_)) => {
                return Err("an exact plan carries no ef");
            }
            (VectorPath::Ivf, Some(_)) => return Err("an ivf plan carries no ef"),
            _ => {}
        }
        Ok(Self {
            path: fields.path,
            regime: fields.regime,
            ef: fields.ef,
            rows: fields.rows,
            estimate_micros: fields.estimate_micros,
            share_micros: fields.share_micros,
            index_wanted: fields.index_wanted,
        })
    }
}

http_object! {
    struct RecallTraceVectorPlanFields {
        path: VectorPath,
        regime: VectorRegime,
        ef: Option<u32>,
        rows: Option<u64>,
        estimate_micros: Option<u64>,
        share_micros: Option<u64>,
        index_wanted: bool,
    }
}

http_object! {
    /// The unindexed tail a space read scanned.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceSpaceTip {
        pub frames: u64,
        pub rows: u64,
    }
}

http_object! {
    /// Candidate counts after each filter, and what each filter dropped. `before`
    /// counts every fused candidate; each one is either returned or named in
    /// exactly one `dropped_by_*` list (each list holds at most 64 ids; the
    /// counts are exact).
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceFilterChain {
        pub before: u32,
        /// Candidates whose salience at the read time reaches the recall's floor.
        pub after_salience: u32,
        pub after_type: u32,
        pub after_temporal: u32,
        pub after_confidence: u32,
        pub after_tombstone: u32,
        pub after_supersession: u32,
        pub after_as_of: u32,
        /// Candidates left once every consolidated memory whose sources all rank
        /// ahead of it is withheld.
        pub after_summary: u32,
        pub after_limit: u32,
        pub dropped_by_salience: Vec<TraceItem>,
        pub dropped_by_type: Vec<String>,
        pub dropped_by_temporal: Vec<String>,
        pub dropped_by_confidence: Vec<String>,
        pub dropped_by_tombstone: Vec<String>,
        pub dropped_by_supersession: Vec<TraceItem>,
        pub dropped_by_as_of: Vec<TraceItem>,
        pub dropped_by_summary: Vec<TraceItem>,
        pub dropped_by_limit: Vec<TraceItem>,
    }
}

http_object! {
    /// What the reranker did.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceRerank {
        pub applied: bool,
        pub candidates: u32,
        pub latency_ms: f64,
        pub before_order: Vec<String>,
        pub after_order: Vec<String>,
    }
}

http_object! {
    /// The fused order and each lane's contribution.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceFusion {
        pub items: Vec<RecallTraceFusionItem>,
    }
}

http_object! {
    /// One fused candidate.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceFusionItem {
        /// Decimal memory id.
        pub memory_id: String,
        pub rrf_score: f32,
        pub lane_scores: Vec<LaneScore>,
    }
}

http_object! {
    /// One lane's score for a fused candidate.
    #[derive(Clone, Debug, PartialEq)]
    pub struct LaneScore {
        pub retriever: RetrieverName,
        pub score: f32,
    }
}

http_object! {
    /// What happened between the fused order and resolution.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceAssembly {
        pub graph_only: Vec<String>,
        pub statement_sourced: Vec<RecallTraceStatementSource>,
        pub projector_dropped: Vec<RecallTraceProjectorDrop>,
        pub order_into_resolution: Vec<String>,
    }
}

http_object! {
    /// A memory that entered the answer through a statement hit.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceStatementSource {
        pub memory_id: String,
        pub statement_id: String,
        pub fused_rank: u32,
        pub fused_score: f32,
    }
}

http_object! {
    /// A candidate the statement projector removed, and why.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceProjectorDrop {
        pub item: TraceItem,
        pub cause: ProjectorDropCause,
    }
}

http_object! {
    /// How resolution treated the declared shape, and the evidence it left out.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceResolution {
        pub outcome: ResolutionOutcome,
        pub gaps: Vec<RecallTraceGap>,
    }
}

http_object! {
    /// Evidence missing from the answer.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallTraceGap {
        pub item: TraceItem,
        pub reason: Option<DropReason>,
    }
}

http_object! {
    /// The cache-only query vector lookup in a traced recall.
    #[derive(Clone, Debug, PartialEq)]
    pub struct RecallTraceEmbed {
        /// Zero for RECALL.
        pub cue_latency_ms: f64,
        /// Wall-time of the local query vector cache lookup, in milliseconds.
        pub query_latency_ms: f64,
        /// False for RECALL.
        pub query_reused_cue: bool,
        /// False for RECALL.
        #[serde(default)]
        pub query_hedge_fired: bool,
        /// False for RECALL.
        #[serde(default)]
        pub query_hedge_won: bool,
        /// Whether no eligible cached query vector was available for the cue.
        pub semantic_unavailable: bool,
    }
}

http_object! {
    /// The write-analysis trace of one encode, present when it waited for
    /// derivation.
    #[derive(Clone, Debug, PartialEq)]
    pub struct EncodeTrace {
        pub stages: Vec<EncodeTraceStage>,
        pub artifacts: EncodeTraceArtifacts,
        pub total_latency_us: u64,
    }
}

http_object! {
    /// One derivation stage's run.
    #[derive(Clone, Debug, PartialEq)]
    pub struct EncodeTraceStage {
        pub name: String,
        pub status: TraceStatus,
        pub latency_us: u64,
        pub detail: String,
        #[serde(default)]
        pub artifact: Option<StageArtifact>,
    }
}

http_object! {
    /// What derivation produced.
    #[derive(Clone, Debug, PartialEq)]
    pub struct EncodeTraceArtifacts {
        pub entities: Vec<EncodeTraceEntity>,
        pub statements: Vec<EncodeTraceStatement>,
        pub relations: Vec<EncodeTraceRelation>,
        pub indexes: Vec<EncodeTraceIndex>,
        pub dedup: EncodeTraceDedup,
    }
}

http_object! {
    /// An entity derivation produced; `name` is `None` once it is erased.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct EncodeTraceEntity {
        pub id: String,
        pub name: Option<String>,
        pub type_qname: String,
    }
}

http_object! {
    /// A statement derivation produced.
    #[derive(Clone, Debug, PartialEq)]
    pub struct EncodeTraceStatement {
        pub id: String,
        pub subject_name: Option<String>,
        pub predicate: String,
        pub object_name: Option<String>,
        pub confidence: f32,
        #[serde(default)]
        pub event_at_unix_nanos: Option<u64>,
    }
}

http_object! {
    /// A relation derivation produced.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct EncodeTraceRelation {
        pub source_name: Option<String>,
        pub predicate: String,
        pub target_name: Option<String>,
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        #[serde(deserialize_with = "object_shape::wire")]
        pub modality: Modality,
    }
}

http_object! {
    /// One index the write updated.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct EncodeTraceIndex {
        pub name: String,
        pub status: TraceStatus,
    }
}

http_object! {
    /// Whether the write collapsed onto an existing memory.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct EncodeTraceDedup {
        pub was_deduplicated: bool,
        pub matched_memory_id: Option<String>,
    }
}

// --- encode ----------------------------------------------------------------

http_object! {
    /// Source metadata for one memory. Spans address the bytes of its text.
    #[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct SourceContext {
        #[serde(skip_serializing_if = "Option::is_none")]
        pub created_at: Option<CreatedAt>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub creator: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub submitter: Option<String>,
        #[serde(
            default,
            skip_serializing_if = "Vec::is_empty",
            deserialize_with = "deserialize_bounded_rows::<_, _, 4096>"
        )]
        pub audience: Vec<AudienceMember>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub source: Option<Source>,
        #[serde(
            default,
            skip_serializing_if = "Vec::is_empty",
            deserialize_with = "deserialize_bounded_rows::<_, _, 16>"
        )]
        pub attachments: Vec<SourceAttachment>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub lang: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub region: Option<String>,
        #[serde(
            default,
            skip_serializing_if = "Vec::is_empty",
            deserialize_with = "deserialize_bounded_rows::<_, _, 4096>"
        )]
        pub segments: Vec<SourceSegment>,
        /// What kind of content the memory is. Omitted when undeclared.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        #[serde(deserialize_with = "object_shape::wire")]
        pub source_kind: Option<SourceKindWire>,
        /// What kind of agent `creator` is. Omitted when undeclared.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        #[serde(deserialize_with = "object_shape::wire")]
        pub creator_kind: Option<AgentKindWire>,
        /// Everyone taking part in the content, at most [`MAX_PARTICIPANTS`].
        /// With no primary `audience` member, the single participant other than
        /// the speaker is the addressee.
        #[serde(
            default,
            skip_serializing_if = "Vec::is_empty",
            deserialize_with = "deserialize_bounded_rows::<_, _, MAX_PARTICIPANTS>"
        )]
        pub participants: Vec<String>,
        /// A group the content addresses as its reader.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub audience_group: Option<String>,
        /// The principal an agent creator acts for.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub on_behalf_of: Option<String>,
        /// The organization the creator speaks for.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub organization: Option<String>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct AudienceMember {
        pub agent: String,
        pub primary: bool,
    }
}

http_object! {
    #[derive(Clone, Debug, Default, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct Source {
        #[serde(skip_serializing_if = "Option::is_none")]
        pub id: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub title: Option<String>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub part_of: Option<String>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct SourceAttachment {
        pub text: String,
        pub media_type: String,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct SourceSegment {
        #[serde(deserialize_with = "object_shape::wire")]
        pub span: Span,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub created_at: Option<CreatedAt>,
        #[serde(skip_serializing_if = "Option::is_none")]
        pub creator: Option<String>,
    }
}

/// A source clock reading at its supplied precision.
#[derive(Clone, Debug, PartialEq, Eq, Serialize)]
pub struct CreatedAt {
    pub value: TimePoint,
    pub precision: TimePrecision,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub zone: Option<Zone>,
}

validated_by! { CreatedAt => CreatedAtFields }

http_object! {
    #[serde(deny_unknown_fields)]
    struct CreatedAtFields {
        value: TimePoint,
        precision: TimePrecision,
        #[serde(default, deserialize_with = "object_shape::wire")]
        zone: Option<Zone>,
    }
}

impl TryFrom<CreatedAtFields> for CreatedAt {
    type Error = &'static str;

    fn try_from(fields: CreatedAtFields) -> Result<Self, Self::Error> {
        if matches!(
            fields.precision,
            TimePrecision::Unknown | TimePrecision::UnknownWithinRange
        ) {
            return Err("created_at requires a definite precision");
        }
        match (&fields.zone, fields.value) {
            (Some(Zone::Floating), TimePoint::Instant(_)) => {
                return Err("an instant cannot have a floating zone");
            }
            (Some(Zone::Iana(name)), _) if name.is_empty() => {
                return Err("expected an IANA zone identifier");
            }
            _ => {}
        }
        Ok(Self {
            value: fields.value,
            precision: fields.precision,
            zone: fields.zone,
        })
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum TimePoint {
        Civil(#[serde(deserialize_with = "object_shape::wire")] CivilDateTime),
        Instant(
            #[serde(
                serialize_with = "serialize_decimal_i128",
                deserialize_with = "decimal_i128"
            )]
            i128,
        ),
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum TimePrecision {
        Year,
        Season,
        Month,
        Week,
        Day,
        PartOfDay,
        Hour,
        Minute,
        Second,
        Nanos,
        Unknown,
        UnknownWithinRange,
    }
}

fn serialize_decimal_i128<S: serde::Serializer>(
    value: &i128,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    serializer.collect_str(value)
}

fn decimal_i128<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<i128, D::Error> {
    let value = String::deserialize(decoder)?;
    let digits = value.strip_prefix('-').unwrap_or(&value);
    if digits.is_empty() || !digits.bytes().all(|byte| byte.is_ascii_digit()) {
        return Err(serde::de::Error::custom("expected a signed decimal string"));
    }
    value.parse().map_err(serde::de::Error::custom)
}

http_object! {
    /// Result of requesting extraction for an existing memory.
    #[derive(Clone, Debug)]
    pub struct MemoryReextractResult {
        pub memory_id: String,
        pub outcome: MemoryReextractOutcome,
        #[serde(deserialize_with = "decimal_u64")]
        pub write_lsn: u64,
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryReextractOutcome {
        Queued,
        AlreadyExtracted,
    }
}

http_object! {
    /// Result of restoring a forgotten memory.
    #[derive(Clone, Debug)]
    pub struct MemoryRestoreResult {
        pub memory_id: String,
        pub outcome: MemoryRestoreOutcome,
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryRestoreOutcome {
        Restored,
        AlreadyActive,
    }
}

http_object! {
    /// What the caller did with one recalled memory. `Wrong` is a ranking signal,
    /// not a correction: a claim changes only by an explicit supersede or retract.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryFeedbackVerdict {
        /// The memory contributed to the caller's answer.
        Used,
        /// The memory was recalled and not used.
        NotUsed,
        /// The memory states something the caller found to be false.
        Wrong,
    }
}

/// One memory's verdict in [`MemoryFeedbackInput`].
#[derive(Clone, Debug, Serialize)]
pub struct MemoryFeedbackItem {
    /// Canonical decimal string on the wire.
    pub memory_id: String,
    pub verdict: MemoryFeedbackVerdict,
    /// The claim (statement UUID) the verdict is about, when the caller can
    /// name one.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub statement_id: Option<String>,
}

/// `memory_feedback` input: 1 to 64 verdicts, each on a distinct memory. The
/// edge refuses any other count, or a memory named twice, with `400` naming
/// `items`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MemoryFeedbackInput {
    pub items: Vec<MemoryFeedbackItem>,
}

http_object! {
    /// What one feedback request recorded.
    #[derive(Clone, Debug)]
    pub struct MemoryFeedbackResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// Verdicts applied to memories the space holds.
        pub recorded: u32,
        /// Memories named in the request that the space does not hold, as
        /// canonical decimal strings; their verdicts were not recorded.
        #[serde(deserialize_with = "decimal_memory_ids")]
        pub unknown: Vec<String>,
        /// Statement UUIDs the `wrong` memories evidence.
        pub wrong_claims: Vec<String>,
        pub recorded_at_unix_nanos: u64,
    }
}

fn decimal_memory_ids<'de, D: serde::Deserializer<'de>>(
    decoder: D,
) -> Result<Vec<String>, D::Error> {
    struct DecimalMemoryId(String);

    impl<'de> serde::Deserialize<'de> for DecimalMemoryId {
        fn deserialize<D: serde::Deserializer<'de>>(decoder: D) -> Result<Self, D::Error> {
            decimal_memory_id(decoder).map(Self)
        }
    }

    Vec::<DecimalMemoryId>::deserialize(decoder)
        .map(|ids| ids.into_iter().map(|DecimalMemoryId(id)| id).collect())
}

/// Paging for the speakers the selected space's memories name.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MemorySpeakersQuery {
    /// Page size from 1 to 100. Defaults to 50.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Opaque hex continuation from the previous page's `next_cursor`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// One speaker named by at least one current memory.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct MemorySpeaker {
        /// The name `memory_list`'s `speaker` filter accepts.
        pub name: String,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemorySpeakersMeta {
        /// Absent on the last page.
        pub next_cursor: Option<String>,
    }
}

http_object! {
    /// One cursor page of speakers, in an order that is stable but carries no
    /// meaning.
    #[derive(Clone, Debug)]
    pub struct MemorySpeakersPage {
        /// Brain-assigned request identifier from the response header.
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        pub receipt: Option<HttpReceipt>,
        pub data: Vec<MemorySpeaker>,
        pub meta: MemorySpeakersMeta,
    }
}

/// Replacement memory submitted to `memory_supersede`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MemorySupersedeInput {
    pub text: String,
    /// Canonical decimal string on the wire.
    #[serde(
        skip_serializing_if = "Option::is_none",
        serialize_with = "as_decimal_opt"
    )]
    pub session: Option<u64>,
    /// Source metadata for the replacement, supplied separately from its text.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_context: Option<SourceContext>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub client_request_id: Option<String>,
}

http_object! {
    /// Replacement memory and the write that superseded its predecessor.
    #[derive(Clone, Debug)]
    pub struct MemorySupersedeResult {
        pub memory_id: String,
        pub superseded_id: String,
        #[serde(deserialize_with = "decimal_u64")]
        pub lsn: u64,
        pub pending_stages: Vec<StageKind>,
    }
}

/// `encode` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct EncodeInput {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub client_request_id: Option<String>,
    pub text: String,
    /// Canonical decimal string on the wire.
    #[serde(
        skip_serializing_if = "Option::is_none",
        serialize_with = "as_decimal_opt"
    )]
    pub session: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_context: Option<SourceContext>,
    /// [`WaitMode::Ack`] (the default, omitted from the body) returns once the
    /// write is durable, with background derivation still running and
    /// `trace` absent. [`WaitMode::Derived`] holds the response until
    /// derivation finishes and returns its [`EncodeResult::trace`].
    #[serde(skip_serializing_if = "WaitMode::is_ack")]
    pub wait: WaitMode,
    /// Store the text as a new memory even when byte-identical text already
    /// exists in the same `(space, session)`. Off by default: a repeat then
    /// returns the existing `memory_id` with `was_deduplicated` set and
    /// writes nothing. With it on, a retried attempt after an ambiguous
    /// failure can store a second copy.
    #[serde(skip_serializing_if = "is_false")]
    pub allow_duplicates: bool,
}

http_object! {
    /// `encode` result.
    #[derive(Clone, Debug)]
    pub struct EncodeResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub memory_id: String,
        pub was_deduplicated: bool,
        pub salience: f32,
        pub kind: MemoryKind,
        #[serde(deserialize_with = "ingested_at_nanos")]
        pub ingested_at: u64,
        pub auto_edges_added: u32,
        /// The write's position in the space. Use lifecycle events from
        /// `subscribe` to follow the memory's write progress.
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub lsn: u64,
        pub space_id: String,
        /// Canonical decimal string on the wire; `None` (JSON `null`) for a
        /// sessionless memory.
        #[serde(deserialize_with = "decimal_u64_opt")]
        pub session_id: Option<u64>,
        pub edges_out_count: u32,
        /// The embedding model's 16-byte fingerprint as lowercase hex.
        pub embedding_model_fp: String,
        /// Background stages this write queued and that had not finished when it
        /// was acknowledged.
        pub pending_stages: Vec<StageKind>,
        /// Whether the space had a schema in force, which decides whether the
        /// extractor stage can run on this write.
        pub has_active_schema: bool,
        /// The write-analysis trace, present only when the request set
        /// [`EncodeInput::wait`] to [`WaitMode::Derived`].
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub trace: Option<EncodeTrace>,
        /// Memories of the space still queued for embedding and extraction when
        /// the write was acknowledged.
        pub processing_lag: u64,
    }
}

// --- recall ----------------------------------------------------------------

/// `recall` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct RecallInput {
    pub query: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_results: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub subject: Option<String>,
    /// Return Brain's read-pipeline trace as [`RecallResult::trace`] — which
    /// retrievers ran, how they were fused, what the filter chain dropped,
    /// what the reranker moved.
    ///
    /// **It is large, and it does not scale with `max_results`.** The trace
    /// reports every candidate each lane considered, so it grows with the size
    /// of the space being searched: a three-hit recall over ~700 memories
    /// measured 121 KB, nearly all of it the per-lane candidate lists. Leave it
    /// off in hot paths and switch it on when chasing a bad answer. Free when
    /// off — the server only builds the trace when the request asks for one.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_trace: Option<bool>,
    /// Enable one-hop graph scoring. Defaults to true.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_graph: Option<bool>,
    /// Attach each hit's outgoing memory edges as [`MemoryResult::edges`].
    #[serde(skip_serializing_if = "is_false")]
    pub include_edges: bool,
    /// Return each hit's text. The edge sends it unless this is `Some(false)`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_text: Option<bool>,
    /// The shape the answer should take. `None` declares no shape and the
    /// answer is `passages`. `Singular` and `Set` require
    /// [`Self::resolved_cell`]; without one the request is refused.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub want: Option<Want>,
    /// The `(subject, predicate)` cell the question is about. Only a declared
    /// cell makes a claim shape reachable.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub resolved_cell: Option<RecallCell>,
    /// Keyset cursor into a `set` answer's claims, lowercase hex: `None` for
    /// the first page, then the previous response's
    /// [`RecallResult::claims_next_cursor`], sent back exactly as received.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub claims_cursor: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub confidence_threshold: Option<f32>,
    /// Sessions to read from. `None` reads every session in the space.
    /// Each session ID is a canonical decimal string on the wire.
    #[serde(
        skip_serializing_if = "Option::is_none",
        serialize_with = "as_decimal_vec_opt"
    )]
    pub session_filter: Option<Vec<u64>>,
    /// Only memories created at or after this instant, unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub age_bound_unix_nanos: Option<u64>,
    /// Read the space as it was recorded at this instant, unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub as_of_record_time_unix_nanos: Option<u64>,
    /// Memory kinds to read. An empty list reads every kind.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub kinds: Vec<MemoryKind>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub speaker: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub entity: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub state: Option<MemoryListState>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub salience_floor: Option<f32>,
    /// When the asked-about memories were said: a range or the instant the
    /// question is asked at. Memories said inside rank higher; none is
    /// removed. A window naming neither form, both, or an empty range is
    /// refused with 400.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub time_window: Option<RecallTimeWindowWire>,
}

http_object! {
    /// The `(subject, predicate)` cell a recall declares its question to be
    /// about. Both halves address the cell; half a declaration addresses nothing.
    #[derive(Clone, Debug, Serialize, PartialEq, Eq)]
    pub struct RecallCell {
        /// The subject entity's id, as a UUID string.
        pub subject: String,
        /// The canonical `"namespace:name"` predicate.
        pub predicate: String,
    }
}

http_object! {
    /// An outgoing memory edge on a recalled memory.
    #[derive(Clone, Debug)]
    pub struct RecallEdge {
        /// The target memory's id, decimal.
        pub target: String,
        pub kind: EdgeKind,
        pub weight: f32,
    }
}

http_object! {
    /// One claim of a shaped recall answer. Claims are the answer; the hits in
    /// [`RecallResult::memories`] are their evidence.
    #[derive(Clone, Debug)]
    pub struct RecallClaim {
        pub statement_id: String,
        pub object_label: String,
        /// The object's entity id when the object is an entity; `None` for a
        /// literal.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub object_entity_id: Option<String>,
        /// The typed literal the claim states (a `time` such as `"T09:30"`, text,
        /// an amount), so a caller compares values by type, never by the label;
        /// `None` for an entity object.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub object_value: Option<StatementValue>,
        /// A value is reported only from a `Current` claim.
        pub state: ClaimState,
        /// `Negative`: the subject does not hold the value. A denied claim is
        /// never a member of a `singular`, `set` or `contested` answer, so render
        /// it as "not X" or hide it, never as the value held.
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        pub tier: TrustTier,
        pub confidence: f32,
        pub valid_from_unix_nanos: u64,
        pub valid_to_unix_nanos: u64,
        /// Ids of the memories that evidence this claim, decimal.
        pub evidence: Vec<String>,
    }
}

http_object! {
    /// One hit's typed-graph neighbourhood, present when the request set
    /// `include_graph`.
    ///
    /// Flat lists rather than a node/edge graph: these are the rows the
    /// extractor attached to this one memory, not a subgraph to traverse. Use
    /// `GET /v1/graph` for structure.
    #[derive(Clone, Debug)]
    pub struct RecallGraph {
        #[serde(default)]
        pub entities: Vec<serde_json::Value>,
        #[serde(default)]
        pub statements: Vec<serde_json::Value>,
        #[serde(default)]
        pub relations: Vec<RecallRelation>,
    }
}

http_object! {
    /// A relation incident to an entity mentioned by the recalled memory.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallRelation {
        pub from_name: Option<String>,
        pub predicate: String,
        pub to_name: Option<String>,
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        #[serde(deserialize_with = "object_shape::wire")]
        pub modality: Modality,
    }
}

http_object! {
    /// One source turn in a recalled exchange.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct ExchangeMember {
        pub memory_id: String,
        pub text: Option<String>,
        pub created_at: Option<CreatedAt>,
        pub assertion: Option<PromotedAssertion>,
        #[serde(deserialize_with = "ingested_at_nanos")]
        pub ingested_at: u64,
        #[serde(deserialize_with = "serde::Deserialize::deserialize")]
        pub creator: Option<String>,
        /// What the turn's attachments are described as, in the order they were
        /// supplied; empty when it has none or its text was withheld.
        #[serde(default, deserialize_with = "deserialize_bounded_rows::<_, _, 16>")]
        pub attachments: Vec<SourceAttachment>,
        pub matched: bool,
    }
}

/// Most claims one recall hit carries.
pub const MAX_RECALL_HIT_CLAIMS: usize = 6;
/// Most citing memories a claim lists.
pub const MAX_RECALL_CLAIM_SOURCES: usize = 3;
/// Most entity classes a claim's entity value carries.
pub const MAX_RECALL_VALUE_CLASSES: usize = 2;
/// Most graph paths one recall response carries.
pub const MAX_RECALL_PATHS: usize = 6;
/// Most relations one graph path crosses.
pub const MAX_RECALL_PATH_EDGES: usize = 8;
/// Most evidence memories one path edge lists.
pub const MAX_RECALL_EDGE_MEMORIES: usize = 2;

http_object! {
    /// An entity a recall claim or set names.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallEntityRef {
        /// The entity's UUID.
        pub id: String,
        /// The entity's canonical name; `null` when it is unnamed. The key is
        /// required.
        #[serde(deserialize_with = "Option::deserialize")]
        pub name: Option<String>,
        /// The entity's open, coarse kind (`person`, `place`, `thing` or a user
        /// label); `null` when no labelled evidence created it. The key is
        /// required.
        #[serde(deserialize_with = "Option::deserialize")]
        pub kind: Option<String>,
    }
}

http_object! {
    /// One claim a recalled memory evidences, attributed to its holder.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallHitClaim {
        /// The entity the claim is about or that holds the value; `None` when
        /// the subject is not a resolved entity.
        pub holder: Option<RecallEntityRef>,
        /// The subject as the citing memory spells it.
        pub subject_text: String,
        pub relation: RecallClaimRelation,
        pub value: RecallClaimValue,
        /// Whether the source affirms the claim or denies it.
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        /// Whether the claim is actual or qualified (intended, possible, ...).
        #[serde(deserialize_with = "object_shape::wire")]
        pub modality: Modality,
        pub kind: RecallClaimKind,
        /// The claim's absolute event time; `None` when it states none.
        pub event_at_unix_nanos: Option<u64>,
        /// Cited times of the supporting assertions, in source order.
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_RECALL_CLAIM_SOURCES>")]
        pub assertion_times: Vec<RecallCitedAssertionTime>,
        pub currency: RecallClaimCurrency,
        pub sources: RecallClaimSources,
    }
}

http_object! {
    /// The time one supporting assertion states and the byte range that cites it.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(deny_unknown_fields)]
    pub struct RecallCitedAssertionTime {
        pub assertion_id: AssertionId,
        #[serde(deserialize_with = "object_shape::wire")]
        pub citation: Span,
        pub time: RecallAssertionTime,
        pub recorded_at_unix_nanos: u64,
    }
}

http_object! {
    /// The time an assertion states on one clock.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(tag = "state", rename_all = "snake_case", deny_unknown_fields)]
    pub enum RecallAssertionTime {
        Unknown {
            #[serde(deserialize_with = "object_shape::wire")]
            axis: AssertionTimeAxis,
        },
        Stated {
            #[serde(deserialize_with = "object_shape::wire")]
            axis: AssertionTimeAxis,
            start: TimeBound,
            end: TimeBound,
            precision: TimePrecision,
            approximate: bool,
            anchor: RecallTimeAnchor,
        },
    }
}

http_object! {
    /// What positions the assertion's stated interval.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
    pub enum RecallTimeAnchor {
        Absolute {},
        SourceCreated {
            #[serde(deserialize_with = "Option::deserialize")]
            at: Option<TimePoint>,
        },
        SourceRecorded {
            #[serde(deserialize_with = "Option::deserialize")]
            at: Option<TimePoint>,
        },
        Assertion {
            ordinal: u32,
            #[serde(deserialize_with = "object_shape::wire")]
            relation: AnchorRelation,
        },
    }
}

http_object! {
    /// The relation a claim states, by its class.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "class", rename_all = "snake_case")]
    pub enum RecallClaimRelation {
        /// The holder has, owns or keeps the value.
        Holding { label: String },
        /// A property of the holder, with one value at a time or many.
        Property {
            label: String,
            cardinality: RecallPropertyCardinality,
        },
        /// A coined predicate sense.
        Sense { label: String },
        /// A predicate the space's schema declares.
        Declared { label: String },
        /// A class this build cannot name.
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// How many current values a property holds.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallPropertyCardinality {
        One,
        Many,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// The value a claim states, by its type.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "type", rename_all = "snake_case")]
    pub enum RecallClaimValue {
        /// A resolved entity and at most two of its classes (warfarin has class `anticoagulant`).
        Entity {
            entity: RecallEntityRef,
            #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_RECALL_VALUE_CLASSES>")]
            classes: Vec<String>,
        },
        /// Text the claim states as written.
        Literal { text: String },
        /// An exact decimal amount, or the range `value..=high`, in `unit`.
        Quantity {
            value: String,
            high: Option<String>,
            unit: Option<String>,
        },
        /// A stated time in its ISO 8601 / EDTF form.
        Time { stated: String },
        /// A value type this build cannot name.
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Whether a claim reports an event or a state.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallClaimKind {
        Event,
        State,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Whether a claim is in force when the recall runs.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallClaimCurrency {
        Current,
        /// Its validity window closed.
        Ended,
        /// A later claim in its cell displaced it.
        Superseded,
        /// Its cell is disputed and no claim in it is current.
        Contested,
        #[serde(other)]
        Unknown,
    }
}

/// How many memories cite a claim, with the first of them listed.
///
/// Lists exactly `min(count, MAX_RECALL_CLAIM_SOURCES)` sources; decoding
/// refuses any other number.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RecallClaimSources {
    count: u32,
    first: Vec<RecallClaimSource>,
}

validated_by! { RecallClaimSources => RecallClaimSourcesFields }

http_object! {
    struct RecallClaimSourcesFields {
        count: u32,
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_RECALL_CLAIM_SOURCES>")]
        first: Vec<RecallClaimSource>,
    }
}

impl TryFrom<RecallClaimSourcesFields> for RecallClaimSources {
    type Error = String;

    fn try_from(fields: RecallClaimSourcesFields) -> Result<Self, Self::Error> {
        let expected = usize::try_from(fields.count).map_or(MAX_RECALL_CLAIM_SOURCES, |count| {
            count.min(MAX_RECALL_CLAIM_SOURCES)
        });
        if fields.first.len() != expected {
            return Err(format!(
                "{} listed claim sources do not match a count of {}",
                fields.first.len(),
                fields.count
            ));
        }
        Ok(Self {
            count: fields.count,
            first: fields.first,
        })
    }
}

impl RecallClaimSources {
    /// How many memories cite the claim.
    #[must_use]
    pub const fn count(&self) -> u32 {
        self.count
    }

    /// The first citing memories, at most [`MAX_RECALL_CLAIM_SOURCES`].
    #[must_use]
    pub fn first(&self) -> &[RecallClaimSource] {
        &self.first
    }
}

http_object! {
    /// One memory that cites a claim.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallClaimSource {
        /// Decimal memory id.
        #[serde(deserialize_with = "decimal_memory_id")]
        pub memory_id: String,
        #[serde(deserialize_with = "Option::deserialize")]
        pub session_ordinal: Option<u64>,
    }
}

/// A set: the members one holder has under the spans its cue bound.
/// Members satisfy every span not marked `relaxed`. `total` counts every
/// member found. An untruncated set lists every member and every occurrence
/// of each member. A truncated set may omit members or occurrences.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RecallSet {
    holder: RecallEntityRef,
    spans: Vec<RecallSetSpan>,
    members: Vec<RecallSetMember>,
    total: u32,
    truncation: Option<RecallSetTruncation>,
}

validated_by! { RecallSet => RecallSetFields }

http_object! {
    struct RecallSetFields {
        holder: RecallEntityRef,
        spans: Vec<RecallSetSpan>,
        members: Vec<RecallSetMember>,
        total: u32,
        #[serde(deserialize_with = "Option::deserialize")]
        truncation: Option<RecallSetTruncation>,
    }
}

impl TryFrom<RecallSetFields> for RecallSet {
    type Error = String;

    fn try_from(fields: RecallSetFields) -> Result<Self, Self::Error> {
        let members = fields.members.len();
        let total = fields.total as usize;
        let truncated = fields.truncation.is_some();
        if total < members || (!truncated && total != members) {
            return Err(format!(
                "a set total of {total} disagrees with {members} members (truncated: {truncated})"
            ));
        }
        if !truncated {
            for member in &fields.members {
                let total = member.occurrence_total() as usize;
                let listed = member.occurrences().len();
                if total != listed {
                    return Err(format!(
                        "an untruncated set member has an occurrence total of {total} but lists {listed}"
                    ));
                }
            }
        }
        Ok(Self {
            holder: fields.holder,
            spans: fields.spans,
            members: fields.members,
            total: fields.total,
            truncation: fields.truncation,
        })
    }
}

impl RecallSet {
    #[must_use]
    pub fn holder(&self) -> &RecallEntityRef {
        &self.holder
    }

    /// Every span the cue bound for the holder, in cue order.
    #[must_use]
    pub fn spans(&self) -> &[RecallSetSpan] {
        &self.spans
    }

    #[must_use]
    pub fn members(&self) -> &[RecallSetMember] {
        &self.members
    }

    #[must_use]
    pub fn total(&self) -> u32 {
        self.total
    }

    /// Why members or occurrences were cut, if any.
    #[must_use]
    pub fn truncation(&self) -> Option<RecallSetTruncation> {
        self.truncation
    }
}

http_object! {
    /// Why a set lists fewer members, or a member fewer occurrences, than it
    /// has: `budget` when the response's byte budget was spent (`total` is
    /// exact), `deadline` when the request deadline stopped the read (`total` is
    /// a lower bound). A deadline outranks the budget.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallSetTruncation {
        Budget,
        Deadline,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// One cue span of a set and its bound readings.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallSetSpan {
        pub readings: Vec<RecallSetReading>,
        /// True only after a complete check finds no admitted member satisfying
        /// this span together with the kept spans.
        pub relaxed: bool,
        /// The holder's occurrences under the span's readings; the key is absent
        /// for holdings and facts, and an explicit `null` is refused.
        #[serde(default, deserialize_with = "span_occurrences")]
        pub occurrences: Option<RecallSetOccurrences>,
    }
}

http_object! {
    /// What the holder's occurrences under a span count.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct RecallSetOccurrences {
        /// Distinct occurrences, each counted once however often it was told.
        pub occurrences: u32,
        /// Repeating happenings told under the span ("every morning"): when any
        /// is listed, the number of occurrences is open-ended.
        pub open_ended: u32,
        /// Occurrences only their telling keeps apart from an earlier one: told
        /// in another conversation window with no overlapping stated day, so
        /// each is possibly a restatement.
        pub possibly_restated: u32,
    }
}

http_object! {
    /// One way a span's words bound.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallSetReading {
        /// The relation, class or holds label read.
        pub label: String,
        pub kind: RecallSetReadingKind,
    }
}

http_object! {
    /// How a reading binds: `relation` reads the holder's claims under a
    /// relation with the holder as subject, `relation_of` the claims under a
    /// relation whose object is the holder (the members are their subjects),
    /// `class` the holder's values of one entity class, `holds` everything the
    /// holder holds.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallSetReadingKind {
        Relation,
        RelationOf,
        Class,
        Holds,
        #[serde(other)]
        Unknown,
    }
}

/// One member of a set and where it occurred. `occurrence_total` counts
/// every occurrence the reader may see; `occurrences` lists the earliest of
/// them, as many as fit the budget.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct RecallSetMember {
    claim: RecallHitClaim,
    role: RecallMemberRole,
    occurrences: Vec<RecallSetOccurrence>,
    occurrence_total: u32,
    evidence: RecallMemberEvidence,
}

validated_by! { RecallSetMember => RecallSetMemberFields }

http_object! {
    struct RecallSetMemberFields {
        claim: RecallHitClaim,
        role: RecallMemberRole,
        occurrences: Vec<RecallSetOccurrence>,
        occurrence_total: u32,
        evidence: RecallMemberEvidence,
    }
}

impl TryFrom<RecallSetMemberFields> for RecallSetMember {
    type Error = String;

    fn try_from(fields: RecallSetMemberFields) -> Result<Self, Self::Error> {
        let listed = fields.occurrences.len();
        let total = fields.occurrence_total as usize;
        if total < listed {
            return Err(format!(
                "an occurrence total of {total} is below the {listed} occurrences listed"
            ));
        }
        if let RecallMemberEvidence::Quote { memory_id, text } = &fields.evidence {
            if let Some(text) = text {
                let bytes = text.len();
                if bytes > MAX_OCCURRENCE_QUOTE_BYTES {
                    return Err(format!(
                        "a set quote of {bytes} bytes exceeds {MAX_OCCURRENCE_QUOTE_BYTES} bytes"
                    ));
                }
            }
            if !fields.occurrences.iter().any(|o| &o.memory_id == memory_id) {
                return Err(
                    "a set member's quote must come from one of its listed occurrences".to_owned(),
                );
            }
        }
        Ok(Self {
            claim: fields.claim,
            role: fields.role,
            occurrences: fields.occurrences,
            occurrence_total: fields.occurrence_total,
            evidence: fields.evidence,
        })
    }
}

impl RecallSetMember {
    #[must_use]
    pub fn claim(&self) -> &RecallHitClaim {
        &self.claim
    }

    #[must_use]
    pub fn role(&self) -> RecallMemberRole {
        self.role
    }

    #[must_use]
    pub fn occurrences(&self) -> &[RecallSetOccurrence] {
        &self.occurrences
    }

    #[must_use]
    pub fn occurrence_total(&self) -> u32 {
        self.occurrence_total
    }

    #[must_use]
    pub fn evidence(&self) -> &RecallMemberEvidence {
        &self.evidence
    }
}

http_object! {
    /// Which end of its claim a member holds: `object` when the member is what
    /// the holder has, `subject` when the holder is the claim's object.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallMemberRole {
        Object,
        Subject,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Where a member's words can be read, by `type`: `hit` names the
    /// zero-based `rank` of the page hit whose memory tells the member; `quote`
    /// quotes a memory telling it, one of the member's listed occurrences.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "type", rename_all = "snake_case")]
    pub enum RecallMemberEvidence {
        Hit {
            rank: u32,
        },
        Quote {
            /// Decimal memory id.
            #[serde(deserialize_with = "decimal_memory_id")]
            memory_id: String,
            /// The cited text, at most 160 UTF-8 bytes; `null` when the request
            /// set `include_text` to false.
            #[serde(deserialize_with = "Option::deserialize")]
            text: Option<String>,
        },
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// One occurrence of a set member: a citing memory on one day, or one
    /// undated citing memory.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallSetOccurrence {
        /// Decimal memory id.
        #[serde(deserialize_with = "decimal_memory_id")]
        pub memory_id: String,
        #[serde(deserialize_with = "Option::deserialize")]
        pub session_ordinal: Option<u64>,
        /// The claim's event time, else when the citing memory happened as its
        /// source says (a zone-less calendar time read as UTC); `null` when
        /// neither is known.
        #[serde(deserialize_with = "Option::deserialize")]
        pub at_unix_nanos: Option<u64>,
    }
}

/// One discovery or checked path through a chain of relations from a bound
/// subject. A checked path carries one admitted source from the response per edge.
///
/// A complete path answers with the far end of its last edge. A partial path
/// answers nothing and lists exactly the `reached` edges it crossed; only a
/// path stopped by [`RecallPathStop::KindMismatch`] reaches every relation
/// and still answers nothing. Decoding refuses a path whose completion
/// disagrees with its edges or answer.
#[derive(Clone, Debug, PartialEq)]
pub struct RecallPath {
    anchor: RecallPathAnchor,
    edges: Vec<RecallPathEdge>,
    answer: Option<RecallClaimValue>,
    completion: RecallPathCompletion,
    score: f32,
    truncated_steps: u8,
}

validated_by! { RecallPath => RecallPathFields }

http_object! {
    struct RecallPathFields {
        anchor: RecallPathAnchor,
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_RECALL_PATH_EDGES>")]
        edges: Vec<RecallPathEdge>,
        answer: Option<RecallClaimValue>,
        completion: RecallPathCompletion,
        score: f32,
        truncated_steps: u8,
    }
}

impl TryFrom<RecallPathFields> for RecallPath {
    type Error = String;

    fn try_from(fields: RecallPathFields) -> Result<Self, Self::Error> {
        let consistent = match fields.completion {
            RecallPathCompletion::Complete => {
                fields.edges.last().map(|edge| &edge.to) == fields.answer.as_ref()
                    && fields.answer.is_some()
            }
            RecallPathCompletion::Partial { reached, of, stop } => {
                fields.answer.is_none()
                    && usize::from(reached) == fields.edges.len()
                    && (reached < of || (reached == of && stop == RecallPathStop::KindMismatch))
            }
            RecallPathCompletion::Unknown => true,
        };
        if !consistent || usize::from(fields.truncated_steps) > fields.edges.len() {
            return Err("a path's completion disagrees with its edges or answer".to_owned());
        }
        Ok(Self {
            anchor: fields.anchor,
            edges: fields.edges,
            answer: fields.answer,
            completion: fields.completion,
            score: fields.score,
            truncated_steps: fields.truncated_steps,
        })
    }
}

impl RecallPath {
    /// The subject the path starts from.
    #[must_use]
    pub fn anchor(&self) -> &RecallPathAnchor {
        &self.anchor
    }

    /// The relations the path crossed, in order; at most
    /// [`MAX_RECALL_PATH_EDGES`].
    #[must_use]
    pub fn edges(&self) -> &[RecallPathEdge] {
        &self.edges
    }

    /// The far end of the last edge of a complete path; `None` for a partial
    /// one.
    #[must_use]
    pub fn answer(&self) -> Option<&RecallClaimValue> {
        self.answer.as_ref()
    }

    /// Whether the path took every relation of the chain.
    #[must_use]
    pub const fn completion(&self) -> RecallPathCompletion {
        self.completion
    }

    /// For discovery, the product of edge weights measures evidence support.
    /// A checked path has score zero because its proof is unranked.
    #[must_use]
    pub const fn score(&self) -> f32 {
        self.score
    }

    /// Edges read from a relation range with more rows than the walk's share.
    #[must_use]
    pub const fn truncated_steps(&self) -> u8 {
        self.truncated_steps
    }
}

http_object! {
    /// The subject a path starts from.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallPathAnchor {
        pub entity: RecallEntityRef,
        /// The position of the query's subject operand the anchor binds.
        pub operand: u8,
        /// The query's subject named several entities and this is one of them;
        /// an answer reached from it is not certain.
        pub ambiguous: bool,
    }
}

http_object! {
    /// One relation a path crossed: `from` is the end the path entered at, `to` the
    /// end it left by.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallPathEdge {
        pub evidence: RecallPathEdgeEvidence,
        pub relation: RecallClaimRelation,
        pub direction: RecallPathDirection,
        pub from: RecallEntityRef,
        pub to: RecallClaimValue,
        /// The first admitted memories citing the claim, in source order; empty
        /// for a claim stated directly.
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_RECALL_EDGE_MEMORIES>")]
        pub memories: Vec<RecallPathMemory>,
    }
}

http_object! {
    /// The evidence that licenses one traversal step.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
    pub enum RecallPathEdgeEvidence {
        Claim { statement_id: String },
        AssertionRelation(Box<RecallAssertionPathEdge>),
    }
}

http_object! {
    /// Which roles the two ends of a relation fill in its supporting assertion.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(deny_unknown_fields)]
    pub struct RecallAssertionPathEdge {
        pub relation_id: String,
        #[serde(deserialize_with = "object_shape::wire")]
        pub from_role: RelationRole,
        #[serde(deserialize_with = "object_shape::wire")]
        pub to_role: RelationRole,
        pub time: RecallAssertionTime,
    }
}

http_object! {
    /// Which end of an edge's claim the path entered from.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallPathDirection {
        /// `from` is the claim's subject and `to` its object.
        Forward,
        /// `from` is the claim's object and `to` its subject.
        Backward,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// A memory that evidences a path edge.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RecallPathMemory {
        /// Decimal memory id.
        #[serde(deserialize_with = "decimal_memory_id")]
        pub memory_id: String,
        /// The cited text, at most 160 UTF-8 bytes; `None` when the memory's text
        /// could not be read or the request set [`RecallInput::include_text`] to
        /// false. The key is always present.
        #[serde(deserialize_with = "path_quote")]
        pub quote: Option<String>,
    }
}

http_object! {
    /// Whether a path took every relation of the chain.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(tag = "state", rename_all = "snake_case")]
    pub enum RecallPathCompletion {
        Complete,
        /// `reached` of the chain's `of` relations, then `stop`.
        Partial {
            reached: u8,
            of: u8,
            stop: RecallPathStop,
        },
        /// A completion this build cannot name.
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// Why a walk stopped before a path took every relation of the chain.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallPathStop {
        /// The request's deadline came before the next read.
        Deadline,
        /// The recall's graph row allowance was spent.
        Rows,
        /// No live claim continues the path.
        NoEdge,
        /// The path's last entity is not of the class the query asks for.
        KindMismatch,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// A part of a recall response's evidence.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum RecallTraceEvidencePart {
        /// The claims on the hits.
        Claims,
        /// The response's sets.
        Sets,
        #[serde(other)]
        Unknown,
    }
}

http_object! {
    /// One recalled memory.
    ///
    /// `RecallResult::memories` keeps Brain's order. `fused_score` descending
    /// leads it, but the reranker, a diversity pass for list questions and
    /// off-topic graph-only hits can reorder it, so `fused_score` is not
    /// monotonic down the list.
    #[derive(Clone, Debug)]
    pub struct MemoryResult {
        #[serde(deserialize_with = "serde::Deserialize::deserialize")]
        pub creator: Option<String>,
        pub memory_id: String,
        pub text: String,
        /// What the memory's attachments are described as, in the order they
        /// were supplied; recall searches them with the text. Empty when it has
        /// none.
        #[serde(default, deserialize_with = "deserialize_bounded_rows::<_, _, 16>")]
        pub attachments: Vec<SourceAttachment>,
        /// Cosine similarity between the query and this memory from the semantic
        /// lane. `0` for a hit found outside the semantic lane. It never decides
        /// the order.
        pub similarity_score: f32,
        /// Reciprocal-rank fusion of every retriever lane that found the hit: the
        /// primary ranking score, higher first. An unbounded sum, not a
        /// probability. Always present.
        pub fused_score: f32,
        /// The cross-encoder reranker's raw score for this hit; `None` when the
        /// reranker did not score it (it did not run, or the hit was outside its
        /// window).
        pub rerank_score: Option<f32>,
        pub confidence: f32,
        /// The memory's salience at the read time.
        pub salience_now: f32,
        pub kind: MemoryKind,
        #[serde(deserialize_with = "ingested_at_nanos")]
        pub ingested_at: u64,
        /// What this memory is connected to. Present only when the request set
        /// `include_graph`; omitted entirely otherwise, so a caller that did not
        /// ask sees the response it always saw.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub graph: Option<RecallGraph>,
        /// The space the memory lives in, by the id the deployment names it
        /// with; `None` for a namespace-scoped hit whose space has no name the
        /// caller can use.
        pub space_id: Option<String>,
        /// Canonical decimal string on the wire; `None` (JSON `null`) for a
        /// sessionless memory.
        #[serde(deserialize_with = "decimal_u64_opt")]
        pub session_id: Option<u64>,
        /// Outgoing memory edges; `None` unless the request set
        /// [`RecallInput::include_edges`].
        pub edges: Option<Vec<RecallEdge>>,
        /// The retriever lanes that found this hit.
        pub contributing_retrievers: Vec<RetrieverName>,
        /// The claims this memory evidences that helped retrieve it, each
        /// attributed to its holder; at most [`MAX_RECALL_HIT_CLAIMS`], empty when
        /// none did.
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_RECALL_HIT_CLAIMS>")]
        pub claims: Vec<RecallHitClaim>,
        pub exchange: Vec<ExchangeMember>,
        pub salience_initial: f32,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub lsn: u64,
        pub flags: u32,
        pub consolidated_at_unix_nanos: Option<u64>,
        pub created_at: Option<CreatedAt>,
        pub assertion: Option<PromotedAssertion>,
        pub edges_out_count: u32,
        pub edges_in_count: u32,
    }
}

http_object! {
    /// The outcome of a checked relationship read.
    #[derive(Clone, Debug)]
    #[serde(tag = "state", rename_all = "snake_case", deny_unknown_fields)]
    pub enum RecallCheckedAnswer {
        Value { row: RecallCheckedRow },
        List {
            #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, { crate::wire::types::MAX_CHECKED_ROWS }>")]
            rows: Vec<RecallCheckedRow>,
        },
        Count {
            #[serde(deserialize_with = "decimal_u64")]
            count: u64,
            #[serde(deserialize_with = "decimal_memory_ids")]
            sources: Vec<String>,
        },
        Absent {},
        Ambiguous {},
        Incomplete {
            #[serde(deserialize_with = "object_shape::wire")]
            reason: CheckedStopWire,
        },
    }
}

http_object! {
    /// A checked value and the decimal memory IDs that cite it.
    #[derive(Clone, Debug)]
    #[serde(deny_unknown_fields)]
    pub struct RecallCheckedRow {
        pub value: RecallCheckedValue,
        #[serde(deserialize_with = "decimal_memory_ids")]
        pub sources: Vec<String>,
    }
}

http_object! {
    /// A checked value in its declared representation.
    #[derive(Clone, Debug)]
    #[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
    pub enum RecallCheckedValue {
        Claim { value: RecallClaimValue },
        Boolean { value: bool },
        Statement { value: StatementObject },
    }
}

http_object! {
    /// `recall` result.
    #[derive(Clone, Debug)]
    pub struct RecallResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// The shape of the answer: `singular`, `set`, `contested`, `scalar`,
        /// `empty`, `passages`, or `unknown` from a server this build cannot
        /// name.
        ///
        /// A claim shape is reachable only when the request declares
        /// [`RecallInput::resolved_cell`]; without one the answer is `passages`.
        /// `empty` means a declared cell held no claim in force, which is a
        /// different answer from `passages` with no memories.
        pub shape: String,
        /// Whether every memory the answer rests on is in `memories`.
        ///
        /// False means *this is the answer and I could not show you all of it*: a
        /// filter, the result bound, the token budget or a declining retriever
        /// lane removed evidence. For a `passages` answer the returned set IS the
        /// evidence, so any drop makes it false — most often because
        /// `max_results` cut a longer list. It never changes the shape.
        pub evidence_complete: bool,
        /// Whether a `passages` answer found anything that answers the query:
        /// `no_match` (no memories) is a different answer from an empty space,
        /// which is `unjudged`.
        pub relevance: Relevance,
        /// Whether the entities the query names hold the facts that answer it.
        /// `None` when the recall did not check: a cell, event or scalar answer,
        /// or a query that names no known entity.
        #[serde(default)]
        pub premise: Option<RecallPremise>,
        pub memories: Vec<MemoryResult>,
        /// Whether the shape was not declared, honoured as asked, or displaced by
        /// the cell's truth state.
        pub shape_disposition: ShapeDisposition,
        /// Why an `empty` answer is empty; absent for every other shape.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub empty_reason: Option<EmptyReason>,
        /// The claim state that left the cell with no current claim.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub emptied_by_state: Option<ClaimState>,
        /// The cell the answer was resolved against.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub cell: Option<RecallCell>,
        /// The answer's claims; empty for `passages`.
        pub claims: Vec<RecallClaim>,
        /// What each holder the query binds has under the spans its cue bound.
        /// These sets come from the final frame and are bounded by the response byte budget.
        pub sets: Vec<RecallSet>,
        /// Discovery paths or one complete checked path from the final frame,
        /// at most [`MAX_RECALL_PATHS`]. Discovery lists complete paths before
        /// partial ones, each group by descending score.
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_RECALL_PATHS>")]
        pub paths: Vec<RecallPath>,
        /// The checked relationship result, or `None` when none was returned.
        #[serde(deserialize_with = "Option::deserialize")]
        pub checked_answer: Option<RecallCheckedAnswer>,
        /// Cursor for the next page of a `set` answer's claims, lowercase hex;
        /// `None` when this page completes the cell.
        #[serde(default)]
        pub claims_next_cursor: Option<String>,
        pub is_final: bool,
        pub cumulative_count: u32,
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub estimated_remaining: Option<u32>,
        /// The read-pipeline trace, present when `include_trace` was requested.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub trace: Option<Box<RecallTrace>>,
        /// The space's settled watermark when the read started: every write at or
        /// below it is fully visible to this read (meaning, links, facts). A
        /// memory matched by text can be newer. Canonical decimal string on the
        /// wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub settled_through_lsn: u64,
        /// The space's newest accepted write when the read started. Canonical
        /// decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub accepted_write_lsn: u64,
        /// The part of the read pipeline this answer was read without; `None`
        /// when the recall ran whole.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub degraded: Option<RecallDegraded>,
    }
}

// --- forget ----------------------------------------------------------------

/// `forget` input.
#[derive(Clone, Debug, Serialize)]
pub struct ForgetInput {
    pub memory_id: String,
    #[serde(skip_serializing_if = "is_false")]
    pub hard: bool,
}

http_object! {
    /// `forget` result.
    #[derive(Clone, Debug)]
    pub struct ForgetResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub memory_id: String,
        pub was_already_forgotten: bool,
        pub edges_removed: u32,
        /// Restore deadline in Unix nanoseconds, when the memory can be restored.
        pub restore_until: Option<u64>,
    }
}

// --- link / unlink ---------------------------------------------------------

/// `link` input.
#[derive(Clone, Debug, Serialize)]
pub struct LinkInput {
    pub source: String,
    pub target: String,
    pub kind: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub weight: Option<f32>,
}

http_object! {
    /// `link` result.
    #[derive(Clone, Debug)]
    pub struct LinkResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub source: String,
        pub target: String,
        pub kind: String,
        pub weight: f32,
        pub created_at_unix_nanos: u64,
        pub already_existed: bool,
    }
}

/// `unlink` input.
#[derive(Clone, Debug, Serialize)]
pub struct UnlinkInput {
    pub source: String,
    pub target: String,
    pub kind: String,
}

http_object! {
    /// `unlink` result.
    #[derive(Clone, Debug)]
    pub struct UnlinkResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub source: String,
        pub target: String,
        pub kind: String,
        pub removed: bool,
    }
}

// --- plan / reason ---------------------------------------------------------

/// A plan/reason endpoint: `text` or `memory_id`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct Endpoint {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub memory_id: Option<String>,
}

impl Endpoint {
    /// An endpoint from free text.
    #[must_use]
    pub fn text(text: impl Into<String>) -> Self {
        Self {
            text: Some(text.into()),
            memory_id: None,
        }
    }

    /// An endpoint from an existing memory id.
    #[must_use]
    pub fn memory(memory_id: impl Into<String>) -> Self {
        Self {
            text: None,
            memory_id: Some(memory_id.into()),
        }
    }
}

/// `plan` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct PlanInput {
    pub start: Endpoint,
    pub goal: Endpoint,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_steps: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_wall_time_ms: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_branches: Option<u32>,
    /// `auto` (the default), `a_star`, `mcts` or `attractor_rollout`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub strategy: Option<String>,
    /// Return the engine's search trace as `trace` on the result.
    ///
    /// Off by default and free when off — the engine builds it only when the
    /// request asks. Mirrors `recall`'s `include_trace`, and like it, the
    /// trace reports everything considered rather than only what came back,
    /// so it is for diagnosing one answer rather than for leaving on.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_trace: Option<bool>,
}

http_object! {
    /// One planned step.
    #[derive(Clone, Debug)]
    pub struct PlanStep {
        pub step_index: u32,
        pub memory_id: String,
        pub text: String,
        pub transition_kind: String,
        pub confidence: f32,
        pub estimated_distance_to_goal: f32,
    }
}

http_object! {
    /// `plan` result.
    #[derive(Clone, Debug)]
    pub struct PlanResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub steps: Vec<PlanStep>,
        /// How the search ended — whether it reached the goal, exhausted a
        /// budget, or found nothing. A budget-limited result is a real answer
        /// and not an error, so the distinction is only visible here.
        #[serde(default)]
        pub status: Option<String>,
        /// The search trace as a JSON **string**, present only when
        /// `include_trace` was asked for. A string rather than a parsed value
        /// because its ids are 128-bit integers that a JSON number would round;
        /// parse it with a big-integer-safe reader.
        #[serde(default)]
        pub trace: Option<String>,
    }
}

/// `reason` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ReasonInput {
    pub observation: Endpoint,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub depth: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub confidence_threshold: Option<f32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_inferences: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub budget_wall_time_ms: Option<u32>,
    /// Return the engine's search trace as `trace` on the result.
    ///
    /// Off by default and free when off — the engine builds it only when the
    /// request asks. Mirrors `recall`'s `include_trace`, and like it, the
    /// trace reports everything considered rather than only what came back,
    /// so it is for diagnosing one answer rather than for leaving on.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_trace: Option<bool>,
}

http_object! {
    /// One inference step.
    #[derive(Clone, Debug)]
    pub struct InferenceStep {
        pub step_index: u32,
        pub claim: String,
        pub supporting_memories: Vec<String>,
        pub contradicting_memories: Vec<String>,
        pub confidence: f32,
        pub inference_kind: String,
    }
}

http_object! {
    /// `reason` result.
    #[derive(Clone, Debug)]
    pub struct ReasonResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub inferences: Vec<InferenceStep>,
        /// How the search ended — whether it reached the goal, exhausted a
        /// budget, or found nothing. A budget-limited result is a real answer
        /// and not an error, so the distinction is only visible here.
        #[serde(default)]
        pub status: Option<String>,
        /// The search trace as a JSON **string**, present only when
        /// `include_trace` was asked for. A string rather than a parsed value
        /// because its ids are 128-bit integers that a JSON number would round;
        /// parse it with a big-integer-safe reader.
        #[serde(default)]
        pub trace: Option<String>,
    }
}

// --- identity --------------------------------------------------------------

http_object! {
    /// Resolved permission flags.
    #[derive(Clone, Debug)]
    pub struct Permissions {
        pub can_encode: bool,
        pub can_recall: bool,
        pub can_plan: bool,
        pub can_reason: bool,
        pub can_forget: bool,
        pub can_admin: bool,
        /// Authorizes the operations that move a claim's currency — on this
        /// surface, `retract_statement`.
        ///
        /// Necessary and not sufficient: each such operation also requires the
        /// acting identity's trust tier to be at least the highest tier present
        /// in the contest, which a connection-level flag cannot express. A caller
        /// holding it can still be refused a particular statement.
        pub can_resolve: bool,
    }
}

http_object! {
    /// `whoami` result.
    #[derive(Clone, Debug)]
    pub struct Whoami {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub namespace: String,
        /// The id the deployment names the space by; a request may send it back
        /// to address the same space.
        pub space_id: String,
        /// The space's human-readable name: its slug where the deployment has
        /// slugs, otherwise equal to `space_id`.
        pub space: String,
        pub permissions: Permissions,
    }
}

http_object! {
    /// `capabilities` result.
    #[derive(Clone, Debug)]
    pub struct Capabilities {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub rerank: bool,
        pub llm_extractor: bool,
        pub classifier_extractor: bool,
        pub pattern_extractor: bool,
        pub schema_namespaces: Vec<String>,
        pub vector_dim: u16,
    }
}

// --- memories: list / inspect ----------------------------------------------
//
// Every query field below is an `Option` that skips when `None`, including the
// ones the edge declares as plain `bool`/`String` with a `#[serde(default)]`.
// An omitted query param is what asks for the edge's default; sending
// `include_tombstoned=false` and omitting it are the same thing today, but a
// field whose default is a *named function* (`only_current`,
// `follow_supersession` — both default to `true`) is not, and a client that
// cannot send `false` cannot ask those questions at all. One rule for all
// query fields is cheaper to hold than a per-field one.

/// Filters for a page of memories in the selected space.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MemoryListQuery {
    /// Page size from 1 to 100. Defaults to 50.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Opaque continuation from a page with the same filters and sort.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub dir: Option<MemoryListDir>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub sort: Option<MemoryListSort>,
    /// Literal lexical search, including the speaker field.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub q: Option<String>,
    /// Comma-separated memory kind names.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kinds: Option<String>,
    /// Defaults to current memories.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub state: Option<MemoryListState>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub pipeline: Option<MemoryListPipeline>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub speaker: Option<String>,
    /// Entity UUID.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub entity: Option<String>,
    /// Canonical decimal string on the wire.
    #[serde(
        skip_serializing_if = "Option::is_none",
        serialize_with = "as_decimal_opt"
    )]
    pub session: Option<u64>,
    /// Comma-separated decimal memory IDs, up to 100.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ids: Option<String>,
    /// Lower ingestion-time bound in Unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ingested_from: Option<u64>,
    /// Upper ingestion-time bound in Unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ingested_to: Option<u64>,
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "state", rename_all = "snake_case")]
    pub enum MemoryLifecycle {
        Current,
        Superseded {
            superseded_by: String,
        },
        Forgotten {
            forgotten_at: u64,
            restore_until: Option<u64>,
        },
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryPipelineStage {
        Embedding,
        Extraction,
        EntityResolution,
        StatementIndexing,
        LexicalPublication,
        StatementVectors,
        AutoEdges,
        TemporalEdges,
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryPipelineFailureCause {
        PermanentProviderFailure,
        RetryExhausted,
        PublicationFailed,
        InvalidData,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "state", rename_all = "snake_case")]
    pub enum MemoryPipelineSummary {
        Settled,
        Processing {
            stage: Option<MemoryPipelineStage>,
        },
        Failed {
            stage: MemoryPipelineStage,
            cause: MemoryPipelineFailureCause,
        },
        Unknown {
            reason: UnknownReason,
        },
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct MemoryRowCounts {
        pub statements: u64,
        pub entities: u64,
        /// Number of Person entities the memory produced.
        pub people: u64,
        pub relations: u64,
        pub links_in: u64,
        pub links_out: u64,
    }
}

http_object! {
    /// One memory in a `memory_list` page.
    #[derive(Clone, Debug)]
    pub struct MemoryListItem {
        pub memory_id: String,
        pub text: String,
        pub kind: MemoryKind,
        pub speaker: Option<String>,
        pub space_id: String,
        /// Canonical decimal string on the wire; `None` (JSON `null`) for a
        /// sessionless memory.
        #[serde(deserialize_with = "decimal_u64_opt")]
        pub session_id: Option<u64>,
        pub session_ordinal: Option<u64>,
        pub lifecycle: MemoryLifecycle,
        #[serde(deserialize_with = "ingested_at_nanos")]
        pub ingested_at: u64,
        /// Source creation time at its stated precision.
        #[serde(default)]
        pub created_at: Option<CreatedAt>,
        pub salience_now: f32,
        pub salience_initial: f32,
        pub counts: Known<MemoryRowCounts>,
        pub pipeline: MemoryPipelineSummary,
        #[serde(default)]
        pub source: Option<MemorySource>,
    }
}

http_object! {
    /// Attribution stored with a memory.
    #[derive(Clone)]
    pub struct MemorySource {
        #[serde(default)]
        pub client_request_id: Option<String>,
        #[serde(default)]
        pub key_id: Option<String>,
    }
}

impl std::fmt::Debug for MemorySource {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        f.debug_struct("MemorySource")
            .field("client_request_id", &self.client_request_id)
            .finish_non_exhaustive()
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "exactness", rename_all = "snake_case")]
    pub enum MemoryTotal {
        Exact {
            #[serde(deserialize_with = "deserialize_memory_total_value")]
            value: u64,
        },
        Estimate {
            #[serde(deserialize_with = "deserialize_memory_total_value")]
            value: u64,
        },
        Unknown,
    }
}

fn deserialize_memory_total_value<'de, D: serde::Deserializer<'de>>(
    decoder: D,
) -> Result<u64, D::Error> {
    u64::deserialize(decoder)
        .map_err(|error| serde::de::Error::custom(format!("meta.total.value: {error}")))
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryListMeta {
        /// An empty page may still carry a continuation.
        pub next_cursor: Option<String>,
        pub total: MemoryTotal,
        /// Creation time reached when the page's scan budget ran out.
        pub scanned_through: Option<u64>,
    }
}

http_object! {
    /// One cursor page of memories.
    #[derive(Clone, Debug)]
    pub struct MemoryListPage {
        /// Brain-assigned request identifier from the response header.
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        pub receipt: Option<HttpReceipt>,
        pub data: Vec<MemoryListItem>,
        pub meta: MemoryListMeta,
    }
}

http_object! {
    /// The stored detail of one memory in the selected space.
    #[derive(Clone, Debug)]
    pub struct MemoryDetail {
        /// Canonical decimal string on the wire.
        pub memory_id: String,
        pub text: String,
        pub kind: MemoryKind,
        pub speaker: Option<String>,
        pub space_id: String,
        /// Canonical decimal string on the wire; `None` (JSON `null`) for a
        /// sessionless memory.
        #[serde(deserialize_with = "decimal_u64_opt")]
        pub session_id: Option<u64>,
        pub session_ordinal: Option<u64>,
        pub lifecycle: MemoryLifecycle,
        #[serde(deserialize_with = "ingested_at_nanos")]
        pub ingested_at: u64,
        /// Source creation time at its stated precision.
        #[serde(default)]
        pub created_at: Option<CreatedAt>,
        pub salience_now: f32,
        pub salience_initial: f32,
        pub counts: Known<MemoryRowCounts>,
        pub text_len: u32,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub lsn: u64,
        pub stored_at: u64,
        /// Canonical decimal string on the wire when present.
        pub supersedes: Option<String>,
        /// Canonical decimal string on the wire when present.
        pub superseded_by: Option<String>,
        pub restore_until: Option<u64>,
        pub pipeline: Option<MemoryPipelineDetail>,
        pub source: Option<MemorySource>,
    }
}

http_object! {
    /// Stage progress for one memory.
    #[derive(Clone, Debug)]
    pub struct MemoryPipelineDetail {
        /// The attempt ended with all required work complete.
        pub settled: bool,
        /// The attempt ended with nothing outstanding and a failed stage; only an
        /// operator repair continues the write.
        pub halted: bool,
        pub stages: Vec<MemoryPipelineStageRecord>,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryPipelineStageRecord {
        pub stage: MemoryPipelineStage,
        #[serde(flatten)]
        pub state: MemoryPipelineStageState,
        pub attempt: u64,
        pub at: Option<u64>,
        /// When the stage became runnable in this attempt; `at - queued_at` is
        /// its span, waiting included. `None` when no queue time was recorded.
        #[serde(default)]
        pub queued_at: Option<u64>,
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(tag = "state", rename_all = "snake_case")]
    pub enum MemoryPipelineStageState {
        Queued,
        Started,
        Retrying,
        Completed,
        Failed { cause: MemoryPipelineFailureCause },
        Skipped,
    }
}

/// Pagination for the history of one memory.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MemoryHistoryQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryHistoryPage {
        pub data: Vec<MemoryHistoryEntry>,
        pub meta: MemoryHistoryMeta,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryHistoryEntry {
        pub at: u64,
        pub change: MemoryHistoryChange,
        /// Identifier of the changed object.
        pub object_id: Option<String>,
        /// Canonical decimal string on the wire when present.
        pub by_memory: Option<String>,
        /// The subject a `Subject` change acted as.
        pub actor: Option<String>,
        /// Who made the change; `None` when none was recorded.
        #[serde(default)]
        pub actor_kind: Option<MemoryHistoryActorKind>,
    }
}

http_object! {
    /// Who made a memory history change.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryHistoryActorKind {
        /// Brain's extraction derived the change from the memory's text.
        Extraction,
        /// A caller's write; `actor` names the subject it acted as.
        Subject,
    }
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryHistoryChange {
        Stored,
        FactAdded,
        FactSuperseded,
        FactRetracted,
        RelationAdded,
        RelationSuperseded,
        Linked,
        Unlinked,
        Superseded,
        Forgotten,
        Restored,
        Reextracted,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryHistoryMeta {
        pub next_cursor: Option<String>,
        pub truncated_before: Option<u64>,
    }
}

/// Group selection and pagination for related memories.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MemoryRelatedQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub group: Option<MemoryRelatedGroupKind>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum MemoryRelatedGroupKind {
        SharedEntity,
        SharedRelation,
        Contradicts,
        Supersedes,
        SupersededBy,
        SameExchange,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryRelatedPage {
        pub data: Vec<MemoryRelatedGroup>,
        pub meta: MemoryRelatedMeta,
    }
}

http_object! {
    /// The related-memory envelope has no page-wide pagination fields.
    #[derive(Clone, Debug)]
    pub struct MemoryRelatedMeta {}
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryRelatedGroup {
        pub group: MemoryRelatedGroupKind,
        /// Distinct related memories when `count_exact`; otherwise the group's
        /// evidence pair count, an upper bound on them.
        pub count: u64,
        pub count_exact: bool,
        pub items: Vec<MemoryRelatedItem>,
        pub next_cursor: Option<String>,
    }
}

http_object! {
    /// One related memory, listed once per group.
    #[derive(Clone, Debug)]
    pub struct MemoryRelatedItem {
        #[serde(flatten)]
        pub memory: MemoryListItem,
        /// Every entity or relation-pair id (UUID) the memory shares with the
        /// anchor memory in a shared group; empty in the other groups.
        pub via: Vec<String>,
    }
}

/// Filters for similar memories in the selected space.
#[derive(Clone, Debug, Default, Serialize)]
pub struct SimilarQuery {
    /// Maximum results, from 1 to 100.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Minimum similarity score, from 0 to 1 inclusive.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub min_score: Option<f64>,
    /// When true, only memories with the seed memory's speaker are returned;
    /// a seed without a speaker matches only memories without one. Unset or
    /// false returns memories from every speaker.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub same_speaker: Option<bool>,
}

impl SimilarQuery {
    /// Validate the limits and score bounds before sending a request.
    ///
    /// # Errors
    ///
    /// Returns a configuration error for an out-of-range limit or score.
    pub fn validate(&self) -> Result<(), super::BrainHttpError> {
        if self.limit.is_some_and(|limit| !(1..=100).contains(&limit)) {
            return Err(crate::http::failure::config("limit must be in 1..=100"));
        }
        if self
            .min_score
            .is_some_and(|score| !(0.0..=1.0).contains(&score))
        {
            return Err(crate::http::failure::config(
                "min_score must be finite and in 0..=1",
            ));
        }
        Ok(())
    }
}

http_object! {
    /// One memory similar to the seed memory, with the same fields as a memory
    /// list row.
    #[derive(Clone, Debug)]
    pub struct SimilarItem {
        #[serde(flatten)]
        pub memory: MemoryListItem,
        /// Cosine similarity to the seed memory's stored embedding: above 0, at
        /// most 1, and never below the query's `min_score`.
        pub score: f32,
    }
}

http_object! {
    /// Facts about how complete a similar-memories answer is.
    #[derive(Clone, Debug)]
    pub struct SimilarMeta {
        /// True when the search budget stopped the scan before it covered the
        /// whole space, so a closer memory may be missing from the page.
        pub incomplete: bool,
    }
}

http_object! {
    /// The memories most similar to one seed memory in the selected space,
    /// highest score first. The seed itself is never listed.
    #[derive(Clone, Debug)]
    pub struct SimilarPage {
        /// Brain-assigned request identifier from the response header.
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        pub receipt: Option<HttpReceipt>,
        pub data: Vec<SimilarItem>,
        pub meta: SimilarMeta,
    }
}

http_object! {
    /// The durable metadata row an encode wrote.
    #[derive(Clone, Debug, PartialEq)]
    pub struct StageRecord {
        pub memory_id: String,
        pub kind: MemoryKind,
        pub salience: f32,
        #[serde(deserialize_with = "ingested_at_nanos")]
        pub ingested_at: u64,
        pub created_at: Option<CreatedAt>,
        pub vector_dim: u32,
        pub text_len: u32,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub lsn: u64,
    }
}

http_object! {
    /// One text-index field and the analyzed terms the write produced for it.
    #[derive(Clone, Debug, PartialEq)]
    pub struct StageKeywordField {
        pub field: String,
        pub terms: Vec<String>,
    }
}

http_object! {
    /// A node in the knowledge graph an encode produced.
    #[derive(Clone, Debug, PartialEq)]
    pub struct StageGraphNode {
        pub id: String,
        /// The node's display name, or `None` when every subject who named it has
        /// been erased — a name that is gone, never a name that is empty. The
        /// node is still addressable by `id` and still carries its edges.
        pub name: Option<String>,
        pub kind: String,
        pub type_qname: String,
    }
}

/// An edge in the knowledge graph an encode produced.
#[derive(Clone, Debug, PartialEq)]
pub struct StageGraphEdge {
    pub source: String,
    pub target: String,
    pub predicate: String,
    pub kind: String,
    pub confidence: f32,
    pub event_at_unix_nanos: Option<u64>,
    pub polarity: Option<Polarity>,
    pub modality: Option<Modality>,
}

http_object! {
    struct StageGraphEdgeFields {
        source: String,
        target: String,
        predicate: String,
        kind: String,
        confidence: f32,
        event_at_unix_nanos: Option<u64>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        polarity: Option<Polarity>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        modality: Option<Modality>,
    }
}

impl TryFrom<StageGraphEdgeFields> for StageGraphEdge {
    type Error = serde::de::value::Error;

    fn try_from(edge: StageGraphEdgeFields) -> Result<Self, Self::Error> {
        check_edge_qualification(&edge.kind, edge.polarity, edge.modality)?;
        Ok(Self {
            source: edge.source,
            target: edge.target,
            predicate: edge.predicate,
            kind: edge.kind,
            confidence: edge.confidence,
            event_at_unix_nanos: edge.event_at_unix_nanos,
            polarity: edge.polarity,
            modality: edge.modality,
        })
    }
}

validated_by! { StageGraphEdge => StageGraphEdgeFields }

http_object! {
    /// The knowledge graph an encode produced.
    #[derive(Clone, Debug, PartialEq)]
    pub struct StageGraph {
        pub nodes: Vec<StageGraphNode>,
        pub edges: Vec<StageGraphEdge>,
    }
}

http_object! {
    /// Everything the encode pipeline produced for one memory.
    #[derive(Clone, Debug, PartialEq)]
    pub struct StageArtifact {
        pub vector: Vec<f32>,
        pub record: Option<StageRecord>,
        pub keyword_fields: Vec<StageKeywordField>,
        pub graph: Option<StageGraph>,
        pub receipt: Option<DerivationReceiptView>,
    }
}

/// Options for reading the available sections of one memory. Paging
/// options and cursors apply to traced reads only.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MemoryInspectQuery {
    /// Record time in Unix nanoseconds.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub as_of: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include: Option<MemoryInspectInclude>,
    /// Rows per section, from 1 to 200. The server default applies when omitted.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub section_limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub trace: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub assertions: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub detect_findings: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub compose_used: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub compose_unused: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub compose_outcomes: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub admit_outcomes: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub admit_downgrades: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub admit_diagnostics: Option<String>,
}

/// Optional payloads that can be included in a memory inspection.
#[derive(Clone, Copy, Debug, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum MemoryInspectInclude {
    Vector,
}

impl MemoryInspectQuery {
    /// Build an inspect query. `as_of` is record time in Unix nanoseconds.
    /// An omitted section limit uses the server default.
    ///
    /// # Errors
    ///
    /// Returns a configuration error when the section limit is outside 1–200.
    pub fn new(
        as_of: Option<u64>,
        include: Option<MemoryInspectInclude>,
        section_limit: Option<u32>,
    ) -> Result<Self, super::BrainHttpError> {
        let query = Self {
            as_of,
            include,
            section_limit,
            ..Self::default()
        };
        query.validate()?;
        Ok(query)
    }

    /// Check the section limit before the request is sent.
    ///
    /// # Errors
    ///
    /// Returns a configuration error when the section limit is outside 1–200.
    pub fn validate(&self) -> Result<(), super::BrainHttpError> {
        if self
            .section_limit
            .is_some_and(|limit| !(1..=200).contains(&limit))
        {
            return Err(crate::http::failure::config(
                "section_limit must be an integer from 1 to 200",
            ));
        }
        Ok(())
    }
}

http_object! {
    /// `memory_inspect` result.
    ///
    /// There is no `found` flag: the edge answers an unknown (or another
    /// tenant's) id with `404`, which surfaces here as a `BrainHttpError`.
    #[derive(Clone, Debug)]
    pub struct MemoryInspect {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub memory_id: String,
        pub text: String,
        /// Source metadata, on traced reads.
        #[serde(default)]
        pub source_context: Option<SourceContext>,
        /// Assertion and receipt pages of the memory's published derivation, on
        /// traced reads.
        #[serde(default)]
        pub assertion_inspect: Option<AssertionInspectView>,
        pub sections: MemoryInspectSections,
        #[serde(deserialize_with = "object_shape::wire")]
        pub pending: Vec<MemoryInspectSectionName>,
        pub vector: Option<Vec<f32>>,
    }
}

pub use crate::wire::types::{
    InspectIndexNameWire as InspectIndexName, InspectRelationStateWire as InspectRelationState,
    MatchedQuestionSourceWire as InspectQuestionSource, MemoryInspectSectionName,
};

http_object! {
    /// One question the memory answers.
    #[derive(Clone, Debug, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct InspectQuestion {
        pub ordinal: u32,
        pub text: String,
        #[serde(deserialize_with = "object_shape::wire")]
        pub source: InspectQuestionSource,
        /// Where the answer sits in the source text, when it is located.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub answer_range: Option<InspectTextRange>,
    }
}

http_object! {
    /// Half-open byte range in the source text.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct InspectTextRange {
        pub start: u32,
        pub end: u32,
    }
}

http_object! {
    /// One indexed term and where it occurs in the field's text.
    #[derive(Clone, Debug, PartialEq, Eq, Serialize)]
    #[serde(deny_unknown_fields)]
    pub struct InspectKeyword {
        pub field: String,
        pub term: String,
        pub ranges: Vec<InspectTextRange>,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct MemoryInspectSections {
        pub statements: Option<InspectSection<InspectStatement>>,
        pub entities: Option<InspectSection<InspectEntity>>,
        pub relations: Option<InspectSection<InspectRelation>>,
        pub links: InspectSection<MemoryEdge>,
        pub questions: Option<InspectSection<InspectQuestion>>,
        pub keywords: Option<InspectSection<InspectKeyword>>,
        pub indexing: Option<InspectSection<InspectIndex>>,
        pub exchange: Option<InspectSection<ExchangeMember>>,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct InspectSection<T> {
        pub items: Vec<T>,
        #[serde(deserialize_with = "deserialize_inspect_total")]
        pub total: Option<u64>,
        pub truncated: bool,
    }
}

fn deserialize_inspect_total<'de, D: serde::Deserializer<'de>>(
    decoder: D,
) -> Result<Option<u64>, D::Error> {
    Option::<u64>::deserialize(decoder)
        .map_err(|error| serde::de::Error::custom(format!("total: {error}")))
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct InspectStatement {
        pub id: String,
        pub subject: String,
        pub predicate: String,
        pub object: StatementObject,
        /// `negative` for a value the memory denies or replaces: the subject does
        /// not hold it.
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        pub kind: String,
        pub confidence: f32,
        pub state: ClaimState,
        pub valid_from: Option<u64>,
        pub valid_to: Option<u64>,
        pub assertion_times: Vec<RecallCitedAssertionTime>,
        pub superseded_by: Option<String>,
        pub templated_questions: Vec<String>,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct InspectEntity {
        pub id: String,
        pub name: Option<String>,
        pub type_qname: String,
        /// The entity's open kind (`person`, `organization`, `place`, `thing` or
        /// a user detection label); `None` when no labelled evidence named it.
        pub kind: Option<String>,
        pub aliases: Vec<String>,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct InspectRelation {
        pub id: String,
        pub subject: String,
        pub predicate: String,
        pub object: String,
        pub valid_from: Option<u64>,
        pub valid_to: Option<u64>,
        pub assertion_times: Vec<RecallCitedAssertionTime>,
        #[serde(deserialize_with = "object_shape::wire")]
        pub state: InspectRelationState,
        /// `Negative`: the source denies the relation.
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct InspectIndex {
        #[serde(deserialize_with = "object_shape::wire")]
        pub index: InspectIndexName,
        pub state: String,
        pub at: Option<u64>,
        /// What the index holds for this memory; present once it is settled.
        #[serde(default)]
        pub holds: Option<InspectIndexHolds>,
    }
}

http_object! {
    /// What one index holds for a memory, shaped by the row's `index`.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(untagged)]
    pub enum InspectIndexHolds {
        Text { terms: u64, fields: u32 },
        Meaning { dims: u32 },
        Question { questions: u64 },
        Graph { entities: u64, relations: u64 },
        RelationshipSearch { links: u64 },
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(deny_unknown_fields)]
    pub struct AssertionId {
        #[serde(deserialize_with = "decimal_memory_id")]
        pub memory_id: String,
        #[serde(deserialize_with = "assertion_generation")]
        pub generation: u64,
        pub ordinal: u32,
    }
}

fn decimal_memory_id<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<String, D::Error> {
    let value = String::deserialize(decoder)?;
    if !is_canonical_unsigned(&value) || value.parse::<u128>().is_err() {
        return Err(serde::de::Error::custom(
            "expected a decimal u128 memory ID",
        ));
    }
    Ok(value)
}

fn path_quote<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<Option<String>, D::Error> {
    let quote = Option::<String>::deserialize(decoder)?;
    if let Some(text) = &quote {
        let bytes = text.len();
        if bytes > MAX_OCCURRENCE_QUOTE_BYTES {
            return Err(serde::de::Error::custom(format!(
                "a path quote of {bytes} bytes exceeds {MAX_OCCURRENCE_QUOTE_BYTES} bytes"
            )));
        }
    }
    Ok(quote)
}

fn span_occurrences<'de, D: serde::Deserializer<'de>>(
    decoder: D,
) -> Result<Option<RecallSetOccurrences>, D::Error> {
    <RecallSetOccurrences as serde::Deserialize>::deserialize(decoder).map(Some)
}

fn ingested_at_nanos<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<u64, D::Error> {
    let value = String::deserialize(decoder)?;
    if !is_canonical_unsigned(&value) {
        return Err(serde::de::Error::custom(
            "expected a decimal ingestion timestamp",
        ));
    }
    value.parse().map_err(serde::de::Error::custom)
}

fn assertion_generation<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<u64, D::Error> {
    let value = String::deserialize(decoder)?;
    if !is_canonical_unsigned(&value) || value == "0" {
        return Err(serde::de::Error::custom(
            "expected a positive decimal generation",
        ));
    }
    value.parse().map_err(serde::de::Error::custom)
}

fn is_canonical_unsigned(value: &str) -> bool {
    let digits = value.as_bytes();
    !digits.is_empty()
        && (digits.len() == 1 || digits[0] != b'0')
        && digits.iter().all(u8::is_ascii_digit)
}

http_object! {
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum TimeBound {
        Known(TimePoint),
        Uncertain(TimePoint),
        Open,
        Unknown,
        Unresolved,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct TimeAnchor {
        pub target: AssertionId,
        #[serde(deserialize_with = "object_shape::wire")]
        pub relation: AnchorRelation,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub offset: Option<AnchorOffsetView>,
    }
}

http_object! {
    /// The assertion that promoted a recall hit or exchange member.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(deny_unknown_fields)]
    pub struct PromotedAssertion {
        pub id: AssertionId,
        #[serde(deserialize_with = "serde::Deserialize::deserialize")]
        pub time: Option<PromotedTime>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct PromotedTime {
        pub start: TimeBound,
        pub end: TimeBound,
        pub precision: TimePrecision,
        pub approximate: bool,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub span: Option<Span>,
        pub anchor: Option<TimeAnchor>,
        /// The cited text when the caller can read it.
        pub text: Option<String>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct AssertionTime {
        pub text: Option<String>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub span: Option<Span>,
        /// A normalized EDTF value when it can be established.
        pub value: Option<String>,
        pub precision: TimePrecision,
        #[serde(deserialize_with = "object_shape::wire")]
        pub zone: Zone,
        pub approximate: bool,
        pub anchor: Option<TimeAnchor>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub explanation: Option<AssertionTimeExplanation>,
        /// How the time repeats, as a canonical RFC 5545 recurrence rule
        /// (`FREQ=MONTHLY;BYDAY=1MO`). A repeating time names no single calendar
        /// date: its value is absent, a time of day, a month or year, or the
        /// period the rule holds over. `None` for a time that does not repeat.
        pub rule: Option<String>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct AssertionFiller {
        #[serde(deserialize_with = "object_shape::wire")]
        pub slot: StructuralSlot,
        pub value: AssertionValue,
        #[serde(deserialize_with = "object_shape::wire")]
        pub citation: Citation,
        pub schema_role: Option<String>,
        /// The composer's label for the filler's words and how their referent
        /// was decided; `None` when the composer labels no words for it.
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub reference: Option<RoleReferenceView>,
        pub label: Option<String>,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub question: Option<QuestionView>,
        pub purpose: Option<bool>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum AssertionValue {
        Entity { id: String, text: Option<String> },
        Literal(String),
        Quantity(Box<Quantity>),
        Time(Box<AssertionTime>),
        Assertion(AssertionId),
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct Quantity {
        pub value: QuantityValue,
        #[serde(deserialize_with = "object_shape::wire")]
        pub unit: QuantityUnit,
        pub property: String,
        pub of: Option<QuantityOf>,
        #[serde(deserialize_with = "object_shape::wire")]
        pub bound: QuantityBoundView,
        pub subset_of: Option<QuantityReference>,
        pub inferred: bool,
        pub derived: bool,
        #[serde(deserialize_with = "object_shape::wire")]
        pub spans: QuantitySpans,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum QuantityValue {
        Value(#[serde(deserialize_with = "quantity_decimal")] String),
        Range {
            #[serde(deserialize_with = "quantity_decimal")]
            low: String,
            #[serde(deserialize_with = "quantity_decimal")]
            high: String,
        },
    }
}

fn quantity_decimal<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<String, D::Error> {
    let value = String::deserialize(decoder)?;
    let digits = value.strip_prefix(['+', '-']).unwrap_or(&value);
    let (whole, fraction) = digits.split_once('.').unwrap_or((digits, "0"));
    let decimal_digits = |part: &str| !part.is_empty() && part.bytes().all(|b| b.is_ascii_digit());
    if value.len() > 64 || !decimal_digits(whole) || !decimal_digits(fraction) {
        return Err(serde::de::Error::custom(
            "expected an exact decimal quantity",
        ));
    }
    Ok(value)
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum QuantityOf {
        Entity(String),
        Role(String),
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct QuantityReference {
        pub assertion: AssertionId,
        pub ordinal: u16,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum AssertionFallback {
        Declared,
        Open,
        Unstructured { created_at: Option<CreatedAt> },
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct Attribution {
        pub agent: AttributionAgent,
        #[serde(deserialize_with = "object_shape::wire")]
        pub basis: AttributionBasis,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub span: Option<Span>,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum AttributionAgent {
        Creator,
        Audience,
        Source,
        SegmentCreator,
        Entity(String),
        Literal(String),
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct AssertionLink {
        #[serde(deserialize_with = "object_shape::wire")]
        pub kind: LinkKind,
        pub target: AssertionId,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct AssertionInspectRow {
        pub assertion_id: AssertionId,
        #[serde(deserialize_with = "schema_generation_hex")]
        pub schema_generation_id: SchemaGenerationId,
        pub text: String,
        #[serde(deserialize_with = "object_shape::wire")]
        pub span: Span,
        #[serde(deserialize_with = "object_shape::wire")]
        pub kind: AssertionKind,
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub predicate: Option<AssertionPredicateView>,
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, 4096>")]
        pub roles: Vec<AssertionFiller>,
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, 4096>")]
        pub circumstances: Vec<AssertionFiller>,
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        #[serde(deserialize_with = "object_shape::wire")]
        pub modality: Modality,
        #[serde(deserialize_with = "object_shape::wire")]
        pub recurrence: Recurrence,
        /// The property of the subject whose value the object states; `None`
        /// when the assertion states none.
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub property: Option<AssertionProperty>,
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, 16>")]
        pub attribution: Vec<Attribution>,
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, 32>")]
        pub links: Vec<AssertionLink>,
        pub nested: bool,
        pub fallback: AssertionFallback,
        pub time: Option<AssertionTime>,
    }
}

const ASSERTION_INSPECT_MAX_ROWS: usize = 64;

http_object! {
    #[derive(Clone, Debug, PartialEq)]
    #[serde(deny_unknown_fields)]
    pub struct AssertionInspectView {
        pub assertions: InspectPage<AssertionInspectRow>,
        pub receipt: Option<InspectReceiptView>,
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct InspectPage<T> {
    pub rows: Vec<T>,
    pub total: u32,
    pub next: Option<String>,
}

validated_by! { InspectPage<T> => InspectPageFields<T> }

http_object! {
    #[serde(deny_unknown_fields, bound(deserialize = "T: serde::Deserialize<'de>"))]
    struct InspectPageFields<T> {
        #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, ASSERTION_INSPECT_MAX_ROWS>")]
        rows: Vec<T>,
        total: u32,
        next: Option<String>,
    }
}

impl<T> TryFrom<InspectPageFields<T>> for InspectPage<T> {
    type Error = &'static str;

    fn try_from(fields: InspectPageFields<T>) -> Result<Self, Self::Error> {
        let n = fields.rows.len();
        let total = fields.total as usize;
        if n > total
            || (n == 0 && total != 0)
            || fields.next.as_ref().is_some_and(|next| {
                n == total
                    || next.is_empty()
                    || !next
                        .bytes()
                        .all(|b| b.is_ascii_alphanumeric() || matches!(b, b'-' | b'_'))
            })
        {
            return Err("invalid HTTP inspect page");
        }
        Ok(Self {
            rows: fields.rows,
            total: fields.total,
            next: fields.next,
        })
    }
}

pub type InspectReceiptView = DerivationReceiptView<
    DetectReceiptView<InspectPage<DetectedSpanView>>,
    ComposeReceiptView<InspectPage<u32>, InspectPage<ComposeReceiptRowView>>,
    AdmitReceiptView<
        InspectPage<AdmitReceiptRowView>,
        InspectPage<SlotDowngradeView>,
        InspectPage<AdmissionDiagnostic>,
    >,
>;

http_object! {
    #[derive(Clone, Debug, PartialEq)]
    #[serde(bound(deserialize = "Detect: serde::Deserialize<'de>, \
        Compose: serde::Deserialize<'de>, Admit: serde::Deserialize<'de>"))]
    pub struct DerivationReceiptView<
        Detect = DetectReceiptView,
        Compose = ComposeReceiptView,
        Admit = AdmitReceiptView,
    > {
        /// Schema identity of the settled set, including when it has no assertions.
        #[serde(deserialize_with = "schema_generation_hex")]
        pub schema_generation_id: SchemaGenerationId,
        #[serde(deserialize_with = "object_shape::wire")]
        pub detect: Detect,
        #[serde(deserialize_with = "object_shape::wire")]
        pub compose: Compose,
        pub admit: Admit,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum AdmissionDisposition {
        Admitted(AssertionId),
        Dropped(#[serde(deserialize_with = "object_shape::wire")] AdmissionReason),
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct AdmitReceiptRowView {
        pub ordinal: u32,
        pub disposition: AdmissionDisposition,
    }
}

http_object! {
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    #[serde(bound(deserialize = "Outcomes: serde::Deserialize<'de>, \
        Downgrades: serde::Deserialize<'de>, Diagnostics: serde::Deserialize<'de>"))]
    pub enum AdmitReceiptView<
        Outcomes = ReceiptRows<AdmitReceiptRowView>,
        Downgrades = ReceiptRows<SlotDowngradeView>,
        Diagnostics = ReceiptRows<AdmissionDiagnostic>,
    > {
        NotRun,
        Failed(#[serde(deserialize_with = "object_shape::wire")] AdmitFailure),
        Completed {
            #[serde(deserialize_with = "object_shape::wire")]
            outcomes: Outcomes,
            #[serde(deserialize_with = "object_shape::wire")]
            downgrades: Downgrades,
            #[serde(deserialize_with = "object_shape::wire")]
            diagnostics: Diagnostics,
        },
    }
}

http_object! {
    /// One memory↔memory edge, as returned by `memory_inspect`.
    #[derive(Clone, Debug)]
    pub struct MemoryEdge {
        /// Snake-case kind name — the same vocabulary `link` accepts.
        pub kind: String,
        /// `"outgoing"` when this memory is the edge's source, else `"incoming"`.
        pub direction: String,
        /// Decimal string of the memory at the other end.
        pub peer: String,
        pub weight: f32,
        pub created_at_unix_nanos: u64,
        #[serde(default)]
        pub annotation: Option<String>,
    }
}

// --- entities ---------------------------------------------------------------

/// `list_entities` query. Each field is a filter; omitting it applies none.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListEntitiesQuery {
    /// The entity type to list, sent as `type_id`: an
    /// [`EntityType::entity_type_id`]. Omitted, every type of the space is
    /// listed.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub type_id: Option<u32>,
    /// The open kind to keep (`person`, `organization`, … or a detection
    /// label, with or without its schema namespace). Omitted, every kind.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub prefix: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub mention_count_min: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_tombstoned: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_merged: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Resume after the previous page (its `next_cursor`). Keep the other
    /// filters identical across pages — the cursor is bound to them.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// One entity, as the edge projects it.
    #[derive(Clone, Debug)]
    pub struct EntityDetail {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub entity_id: String,
        pub entity_type_id: u32,
        /// The entity's open, coarse kind (`person`, `organization`, `place`,
        /// `thing` or a user detection label), taken from the labelled evidence
        /// that created it; `None` when no labelled evidence created it.
        pub kind: Option<String>,
        /// Canonical display name, or `None` when no readable spelling is left.
        ///
        /// An entity row holds no name of its own: the spelling lives on the
        /// mentions that supplied it, sealed under each contributing subject's
        /// key. Erase every one of those subjects and the name is unrecoverable
        /// while the entity itself remains — it keeps its type, its aliases, its
        /// edges and this id.
        ///
        /// `None` is an erased name, never an empty one. Do not substitute `""`:
        /// the two are different facts, and only one of them is recoverable by
        /// renaming.
        pub canonical_name: Option<String>,
        pub aliases: Vec<String>,
        /// The opaque attribute blob as lowercase hex; `None` when empty.
        ///
        /// `update_entity` REPLACES the blob rather than merging into it, so an
        /// update that only meant to change a name wipes attributes the caller
        /// never saw. Reading it here is the only way to write it back.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub attributes: Option<String>,
        pub mention_count: u32,
        /// First-mention time (unix nanos), or `None` when none is readable.
        ///
        /// An entity row carries no time of its own; this is read from a readable
        /// mention, so it is gone for the same reason the name is. **Never render
        /// `None` as `0`** — the entity was not first mentioned at the epoch, and
        /// a client that substitutes one will sort it to the beginning of every
        /// list it appears in.
        pub created_at_unix_nanos: Option<u64>,
        /// Last-mention time (unix nanos), or `None` when none is readable. Same
        /// rule as `created_at_unix_nanos`.
        pub updated_at_unix_nanos: Option<u64>,
        /// The surviving entity when this one was merged away; `None` otherwise.
        pub merged_into: Option<String>,
        /// The merge redirects `get_entity` followed to reach this entity, oldest
        /// first and EXCLUDING the entity itself. Empty on a direct hit, and
        /// always empty on list/create, which do no redirecting.
        ///
        /// Non-empty means the row returned is NOT the one asked for: with
        /// `A → B → C`, `get_entity("A")` answers with `C`. Nothing else in the
        /// response says the id changed, so a caller that ignores this field
        /// silently attributes `C`'s name, aliases and mentions to `A`.
        #[serde(default)]
        pub resolved_from: Vec<String>,
        /// Live entities in the same space that a merge proposal pairs with this
        /// one, on either side: at most 8, distinct, never this entity. A
        /// non-empty list invites `merge_entities`; merging or deleting either side
        /// removes the pair. Filled only by `get_entity`; always empty on
        /// list, update and rename.
        #[serde(default)]
        pub duplicate_candidates: Vec<String>,
    }
}

http_object! {
    /// `list_entities` result.
    #[derive(Clone, Debug)]
    pub struct ListEntitiesResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub entities: Vec<EntityDetail>,
        pub count: usize,
        /// Present when more rows follow; pass it back as `cursor`. Absent (not
        /// null) once the enumeration is exhausted, so `None` means "last page",
        /// never "this server does not paginate".
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub next_cursor: Option<String>,
    }
}

/// `create_entity` input. `aliases` is omitted when empty.
#[derive(Clone, Debug, Default, Serialize)]
pub struct CreateEntityInput {
    pub entity_type_id: u32,
    pub canonical_name: String,
    /// Alternate names: at most 8, each non-blank and at most 256 bytes.
    /// Brain deduplicates them after normalising. A breach is a `400` whose
    /// `field_errors` name `aliases`.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub aliases: Vec<String>,
}

http_object! {
    /// `create_entity` result.
    #[derive(Clone, Debug)]
    pub struct CreateEntityResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub entity_id: String,
    }
}

/// `resolve_entity` input: a name to match against the typed graph.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ResolveEntityInput {
    pub candidate_name: String,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub resolution_context: String,
    /// Entity type id to prefer. The edge treats an absent hint as no hint.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub type_hint: Option<u32>,
    #[serde(skip_serializing_if = "is_false")]
    pub allow_create: bool,
}

http_object! {
    /// `resolve_entity` result. `entity_id` is set when `outcome` resolved to one
    /// entity; `candidate_ids` is the ranked list when it was ambiguous.
    #[derive(Clone, Debug)]
    pub struct ResolveEntityResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// `"resolved"`, `"created"`, `"ambiguous"` or `"not_found"`. Any other
        /// value comes from a server newer than this build.
        pub outcome: String,
        pub tier: ResolutionTier,
        pub confidence: f32,
        pub entity_id: Option<String>,
        pub candidate_ids: Vec<String>,
    }
}

/// `traverse_relations` input: a multi-hop walk from one entity.
#[derive(Clone, Debug, Default, Serialize)]
pub struct TraverseInput {
    /// `outgoing` (the default when empty), `incoming` or `both`.
    #[serde(skip_serializing_if = "String::is_empty")]
    pub direction: String,
    /// Relation types to follow; empty follows every type.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub relation_types: Vec<String>,
    /// Open labels to follow; empty follows every label.
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub labels: Vec<String>,
    /// `1..=5`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_depth: Option<u32>,
    /// `1..=1000`: the most entities the walk reaches besides the start.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_nodes: Option<u32>,
    /// Follow only edges valid at this instant. Excludes the window bounds.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub as_of_unix_nanos: Option<u64>,
    /// Follow only edges valid at some time in `[valid_from, valid_to)`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub valid_from_unix_nanos: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub valid_to_unix_nanos: Option<u64>,
    #[serde(skip_serializing_if = "is_false")]
    pub include_superseded: bool,
    /// Follow every relation whatever its polarity and modality. Without it
    /// the walk follows affirmed actual or habitual relations, and affirmed
    /// intended or scheduled ones whose `valid_from` has come by
    /// `as_of_unix_nanos` when given, else by the time of the read.
    #[serde(skip_serializing_if = "is_false")]
    pub include_qualified: bool,
}

http_object! {
    /// How a traversal step walked its relation.
    #[derive(Clone, Copy, Debug, PartialEq, Eq, Hash, Serialize)]
    #[serde(rename_all = "snake_case")]
    pub enum StepDirection {
        /// From the relation's `from` entity to its `to` entity.
        Forward,
        /// From the relation's `to` entity back to its `from` entity.
        Reverse,
    }
}

http_object! {
    /// One hop of a traversal, in walk order: `from` is the entity the walk left
    /// and `to` the entity it reached; `direction` says how it walked the
    /// relation.
    #[derive(Clone, Debug)]
    pub struct TraversalStep {
        #[serde(flatten)]
        pub identity: RelationIdentity,
        pub from: String,
        pub to: String,
        pub direction: StepDirection,
        pub depth: u32,
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        #[serde(deserialize_with = "object_shape::wire")]
        pub modality: Modality,
        #[serde(deserialize_with = "object_shape::wire")]
        pub recurrence: Recurrence,
    }
}

http_object! {
    /// One path the traversal found, as an ordered list of steps.
    #[derive(Clone, Debug)]
    pub struct TraversalPath {
        pub steps: Vec<TraversalStep>,
    }
}

http_object! {
    /// One entity a traversal reached, or its start.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct TraversalNode {
        pub entity_id: String,
        /// The entity's readable name; `None` when no readable mention names it.
        pub name: Option<String>,
        /// The entity's open kind; `None` when no labelled evidence created it.
        pub kind: Option<String>,
    }
}

http_object! {
    /// `traverse_relations` result. `nodes` holds the start and every entity a
    /// path touches. `truncated` means a bound cut the walk short; `total_paths`
    /// is then a lower bound.
    #[derive(Clone, Debug)]
    pub struct TraverseResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub paths: Vec<TraversalPath>,
        pub nodes: Vec<TraversalNode>,
        pub total_paths: u32,
        pub truncated: bool,
    }
}

// --- relations --------------------------------------------------------------

/// `list_relations` query — the relations incident to one entity.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListRelationsQuery {
    /// `from` (the default: relations the entity is the source of) or `to`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub direction: Option<String>,
    /// The relation type to filter on. Sent as `type`, which is the query
    /// parameter the edge reads (`relation_type` would be silently ignored).
    #[serde(rename = "type", skip_serializing_if = "Option::is_none")]
    pub relation_type: Option<String>,
    /// The open label to keep, matched by canonical form.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub label: Option<String>,
    /// Keep relations valid at this instant. Excludes the window bounds.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub as_of_unix_nanos: Option<u64>,
    /// Keep relations valid at some time in `[valid_from, valid_to)`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub valid_from_unix_nanos: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub valid_to_unix_nanos: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_superseded: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_tombstoned: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Resume after the previous page (its `next_cursor`). Keep the other
    /// filters identical across pages — the cursor is bound to them.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// What every relation read names a relation by: list rows, detail,
    /// traversal steps and graph relation edges.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RelationIdentity {
        pub relation_id: String,
        /// Canonical relation type, `namespace:name`.
        pub relation_type: String,
        /// The wording, sense, target role and canonical predicate of a
        /// `brain:related_to` relation; `None` on a declared relation type.
        pub open_label: Option<OpenRelationLabel>,
        /// Whether the relation reads the same from either endpoint: listed from
        /// both and traversed either way.
        pub symmetric: bool,
        pub evidence: RelationEvidence,
    }
}

http_object! {
    /// The open label of a `brain:related_to` relation.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct OpenRelationLabel {
        pub text: String,
        pub definition: String,
        /// The part the target entity plays in the fact that projected the
        /// relation; `None` on a directly written relation.
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub role: Option<RelationRole>,
        /// The part the source entity plays in the fact that projected the relation.
        #[serde(default, deserialize_with = "object_shape::wire")]
        pub source_role: Option<Box<RelationRole>>,
        /// The canonical predicate the relation states; `None` on a directly
        /// written relation.
        pub predicate_id: Option<u32>,
    }
}

http_object! {
    /// The memories behind a relation: `count` distinct memories, of which the
    /// first 32 in evidence order are listed in `sources`.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RelationEvidence {
        pub count: u32,
        pub sources: Vec<RelationSource>,
        pub assertion_times: Vec<RecallCitedAssertionTime>,
    }
}

http_object! {
    /// One evidencing memory (decimal id) and, when one projected the relation,
    /// the assertion of it that did.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct RelationSource {
        pub memory_id: String,
        pub assertion_id: Option<AssertionId>,
    }
}

http_object! {
    /// One relation: its identity, qualifiers, endpoints in the direction the
    /// fact reads, and `record` — its validity and history.
    #[derive(Clone, Debug)]
    pub struct RelationDetail {
        #[serde(default)]
        pub server_request_id: Option<crate::ServerRequestId>,
        #[serde(default)]
        pub receipt: Option<HttpReceipt>,
        #[serde(flatten)]
        pub identity: RelationIdentity,
        pub from_entity: String,
        /// `from_entity`'s canonical name; `None` when unknown.
        pub from_name: Option<String>,
        /// `from_entity`'s open kind (`person`, `organization`, ...); `None` when unknown.
        pub from_kind: Option<String>,
        pub to_entity: String,
        /// `to_entity`'s canonical name; `None` when unknown.
        pub to_name: Option<String>,
        /// `to_entity`'s open kind; `None` when unknown.
        pub to_kind: Option<String>,
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        #[serde(deserialize_with = "object_shape::wire")]
        pub modality: Modality,
        #[serde(deserialize_with = "object_shape::wire")]
        pub recurrence: Recurrence,
        pub record: RelationRecord,
    }
}

http_object! {
    /// The validity, version chain and lifecycle of a relation.
    #[derive(Clone, Debug)]
    pub struct RelationRecord {
        #[serde(deserialize_with = "de_f32")]
        pub confidence: f32,
        pub valid_from_unix_nanos: u64,
        pub valid_to_unix_nanos: u64,
        /// The opaque property blob as lowercase hex; `None` when empty.
        ///
        /// A supersede REPLACES the blob, so revising only a relation's validity
        /// drops its properties unless the caller read them back first.
        pub properties: Option<String>,

        /// Position in the supersession chain, 1-based.
        pub version: u32,
        /// The relation that replaced this one; `None` while it is current.
        pub superseded_by: Option<String>,
        /// The relation this one replaced; `None` if it is the first.
        pub supersedes: Option<String>,
        /// First relation in the chain — the edge's stable identity across every
        /// revision of it, and so the key to group revisions by. `relation_id`
        /// changes on each supersede; this does not.
        pub chain_root: String,
        /// Which extractor produced it (`0` = written directly).
        pub extractor_id: u32,
        /// When the extractor produced it (unix nanos) — distinct from
        /// `valid_from_unix_nanos`, which is when the fact it asserts began.
        pub extracted_at_unix_nanos: u64,
        /// When it was tombstoned (unix nanos; `0` = not tombstoned).
        /// `tombstoned` says whether; this says when.
        pub tombstoned_at_unix_nanos: u64,
        pub tombstoned: bool,
    }
}

http_object! {
    /// `list_relations` result.
    #[derive(Clone, Debug)]
    pub struct ListRelationsResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub relations: Vec<RelationDetail>,
        pub count: usize,
        /// Present when more rows follow; pass it back as `cursor`. Absent (not
        /// null) once the enumeration is exhausted, so `None` means "last page",
        /// never "this server does not paginate".
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub next_cursor: Option<String>,
    }
}

/// `get_relation` query. `follow_supersession` defaults to `true` on the edge:
/// leave it `None` to follow the chain, or send `Some(false)` for this exact
/// row.
#[derive(Clone, Debug, Default, Serialize)]
pub struct GetRelationQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub follow_supersession: Option<bool>,
}

// --- statements -------------------------------------------------------------

/// `list_statements` query. `only_current` defaults to `true` on the edge —
/// send `Some(false)` to see superseded rows.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListStatementsQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub subject: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub predicate: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kind: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub min_confidence: Option<f32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub only_current: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_tombstoned: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Resume after the previous page (its `next_cursor`). Keep the other
    /// filters identical across pages — the cursor is bound to them.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

/// Decode a float buffered while reading a flattened or tagged HTTP response.
fn de_f32<'de, D>(deserializer: D) -> Result<f32, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let number = serde_json::Number::deserialize(deserializer)?;
    f32::deserialize(number).map_err(serde::de::Error::custom)
}

/// Deserialize an `f64` by way of `serde_json::Number`.
///
/// A number inside an internally tagged enum is buffered by serde before the
/// variant is known, and `serde_json`'s `arbitrary_precision` feature renders a
/// buffered float as a map — at which point a plain `f64` field fails with
/// "invalid type: map, expected f64". Whether that feature is on is decided by
/// whoever else is in the dependency graph (this crate's own test profile turns
/// it on), so the SDK does not get to assume it is off. `Number` accepts both
/// renderings, and the float is the only number this enum buffers.
fn de_f64<'de, D>(deserializer: D) -> Result<f64, D::Error>
where
    D: serde::Deserializer<'de>,
{
    let number = serde_json::Number::deserialize(deserializer)?;
    number
        .as_f64()
        .ok_or_else(|| serde::de::Error::custom(format!("{number} is not an f64")))
}

http_object! {
    /// A literal on the object side of a statement. Internally tagged by `type`,
    /// with snake_case tag values: `{"type": "text", "value": "…"}`.
    ///
    /// `Serialize` too, since `create_statement` takes the same shape a read
    /// returns — one representation, not two that can drift apart.
    #[derive(Clone, Debug, Serialize)]
    #[serde(tag = "type", rename_all = "snake_case")]
    pub enum StatementValue {
        Text {
            value: String,
        },
        Integer {
            value: i64,
        },
        Float {
            #[serde(deserialize_with = "de_f64")]
            value: f64,
        },
        Bool {
            value: bool,
        },
        UnixNanos {
            value: u64,
        },
        /// Opaque bytes as a lowercase hex string.
        Blob {
            value: String,
        },
        /// A stated time in its single ISO 8601 / EDTF form (`"T09:30"`,
        /// `"2026-12-21"`, `"T10:05/T10:19"`), or a repeating time's canonical
        /// RFC 5545 recurrence rule (`"FREQ=MONTHLY;BYDAY=1MO"`), never one of its
        /// occurrences.
        Time {
            value: String,
        },
    }
}

http_object! {
    /// What a statement points at. Internally tagged by `kind`, with snake_case tag
    /// values: `{"kind": "entity", "id": "…"}`, `{"kind": "value", "value": {…}}`.
    ///
    /// A MEMORY id is a 128-bit decimal string, the form every memory id in this
    /// contract takes — not a UUID. `Serialize` too; see [`StatementValue`].
    #[derive(Clone, Debug, Serialize)]
    #[serde(tag = "kind", rename_all = "snake_case")]
    pub enum StatementObject {
        Entity { id: String },
        Value { value: StatementValue },
        Memory { id: String },
        Statement { id: String },
    }
}

http_object! {
    /// One statement, as the edge projects it.
    #[derive(Clone, Debug)]
    pub struct StatementDetail {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub statement_id: String,
        /// The statement's own kind (`Fact`, `Preference`, `Event`) — not the
        /// `kind` tag inside [`StatementObject`], which discriminates the object.
        pub kind: String,
        pub subject: String,
        /// The entity subject's canonical name; `None` for a pending or memory
        /// subject, or when unknown.
        pub subject_name: Option<String>,
        /// The entity subject's open kind; `None` when unknown.
        pub subject_kind: Option<String>,
        pub predicate: String,
        pub object: StatementObject,
        /// The entity object's canonical name; `None` for an object that is not an
        /// entity, or when unknown.
        pub object_name: Option<String>,
        /// The entity object's open kind; `None` when unknown.
        pub object_kind: Option<String>,
        /// `positive` when the claim affirms its object; `negative` when it
        /// denies it: a value the subject does not hold (a replaced or ruled-out
        /// value), never to be read as the value the subject has.
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
        pub confidence: f32,
        /// The claim's stored state: `current`, `superseded`, `contested`,
        /// `stale`, `unsupported`, `retracted`, `voided`, or `unspecified`.
        ///
        /// `contested` is the one that asks something of a caller: the cell's
        /// value is disputed, no claim in it is current, and every contesting
        /// claim carries it. Closing a contest means naming one of them as the
        /// survivor — never a choice the engine makes for you.
        ///
        /// Distinct from `tombstoned`, which is whether the row is deleted, and
        /// from `superseded_by`, which is one claim's link to its replacement.
        /// Read `unspecified` as "this server said nothing", never as `current`.
        pub state: String,
        pub event_at_unix_nanos: Option<u64>,
        /// When an event happened as its source states it (`"T10:05"`,
        /// `"T10:05/T10:19"`, `"2026-12-21"`), whether or not it names an
        /// instant; `None` for a claim that is no event or states no time.
        #[serde(default)]
        pub event_time: Option<String>,
        pub valid_from_unix_nanos: Option<u64>,
        pub valid_to_unix_nanos: Option<u64>,
        pub assertion_times: Vec<RecallCitedAssertionTime>,
        pub tombstoned: bool,
        /// Evidence memory IDs as decimal strings.
        pub evidence: Vec<String>,

        // --- supersession + provenance ----------------------------------------
        //
        // A statement's history was invisible from here: the read returned the
        // head of a chain with nothing to say it WAS a head, what it replaced, or
        // what replaced it. `follow_supersession` defaults to true, so a caller
        // asking for one id could silently be handed another, and
        // `supersede_statement` lets a client build a chain it could not read.
        //
        // `serde(default)` throughout: a current edge always sends these, one
        // predating them sends none of them, and a field the server omits must
        // not fail the whole decode.
        /// Position in the supersession chain, 1-based.
        #[serde(default)]
        pub version: u32,
        /// The statement that replaced this one; `None` while it is current.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub superseded_by: Option<String>,
        /// The statement this one replaced; `None` if it is the first.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub supersedes: Option<String>,
        /// First statement in the chain — the claim's stable identity across every
        /// revision of it, and so the key to group revisions by. `statement_id`
        /// changes on each supersede; this does not.
        #[serde(default)]
        pub chain_root: String,
        /// Which extractor produced it (`0` = written directly).
        #[serde(default)]
        pub extractor_id: u32,
        /// When the extractor produced it (unix nanos) — distinct from
        /// `event_at_unix_nanos`, which is when the content happened.
        #[serde(default)]
        pub extracted_at_unix_nanos: u64,
        /// Schema version it was written against, for reading a predicate whose
        /// meaning moved between versions.
        #[serde(default)]
        pub schema_version: u32,
        /// When it was tombstoned (unix nanos; `0` = not tombstoned).
        /// `tombstoned` says whether; this says when.
        #[serde(default)]
        pub tombstoned_at_unix_nanos: u64,
        /// Why it was retired — `none` while it is live — where `tombstoned`
        /// only says that it was.
        #[serde(default)]
        pub tombstone_reason: TombstoneReason,
    }
}

http_object! {
    /// `list_statements` result.
    #[derive(Clone, Debug)]
    pub struct ListStatementsResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub statements: Vec<StatementDetail>,
        pub count: usize,
        /// Present when more rows follow; pass it back as `cursor`. Absent (not
        /// null) once the enumeration is exhausted, so `None` means "last page",
        /// never "this server does not paginate".
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub next_cursor: Option<String>,
    }
}

/// `get_statement` query. Same defaulting as [`GetRelationQuery`]: absent means
/// the edge's `true`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct GetStatementQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub follow_supersession: Option<bool>,
}

// --- graph ------------------------------------------------------------------

/// `graph_fetch` query — one page of the space's typed graph.
#[derive(Clone, Debug, Default, Serialize)]
pub struct GraphFetchQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_statements: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_memories: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_memory_edges: Option<bool>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub include_tombstoned: Option<bool>,
    /// Keep relations and statements valid at this instant. Excludes the
    /// window bounds. Entity and memory nodes are not filtered.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub as_of_unix_nanos: Option<u64>,
    /// Keep relations and statements valid at some time in
    /// `[valid_from, valid_to)`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub valid_from_unix_nanos: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub valid_to_unix_nanos: Option<u64>,
}

http_object! {
    /// One node of the typed graph.
    #[derive(Clone, Debug)]
    pub struct GraphNode {
        pub id: String,
        pub kind: String,
        pub label: String,
        /// An entity's declared type qname; `None` for an entity of open type and
        /// every other node.
        pub type_qname: Option<String>,
        /// An entity's open kind; `None` for an entity created without labelled
        /// evidence and every other node.
        pub entity_kind: Option<String>,
        /// A statement node's claim state; `None` for every other node.
        #[serde(default)]
        pub state: Option<ClaimState>,
    }
}

http_object! {
    /// The statement a `fact` or `has_statement` edge projects.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct GraphStatement {
        pub statement_id: String,
        /// The predicate's registry qname.
        pub predicate: String,
        pub state: ClaimState,
        /// `Negative`: the source denies the claim; it is never a value of its
        /// subject.
        #[serde(deserialize_with = "object_shape::wire")]
        pub polarity: Polarity,
    }
}

/// One edge of the typed graph. `fact` and `has_statement` edges carry the
/// statement they project, and only they do.
#[derive(Clone, Debug)]
pub struct GraphEdge {
    pub from_id: String,
    pub to_id: String,
    pub kind: String,
    pub label: GraphEdgeLabel,
    pub statement: Option<GraphStatement>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub enum GraphEdgeLabel {
    Display(String),
    Relation {
        identity: RelationIdentity,
        polarity: Polarity,
        modality: Modality,
        recurrence: Recurrence,
    },
}

http_object! {
    struct GraphEdgeFields {
        from_id: String,
        to_id: String,
        kind: String,
        #[serde(default)]
        statement: Option<GraphStatement>,
        #[serde(default)]
        #[serde(deserialize_with = "object_shape::wire")]
        polarity: Option<Polarity>,
        #[serde(default)]
        #[serde(deserialize_with = "object_shape::wire")]
        modality: Option<Modality>,
        #[serde(default)]
        #[serde(deserialize_with = "object_shape::wire")]
        recurrence: Option<Recurrence>,
        #[serde(flatten)]
        label: GraphEdgeLabelFields,
    }
}

http_object! {
    #[serde(untagged)]
    enum GraphEdgeLabelFields {
        Relation(RelationIdentity),
        Display { label: String },
    }
}

impl TryFrom<GraphEdgeFields> for GraphEdge {
    type Error = &'static str;

    fn try_from(edge: GraphEdgeFields) -> Result<Self, Self::Error> {
        if matches!(edge.kind.as_str(), "fact" | "has_statement") != edge.statement.is_some() {
            return Err(
                "fact and has_statement graph edges carry their statement, and only they do",
            );
        }
        let label = match (
            edge.kind.as_str(),
            edge.label,
            edge.polarity,
            edge.modality,
            edge.recurrence,
        ) {
            (
                "relation",
                GraphEdgeLabelFields::Relation(identity),
                Some(polarity),
                Some(modality),
                Some(recurrence),
            ) => GraphEdgeLabel::Relation {
                identity,
                polarity,
                modality,
                recurrence,
            },
            (kind, GraphEdgeLabelFields::Display { label }, None, None, None)
                if kind != "relation" =>
            {
                GraphEdgeLabel::Display(label)
            }
            _ => return Err("graph edge label or qualifiers do not match its kind"),
        };
        Ok(Self {
            from_id: edge.from_id,
            to_id: edge.to_id,
            kind: edge.kind,
            label,
            statement: edge.statement,
        })
    }
}

validated_by! { GraphEdge => GraphEdgeFields }

fn check_edge_qualification<E: serde::de::Error>(
    kind: &str,
    polarity: Option<Polarity>,
    modality: Option<Modality>,
) -> Result<(), E> {
    match (kind, polarity, modality) {
        ("relation", Some(_), Some(_)) => Ok(()),
        ("relation", _, _) => Err(E::custom("relation edges require polarity and modality")),
        (_, None, None) => Ok(()),
        _ => Err(E::custom(
            "only relation edges can carry polarity and modality",
        )),
    }
}

http_object! {
    /// `graph_fetch` result. `next_cursor` is absent on the last page.
    #[derive(Clone, Debug)]
    pub struct GraphPage {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub nodes: Vec<GraphNode>,
        pub edges: Vec<GraphEdge>,
        pub next_cursor: Option<String>,
    }
}

// --- schema -----------------------------------------------------------------

/// `get_schema` query. Absent `namespace` means the caller's own; absent
/// `version` means the active one.
#[derive(Clone, Debug, Default, Serialize)]
pub struct SchemaGetQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub namespace: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub version: Option<u32>,
}

http_object! {
    /// `get_schema` result.
    #[derive(Clone, Debug)]
    pub struct Schema {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub namespace: String,
        pub schema_version: u32,
        pub schema_document: String,
        pub uploaded_at_unix_nanos: u64,
    }
}

http_object! {
    /// One schema validation diagnostic, positioned in the document.
    #[derive(Clone, Debug)]
    pub struct SchemaError {
        /// Stable issue code supplied by the schema validator.
        pub code: String,
        pub message: String,
        pub line: u32,
        pub column: u32,
        pub length: u32,
        pub severity: SchemaSeverity,
    }
}

/// `upload_schema` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct SchemaUploadInput {
    pub schema_document: String,
    #[serde(skip_serializing_if = "is_false")]
    pub dry_run: bool,
    /// Where this document declares: `"namespace"` (the default — the
    /// tenant's base, which every space resolves) or `"space"` (an overlay at
    /// the caller's effective space, which only that space resolves).
    /// Anything else the edge refuses rather than narrowing to the base.
    ///
    /// `None` omits the field, which the edge reads as the namespace base.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scope: Option<String>,
}

http_object! {
    /// `upload_schema` result. A non-empty `validation_errors` means nothing landed.
    #[derive(Clone, Debug)]
    pub struct SchemaUploadResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub namespace: String,
        pub schema_version: u32,
        pub validation_errors: Vec<SchemaError>,
    }
}

/// `validate_schema` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct SchemaValidateInput {
    pub schema_document: String,
    /// Which scope the declaration applies at: `"namespace"` (the default —
    /// the tenant's base, which every space resolves) or `"space"`, an
    /// overlay only the caller's own space sees.
    ///
    /// Never inferred from the effective space: inferring it would turn every
    /// ordinary namespace-wide declaration into a per-space one invisible to
    /// the rest of the tenant. Anything but those two values is rejected.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scope: Option<String>,
}

http_object! {
    /// `validate_schema` result. `would_be_version` is what an upload would produce.
    #[derive(Clone, Debug)]
    pub struct SchemaValidateResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub namespace: String,
        pub would_be_version: u32,
        pub validation_errors: Vec<SchemaError>,
    }
}

/// `replace_schema` input.
///
/// Deliberately not `Default`: `force_drop_existing` is a confirmation for an
/// irreversible operation, not a mode switch, and the manifest gives it no
/// serde default — the edge always reads it off the wire. Deriving `Default`
/// would let `..Default::default()` fill in the confirmation silently.
#[derive(Clone, Debug, Serialize)]
pub struct SchemaReplaceInput {
    pub schema_document: String,
    /// Which scope the declaration applies at: `"namespace"` (the default —
    /// the tenant's base, which every space resolves) or `"space"`, an
    /// overlay only the caller's own space sees.
    ///
    /// Never inferred from the effective space: inferring it would turn every
    /// ordinary namespace-wide declaration into a per-space one invisible to
    /// the rest of the tenant. Anything but those two values is rejected.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scope: Option<String>,
    /// Must be `true`; the edge rejects the request otherwise.
    pub force_drop_existing: bool,
}

http_object! {
    /// `replace_schema` result. `dropped_count` is how many declared rows the swap
    /// removed.
    #[derive(Clone, Debug)]
    pub struct SchemaReplaceResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub namespace: String,
        pub schema_version: u32,
        pub dropped_count: u32,
        pub validation_errors: Vec<SchemaError>,
    }
}

#[cfg(test)]
mod recall_trace_tests {
    use super::{
        ClaimState, Coverage, HttpReceiptOutcome, MemoryKind, MemoryListState, ReadStrategy,
        RecallClaimValue, RecallDegraded, RecallInput, RecallPathCompletion, RecallPathDirection,
        RecallPathStop, RecallResult, RecallTimeWindowWire, RecallTraceEmbed, RecallTraceWalkPath,
        RecallTraceWalkStop, Relevance, ResolutionOutcome, RetrieverName, ShapeDisposition,
        TraceItemKind, TrustTier, Want, MAX_RECALL_PATHS, MAX_RECALL_PATH_EDGES,
    };
    use serde_json::json;

    /// The trace is several KB per call, so the field is opt-in AND absent
    /// from the body when it is not asked for — a hot path's request is
    /// byte-identical to what it was before the field existed.
    #[test]
    fn include_trace_is_omitted_unless_set() {
        let body = serde_json::to_string(&RecallInput {
            query: "x".into(),
            max_results: Some(5),
            ..Default::default()
        })
        .expect("serialize");
        assert!(!body.contains("include_trace"), "{body}");
    }

    #[test]
    fn include_trace_is_sent_when_set() {
        let body = serde_json::to_string(&RecallInput {
            query: "x".into(),
            include_trace: Some(true),
            ..Default::default()
        })
        .expect("serialize");
        assert!(body.contains(r#""include_trace":true"#), "{body}");
    }

    /// A premise check reaches the result by entity id; a recall that did not
    /// check carries none, and a state this build cannot name reads `unknown`.
    #[test]
    fn recall_reports_the_premise_check_by_entity_id() {
        let body = |premise: &str| {
            format!(
                r#"{{"shape":"passages","evidence_complete":true,"checked_answer":null,"memories":[],
                "shape_disposition":"not_declared","relevance":"matched","claims":[],"sets":[],"paths":[],
                "is_final":true,"cumulative_count":0,
                "settled_through_lsn":"0","accepted_write_lsn":"0"{premise}}}"#
            )
        };
        let checked: super::RecallResult = serde_json::from_str(&body(
            r#","premise":{"state":"contradicted","asked":["11111111-1111-1111-1111-111111111111"],"found":["22222222-2222-2222-2222-222222222222"],"contradiction":"other_subject","claims":[],"memories":[]}"#,
        ))
        .expect("decode recall");
        let premise = checked.premise.expect("premise");
        assert_eq!(premise.state, super::PremiseState::Contradicted);
        assert_eq!(
            premise.contradiction,
            Some(super::PremiseContradiction::OtherSubject)
        );
        assert_eq!(premise.asked, ["11111111-1111-1111-1111-111111111111"]);
        assert_eq!(premise.found, ["22222222-2222-2222-2222-222222222222"]);
        let unchecked: super::RecallResult = serde_json::from_str(&body("")).unwrap();
        assert!(unchecked.premise.is_none());
        assert_eq!(
            serde_json::from_str::<super::PremiseState>(r#""contested""#).unwrap(),
            super::PremiseState::Contested
        );
        assert_eq!(
            serde_json::from_str::<super::PremiseState>(r#""a_future_state""#).unwrap(),
            super::PremiseState::Unknown
        );
        assert_eq!(
            serde_json::from_str::<super::PremiseUnknownReason>(r#""other_holder""#).unwrap(),
            super::PremiseUnknownReason::OtherHolder
        );
    }

    const RECALL_TRACE_BODY: &str = r#"{
                "shape":"passages","evidence_complete":true,"checked_answer":null,"memories":[],
                "shape_disposition":"not_declared","relevance":"no_match","claims":[],
                "sets":[],"paths":[],"is_final":true,"cumulative_count":0,
                "settled_through_lsn":"0","accepted_write_lsn":"0",
                "trace":{
                    "retrievers": [{"name":"semantic","lane":"semantic","status":"success","status_detail":"","latency_ms":0.5,"candidate_count":1,
                        "candidates":[{"kind":"memory","id":"340282366920938463463374607431768211455","text":"t","score":0.9}]}],
                    "space_reads": [{"space_id":null,"tip":null,"coverage":"unavailable","strategy":"resident_hnsw",
                        "frames_opened":null,"rows_scored":3,"rows_dropped_dead":null,"hits":1,"latency_micros":40}],
                    "filter_chain": {"before":1,"after_salience":1,"after_type":1,"after_temporal":1,"after_confidence":1,"after_tombstone":1,"after_supersession":1,"after_as_of":1,"after_summary":1,"after_limit":1,"dropped_by_salience":[],"dropped_by_type":[],"dropped_by_temporal":[],"dropped_by_confidence":[],"dropped_by_tombstone":[],"dropped_by_supersession":[],"dropped_by_as_of":[],"dropped_by_summary":[],"dropped_by_limit":[{"kind":"statement","id":"00000000-0000-0000-0000-000000000009"}]},
                    "rerank": null,
                    "total_latency_ms": 1.5,
                    "fusion": {"items":[{"memory_id":"340282366920938463463374607431768211455","rrf_score":0.5,"lane_scores":[{"retriever":"lexical","score":0.25}]}]},
                    "occurrence": {"seeds": 2, "admissions": 1, "reached": 1, "visited": 9, "cap": "peers",
                        "hop": {"reads": 0, "hubs_skipped": 0, "steps_rejected_by_witness": 0, "paths": []}},
                    "diagnostics": {"lexical_terms":["kettl"],"scorer_promotions":[{"scorer":"claim:lexical","memory_ids":["340282366920938463463374607431768211455"]}],"scores":[{"memory_id":"340282366920938463463374607431768211455","before_weight":0.5,"after_weight":0.25,"rank_before_diversity":0,"rank_after_diversity":1}],"graph_seed_ids":["340282366920938463463374607431768211455"],"graph_peer_ids":["340282366920938463463374607431768211455"],"graph_truncations":1,"omitted_evidence":[]},
                    "assembly": {"graph_only":[],"statement_sourced":[],"projector_dropped":[],"order_into_resolution":[]},
                    "resolution": {"outcome":"a_future_outcome","gaps":[]},
                    "embed": {"cue_latency_ms":1.25,"query_latency_ms":0,"query_reused_cue":false,"query_hedge_fired":true,"query_hedge_won":true,"semantic_unavailable":true},
                    "walk": {"depths":[{"rows_allowed":64,"rows_read":3,"states_expanded":1,"pruned":0,"truncated":1}],
                        "refused":{"superseded":1,"denied":0,"modality":2,"unbound":0,"not_admitted":0,"out_of_window":1},
                        "cycles_skipped":0,"witness_rejects":1,"stop":{"reason":"deadline","depth":2},
                        "reads":3,"elapsed_us":420,"slowest_read_us":180,"paths":[{"complete":false,"reserved":0}]}
                }
            }"#;

    #[test]
    fn trace_decodes_as_an_object_with_names_and_hedge_fields() {
        let result: RecallResult = serde_json::from_str(RECALL_TRACE_BODY).expect("decode recall");
        assert!(serde_json::from_str::<Coverage>(r#""unknown""#).is_err());
        assert!(serde_json::from_str::<ClaimState>(r#""unknown""#).is_err());
        assert!(result.claims_next_cursor.is_none());
        assert_eq!(result.shape_disposition, ShapeDisposition::NotDeclared);
        assert_eq!(result.relevance, Relevance::NoMatch);
        let trace = result.trace.expect("trace");
        assert_eq!(trace.diagnostics.graph_seed_ids, [u128::MAX.to_string()]);
        assert_eq!(trace.diagnostics.scores[0].after_weight, Some(0.25));
        assert_eq!(trace.retrievers[0].name, RetrieverName::Semantic);
        assert_eq!(
            trace.retrievers[0].candidates[0].kind,
            TraceItemKind::Memory
        );
        assert_eq!(trace.space_reads[0].coverage, Coverage::Unavailable);
        assert_eq!(trace.space_reads[0].strategy, ReadStrategy::ResidentHnsw);
        assert_eq!(
            trace.filter_chain.dropped_by_limit[0].kind,
            TraceItemKind::Statement
        );
        let fusion = trace.fusion.expect("fusion");
        assert_eq!(fusion.items[0].memory_id, u128::MAX.to_string());
        assert_eq!(
            fusion.items[0].lane_scores[0].retriever,
            RetrieverName::Lexical
        );
        assert_eq!(trace.resolution.outcome, ResolutionOutcome::Unknown);
        assert!(trace.embed.query_hedge_fired);
        assert!(trace.embed.query_hedge_won);
        assert!(trace.embed.semantic_unavailable);
        let walk = trace.walk.expect("walk");
        assert_eq!(walk.depths[0].rows_allowed, 64);
        assert_eq!(walk.refused.out_of_window, 1);
        assert_eq!(
            walk.stop,
            Some(RecallTraceWalkStop {
                reason: RecallPathStop::Deadline,
                depth: 2,
            })
        );
        assert_eq!(walk.elapsed_us, 420);
        assert_eq!(
            walk.paths,
            [RecallTraceWalkPath {
                complete: false,
                reserved: 0,
            }]
        );
    }

    #[test]
    fn recall_trace_decodes_relevance_and_multihop_evidence_with_decimal_ids() {
        let memory = u128::MAX.to_string();
        let entity = "06060606-0606-0606-0606-060606060606";
        let mut body: serde_json::Value = serde_json::from_str(RECALL_TRACE_BODY).unwrap();
        body["trace"]["diagnostics"]["relevance"] = json!({
            "verdict": "no_match",
            "memory_scale": {"answering": 7, "other": 13, "floor": 0.75},
            "question_scale": {"answering": 5, "other": 11, "floor": null},
            "statement_scale": null,
            "hits": [
                {"memory_id": memory, "cosine": 0.5, "memory": 0.125,
                 "question_cosine": 0.25, "question": 0.125, "statement_cosine": -0.25,
                 "statement": 0.0, "terms": 0.0, "structured": false, "confidence": 0.125},
                {"memory_id": "7", "cosine": null, "memory": null, "question_cosine": null,
                 "question": null, "statement_cosine": null, "statement": null, "terms": null,
                 "structured": false, "confidence": 0.25}
            ]
        });
        let section = |row| json!({"observed": 2, "truncated": true, "rows": [row]});
        body["trace"]["diagnostics"]["multihop"] = json!({
            "identity": {
                "build_id": "revision", "query_id": "00000000000000000000000000000001",
                "namespace_id": "02020202-0202-0202-0202-020202020202",
                "space_id": "03030303-0303-0303-0303-030303030303",
                "generation_id": "04040404-0404-0404-0404-040404040404", "records_frontier": 12,
                "overlay": {"transaction_id": "05050505-0505-0505-0505-050505050505", "frontier": 14}
            },
            "slots": section(json!({"kind": "subject", "operand": 0, "direction": 1,
                "resolution": {"status": "resolved", "value": entity}})),
            "clauses": section(json!({"lane": "hype", "field": "question", "occurrence": "optional",
                "kind": {"kind": "term"}, "label": "warfarin"})),
            "lanes": section(json!({"lane": "hype", "work": "candidates", "ceiling": 48, "consumed": 12})),
            "ranks": section(json!({"memory_id": memory, "weighted_rank": 1})),
            "dispositions": section(json!({"lane": "hype", "admission": {"status": "admitted"},
                "count": 1, "source_memory_id": memory, "evidence": {"memory": memory}})),
            "coverage": section(json!({"memory_id": memory, "window_anchor_id": "7",
                "decision": "adds_evidence", "new_evidence": section(json!({"memory": memory}))})),
            "hydration": section(json!({"window_anchor_id": "7", "outcome": "returned", "tokens_used": 15,
                "witnesses": section(json!({"memory_id": memory, "span": {"start": 1, "end": 7}}))}))
        });

        let recall: RecallResult = serde_json::from_value(body).expect("decode recall");
        let diagnostics = recall.trace.unwrap().diagnostics;
        let relevance = diagnostics.relevance.unwrap();
        assert_eq!(relevance.verdict, Relevance::NoMatch);
        assert_eq!(
            relevance.memory_scale,
            Some(super::RecallTraceCosineScale {
                answering: 7,
                other: 13,
                floor: Some(0.75),
            })
        );
        assert_eq!(relevance.question_scale.unwrap().floor, None);
        assert!(relevance.statement_scale.is_none());
        assert_eq!(relevance.hits[0].memory_id, memory);
        assert_eq!(relevance.hits[0].statement_cosine, Some(-0.25));
        assert_eq!(relevance.hits[1].memory_id, "7");
        assert_eq!(relevance.hits[1].confidence.to_bits(), 0.25_f32.to_bits());

        let multihop = diagnostics.multihop.unwrap();
        assert_eq!(multihop.identity.overlay.unwrap().frontier, 14);
        assert!(
            matches!(&multihop.slots.unwrap().rows[0], super::RecallTraceSlot::Subject {
            resolution: crate::wire::types::RecallTraceSlotResolution::Resolved { value }, ..
        } if value == entity)
        );
        assert_eq!(
            multihop.clauses.unwrap().rows[0].label.as_deref(),
            Some("warfarin")
        );
        assert_eq!(multihop.lanes.unwrap().rows[0].ceiling, 48);
        let ranks = multihop.ranks.unwrap();
        assert!(ranks.truncated);
        assert_eq!(ranks.observed, 2);
        assert_eq!(ranks.rows[0].memory_id, memory);
        assert_eq!(ranks.rows[0].weighted_rank, Some(1));
        let dispositions = multihop.dispositions.unwrap();
        assert_eq!(
            dispositions.rows[0].source_memory_id.as_deref(),
            Some(memory.as_str())
        );
        let evidence = super::RecallTraceEvidenceId::Memory(memory.clone());
        assert_eq!(dispositions.rows[0].evidence.as_ref(), Some(&evidence));
        let coverage = multihop.coverage.unwrap();
        assert_eq!(coverage.rows[0].window_anchor_id, "7");
        assert_eq!(
            coverage.rows[0].new_evidence.as_ref().unwrap().rows,
            [evidence]
        );
        let hydration = multihop.hydration.unwrap();
        let witness = &hydration.rows[0].witnesses.as_ref().unwrap().rows[0];
        assert_eq!(witness.memory_id, memory);
        assert_eq!((witness.span.start(), witness.span.end()), (1, 7));
    }

    #[test]
    fn recall_trace_leaves_unreported_relevance_and_multihop_empty() {
        let recall: RecallResult = serde_json::from_str(RECALL_TRACE_BODY).expect("decode recall");
        let diagnostics = recall.trace.unwrap().diagnostics;
        assert!(diagnostics.relevance.is_none());
        assert!(diagnostics.multihop.is_none());
    }

    fn recall_with_paths(paths: &str) -> Result<RecallResult, serde_json::Error> {
        serde_json::from_str(&format!(
            r#"{{"shape":"passages","evidence_complete":true,"checked_answer":null,"memories":[],
                "shape_disposition":"not_declared","relevance":"matched","claims":[],
                "sets":[],"paths":{paths},"is_final":true,"cumulative_count":0,
                "settled_through_lsn":"0","accepted_write_lsn":"0"}}"#
        ))
    }

    const ADA: &str =
        r#"{"id":"11111111-1111-1111-1111-111111111111","name":"Ada","kind":"person"}"#;

    fn sees_edge() -> String {
        format!(
            r#"{{"evidence":{{"type":"claim","statement_id":"33333333-3333-3333-3333-333333333333"}},
                "relation":{{"class":"sense","label":"sees"}},"direction":"forward","from":{ADA},
                "to":{{"type":"literal","text":"Northside Clinic"}},
                "memories":[{{"memory_id":"170","quote":"Ada sees Dr. Lee"}}]}}"#
        )
    }

    /// A complete path answers with its last edge's far end and a partial one
    /// with null; a recall that walked no chain carries an empty list.
    #[test]
    fn recall_paths_decode_with_their_completion_and_answer() {
        let edge = sees_edge();
        let result = recall_with_paths(&format!(
            r#"[{{"anchor":{{"entity":{ADA},"operand":0,"ambiguous":false}},"edges":[{edge}],
                "answer":{{"type":"literal","text":"Northside Clinic"}},
                "completion":{{"state":"complete"}},"score":0.5,"truncated_steps":1}},
               {{"anchor":{{"entity":{ADA},"operand":1,"ambiguous":true}},"edges":[{edge}],
                "answer":null,"completion":{{"state":"partial","reached":1,"of":2,"stop":"a_future_stop"}},
                "score":0.25,"truncated_steps":0}}]"#
        ))
        .expect("decode paths");
        let [complete, partial] = result.paths.as_slice() else {
            panic!("expected two paths");
        };
        assert_eq!(complete.completion(), RecallPathCompletion::Complete);
        assert_eq!(
            complete.answer(),
            Some(&RecallClaimValue::Literal {
                text: "Northside Clinic".to_owned()
            })
        );
        assert_eq!(complete.edges()[0].direction, RecallPathDirection::Forward);
        assert_eq!(complete.edges()[0].from, complete.anchor().entity);
        assert_eq!(complete.edges()[0].memories[0].memory_id, "170");
        assert_eq!(complete.truncated_steps(), 1);
        assert_eq!(
            partial.completion(),
            RecallPathCompletion::Partial {
                reached: 1,
                of: 2,
                stop: RecallPathStop::Unknown,
            }
        );
        assert!(partial.anchor().ambiguous);
        assert_eq!(partial.answer(), None);
        assert_eq!(recall_with_paths("[]").unwrap().paths.len(), 0);
    }

    /// A path whose completion disagrees with its edges or answer, or a list
    /// over a cap, is refused.
    #[test]
    fn a_path_whose_completion_disagrees_with_its_edges_is_refused() {
        let edge = sees_edge();
        let path = |edges: &str, answer: &str, completion: &str, truncated: u8| {
            format!(
                r#"{{"anchor":{{"entity":{ADA},"operand":0,"ambiguous":false}},"edges":[{edges}],
                    "answer":{answer},"completion":{completion},"score":0.5,"truncated_steps":{truncated}}}"#
            )
        };
        let literal = r#"{"type":"literal","text":"Northside Clinic"}"#;
        let other = r#"{"type":"literal","text":"Eastside Clinic"}"#;
        let complete = r#"{"state":"complete"}"#;
        let short = r#"{"state":"partial","reached":1,"of":2,"stop":"no_edge"}"#;
        let reached_all = r#"{"state":"partial","reached":1,"of":1,"stop":"rows"}"#;
        for refused in [
            path(&edge, "null", complete, 0),
            path(&edge, other, complete, 0),
            path("", literal, complete, 0),
            path(&edge, literal, short, 0),
            path(&format!("{edge},{edge}"), "null", short, 0),
            path(&edge, "null", reached_all, 0),
            path(&edge, literal, complete, 2),
        ] {
            assert!(
                recall_with_paths(&format!("[{refused}]")).is_err(),
                "{refused}"
            );
        }
        let kind_mismatch = r#"{"state":"partial","reached":1,"of":1,"stop":"kind_mismatch"}"#;
        assert!(recall_with_paths(&format!("[{}]", path(&edge, "null", kind_mismatch, 0))).is_ok());

        let one = path(&edge, literal, complete, 0);
        let seven = [one.as_str(); MAX_RECALL_PATHS + 1].join(",");
        assert!(recall_with_paths(&format!("[{seven}]")).is_err());
        let nine = [edge.as_str(); MAX_RECALL_PATH_EDGES + 1].join(",");
        assert!(recall_with_paths(&format!("[{}]", path(&nine, literal, complete, 0))).is_err());
        let three_memories = edge.replace(
            r#"[{"memory_id":"170","quote":"Ada sees Dr. Lee"}]"#,
            r#"[{"memory_id":"1","quote":null},{"memory_id":"2","quote":null},{"memory_id":"3","quote":null}]"#,
        );
        assert!(recall_with_paths(&format!(
            "[{}]",
            path(&three_memories, literal, complete, 0)
        ))
        .is_err());
    }

    /// The hedge fields are absent from a trace whose hedge never fired.
    #[test]
    fn absent_hedge_fields_read_as_false() {
        let embed: RecallTraceEmbed = serde_json::from_str(
            r#"{"cue_latency_ms":1.0,"query_latency_ms":1.0,"query_reused_cue":false,"semantic_unavailable":false}"#,
        )
        .expect("decode embed");
        assert!(!embed.query_hedge_fired);
        assert!(!embed.query_hedge_won);
        assert!(!embed.semantic_unavailable);
    }

    /// A recall read without the semantic lane names that part; one that ran
    /// whole carries none, and a part this build cannot name reads `unknown`.
    #[test]
    fn recall_names_the_pipeline_part_it_was_read_without() {
        let body = |degraded: &str| {
            format!(
                r#"{{"shape":"passages","evidence_complete":true,"checked_answer":null,"memories":[],
                "shape_disposition":"not_declared","relevance":"unjudged","claims":[],"sets":[],"paths":[],
                "is_final":true,"cumulative_count":0,
                "settled_through_lsn":"0","accepted_write_lsn":"0"{degraded}}}"#
            )
        };
        let degraded: RecallResult =
            serde_json::from_str(&body(r#","degraded":"semantic_unavailable""#))
                .expect("decode recall");
        assert_eq!(degraded.degraded, Some(RecallDegraded::SemanticUnavailable));
        let whole: RecallResult = serde_json::from_str(&body("")).expect("decode recall");
        assert_eq!(whole.degraded, None);
        let future: RecallResult =
            serde_json::from_str(&body(r#","degraded":"a_future_part""#)).expect("decode recall");
        assert_eq!(future.degraded, Some(RecallDegraded::Unknown));
        let walk: RecallResult =
            serde_json::from_str(&body(r#","degraded":"graph_walk""#)).expect("decode recall");
        assert_eq!(walk.degraded, Some(RecallDegraded::GraphWalk));
    }

    /// A set answer's claim cursor is hex both ways: received as a string and
    /// sent back exactly as received.
    #[test]
    fn claims_cursor_is_hex_both_ways() {
        let result: RecallResult = serde_json::from_str(
            r#"{"shape":"set","evidence_complete":true,"checked_answer":null,"memories":[],
                "shape_disposition":"honoured","relevance":"unjudged","claims":[{"statement_id":"s","object_label":"o",
                "object_entity_id":null,"state":"unspecified","polarity":"positive","tier":"asserted",
                "confidence":1.0,"valid_from_unix_nanos":0,"valid_to_unix_nanos":0,"evidence":[]}],
                "claims_next_cursor":"0aff","sets":[],"paths":[],"is_final":false,"cumulative_count":1,
                "settled_through_lsn":"0","accepted_write_lsn":"0"}"#,
        )
        .expect("decode recall");
        assert_eq!(result.claims[0].state, ClaimState::Unspecified);
        assert_eq!(result.claims[0].tier, TrustTier::Asserted);
        let body = serde_json::to_value(RecallInput {
            query: "x".into(),
            claims_cursor: result.claims_next_cursor,
            want: Some(Want::Set),
            kinds: vec![MemoryKind::Episodic],
            speaker: Some("Ada".into()),
            entity: Some("e1".into()),
            state: Some(MemoryListState::Superseded),
            ..Default::default()
        })
        .expect("serialize");
        assert_eq!(body["claims_cursor"], "0aff");
        assert_eq!(body["want"], "set");
        assert_eq!(body["kinds"], serde_json::json!(["episodic"]));
        assert_eq!(body["speaker"], "Ada");
        assert_eq!(body["entity"], "e1");
        assert_eq!(body["state"], "superseded");
        assert!(body.get("time_window").is_none());
    }

    /// A said-at window sends only the bounds it names, as signed integers.
    #[test]
    fn a_said_at_window_sends_only_the_bounds_it_names() {
        let ranged = serde_json::to_value(RecallInput {
            query: "x".into(),
            time_window: Some(RecallTimeWindowWire::range(Some(-5), None)),
            ..Default::default()
        })
        .expect("serialize");
        assert_eq!(
            ranged["time_window"],
            serde_json::json!({"from_unix_nanos": -5})
        );
        let referenced = serde_json::to_value(RecallInput {
            query: "x".into(),
            time_window: Some(RecallTimeWindowWire::reference(1_700_000_000_000_000_000)),
            ..Default::default()
        })
        .expect("serialize");
        assert_eq!(
            referenced["time_window"],
            serde_json::json!({"reference_unix_nanos": 1_700_000_000_000_000_000_i64})
        );
    }

    /// A name this build was not made with decodes to `Unknown` rather than
    /// failing the response.
    #[test]
    fn an_unrecognised_enum_name_decodes_to_unknown() {
        let kinds: Vec<MemoryKind> =
            serde_json::from_str(r#"["semantic","procedural"]"#).expect("decode kinds");
        assert_eq!(kinds, vec![MemoryKind::Semantic, MemoryKind::Unknown]);
        let outcome: HttpReceiptOutcome =
            serde_json::from_str(r#"{"kind":"deferred"}"#).expect("decode outcome");
        assert_eq!(outcome, HttpReceiptOutcome::Unknown);
    }

    /// A server without the flag returns no trace at all. That is not an
    /// error, and it must not fail deserialization.
    #[test]
    fn a_missing_trace_is_none_not_an_error() {
        let r: RecallResult = serde_json::from_str(
            r#"{"shape":"passages","evidence_complete":true,"checked_answer":null,"memories":[],
                "shape_disposition":"not_declared","relevance":"unjudged","claims":[],"sets":[],"paths":[],
                "is_final":true,"cumulative_count":0,
                "settled_through_lsn":"9007199254740993","accepted_write_lsn":"18446744073709551615"}"#,
        )
        .expect("deserialize");
        assert_eq!(r.settled_through_lsn, 9_007_199_254_740_993);
        assert_eq!(r.accepted_write_lsn, u64::MAX);
        assert!(r.trace.is_none());
    }
}

#[cfg(test)]
mod erased_name_tests {
    use super::{EntityDetail, GraphEvent, StageGraphNode};

    /// An erased name arrives as an explicit `null`, and decodes to `None`.
    /// `""` would be a name the entity does not have.
    #[test]
    fn an_erased_entity_name_decodes_to_none() {
        let e: EntityDetail = serde_json::from_str(
            r#"{"entity_id":"1","entity_type_id":1,"canonical_name":null,
                "aliases":["Lovelace"],"mention_count":3,
                "created_at_unix_nanos":null,"updated_at_unix_nanos":null,
                "merged_into":null}"#,
        )
        .expect("deserialize");
        assert!(e.canonical_name.is_none());
        assert!(e.created_at_unix_nanos.is_none());
        assert!(e.updated_at_unix_nanos.is_none());
        assert_eq!(e.aliases, vec!["Lovelace".to_string()]);
    }

    #[test]
    fn an_erased_stage_node_name_decodes_to_none() {
        let n: StageGraphNode = serde_json::from_str(
            r#"{"id":"11","name":null,"kind":"entity","type_qname":"brain:Person"}"#,
        )
        .expect("deserialize");
        assert!(n.name.is_none());
    }

    #[test]
    fn an_erased_rename_endpoint_decodes_to_none() {
        let g: GraphEvent = serde_json::from_str(
            r#"{"type":"entity_renamed","entity_id":"1","old_canonical_name":null,
                "new_canonical_name":null,"old_moved_to_alias":false}"#,
        )
        .expect("deserialize");
        let GraphEvent::EntityRenamed {
            old_canonical_name,
            new_canonical_name,
            ..
        } = g
        else {
            panic!("entity_renamed");
        };
        assert!(old_canonical_name.is_none());
        assert!(new_canonical_name.is_none());
    }
}

// --- space lifecycle -------------------------------------------------------
//
// All three act on the CALLER's effective space: Brain resolves it from the
// credential and never takes it from the request, so none of these name one.

/// `create_space` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct CreateSpaceInput {
    /// Opaque caller metadata. Write-only: no op returns it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub metadata: Option<String>,
}

http_object! {
    /// `create_space` result.
    #[derive(Clone, Debug)]
    pub struct SpaceProvision {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// The space, by the id the deployment names it with.
        pub space_id: String,
        /// Whether THIS call created it. The op is idempotent, so the rest of the
        /// body is identical either way and this is the only thing that tells
        /// "made it" from "it was already there".
        pub created: bool,
        pub created_at_unix_nanos: u64,
        pub last_active_unix_nanos: u64,
        pub memory_count: u64,
        pub session_count: u32,
    }
}

/// Paging and filtering for `list_spaces`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListSpacesQuery {
    /// Page size from 1 to 1000. Defaults to 50.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Opaque hex continuation from the previous page's `next_cursor`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
    /// Comma-separated `space_id`s, 1 to 200 distinct: the page holds only
    /// these spaces. One not in the caller's namespace is absent from the
    /// page, not refused. Omitted lists every space.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub ids: Option<String>,
}

http_object! {
    /// One row of a space listing.
    #[derive(Clone, Debug)]
    pub struct SpaceSummary {
        pub space_id: String,
        pub created_at_unix_nanos: u64,
        pub last_active_unix_nanos: u64,
        pub memory_count: u64,
        pub session_count: u32,
    }
}

http_object! {
    /// `list_spaces` page metadata.
    #[derive(Clone, Debug)]
    pub struct ListSpacesMeta {
        /// Absent on the last page.
        pub next_cursor: Option<String>,
        /// `false` when the listing covered only the caller's shard. Treat a
        /// `false` as partial: concluding a space is gone from an incomplete
        /// listing is the failure this field exists to prevent.
        pub cross_shard_complete: bool,
    }
}

http_object! {
    /// One cursor page of the caller's namespace's spaces, in the namespace's
    /// stable space order.
    /// A page can hold fewer than `limit` rows, even none, and still carry
    /// `meta.next_cursor`; page until it is absent.
    #[derive(Clone, Debug)]
    pub struct ListSpacesResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub data: Vec<SpaceSummary>,
        pub meta: ListSpacesMeta,
    }
}

http_object! {
    /// `delete_space` result.
    #[derive(Clone, Debug)]
    pub struct SpaceErased {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub space_id: String,
        /// `false` when there was no registry row — already erased, or never
        /// written to.
        pub existed: bool,
        pub memories_forgotten: u64,
    }
}

http_object! {
    /// `space_state` result: a space's current counts and logical stored bytes.
    ///
    /// A group of statistics can be unknown with a reason. Each available row
    /// count is exact or explicitly unindexed. Two reads with the same
    /// `stats_epoch` report the same statistics.
    #[derive(Clone, Debug)]
    pub struct SpaceState {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// The space's configured extraction mode.
        #[serde(deserialize_with = "object_shape::wire")]
        pub extraction: ExtractionMode,
        pub counts: Known<SpaceCounts>,
        pub by_kind: Known<MemoryKindCounts>,
        pub stored_bytes: Known<StoreClassBytes>,
        pub stats_epoch: u64,
    }
}

fn decimal_u64<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<u64, D::Error> {
    let value = String::deserialize(decoder)?;
    if value.is_empty()
        || (value.len() > 1 && value.starts_with('0'))
        || !value.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err(serde::de::Error::custom(
            "expected an unsigned decimal string",
        ));
    }
    value.parse().map_err(serde::de::Error::custom)
}

fn schema_generation_hex<'de, D: serde::Deserializer<'de>>(
    decoder: D,
) -> Result<SchemaGenerationId, D::Error> {
    let value = String::deserialize(decoder)?;
    let mut id = [0; 32];
    if value.len() != id.len() * 2
        || !value
            .bytes()
            .all(|byte| matches!(byte, b'0'..=b'9' | b'a'..=b'f'))
    {
        return Err(serde::de::Error::custom(
            "expected a schema generation ID with 64 lowercase hexadecimal digits",
        ));
    }
    for (index, byte) in id.iter_mut().enumerate() {
        let start = index * 2;
        *byte =
            u8::from_str_radix(&value[start..start + 2], 16).map_err(serde::de::Error::custom)?;
    }
    Ok(id)
}

struct DecimalU64(u64);

impl<'de> serde::Deserialize<'de> for DecimalU64 {
    fn deserialize<D: serde::Deserializer<'de>>(decoder: D) -> Result<Self, D::Error> {
        decimal_u64(decoder).map(Self)
    }
}

impl Serialize for DecimalU64 {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        as_decimal(&self.0, serializer)
    }
}

// The response models currently have only scalar decimal fields.
#[allow(dead_code)]
fn decimal_u64_opt<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<Option<u64>, D::Error> {
    Option::<DecimalU64>::deserialize(decoder).map(|value| value.map(|decimal| decimal.0))
}

#[allow(dead_code)]
fn decimal_u64_vec<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<Vec<u64>, D::Error> {
    Vec::<DecimalU64>::deserialize(decoder)
        .map(|values| values.into_iter().map(|decimal| decimal.0).collect())
}

#[allow(clippy::trivially_copy_pass_by_ref)] // Serde passes the field by reference.
fn as_decimal<S: serde::Serializer>(value: &u64, serializer: S) -> Result<S::Ok, S::Error> {
    serializer.collect_str(value)
}

fn as_decimal_opt<S: serde::Serializer>(
    value: &Option<u64>,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    value.map(DecimalU64).serialize(serializer)
}

fn as_decimal_vec<S: serde::Serializer>(values: &[u64], serializer: S) -> Result<S::Ok, S::Error> {
    serializer.collect_seq(values.iter().copied().map(DecimalU64))
}

fn as_decimal_vec_opt<S: serde::Serializer>(
    values: &Option<Vec<u64>>,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    match values {
        Some(values) => as_decimal_vec(values, serializer),
        None => serializer.serialize_none(),
    }
}

http_object! {
    /// Settlement snapshot for the addressed space.
    #[derive(Clone, Debug)]
    pub struct SpaceStatus {
        pub server_request_id: Option<crate::ServerRequestId>,
        pub receipt: Option<HttpReceipt>,
        pub settled: bool,
        /// Every write is settled and no derivation stage has work queued or
        /// in flight, consolidation and schema re-derivation included. Only
        /// work started by a later write or schema change makes it false
        /// again.
        pub quiescent: bool,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub accepted_write_lsn: u64,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub settled_through_lsn: u64,
        /// Writes whose memory still waits for its embedding.
        #[serde(deserialize_with = "SpaceStatus::embedding_pending")]
        pub embedding_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::extraction_pending")]
        pub extraction_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::entity_resolution_pending")]
        pub entity_resolution_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::statement_indexing_pending")]
        pub statement_indexing_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::lexical_publication_pending")]
        pub lexical_publication_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::statement_vectors_queued")]
        pub statement_vectors_queued: u64,
        #[serde(deserialize_with = "SpaceStatus::statement_vectors_in_flight")]
        pub statement_vectors_in_flight: u64,
        /// Memories queued for their similarity and temporal links.
        #[serde(deserialize_with = "SpaceStatus::links_pending")]
        pub links_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::auto_edges_pending")]
        pub auto_edges_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::temporal_edges_pending")]
        pub temporal_edges_pending: u64,
        /// Memories queued for consolidation, including those a running pass
        /// holds until it commits.
        #[serde(deserialize_with = "SpaceStatus::consolidation_pending")]
        pub consolidation_pending: u64,
        #[serde(deserialize_with = "SpaceStatus::failed_writes")]
        pub failed_writes: u64,
        /// Open entities waiting under the identity keys their referring
        /// roles carried. Each resolves whenever identity arrives for one of
        /// its keys; neither verdict waits for them.
        #[serde(deserialize_with = "SpaceStatus::open_references")]
        pub open_references: u64,
        /// Open references with a review proposal pending against the
        /// confirmed entities holding their key. Neither verdict waits for
        /// them.
        #[serde(deserialize_with = "SpaceStatus::ambiguous_references")]
        pub ambiguous_references: u64,
        /// Referring roles the space's current publications keep as their
        /// words because they carry no key any identity could resolve. They
        /// never become entities and close only when the memory publishes
        /// again without them or is forgotten; neither verdict waits for
        /// them.
        #[serde(deserialize_with = "SpaceStatus::unkeyed_references")]
        pub unkeyed_references: u64,
        /// Facts refused when they were composed, such as a malformed
        /// extraction. They are not failed writes.
        #[serde(deserialize_with = "SpaceStatus::refused_facts")]
        pub refused_facts: u64,
        #[serde(deserialize_with = "serde::Deserialize::deserialize")]
        pub first_failure: Option<SpaceStatusFailure>,
        #[serde(deserialize_with = "serde::Deserialize::deserialize")]
        pub latest_failure: Option<SpaceStatusFailure>,
        pub schema_rederivation: SchemaRederivationStatus,
        /// Memories queued for embedding and extraction, as the space last
        /// measured them.
        #[serde(deserialize_with = "SpaceStatus::processing_lag")]
        pub processing_lag: u64,
        /// The lag the space may reach before new writes wait for it to drain.
        #[serde(deserialize_with = "SpaceStatus::processing_lag_budget")]
        pub processing_lag_budget: u64,
    }
}

http_object! {
    /// Progress for the active schema generation in this space.
    #[derive(Clone, Debug, PartialEq, Eq)]
    pub struct SchemaRederivationStatus {
        #[serde(deserialize_with = "schema_generation_hex")]
        pub schema_generation_id: SchemaGenerationId,
        #[serde(deserialize_with = "object_shape::wire")]
        pub state: SchemaRederivationState,
        pub scan_complete: bool,
        #[serde(deserialize_with = "decimal_u64")]
        pub examined: u64,
        #[serde(deserialize_with = "decimal_u64")]
        pub replaced: u64,
        #[serde(deserialize_with = "decimal_u64")]
        pub skipped: u64,
        #[serde(deserialize_with = "decimal_u64")]
        pub pending: u64,
        #[serde(deserialize_with = "decimal_u64")]
        pub failed: u64,
    }
}

http_object! {
    /// An accepted write that cannot settle without repair.
    #[derive(Clone, Debug, Eq, PartialEq)]
    pub struct SpaceStatusFailure {
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub write_lsn: u64,
        pub member: u32,
        #[serde(deserialize_with = "SpaceStatusFailure::stage")]
        pub stage: LifecycleStage,
        #[serde(deserialize_with = "SpaceStatusFailure::cause")]
        pub cause: LifecycleFailureCause,
        /// When the failure was recorded, in Unix nanoseconds.
        #[serde(default)]
        pub at_unix_nanos: Option<u64>,
        /// The memory whose derivation failed, when the failure names one.
        #[serde(default)]
        pub memory_id: Option<String>,
    }
}

pub use crate::wire::types::{ExtractionMode, LifecycleFailureCause, LifecycleStage};

impl SpaceStatusFailure {
    fn stage<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<LifecycleStage, D::Error> {
        let name = String::deserialize(decoder)
            .map_err(|error| serde::de::Error::custom(format_args!("stage: {error}")))?;
        match name.as_str() {
            "extraction" => Ok(LifecycleStage::Extraction),
            "entity_resolution" => Ok(LifecycleStage::EntityResolution),
            "statement_indexing" => Ok(LifecycleStage::StatementIndexing),
            "lexical_publication" => Ok(LifecycleStage::LexicalPublication),
            "statement_vectors" => Ok(LifecycleStage::StatementVectors),
            "auto_edges" => Ok(LifecycleStage::AutoEdges),
            "temporal_edges" => Ok(LifecycleStage::TemporalEdges),
            "embedding" => Ok(LifecycleStage::Embedding),
            _ => Err(serde::de::Error::custom(format_args!(
                "stage: unknown lifecycle stage {name:?}"
            ))),
        }
    }

    fn cause<'de, D: serde::Deserializer<'de>>(
        decoder: D,
    ) -> Result<LifecycleFailureCause, D::Error> {
        let name = String::deserialize(decoder)
            .map_err(|error| serde::de::Error::custom(format_args!("cause: {error}")))?;
        match name.as_str() {
            "permanent_provider_failure" => Ok(LifecycleFailureCause::PermanentProviderFailure),
            "retry_exhausted" => Ok(LifecycleFailureCause::RetryExhausted),
            "publication_failed" => Ok(LifecycleFailureCause::PublicationFailed),
            "invalid_data" => Ok(LifecycleFailureCause::InvalidData),
            _ => Err(serde::de::Error::custom(format_args!(
                "cause: unknown lifecycle failure cause {name:?}"
            ))),
        }
    }
}

/// Outcome of waiting for an accepted-write watermark over HTTP.
#[derive(Debug, thiserror::Error)]
pub enum WaitSettledError {
    #[error("settlement wait exceeded {0:?}")]
    Timeout(std::time::Duration),
    #[error("settlement wait cancelled")]
    Cancelled,
    #[error(transparent)]
    Request(#[from] super::BrainHttpError),
}

http_object! {
    /// A space statistic: exact, or explicitly unknown with a reason — never an
    /// estimate, and an unknown count is not an empty space.
    #[derive(Clone, Debug, PartialEq, Eq)]
    #[serde(tag = "state", rename_all = "snake_case")]
    pub enum Known<T> {
        Exact { value: T },
        Unknown { reason: UnknownReason },
    }
}

http_object! {
    /// An exact row count or an unindexed count.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(tag = "exactness", rename_all = "snake_case")]
    pub enum Count {
        Exact { value: u64 },
        Unindexed,
    }
}

http_object! {
    /// A space's row counts.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct SpaceCounts {
        #[serde(deserialize_with = "Count::memories")]
        pub memories: Count,
        #[serde(deserialize_with = "Count::entities")]
        pub entities: Count,
        #[serde(deserialize_with = "Count::relations")]
        pub relations: Count,
        #[serde(deserialize_with = "Count::sessions")]
        pub sessions: Count,
        #[serde(deserialize_with = "Count::statements")]
        pub statements: Count,
        #[serde(deserialize_with = "Count::forgotten")]
        pub forgotten: Count,
    }
}

http_object! {
    /// A space's memory counts by kind.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct MemoryKindCounts {
        #[serde(deserialize_with = "Count::episodic")]
        pub episodic: Count,
        #[serde(deserialize_with = "Count::semantic")]
        pub semantic: Count,
        #[serde(deserialize_with = "Count::consolidated")]
        pub consolidated: Count,
    }
}

macro_rules! count_fields {
    ($value:ty; $($field:ident),+ $(,)?) => {
        $(
            fn $field<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<$value, D::Error> {
                <$value>::deserialize(decoder).map_err(|error| {
                    serde::de::Error::custom(format_args!("{}: {error}", stringify!($field)))
                })
            }
        )+
    };
}

impl SpaceStatus {
    count_fields!(
        u64;
        embedding_pending,
        extraction_pending,
        entity_resolution_pending,
        statement_indexing_pending,
        lexical_publication_pending,
        statement_vectors_queued,
        statement_vectors_in_flight,
        links_pending,
        auto_edges_pending,
        temporal_edges_pending,
        consolidation_pending,
        failed_writes,
        open_references,
        ambiguous_references,
        unkeyed_references,
        refused_facts,
        processing_lag,
        processing_lag_budget,
    );
}

impl Count {
    count_fields!(
        Self;
        memories,
        entities,
        relations,
        sessions,
        statements,
        forgotten,
        episodic,
        semantic,
        consolidated,
    );
}

http_object! {
    /// A space's logical stored bytes per store class.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    pub struct StoreClassBytes {
        pub records: u64,
        pub vectors: u64,
        pub lexical: u64,
        pub graph: u64,
    }
}

// --- session lifecycle -----------------------------------------------------

/// `create_session` input. The id is client-chosen so a caller's own
/// conversation id can BE the session id rather than needing a mapping.
#[derive(Clone, Debug, Default, Serialize)]
pub struct CreateSessionInput {
    /// Canonical decimal string on the wire.
    #[serde(serialize_with = "as_decimal")]
    pub session_id: u64,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
}

http_object! {
    /// `create_session` result.
    #[derive(Clone, Debug)]
    pub struct SessionProvision {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// The id the deployment names the space by; a request may send it back
        /// to address the same space.
        pub space_id: String,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub session_id: u64,
        /// Whether THIS call created it; the op is idempotent.
        pub created: bool,
        pub created_at_unix_nanos: u64,
        pub last_active_unix_nanos: u64,
        pub memory_count: u32,
    }
}

/// Paging for `list_sessions`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListSessionsQuery {
    /// Page size from 1 to 1000. Defaults to 50.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Opaque hex continuation from the previous page's `next_cursor`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// Detail of one session in the selected space.
    #[derive(Clone, Debug)]
    pub struct SessionDetail {
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub session_id: u64,
        pub title: Option<String>,
        pub memory_count: u32,
        pub created_at: u64,
        pub last_active: u64,
    }
}

http_object! {
    /// One row of a session listing.
    #[derive(Clone, Debug)]
    pub struct SessionSummary {
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub session_id: u64,
        pub created_at_unix_nanos: u64,
        pub last_active_unix_nanos: u64,
        pub title: Option<String>,
        pub memory_count: u32,
    }
}

http_object! {
    /// `list_sessions` page metadata.
    #[derive(Clone, Debug)]
    pub struct ListSessionsMeta {
        /// The id the deployment names the space by; a request may send it back
        /// to address the same space.
        pub space_id: String,
        /// Absent on the last page.
        pub next_cursor: Option<String>,
    }
}

http_object! {
    /// One cursor page of the selected space's sessions, most recently active
    /// first.
    /// A page can hold fewer than `limit` rows, even none, and still carry
    /// `meta.next_cursor`; page until it is absent.
    #[derive(Clone, Debug)]
    pub struct ListSessionsResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub data: Vec<SessionSummary>,
        pub meta: ListSessionsMeta,
    }
}

/// `delete_session` query. Soft unless `hard` is asked for by name.
#[derive(Clone, Debug, Default, Serialize)]
pub struct DeleteSessionQuery {
    #[serde(skip_serializing_if = "is_false")]
    pub hard: bool,
}

http_object! {
    /// `delete_session` result.
    #[derive(Clone, Debug)]
    pub struct SessionErased {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// The id the deployment names the space by; a request may send it back
        /// to address the same space.
        pub space_id: String,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub session_id: u64,
        pub existed: bool,
        pub memories_forgotten: u64,
    }
}

// --- entity authoring ------------------------------------------------------

/// `update_entity` input — a WHOLESALE replace, matching the edge's `PUT`.
///
/// An omitted `aliases` or `attributes` CLEARS it. `get_entity` returns both,
/// so a read-modify-write round-trips.
#[derive(Clone, Debug, Default, Serialize)]
pub struct UpdateEntityInput {
    pub canonical_name: String,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub aliases: Vec<String>,
    /// The complete attribute blob, lowercase hex.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub attributes: Option<String>,
}

/// `rename_entity` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct RenameEntityInput {
    pub new_canonical_name: String,
}

/// `merge_entities` input. The entity named in the call is the SURVIVOR.
#[derive(Clone, Debug, Serialize)]
pub struct MergeEntitiesInput {
    /// The entity to fold into the survivor.
    pub merged: String,
    pub confidence: f32,
    #[serde(skip_serializing_if = "String::is_empty")]
    pub reason: String,
}

impl Default for MergeEntitiesInput {
    fn default() -> Self {
        Self {
            merged: String::new(),
            confidence: 1.0,
            reason: String::new(),
        }
    }
}

http_object! {
    /// `merge_entities` result.
    #[derive(Clone, Debug)]
    pub struct MergeEntitiesResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub audit_id: String,
        /// How long the merge stays reversible.
        pub grace_period_seconds: u64,
    }
}

http_object! {
    /// `unmerge_entity` result.
    #[derive(Clone, Debug)]
    pub struct UnmergeEntityResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub restored_entity_id: String,
    }
}

/// `tombstone_entity` query.
#[derive(Clone, Debug, Default, Serialize)]
pub struct TombstoneEntityQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
}

http_object! {
    /// `tombstone_entity` result.
    #[derive(Clone, Debug)]
    pub struct TombstoneResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub tombstoned_at_unix_nanos: u64,
    }
}

// --- statement authoring ---------------------------------------------------

/// `create_statement` input.
///
/// `event_at` is when the thing HAPPENED; `valid_from`/`valid_to` are when the
/// claim is held to be true. A meeting that happened Monday and is believed
/// from Tuesday has different values for the two.
#[derive(Clone, Debug, Serialize)]
pub struct CreateStatementInput {
    /// `fact` | `preference` | `event` | `attribute` | `relation` | `directive`.
    pub kind: String,
    pub subject: String,
    pub predicate: String,
    pub object: StatementObject,
    pub confidence: f32,
    #[serde(skip_serializing_if = "is_zero_u64")]
    pub event_at_unix_nanos: u64,
    #[serde(skip_serializing_if = "is_zero_u64")]
    pub valid_from_unix_nanos: u64,
    #[serde(skip_serializing_if = "is_zero_u64")]
    pub valid_to_unix_nanos: u64,
    #[serde(skip_serializing_if = "is_zero_u32")]
    pub extractor_id: u32,
    #[serde(skip_serializing_if = "is_zero_u32")]
    pub schema_version: u32,
    /// Canonical decimal string on the wire.
    #[serde(skip_serializing_if = "is_zero_u64", serialize_with = "as_decimal")]
    pub session_id: u64,
    /// Memory ids this claim rests on (128-bit decimal strings).
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub evidence: Vec<String>,
}

impl Default for CreateStatementInput {
    fn default() -> Self {
        Self {
            kind: "fact".to_string(),
            subject: String::new(),
            predicate: String::new(),
            object: StatementObject::Value {
                value: StatementValue::Bool { value: true },
            },
            confidence: 1.0,
            event_at_unix_nanos: 0,
            valid_from_unix_nanos: 0,
            valid_to_unix_nanos: 0,
            extractor_id: 0,
            schema_version: 0,
            session_id: 0,
            evidence: Vec::new(),
        }
    }
}

http_object! {
    /// `create_statement` result.
    #[derive(Clone, Debug)]
    pub struct CreateStatementResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub statement_id: String,
        /// A statement this one automatically superseded, when Brain recognised it
        /// as a revision of an existing claim.
        pub auto_superseded: Option<String>,
        /// The chain this claim belongs to — its stable identity across revisions.
        pub chain_root: String,
    }
}

http_object! {
    /// `supersede_statement` result.
    #[derive(Clone, Debug)]
    pub struct SupersedeStatementResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub new_statement_id: String,
        pub chain_root: String,
        pub version: u32,
    }
}

/// `tombstone_statement` / `retract_statement` query.
#[derive(Clone, Debug, Default, Serialize)]
pub struct RetireStatementQuery {
    /// Why it is being retired; the edge records `user_request` when `None`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<RetireReason>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
}

http_object! {
    /// `retract_statement` result.
    ///
    /// A retraction is stronger than a tombstone: the content itself is scheduled
    /// to be zeroed, and `will_zero_at_unix_nanos` says when.
    #[derive(Clone, Debug)]
    pub struct RetractStatementResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub retracted_at_unix_nanos: u64,
        pub will_zero_at_unix_nanos: u64,
    }
}

/// `statement_history` query.
#[derive(Clone, Debug, Default, Serialize)]
pub struct StatementHistoryQuery {
    #[serde(skip_serializing_if = "is_false")]
    pub include_tombstoned: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// `statement_history` result — every version of one claim, oldest first.
    #[derive(Clone, Debug)]
    pub struct StatementHistoryResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub items: Vec<StatementDetail>,
        pub chain_root: String,
        pub total_versions: u32,
        pub next_cursor: Option<String>,
    }
}

// --- relation authoring ----------------------------------------------------

/// `create_relation` input.
#[derive(Clone, Debug, Serialize)]
pub struct CreateRelationInput {
    /// A declared relation type or the wording of an open relation.
    pub relation_type: String,
    /// Meaning of unmatched wording, stored on an open `brain:related_to` relation.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub definition: Option<String>,
    pub from_entity: String,
    pub to_entity: String,
    pub confidence: f32,
    #[serde(skip_serializing_if = "is_zero_u64")]
    pub valid_from_unix_nanos: u64,
    #[serde(skip_serializing_if = "is_zero_u64")]
    pub valid_to_unix_nanos: u64,
    #[serde(skip_serializing_if = "is_zero_u32")]
    pub extractor_id: u32,
    /// Canonical decimal string on the wire.
    #[serde(skip_serializing_if = "is_zero_u64", serialize_with = "as_decimal")]
    pub session_id: u64,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub evidence: Vec<String>,
    /// An opaque property blob, lowercase hex. A supersede REPLACES it, which
    /// is why `get_relation` returns it.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub properties: Option<String>,
}

impl Default for CreateRelationInput {
    fn default() -> Self {
        Self {
            relation_type: String::new(),
            definition: None,
            from_entity: String::new(),
            to_entity: String::new(),
            confidence: 1.0,
            valid_from_unix_nanos: 0,
            valid_to_unix_nanos: 0,
            extractor_id: 0,
            session_id: 0,
            evidence: Vec::new(),
            properties: None,
        }
    }
}

http_object! {
    /// `create_relation` result.
    #[derive(Clone, Debug)]
    pub struct CreateRelationResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub relation_id: String,
    }
}

http_object! {
    /// `supersede_relation` result.
    #[derive(Clone, Debug)]
    pub struct SupersedeRelationResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub new_relation_id: String,
        pub version: u32,
    }
}

/// `tombstone_relation` query.
#[derive(Clone, Debug, Default, Serialize)]
pub struct TombstoneRelationQuery {
    /// Why the edge is being retired; the edge records `user_request` when
    /// `None`. The same audit reasons as [`RetireStatementQuery`].
    #[serde(skip_serializing_if = "Option::is_none")]
    pub reason: Option<RetireReason>,
    /// A human note kept alongside the reason.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub message: Option<String>,
}

// --- schema introspection + drop -------------------------------------------

/// `list_schemas` query.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListSchemasQuery {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// One schema version.
    #[derive(Clone, Debug)]
    pub struct SchemaVersion {
        pub schema_version: u32,
        pub uploaded_at_unix_nanos: u64,
        pub has_source_text: bool,
    }
}

http_object! {
    /// `list_schemas` result.
    #[derive(Clone, Debug)]
    pub struct ListSchemasResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub namespace: String,
        pub items: Vec<SchemaVersion>,
        pub total: u32,
        pub next_cursor: Option<String>,
    }
}

http_object! {
    /// One registered extractor.
    #[derive(Clone, Debug)]
    pub struct Extractor {
        /// The id statements carry as `extractor_id`.
        pub extractor_id: u32,
        pub namespace: String,
        pub name: String,
        pub kind: ExtractorKind,
        pub schema_version: u32,
        pub created_at_unix_nanos: u64,
    }
}

/// Paging for `list_extractors`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListExtractorsQuery {
    /// Page size from 1 to 1000. Defaults to 50.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Opaque hex continuation from the previous page's `next_cursor`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// `list_extractors` page metadata.
    #[derive(Clone, Debug)]
    pub struct ListExtractorsMeta {
        /// Absent on the last page.
        pub next_cursor: Option<String>,
    }
}

http_object! {
    /// One cursor page of the extractors the selected scope resolves, ordered by
    /// qualified name. Read-only: extraction is always-on.
    /// A page can hold fewer than `limit` rows, even none, and still carry
    /// `meta.next_cursor`; page until it is absent.
    #[derive(Clone, Debug)]
    pub struct ListExtractorsResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub data: Vec<Extractor>,
        pub meta: ListExtractorsMeta,
    }
}

http_object! {
    /// One entity type: its id, its `<namespace>:<Name>` qname, and whether a
    /// schema document declared it.
    #[derive(Clone, Debug)]
    pub struct EntityType {
        /// The type's id: `entity_type_id` on `create_entity`, `type_id` on
        /// `list_entities`.
        pub entity_type_id: u32,
        /// `brain:Person` for a built-in, the caller's own namespace for a type
        /// they declared or the extractor coined.
        pub type_qname: String,
        /// False when a write coined the type rather than a document declaring
        /// it. Both are usable; only a declared type survives a schema replace.
        pub declared: bool,
        pub created_at_unix_nanos: u64,
    }
}

/// Paging for `list_entity_types`.
#[derive(Clone, Debug, Default, Serialize)]
pub struct ListEntityTypesQuery {
    /// Page size from 1 to 1000. Defaults to 50.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// Opaque hex continuation from the previous page's `next_cursor`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub cursor: Option<String>,
}

http_object! {
    /// `list_entity_types` page metadata.
    #[derive(Clone, Debug)]
    pub struct ListEntityTypesMeta {
        /// Absent on the last page.
        pub next_cursor: Option<String>,
    }
}

http_object! {
    /// One cursor page of the entity types the caller can use, ordered by type
    /// name.
    /// A page can hold fewer than `limit` rows, even none, and still carry
    /// `meta.next_cursor`; page until it is absent.
    #[derive(Clone, Debug)]
    pub struct ListEntityTypesResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub data: Vec<EntityType>,
        pub meta: ListEntityTypesMeta,
    }
}

/// `drop_schema` query.
#[derive(Clone, Debug, Default, Serialize)]
pub struct DropSchemaQuery {
    /// Consent to orphan live rows — they survive as plain memories no longer
    /// enriched from the typed-graph tables. A type nothing uses drops
    /// without it, so this is not a generic "yes I'm sure".
    #[serde(skip_serializing_if = "is_false")]
    pub force: bool,
    /// Which scope the declaration applies at: `"namespace"` (the default —
    /// the tenant's base, which every space resolves) or `"space"`, an
    /// overlay only the caller's own space sees.
    ///
    /// Never inferred from the effective space: inferring it would turn every
    /// ordinary namespace-wide declaration into a per-space one invisible to
    /// the rest of the tenant. Anything but those two values is rejected.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub scope: Option<String>,
}

http_object! {
    /// `drop_schema` result.
    #[derive(Clone, Debug)]
    pub struct DropSchemaResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub namespace: String,
        /// The new active version, or `0` when nothing was dropped.
        pub schema_version: u32,
        pub target_kind: SchemaDropTarget,
        pub target_name: String,
        /// `false` with `live_rows > 0` means the type is still in use and
        /// `force` was not set — nothing changed.
        pub dropped: bool,
        pub live_rows: u32,
        pub validation_errors: Vec<SchemaError>,
    }
}

// --- memory extras ---------------------------------------------------------

/// `encode_vector` input — a memory whose embedding the caller computed.
///
/// `model_fingerprint` is required because vectors from different models are
/// not comparable: a recall that mixed them would rank nonsense confidently.
#[derive(Clone, Debug, Serialize)]
pub struct EncodeVectorInput {
    pub text: String,
    pub vector: Vec<f32>,
    /// 16 bytes as lowercase hex (32 characters).
    pub model_fingerprint: String,
    /// Canonical decimal string on the wire.
    #[serde(
        skip_serializing_if = "Option::is_none",
        serialize_with = "as_decimal_opt"
    )]
    pub session: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub source_context: Option<SourceContext>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kind: Option<MemoryKind>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub salience_hint: Option<f32>,
    /// Collapse a repeat onto the memory it duplicates. `true` by default:
    /// Brain dedupes this route on `(space_id, session_id, BLAKE3(text))`, so
    /// re-sending the same text returns the existing `memory_id` with
    /// `was_deduplicated` set and writes nothing new. Set `false` when the
    /// same text is a genuinely distinct observation that must coexist, and
    /// two memories are the intended outcome.
    ///
    /// Always on the wire. The edge dedupes a body that omits the field, so
    /// only an explicit `false` expresses the opt-out.
    pub deduplicate: bool,
}

impl Default for EncodeVectorInput {
    fn default() -> Self {
        Self {
            text: String::new(),
            vector: Vec::new(),
            model_fingerprint: String::new(),
            session: None,
            source_context: None,
            kind: None,
            salience_hint: None,
            deduplicate: true,
        }
    }
}

/// `materialize_procedural` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct MaterializeProceduralInput {
    /// Each session ID is a canonical decimal string on the wire.
    #[serde(
        skip_serializing_if = "Vec::is_empty",
        serialize_with = "as_decimal_vec"
    )]
    pub sessions: Vec<u64>,
    #[serde(skip_serializing_if = "is_zero_u32")]
    pub top_k: u32,
    pub min_confidence: f32,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub categories: Vec<String>,
}

http_object! {
    /// `materialize_procedural` result — directives rendered for a system prompt.
    #[derive(Clone, Debug)]
    pub struct MaterializeProceduralResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub system_block: String,
        /// The statements it was rendered from, so a caller can show its work.
        pub statement_ids: Vec<String>,
        pub total_candidates: u32,
        /// Whether the block was cut short by the token budget. `true` means some
        /// directives did not make it in — do not read the block as complete.
        pub trimmed_by_budget: bool,
    }
}

// --- query introspection ---------------------------------------------------

/// Per-query fusion weights.
#[derive(Clone, Debug, Default, Serialize)]
pub struct FusionConfig {
    pub k: u32,
    pub semantic_weight: f32,
    pub lexical_weight: f32,
    pub graph_weight: f32,
}

/// A bi-temporal window. Milliseconds, matching the edge.
#[derive(Clone, Debug, Default, Serialize)]
pub struct TimeRange {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub from_unix_ms: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub to_unix_ms: Option<u64>,
}

/// `query_explain` / `query_trace` input.
#[derive(Clone, Debug, Default, Serialize)]
pub struct QueryInput {
    pub text: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub entity_anchor: Option<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub kinds: Vec<String>,
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub predicates: Vec<String>,
    /// Each session ID is a canonical decimal string on the wire.
    #[serde(
        skip_serializing_if = "Vec::is_empty",
        serialize_with = "as_decimal_vec"
    )]
    pub sessions: Vec<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub time_range: Option<TimeRange>,
    /// Read the graph as it was BELIEVED at this record time — a different
    /// axis from `time_range`, which is when the content was true.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub as_of_record_time_unix_nanos: Option<u64>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub confidence_min: Option<f32>,
    #[serde(skip_serializing_if = "is_false")]
    pub include_tombstoned: bool,
    #[serde(skip_serializing_if = "is_false")]
    pub include_superseded: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub limit: Option<u32>,
    /// `auto`, or a pinned list of `semantic` / `lexical` / `graph`. Pinning
    /// is what makes an explain answer "what would THIS plan cost" rather than
    /// "what would the router pick today".
    #[serde(skip_serializing_if = "Vec::is_empty")]
    pub retrievers: Vec<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub fusion: Option<FusionConfig>,
}

http_object! {
    /// `query_explain` result. An estimate — nothing ran.
    #[derive(Clone, Debug)]
    pub struct QueryExplainResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub plan_text: String,
        pub estimated_cost_ms: f32,
    }
}

http_object! {
    /// `query_trace` result. A measurement — the query RAN.
    #[derive(Clone, Debug)]
    pub struct QueryTraceResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub trace_text: String,
        pub total_latency_ms: f64,
    }
}

// --- BYOK provider credentials ---------------------------------------------

/// `put_llm_credential` input.
#[derive(Clone, Default, Serialize)]
pub struct PutLlmCredentialInput {
    /// `openai` | `anthropic`.
    pub provider: String,
    /// The model to run. `None` selects the provider's configured model.
    /// The built-ins are `gpt-6.2-sol` (OpenAI) and `claude-haiku-4-5` (Anthropic).
    /// Deployments can override either default. Read the resolved values with
    /// `GET /v1/llm-credential/defaults`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub model: Option<String>,
    /// API prefix. A new key with no URL uses the official provider endpoint.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub base_url: Option<String>,
    /// A fresh provider key, required for registration or a provider or
    /// endpoint change. Omit it to change only the model of the installed
    /// credential; a keyless change of provider or endpoint is refused with
    /// `409 llm_credential.base_url_key_required`.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub api_key: Option<String>,
}

/// Redacting `Debug`, written by hand rather than derived.
///
/// The HTTP twin of [`crate::wire::types::LlmCredentialPutRequest`], carrying
/// the same live provider key. A derived `Debug` is one log line away from
/// putting that key in a file, and request logging is exactly the kind of
/// thing added later by someone who has not read this file.
impl core::fmt::Debug for PutLlmCredentialInput {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.debug_struct("PutLlmCredentialInput")
            .field("provider", &self.provider)
            .field("model", &self.model)
            .field("base_url", &self.base_url.as_ref().map(|_| "[redacted]"))
            .field("api_key", &"[redacted]")
            .finish()
    }
}

http_object! {
    /// An installed provider credential. Its fingerprint is the provider key's
    /// last four characters, verbatim, so it carries a small amount of real key
    /// material and must be treated as sensitive rather than as an opaque
    /// identifier.
    #[derive(Clone, Debug)]
    pub struct LlmCredential {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub provider: String,
        pub model: String,
        /// Effective provider API prefix.
        pub base_url: String,
        /// Whether the stored URL passes the deployment's current URL policy.
        pub base_url_allowed: bool,
        /// The provider key's last four characters, verbatim. This is a small
        /// amount of real key material, not an opaque or display-safe identifier;
        /// treat it as sensitive.
        pub fingerprint: String,
        pub created_at_unix_nanos: u64,
    }
}

http_object! {
    /// Resolved deployment model names for provider registration.
    #[derive(Clone, Debug)]
    pub struct LlmProviderDefaults {
        pub openai: String,
        pub anthropic: String,
    }
}

http_object! {
    /// `put_llm_credential` result: the credential as stored. Its fingerprint is
    /// the provider key's last four characters, verbatim; treat it as sensitive.
    #[derive(Clone, Debug)]
    pub struct PutLlmCredentialResult {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub provider: String,
        /// The model the credential runs, resolved when the request named none.
        pub model: String,
        /// The endpoint this key is sent to.
        pub base_url: String,
        pub fingerprint: String,
        /// When the credential was stored.
        pub created_at_unix_nanos: u64,
    }
}

http_object! {
    /// `delete_llm_credential` result.
    #[derive(Clone, Debug)]
    pub struct LlmCredentialDeleted {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        /// `false` when there was nothing to remove — which matters when the call
        /// is part of an incident response.
        pub deleted: bool,
    }
}

http_object! {
    /// The outcome of a provider credential check.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum LlmCredentialVerifyOutcome {
        /// Provider accepted the check.
        Ok,
        /// Provider declined the credential.
        Unauthorized,
        /// Provider route or selected model was unavailable.
        NotFound,
        /// The connection or upstream failed.
        Unreachable,
        /// The deployment destination policy refused the request.
        RefusedByPolicy,
        /// TLS negotiation or authentication failed.
        TlsError,
        /// The check deadline expired.
        Timeout,
        /// The provider rate limited the check.
        RateLimited,
    }
}

http_object! {
    /// The result of checking a provider credential.
    #[derive(Clone, Debug)]
    pub struct LlmCredentialCheck {
        /// Brain-assigned request identifier from the response header.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub server_request_id: Option<crate::ServerRequestId>,
        /// Accounting facts supplied by Brain when it answered.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        pub receipt: Option<HttpReceipt>,
        pub status: LlmCredentialVerifyOutcome,
        pub valid: Option<bool>,
        pub reason: Option<String>,
        pub provider: String,
    }
}

// --- change feed (SSE) -----------------------------------------------------

http_object! {
    /// The typed-graph detail on a change event, tagged by `type`.
    #[derive(Clone, Debug)]
    #[serde(tag = "type", rename_all = "snake_case")]
    pub enum GraphEvent {
        EntityCreated {
            entity_id: String,
            entity_type_id: u32,
            canonical_name: String,
        },
        EntityUpdated {
            entity_id: String,
            entity_type_id: u32,
            /// The entity's canonical name, or `None` when every subject who
            /// named it has been erased. A subscriber keying a display cache on
            /// this must key on `entity_id` and treat `None` as "the name is
            /// gone", not as a rename to the empty string.
            canonical_name: Option<String>,
            embedding_version_changed: bool,
        },
        EntityRenamed {
            entity_id: String,
            /// The name the entity carried before the rename, or `None` when that
            /// spelling is no longer readable.
            old_canonical_name: Option<String>,
            /// The name it carries after, or `None` when no readable spelling is
            /// left. **Do not fall back to the old name on `None`**: the entity
            /// is unnamed, not unchanged.
            new_canonical_name: Option<String>,
            old_moved_to_alias: bool,
        },
        EntityMerged {
            survivor: String,
            merged: String,
            audit_id: String,
            confidence: f32,
            statements_rerouted: u32,
            relations_rerouted: u32,
        },
        EntityUnmerged {
            restored_entity_id: String,
            from_survivor: String,
            audit_id: String,
        },
        EntityTombstoned {
            entity_id: String,
            reason: String,
        },
        StatementCreated {
            statement_id: String,
            /// The statement kind's name, as `kind` on a statement read.
            kind: String,
            subject: String,
            predicate: String,
            confidence: f32,
            /// Whether the source affirms the statement or denies it.
            #[serde(deserialize_with = "object_shape::wire")]
            polarity: Polarity,
        },
        StatementSuperseded {
            old_statement_id: String,
            new_statement_id: String,
            chain_root: String,
        },
        StatementTombstoned {
            statement_id: String,
            reason: String,
        },
        RelationCreated {
            relation_id: String,
            relation_type: String,
            from: String,
            to: String,
        },
        RelationSuperseded {
            old_relation_id: String,
            new_relation_id: String,
        },
        RelationTombstoned {
            relation_id: String,
            reason: String,
        },
        SchemaUpdated {
            namespace: String,
            from_version: u32,
            to_version: u32,
        },
    }
}

http_object! {
    /// A memory-graph edge event.
    #[derive(Clone, Debug)]
    pub struct EdgeEvent {
        pub from_kind: EdgeEndKind,
        pub from_id: String,
        pub to_kind: EdgeEndKind,
        pub to_id: String,
        pub kind: EdgeEventKind,
        pub relation_type_id: Option<u32>,
        pub weight: f32,
        pub relation_id: Option<String>,
        pub superseded_relation_id: Option<String>,
        pub origin: EdgeOrigin,
    }
}

http_object! {
    /// A write transition in the exact-space lifecycle journal.
    #[derive(Clone, Debug)]
    pub struct LifecycleEvent {
        #[serde(skip)]
        cursor: String,
        #[serde(deserialize_with = "decimal_u64")]
        pub position: u64,
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub write_lsn: u64,
        pub member: u32,
        #[serde(deserialize_with = "decimal_u64")]
        pub attempt: u64,
        pub state: LifecycleState,
    }
}

http_object! {
    #[derive(Clone, Debug)]
    #[serde(tag = "state", rename_all = "snake_case")]
    pub enum LifecycleState {
        Accepted,
        RepairStarted,
        Queued {
            obligation: LifecycleObligation,
        },
        Started {
            obligation: LifecycleObligation,
        },
        Retrying {
            obligation: LifecycleObligation,
        },
        Completed {
            obligation: LifecycleObligation,
            #[serde(deserialize_with = "decimal_u64")]
            count: u64,
        },
        Skipped {
            obligation: LifecycleObligation,
        },
        Replaced {
            obligation: LifecycleObligation,
            replacement: LifecycleObligation,
        },
        /// A stage failed; the write will not settle in this attempt. Independent
        /// stages may still drain.
        Failed {
            #[serde(deserialize_with = "object_shape::wire")]
            stage: LifecycleStage,
            #[serde(deserialize_with = "object_shape::wire")]
            cause: LifecycleFailureCause,
        },
        /// The attempt ended with all required work complete.
        Settled,
        /// The attempt ended with nothing outstanding and a stage failure
        /// recorded, the failure named here. Sent once per such attempt; only an
        /// operator repair continues the write.
        Halted {
            #[serde(deserialize_with = "object_shape::wire")]
            stage: LifecycleStage,
            #[serde(deserialize_with = "object_shape::wire")]
            cause: LifecycleFailureCause,
        },
    }
}

http_object! {
    #[derive(Clone, Debug)]
    pub struct LifecycleObligation {
        #[serde(deserialize_with = "object_shape::wire")]
        pub stage: LifecycleStage,
        pub item: String,
        #[serde(deserialize_with = "decimal_u64")]
        pub token: u64,
    }
}

http_object! {
    /// An inclusive range of evicted journal positions.
    #[derive(Clone, Debug)]
    pub struct LaggedEvent {
        #[serde(skip)]
        cursor: String,
        #[serde(deserialize_with = "decimal_u64")]
        pub first_missed: u64,
        #[serde(deserialize_with = "decimal_u64")]
        pub last_missed: u64,
    }
}

http_object! {
    /// Live business events lost because the reader fell behind the live
    /// feed. The live feed has no replay: refetch the affected state. The
    /// frame's cursor is the journal position already reached.
    #[derive(Clone, Debug)]
    pub struct LiveLaggedEvent {
        #[serde(skip)]
        cursor: String,
        #[serde(deserialize_with = "decimal_u64")]
        pub missed: u64,
    }
}

impl LifecycleEvent {
    #[must_use]
    pub fn cursor(&self) -> &str {
        &self.cursor
    }

    pub fn decode(data: &str, cursor: String) -> Result<Self, serde_json::Error> {
        let mut event: Self = serde_json::from_str(data)?;
        event.cursor = cursor;
        Ok(event)
    }
}

impl LiveLaggedEvent {
    #[must_use]
    pub fn cursor(&self) -> &str {
        &self.cursor
    }

    pub fn decode(data: &str, cursor: String) -> Result<Self, serde_json::Error> {
        let mut event: Self = serde_json::from_str(data)?;
        event.cursor = cursor;
        Ok(event)
    }
}

impl LaggedEvent {
    #[must_use]
    pub fn cursor(&self) -> &str {
        &self.cursor
    }

    pub fn decode(data: &str, cursor: String) -> Result<Self, serde_json::Error> {
        let mut event: Self = serde_json::from_str(data)?;
        if event.first_missed == 0 || event.last_missed < event.first_missed {
            return Err(serde::de::Error::custom(
                "invalid missed subscription positions",
            ));
        }
        event.cursor = cursor;
        Ok(event)
    }
}

http_object! {
    /// A memory was superseded by another memory.
    #[derive(Clone, Debug)]
    pub struct SupersededEvent {
        #[serde(skip)]
        cursor: String,
        #[serde(deserialize_with = "decimal_u128")]
        pub memory_id: u128,
        #[serde(deserialize_with = "decimal_u128")]
        pub superseded_by: u128,
    }
}

impl SupersededEvent {
    #[must_use]
    pub fn cursor(&self) -> &str {
        &self.cursor
    }

    pub fn decode(data: &str, cursor: String) -> Result<Self, serde_json::Error> {
        let mut event: Self = serde_json::from_str(data)?;
        event.cursor = cursor;
        Ok(event)
    }
}

http_object! {
    /// A forgotten memory was restored.
    #[derive(Clone, Debug)]
    pub struct RestoredEvent {
        #[serde(skip)]
        cursor: String,
        #[serde(deserialize_with = "decimal_u128")]
        pub memory_id: u128,
    }
}

impl RestoredEvent {
    #[must_use]
    pub fn cursor(&self) -> &str {
        &self.cursor
    }

    pub fn decode(data: &str, cursor: String) -> Result<Self, serde_json::Error> {
        let mut event: Self = serde_json::from_str(data)?;
        event.cursor = cursor;
        Ok(event)
    }
}

http_object! {
    /// A memory was forgotten.
    #[derive(Clone, Debug)]
    pub struct ForgottenEvent {
        #[serde(skip)]
        cursor: String,
        #[serde(deserialize_with = "decimal_u128")]
        pub memory_id: u128,
        pub mode: HttpForgetMode,
    }
}

impl ForgottenEvent {
    #[must_use]
    pub fn cursor(&self) -> &str {
        &self.cursor
    }

    pub fn decode(data: &str, cursor: String) -> Result<Self, serde_json::Error> {
        let mut event: Self = serde_json::from_str(data)?;
        event.cursor = cursor;
        Ok(event)
    }
}

http_object! {
    /// The forget mode reported by a journal event.
    #[derive(Clone, Copy, Debug, PartialEq, Eq)]
    #[serde(rename_all = "snake_case")]
    pub enum HttpForgetMode {
        Soft,
        Hard,
    }
}

fn decimal_u128<'de, D: serde::Deserializer<'de>>(decoder: D) -> Result<u128, D::Error> {
    let value = String::deserialize(decoder)?;
    if value.is_empty()
        || (value.len() > 1 && value.starts_with('0'))
        || !value.bytes().all(|byte| byte.is_ascii_digit())
    {
        return Err(serde::de::Error::custom(
            "expected an unsigned decimal string",
        ));
    }
    value.parse().map_err(serde::de::Error::custom)
}

http_object! {
    /// One change-feed event.
    #[derive(Clone, Debug)]
    pub struct SubscriptionEvent {
        pub event_type: String,
        /// A 128-bit decimal string.
        pub memory_id: String,
        /// Canonical decimal string on the wire; `None` (JSON `null`) for a
        /// sessionless memory.
        #[serde(deserialize_with = "decimal_u64_opt")]
        pub session_id: Option<u64>,
        pub text: String,
        pub kind: MemoryKind,
        pub salience: f32,
        pub timestamp_unix_nanos: u64,
        /// The WAL position of the business event.
        /// Canonical decimal string on the wire.
        #[serde(deserialize_with = "decimal_u64")]
        pub lsn: u64,
        pub graph: Option<GraphEvent>,
        pub edge: Option<EdgeEvent>,
    }
}

http_object! {
    /// The terminal event, sent once when the feed closes.
    #[derive(Clone, Debug)]
    pub struct SubscriptionClosed {
        /// The last journal position delivered, when available.
        #[serde(deserialize_with = "serde::Deserialize::deserialize")]
        pub final_cursor: Option<String>,
        /// `unsubscribed` | `ended` | `error`.
        pub reason: String,
    }
}

http_object! {
    /// The opening frame of a subscription: the receipt for opening it.
    struct SubscriptionOpening {
        receipt: Box<HttpReceipt>,
    }
}

impl HttpReceipt {
    /// Decodes a subscription's opening frame, `{"receipt": {...}}`.
    pub fn decode_opening(data: &str) -> Result<Box<Self>, serde_json::Error> {
        serde_json::from_str::<SubscriptionOpening>(data).map(|opening| opening.receipt)
    }
}

impl SubscriptionClosed {
    pub fn decode(data: &str) -> Result<Self, serde_json::Error> {
        let closed: Self = serde_json::from_str(data)?;
        if !matches!(closed.reason.as_str(), "unsubscribed" | "ended" | "error") {
            return Err(serde::de::Error::custom(
                "invalid subscription close reason",
            ));
        }
        if closed
            .final_cursor
            .as_ref()
            .is_some_and(|cursor| cursor.is_empty() || cursor.contains('\0'))
        {
            return Err(serde::de::Error::custom(
                "invalid final subscription cursor",
            ));
        }
        Ok(closed)
    }
}

/// `subscribe` query.
#[derive(Clone, Debug, Default, Serialize)]
pub struct SubscribeQuery {
    /// Comma-separated session ids.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub sessions: Option<String>,
    /// Comma-separated memory kind names.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub kinds: Option<String>,
    /// Comma-separated memory ids (decimal).
    #[serde(skip_serializing_if = "Option::is_none")]
    pub memories: Option<String>,
    #[serde(skip_serializing_if = "is_false")]
    pub include_history: bool,
    /// Exclusive initial journal cursor.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub from_cursor: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub max_inflight: Option<u32>,
}

#[cfg(test)]
mod credential_redaction_tests {
    use super::PutLlmCredentialInput;

    #[test]
    fn debug_hides_the_provider_key_and_keeps_the_rest() {
        let input = PutLlmCredentialInput {
            provider: "openai".into(),
            model: Some("gpt-4o".into()),
            api_key: Some("sk-live-DO-NOT-LOG".into()),
            base_url: None,
        };
        let shown = format!("{input:?}");
        assert!(!shown.contains("sk-live-DO-NOT-LOG"), "{shown}");
        assert!(shown.contains("openai"), "{shown}");
        assert!(shown.contains("gpt-4o"), "{shown}");
    }
}

/// The object rule's structural guards, checked over this module's source:
/// no type here takes `Deserialize` from anything but `http_object!` or
/// `validated_by!`, and every field holding a reused wire DTO decodes through
/// `object_shape::wire` or through one of the hooks in
/// `SCALAR_FIRST_HOOKS`, each of which reads a scalar first. Any other
/// `deserialize_with` hook on such a field fails the sweep.
#[cfg(test)]
mod object_rule_sweep {
    const TYPES: &str = include_str!("types.rs");
    const SSE: &str = include_str!("sse.rs");

    /// The line without a trailing `//` comment, trimmed.
    fn code(line: &str) -> &str {
        line.split("//").next().unwrap_or("").trim()
    }

    const WIRE_PATH: &str = "crate::wire::";

    /// The guard every reused wire DTO field decodes through by default.
    const WIRE_GUARD: &str = "object_shape::wire";

    /// The only other hooks a reused wire DTO field may decode through, each
    /// with why it refuses an array or a map on its own.
    const SCALAR_FIRST_HOOKS: [(&str, &str); 3] = [
        (
            "schema_generation_hex",
            "reads a String first, so an array or a map is refused",
        ),
        (
            "SpaceStatusFailure::stage",
            "reads a String first, so an array or a map is refused",
        ),
        (
            "SpaceStatusFailure::cause",
            "reads a String first, so an array or a map is refused",
        ),
    ];

    /// The hook named by the first `deserialize_with = "…"` in `text`.
    fn hook(text: &str) -> Option<&str> {
        let (_, rest) = text.split_once("deserialize_with = \"")?;
        rest.split_once('"').map(|(name, _)| name)
    }

    fn accepted_hook(name: &str) -> bool {
        name == WIRE_GUARD || SCALAR_FIRST_HOOKS.iter().any(|(hook, _)| *hook == name)
    }

    /// Every name `src` binds to a wire type: each item of every
    /// `use crate::wire::…` import, braced or single, under its `as` alias
    /// when it has one.
    fn reused_wire_names(src: &str) -> Vec<&str> {
        let mut names = Vec::new();
        for line_start in src.match_indices("use crate::wire::").map(|(at, _)| at) {
            let line = &src[src[..line_start].rfind('\n').map_or(0, |at| at + 1)..line_start];
            if !matches!(line.trim(), "" | "pub") {
                continue;
            }
            let import = &src[line_start..];
            let import = &import[..import.find(';').expect("import ends with `;`")];
            let items = match (import.find('{'), import.rfind('}')) {
                (Some(open), Some(close)) => &import[open + 1..close],
                _ => import.rsplit("::").next().unwrap_or(""),
            };
            for item in items
                .split(',')
                .map(str::trim)
                .filter(|item| !item.is_empty())
            {
                let name = match item.split_once(" as ") {
                    Some((_, alias)) => alias.trim(),
                    None => item.rsplit("::").next().unwrap_or(item),
                };
                names.push(name);
            }
        }
        names
    }

    fn names_wire_type(ty: &str, names: &[&str]) -> bool {
        ty.contains(WIRE_PATH)
            || ty
                .split(|c: char| !c.is_ascii_alphanumeric() && c != '_')
                .any(|word| names.contains(&word))
    }

    /// The fields of `src`'s `http_object!` items that hold a wire type and
    /// decode through neither `object_shape::wire` nor a hook in
    /// `SCALAR_FIRST_HOOKS`, and how many wire-typed fields there were.
    fn unguarded_wire_fields(file: &str, src: &str) -> (usize, Vec<String>) {
        let reused = reused_wire_names(src);
        let mut depth = 0usize;
        let mut attrs = String::new();
        let mut checked = 0usize;
        let mut unguarded = Vec::new();
        for (index, raw) in src.lines().enumerate() {
            let line = code(raw);
            if depth == 0 {
                if line == "http_object! {" {
                    depth = 1;
                }
                continue;
            }
            if line.starts_with("#[") || line.starts_with("///") || raw.trim().starts_with("///") {
                attrs.push_str(line);
            } else {
                for ty in field_types(line) {
                    if names_wire_type(ty, &reused) {
                        checked += 1;
                        if !hook(ty).or_else(|| hook(&attrs)).is_some_and(accepted_hook) {
                            unguarded.push(format!("{file}:{}: {line}", index + 1));
                        }
                    }
                }
                attrs.clear();
            }
            let opens = line.matches('{').count();
            let closes = line.matches('}').count();
            depth = (depth + opens).saturating_sub(closes);
        }
        (checked, unguarded)
    }

    /// The declared types of the fields a line holds: `name: Type,`,
    /// `Variant(Type),` and `Variant { a: A, b: B },`.
    fn field_types(line: &str) -> Vec<&str> {
        let Some(line) = line.strip_suffix(',') else {
            return Vec::new();
        };
        if line.starts_with('#') {
            return Vec::new();
        }
        if let Some((head, rest)) = line.split_once(" { ") {
            if head.chars().all(|c| c.is_ascii_alphanumeric()) {
                return rest
                    .trim_end_matches('}')
                    .split(", ")
                    .filter_map(|field| field.split_once(": ").map(|(_, ty)| ty))
                    .collect();
            }
        }
        if let Some((head, rest)) = line.split_once('(') {
            if head.chars().all(|c| c.is_ascii_alphanumeric()) && rest.ends_with(')') {
                return vec![&rest[..rest.len() - 1]];
            }
        }
        match line.split_once(": ") {
            Some((name, ty))
                if name
                    .trim_start_matches("pub ")
                    .chars()
                    .all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '_') =>
            {
                vec![ty]
            }
            _ => Vec::new(),
        }
    }

    #[test]
    fn no_type_derives_deserialize_outside_the_object_macros() {
        for (file, src) in [("types.rs", TYPES), ("sse.rs", SSE)] {
            for (index, line) in src.lines().enumerate() {
                let line = code(line);
                let derive = line.starts_with("#[derive(") && line.contains("Deserialize");
                let remote = line.starts_with("#[serde(") && line.contains("remote");
                assert!(
                    !derive && !remote,
                    "{file}:{}: `{line}` — declare the type through http_object!",
                    index + 1
                );
            }
        }
    }

    #[test]
    fn reused_wire_fields_decode_through_the_wire_guard() {
        let reused = reused_wire_names(TYPES);
        for name in [
            "Span",
            "Polarity",
            "InspectRelationState",
            "InspectQuestionSource",
            "MemoryInspectSectionName",
            "ExtractionMode",
        ] {
            assert!(reused.contains(&name), "the sweep did not collect {name}");
        }
        let mut checked = 0usize;
        let mut unguarded = Vec::new();
        for (file, src) in [("types.rs", TYPES), ("sse.rs", SSE)] {
            let (seen, missing) = unguarded_wire_fields(file, src);
            checked += seen;
            unguarded.extend(missing);
        }
        assert!(checked > 45, "the sweep saw {checked} reused-type fields");
        assert!(unguarded.is_empty(), "unguarded: {unguarded:#?}");
        for (name, _) in SCALAR_FIRST_HOOKS {
            let hooked = format!("deserialize_with = \"{name}\"");
            assert!(TYPES.contains(&hooked), "allowlisted hook {name} is unused");
        }
    }

    #[test]
    fn the_sweep_finds_every_import_form_and_path() {
        let src = [
            "pub use crate::wire::types::{Plain, Wire as Aliased};",
            "use crate::wire::types::Single;",
            "pub use crate::wire::types::Other as Renamed;",
            "// use crate::wire::types::Commented;",
            "http_object! {",
            "    pub struct Holder {",
            "        #[serde(deserialize_with = \"object_shape::wire\")]",
            "        pub guarded: Plain,",
            "        pub aliased: Vec<Aliased>,",
            "        pub single: Option<Single>,",
            "        pub renamed: Renamed,",
            "        pub pathed: Option<crate::wire::types::Pathed>,",
            "        pub commented: Commented,",
            "        pub own: String,",
            "        #[serde(deserialize_with = \"schema_generation_hex\")]",
            "        pub listed: Plain,",
            "        #[serde(deserialize_with = \"lenient_text\")]",
            "        pub unlisted: Plain,",
            "    }",
            "}",
        ]
        .join("\n");
        assert_eq!(
            reused_wire_names(&src),
            ["Plain", "Aliased", "Single", "Renamed"]
        );
        let (checked, unguarded) = unguarded_wire_fields("fixture", &src);
        assert_eq!(checked, 7);
        assert_eq!(
            unguarded,
            [
                "fixture:9: pub aliased: Vec<Aliased>,",
                "fixture:10: pub single: Option<Single>,",
                "fixture:11: pub renamed: Renamed,",
                "fixture:12: pub pathed: Option<crate::wire::types::Pathed>,",
                "fixture:18: pub unlisted: Plain,",
            ]
        );
    }
}
