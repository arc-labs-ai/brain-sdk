//! The HTTP tier of the Brain SDK — [`BrainHttpClient`] + its contract types.
//!
//! Talks JSON to the Brain HTTP edge (`brain-edge` self-hosted, or the Arc cloud
//! gateway). The native wire client is [`crate::BrainClient`]. The method names,
//! request fields, response fields, and error shape match the Python and
//! TypeScript SDKs exactly.

pub mod client;
pub mod error;
mod failure;
mod feed;
pub mod retry;
mod retry_schedule;
pub mod sse;
pub mod types;

pub use client::{BrainHttpClient, BrainHttpClientConfig, DEFAULT_BASE_URL, DEFAULT_TIMEOUT};
pub use error::{BrainHttpError, FieldError, LlmCredentialBaseUrlProblem};
pub use retry::HttpRetryPolicy;
pub use types::{
    Capabilities, ClaimState, Coverage, CreateEntityInput, CreateEntityResult, CreateRelationInput,
    CreateRelationResult, CreateSessionInput, CreateSpaceInput, CreateStatementInput,
    CreateStatementResult, DeleteSessionQuery, DropReason, DropSchemaQuery, DropSchemaResult,
    EdgeEndKind, EdgeEvent, EdgeEventKind, EdgeKind, EdgeOrigin, EmptyReason, EncodeInput,
    EncodeResult, EncodeTrace, EncodeTraceArtifacts, EncodeTraceDedup, EncodeTraceEntity,
    EncodeTraceIndex, EncodeTraceRelation, EncodeTraceStage, EncodeTraceStatement,
    EncodeVectorInput, Endpoint, EntityDetail, EntityType, ExchangeMember, ExtractionMode,
    Extractor, ExtractorKind, ForgetInput, ForgetResult, FusionConfig, GetRelationQuery,
    GetStatementQuery, GraphEdge, GraphEdgeLabel, GraphEvent, GraphFetchQuery, GraphNode,
    GraphPage, GraphStatement, HttpProviderUsage, HttpReceipt, HttpReceiptOutcome, HttpSchemaDecl,
    InferenceStep, Known, LaneScore, LinkInput, LinkResult, ListEntitiesQuery, ListEntitiesResult,
    ListEntityTypesMeta, ListEntityTypesQuery, ListEntityTypesResult, ListExtractorsMeta,
    ListExtractorsQuery, ListExtractorsResult, ListRelationsQuery, ListRelationsResult,
    ListSchemasQuery, ListSchemasResult, ListSessionsMeta, ListSessionsQuery, ListSessionsResult,
    ListSpacesMeta, ListSpacesQuery, ListSpacesResult, ListStatementsQuery, ListStatementsResult,
    LlmCredential, LlmCredentialCheck, LlmCredentialDeleted, LlmCredentialVerifyOutcome,
    LlmProviderDefaults, MaterializeProceduralInput, MaterializeProceduralResult, MemoryEdge,
    MemoryInspect, MemoryInspectInclude, MemoryInspectQuery, MemoryKind, MemoryLifecycle,
    MemoryListDir, MemoryListItem, MemoryListMeta, MemoryListPage, MemoryListPipeline,
    MemoryListQuery, MemoryListSort, MemoryListState, MemoryPipelineFailureCause,
    MemoryPipelineStage, MemoryPipelineSummary, MemoryResult, MemoryRowCounts, MemoryState,
    MemoryTotal, MergeEntitiesInput, MergeEntitiesResult, MultihopRecallTrace, Permissions,
    PlanInput, PlanResult, PlanStep, PremiseBasis, PremiseContradiction, PremiseExtraction,
    PremiseState, PremiseUnknownReason, ProjectorDropCause, PutLlmCredentialInput,
    PutLlmCredentialResult, QueryExplainResult, QueryInput, QueryTraceResult, ReadStrategy,
    ReasonInput, ReasonResult, RecallAssertionPathEdge, RecallAssertionTime, RecallCell,
    RecallCheckedAnswer, RecallCheckedRow, RecallCheckedValue, RecallCitedAssertionTime,
    RecallClaim, RecallClaimCurrency, RecallClaimKind, RecallClaimRelation, RecallClaimSource,
    RecallClaimSources, RecallClaimValue, RecallDegraded, RecallEdge, RecallEntityRef, RecallGraph,
    RecallHitClaim, RecallInput, RecallMemberEvidence, RecallMemberRole, RecallPath,
    RecallPathAnchor, RecallPathCompletion, RecallPathDirection, RecallPathEdge,
    RecallPathEdgeEvidence, RecallPathMemory, RecallPathStop, RecallPremise, RecallPremiseClaim,
    RecallPremiseMemory, RecallPropertyCardinality, RecallResult, RecallSet, RecallSetMember,
    RecallSetOccurrence, RecallSetOccurrences, RecallSetReading, RecallSetReadingKind,
    RecallSetSpan, RecallSetTruncation, RecallTimeAnchor, RecallTrace, RecallTraceAssembly,
    RecallTraceCandidate, RecallTraceCitation, RecallTraceCosineScale, RecallTraceCoverageRow,
    RecallTraceDiagnostics, RecallTraceDisposition, RecallTraceEmbed, RecallTraceEvidenceId,
    RecallTraceEvidencePart, RecallTraceFilterChain, RecallTraceFusion, RecallTraceFusionItem,
    RecallTraceGap, RecallTraceHitEvidence, RecallTraceHydration, RecallTraceIdentity,
    RecallTraceOverlay, RecallTraceProjectorDrop, RecallTraceRanks, RecallTraceRelevance,
    RecallTraceRerank, RecallTraceResolution, RecallTraceRetriever, RecallTraceScore,
    RecallTraceScorerPromotion, RecallTraceSection, RecallTraceSlot, RecallTraceSpaceRead,
    RecallTraceSpaceTip, RecallTraceStatementSource, RecallTraceVectorPlan, RecallTraceWalk,
    RecallTraceWalkDepth, RecallTraceWalkPath, RecallTraceWalkRefusals, RecallTraceWalkStop,
    RelationDetail, RelationEvidence, RelationIdentity, RelationRecord, RelationSource, Relevance,
    RenameEntityInput, ResolutionOutcome, ResolutionTier, ResolveEntityInput, ResolveEntityResult,
    RetireReason, RetireStatementQuery, RetractStatementResult, RetrieverName, RetrieverStatus,
    Schema, SchemaDeclKind, SchemaDropTarget, SchemaError, SchemaGetQuery, SchemaReplaceInput,
    SchemaReplaceResult, SchemaSeverity, SchemaUploadInput, SchemaUploadResult,
    SchemaValidateInput, SchemaValidateResult, SchemaVersion, SessionErased, SessionProvision,
    SessionSummary, ShapeDisposition, SimilarItem, SimilarMeta, SimilarPage, SimilarQuery,
    SpaceCounts, SpaceErased, SpaceProvision, SpaceState, SpaceSummary, StageArtifact, StageGraph,
    StageGraphEdge, StageGraphNode, StageKeywordField, StageKind, StageRecord, StatementDetail,
    StatementHistoryQuery, StatementHistoryResult, StatementObject, StatementValue, StepDirection,
    StoreClassBytes, SubscribeQuery, SubscriptionClosed, SubscriptionEvent,
    SupersedeRelationResult, SupersedeStatementResult, TimeRange, TombstoneEntityQuery,
    TombstoneReason, TombstoneRelationQuery, TombstoneResult, TraceItem, TraceItemKind,
    TraceStatus, TraversalNode, TraversalPath, TraversalStep, TraverseInput, TraverseResult,
    TrustTier, UnknownReason, UnlinkInput, UnlinkResult, UnmergeEntityResult, UpdateEntityInput,
    VectorPath, VectorRegime, WaitMode, Want, Whoami,
};

