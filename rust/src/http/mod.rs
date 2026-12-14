//! The HTTP tier of the Brain SDK — [`BrainHttpClient`] + its contract types.
//!
//! Talks JSON to the Brain HTTP edge (`brain-edge` self-hosted, or the Arc cloud
//! gateway). The native wire client is [`crate::BrainClient`]. The method names,
//! request fields, response fields, and error shape match the Python and
//! TypeScript SDKs exactly.

pub mod client;
pub mod error;
pub mod retry;
pub mod sse;
pub mod types;

pub use client::{BrainHttpClient, BrainHttpClientConfig, DEFAULT_BASE_URL, DEFAULT_TIMEOUT};
pub use error::{BrainHttpError, FieldError};
pub use retry::HttpRetryPolicy;
pub use types::{
    Capabilities, ClaimState, Coverage, CreateEntityInput, CreateEntityResult, CreateRelationInput,
    CreateRelationResult, CreateSessionInput, CreateSpaceInput, CreateStatementInput,
    CreateStatementResult, DeleteSessionQuery, DropReason, DropSchemaQuery, DropSchemaResult,
    EdgeEndKind, EdgeEvent, EdgeKind, EdgeOrigin, EmptyReason, EncodeInput, EncodeResult,
    EncodeTrace, EncodeTraceArtifacts, EncodeTraceDedup, EncodeTraceEntity, EncodeTraceIndex,
    EncodeTraceRelation, EncodeTraceStage, EncodeTraceStatement, EncodeVectorInput, Endpoint,
    EntityDetail, EntityType, ExchangeMember, Extractor, ExtractorKind, ForgetInput, ForgetResult,
    FusionConfig, GetRelationQuery, GetStatementQuery, GraphEdge, GraphEvent, GraphFetchQuery,
    GraphNode, GraphPage, HttpProviderUsage, HttpReceipt, HttpReceiptOutcome, HttpSchemaDecl,
    InferenceStep, Known, LaneScore, LinkInput, LinkResult, ListEntitiesQuery, ListEntitiesResult,
    ListEntityTypesResult, ListExtractorsResult, ListRelationsQuery, ListRelationsResult,
    ListSchemasQuery, ListSchemasResult, ListSessionsQuery, ListSessionsResult, ListSpacesQuery,
    ListSpacesResult, ListStatementsQuery, ListStatementsResult, LlmCredential, LlmCredentialCheck,
    LlmCredentialDeleted, LlmProviderDefaults, MatchedStatement, MaterializeProceduralInput,
    MaterializeProceduralResult, MemoryEdge, MemoryHit, MemoryInspect, MemoryKind, MemoryListItem,
    MemoryListPage, MemoryListQuery, MemoryListSort, MemoryListTimeAxis, MemoryState,
    MergeEntitiesInput, MergeEntitiesResult, Permissions, PlanInput, PlanResult, PlanStep,
    ProjectorDropCause, PutLlmCredentialInput, PutLlmCredentialResult, QueryExplainResult,
    QueryInput, QueryTraceResult, ReadStrategy, ReasonInput, ReasonResult, RecallCell, RecallClaim,
    RecallEdge, RecallGraph, RecallInput, RecallResult, RecallScope, RecallTrace,
    RecallTraceAssembly, RecallTraceCandidate, RecallTraceDiagnostics, RecallTraceEmbed,
    RecallTraceFilterChain, RecallTraceFusion, RecallTraceFusionItem, RecallTraceGap,
    RecallTraceProjectorDrop, RecallTraceRerank, RecallTraceResolution, RecallTraceRetriever,
    RecallTraceScore, RecallTraceScorerPromotion, RecallTraceSpaceRead, RecallTraceSpaceTip,
    RecallTraceStatementSource, RelationDetail, RenameEntityInput, ResolutionOutcome,
    ResolutionTier, ResolveEntityInput, ResolveEntityResult, RetireReason, RetireStatementQuery,
    RetractStatementResult, RetrieverName, RetrieverStatus, Schema, SchemaDeclKind,
    SchemaDropTarget, SchemaError, SchemaGetQuery, SchemaReplaceInput, SchemaReplaceResult,
    SchemaSeverity, SchemaUploadInput, SchemaUploadResult, SchemaValidateInput,
    SchemaValidateResult, SchemaVersion, SessionErased, SessionProvision, SessionSummary,
    ShapeDisposition, SpaceCounts, SpaceErased, SpaceProvision, SpaceState, SpaceSummary,
    StageArtifact, StageEvent, StageGraph, StageGraphEdge, StageGraphNode, StageKeywordField,
    StageKind, StageRecord, StatementDetail, StatementHistoryQuery, StatementHistoryResult,
    StatementObject, StatementValue, StoreClassBytes, SubscribeQuery, SubscriptionClosed,
    SubscriptionEvent, SupersedeRelationResult, SupersedeStatementResult, TimeRange,
    TombstoneEntityQuery, TombstoneReason, TombstoneRelationQuery, TombstoneResult, TraceItem,
    TraceItemKind, TraceStatus, TraversalPath, TraversalStep, TraverseInput, TraverseResult,
    TrustTier, UnknownReason, UnlinkInput, UnlinkResult, UnmergeEntityResult, UpdateEntityInput,
    WaitMode, Want, Whoami,
};

pub use sse::{FeedItem, Subscription};
pub use types::{
    AdmissionDisposition, AdmissionReason, AdmitFailure, AdmitReceiptRowView, AdmitReceiptView,
    AnchorFailure, AssertionId, AssertionInspectRow, AssertionInspectView, AssertionLiteral,
    AssertionTime, CivilDateTime, ComposeDisposition, ComposeFailure, ComposeReason,
    ComposeReceiptRowView, ComposeReceiptView, DerivationReceiptView, DetectFailure,
    DetectReceiptView, DetectedSpanView, DowngradeReason, EntityProvenance, EventTime, FactType,
    Modality, Polarity, Predicate, PromotedEventTime, Quantity, RecallRelation, ReceiptRows,
    SchemaGenerationId, SchemaRederivationState, SchemaRederivationStatus, SlotCitation,
    SlotDowngradeView, SlotValue, Slots, SourceAttachment, SourceContext, SourceDocument,
    SourceRole, SourceTime, Span, TimeAnchor, TimeBound, TimeInterval, TimePoint, TimePrecision,
    UnknownTimeReason,
};
pub use types::{
    LaggedEvent, LifecycleEvent, LifecycleFailureCause, LifecycleObligation, LifecycleStage,
    LifecycleState, SpaceStatus, SpaceStatusFailure, WaitSettledError,
};

fn protocol_error(message: impl Into<String>) -> BrainHttpError {
    let mut error = BrainHttpError::transport(message);
    error.code = "protocol".into();
    error
}
