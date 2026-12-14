//! Core assertion and source values carried inside native messages.
#![allow(missing_docs)]

use crate::wire::types::{deserialize_bounded_rows, WireMemoryId};
use serde::{Deserialize, Serialize};

/// Provenance supplied separately from the utterance.
#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct SourceContext {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub said_at: Option<SourceTime>,
    /// BCP-47 tag as supplied by the caller and checked at admission.
    #[serde(skip_serializing_if = "Option::is_none")]
    pub locale: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub speaker: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub listener: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub document: Option<SourceDocument>,
    #[serde(
        default,
        skip_serializing_if = "Vec::is_empty",
        deserialize_with = "deserialize_bounded_rows::<_, _, MAX_ATTACHMENTS>"
    )]
    pub attachments: Vec<SourceAttachment>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SourceDocument {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub id: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub title: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SourceAttachment {
    pub kind: String,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub caption: Option<String>,
}

/// A civil clock has no known offset. An instant has a known UTC axis.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum SourceTime {
    Civil {
        dt: CivilDateTime,
        precision: TimePrecision,
    },
    Instant {
        nanos: i128,
        precision: TimePrecision,
        /// Offset in seconds east of UTC, when known.
        zone: Option<i32>,
    },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct CivilDateTime {
    pub year: i32,
    pub month: u8,
    pub day: u8,
    pub hour: u8,
    pub minute: u8,
    pub second: u8,
    pub nanosecond: u32,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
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
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum TimePoint {
    Instant(i128),
    Civil(CivilDateTime),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum Bound {
    Closed(TimePoint),
    Open,
}

/// The lower endpoint is inclusive and the upper endpoint is exclusive.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct TimeInterval {
    pub start: Bound,
    pub end: Bound,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum TimeAnchor {
    Absolute,
    SaidAt,
    RelativeTo(u32),
    AfterAssertion(u32),
    BetweenAssertions { start: u32, end: u32 },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum AnchorFailure {
    Absent,
    AnchorTooCoarse,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum UnknownTimeReason {
    NoExpression,
    MissingAnchor(AnchorFailure),
    Ambiguous,
    Unsupported,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EventTime {
    Resolved {
        interval: TimeInterval,
        precision: TimePrecision,
        approximate: bool,
        quote: Span,
        anchor: TimeAnchor,
    },
    ObservedAt,
    Unknown(UnknownTimeReason),
}

/// A half-open byte range in the source text.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "SpanBounds")]
pub struct Span {
    pub start: u32,
    pub end: u32,
}

/// The identity of an assertion within a memory's derivation generation.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AssertionId {
    pub memory_id: WireMemoryId,
    pub generation: u64,
    pub ordinal: u32,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum FactType {
    Event,
    State,
    Preference,
    Attribute,
    Relationship,
    Rule,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Predicate {
    Canonical(u32),
    Unresolved { surface: Span },
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceRole {
    Speaker,
    Listener,
    Document,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum EntityProvenance {
    Span(Span),
    SourceRole(SourceRole),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SlotCitation {
    Span(Span),
    SourceRole(SourceRole),
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssertionLiteral {
    Text,
    Integer(i64),
    Float(f64),
    Bool(bool),
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SlotValue {
    Entity {
        #[serde(with = "crate::wire::cbor::byte_array16")]
        id: [u8; 16],
        provenance: EntityProvenance,
    },
    Literal {
        value: AssertionLiteral,
        citation: SlotCitation,
    },
    Unresolved {
        span: Span,
    },
}

#[derive(Clone, Debug, Default, PartialEq, Serialize, Deserialize)]
pub struct Slots {
    /// Role ordinals in active-schema order.
    #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_SLOTS>")]
    pub values: Vec<(u16, SlotValue)>,
    #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_QUANTITIES>")]
    pub quantities: Vec<Quantity>,
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct Quantity {
    pub value: f64,
    pub amount: Span,
    pub unit: Option<Span>,
    pub of: Option<Span>,
    pub approximate: bool,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AssertionTime {
    pub event_time: EventTime,
    pub validity: Option<EventTime>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DetectFailure {
    Deferred,
    Deadline,
    Provider,
    InvalidOutput,
    LimitExceeded,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComposeFailure {
    Deferred,
    Deadline,
    Provider,
    InvalidOutput,
    LimitExceeded,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AdmitFailure {
    Deferred,
    Deadline,
    StaleAttempt,
    OwnerRefused,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComposeReason {
    MalformedCandidate,
    MalformedCitation,
    MalformedTime,
    MalformedQuantity,
    LimitExceeded,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComposeDisposition {
    Decoded,
    Rejected(ComposeReason),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AdmissionReason {
    ComposeRejected(ComposeReason),
    InvalidCitation,
    InvalidReference,
    CyclicReference,
    InvalidRoleShape,
    IncompatibleValue,
    InvalidAssertion,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AdmissionDisposition {
    Admitted(AssertionId),
    Dropped(AdmissionReason),
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DowngradeReason {
    MissingEntityEvidence,
    IncompatibleEntityEvidence,
    UnresolvedEntity,
}

const MAX_ATTACHMENTS: usize = 16;
const MAX_QUANTITIES: usize = 8;
const MAX_SLOTS: usize = u16::MAX as usize + 1;

#[derive(Deserialize)]
struct SpanBounds {
    start: u32,
    end: u32,
}

impl TryFrom<SpanBounds> for Span {
    type Error = &'static str;

    fn try_from(bounds: SpanBounds) -> Result<Self, Self::Error> {
        if bounds.start >= bounds.end {
            return Err("citation start must precede its end");
        }
        Ok(Self {
            start: bounds.start,
            end: bounds.end,
        })
    }
}

pub type SlotRole = u16;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Polarity {
    Affirmed,
    Denied,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Modality {
    Actual,
    Habitual,
    Planned,
    Scheduled,
    Hypothetical,
    Permitted,
    Desired,
}