pub use sse::{FeedItem, Subscription};
pub use types::{
    AdmissionDiagnostic, AdmissionDiagnosticKind, AdmissionDisposition, AdmissionReason,
    AdmitFailure, AdmitReceiptRowView, AdmitReceiptView, AgentKindWire, AnchorOffsetView,
    AnchorRelation, AssertionFallback, AssertionFiller, AssertionId, AssertionInspectRow,
    AssertionInspectView, AssertionKind, AssertionLink, AssertionPredicateView, AssertionProperty,
    AssertionTime, AssertionTimeAxis, AssertionTimeExplanation, AssertionValue, Attribution,
    AttributionAgent, AttributionBasis, AudienceMember, CheckedStopWire, Citation, CivilDateTime,
    ComposeDisposition, ComposeFailure, ComposeReason, ComposeReceiptRowView, ComposeReceiptView,
    ComposeRefusal, CreatedAt, DeclaredAgentView, DerivationReceiptView, DesignationFailure,
    DetectFailure, DetectReceiptView, DetectedSpanView, DowngradeReason, FactFieldPath,
    GenericRelationSlot, IdentityRuleView, InspectPage, InspectReceiptView, LinkFailure, LinkKind,
    Modality, OpenRelationLabel, OpenedRoleView, PlacementFailure, Polarity, PredicateResolution,
    PromotedAssertion, PromotedTime, PropertyValues, Quantity, QuantityBoundView, QuantityOf,
    QuantityReference, QuantitySpans, QuantityUnit, QuantityValue, QuestionView, RecallRelation,
    RecallTimeWindowWire, RecallTraceLane, ReceiptRows, Recurrence, ReferenceBasis,
    ReferenceLabelView, ReferenceResolutionView, ReferentKey, RefusalDetail, RefusalWords,
    RelationRole, RoleReferenceView, SchemaGenerationId, SchemaRederivationState,
    SchemaRederivationStatus, SlotDowngradeView, Source, SourceAttachment, SourceContext,
    SourceKindWire, SourceSegment, Span, StructuralSlot, TimeAnchor, TimeBound, TimePoint,
    TimePrecision, Zone, ZoneOffset,
};
pub use types::{
    Count, ForgottenEvent, HttpForgetMode, InspectEntity, InspectIndex, InspectIndexHolds,
    InspectIndexName, InspectKeyword, InspectQuestion, InspectQuestionSource, InspectRelation,
    InspectRelationState, InspectSection, InspectStatement, InspectTextRange, MemoryDetail,
    MemoryFeedbackInput, MemoryFeedbackItem, MemoryFeedbackResult, MemoryFeedbackVerdict,
    MemoryHistoryActorKind, MemoryHistoryChange, MemoryHistoryEntry, MemoryHistoryMeta,
    MemoryHistoryPage, MemoryHistoryQuery, MemoryInspectSectionName, MemoryInspectSections,
    MemoryKindCounts, MemoryPipelineDetail, MemoryPipelineStageRecord, MemoryPipelineStageState,
    MemoryReextractOutcome, MemoryReextractResult, MemoryRelatedGroup, MemoryRelatedGroupKind,
    MemoryRelatedItem, MemoryRelatedMeta, MemoryRelatedPage, MemoryRelatedQuery,
    MemoryRestoreOutcome, MemoryRestoreResult, MemorySource, MemorySpeaker, MemorySpeakersMeta,
    MemorySpeakersPage, MemorySpeakersQuery, MemorySupersedeInput, MemorySupersedeResult,
    RecallTraceHop, RecallTraceHopPath, RecallTraceOccurrence, RestoredEvent, SessionDetail,
    SupersededEvent,
};
pub use types::{IvfCacheTemperature, RecallTraceDiskIvf};
pub use types::{
    LaggedEvent, LifecycleEvent, LifecycleFailureCause, LifecycleObligation, LifecycleStage,
    LifecycleState, LiveLaggedEvent, SpaceStatus, SpaceStatusFailure, WaitSettledError,
};

fn protocol_error(message: impl Into<String>) -> BrainHttpError {
    let mut error = failure::transport(message);
    error.code = "protocol".into();
    error
}
