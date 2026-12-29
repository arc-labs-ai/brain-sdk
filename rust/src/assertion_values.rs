//! Checked native assertion, source, and receipt values.
#![allow(missing_docs)]

use crate::wire::types::{schema_generation_id, SchemaGenerationId, WireMemoryId};
use serde::de::{self, SeqAccess, Visitor};
use serde::{Deserialize, Deserializer, Serialize};
use std::{fmt, marker::PhantomData};

mod fact_field_path;
mod inspect_paging;

pub use fact_field_path::{FactFieldPath, InvalidFactFieldPath};
pub use inspect_paging::{
    InspectCollection, InspectCollectionKey, InspectCursor, InspectCursors, InspectPage,
};

const MAX_AUDIENCE: usize = 4096;
const MAX_ATTACHMENTS: usize = 16;
const MAX_SEGMENTS: usize = 4096;
/// The most participants one source context declares.
pub const MAX_PARTICIPANTS: usize = 64;
const MAX_SLOT_FILLERS: usize = 4096;
const MAX_ATTRIBUTION: usize = 16;
const MAX_LINKS: usize = 32;
const ASSERTION_INSPECT_MAX_ROWS: usize = 64;
const DERIVATION_RECEIPT_MAX_ROWS: usize = 64;

/// Source provenance supplied separately from the memory text.
#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SourceContext {
    pub created_at: Option<CreatedAt>,
    pub creator: Option<String>,
    pub submitter: Option<String>,
    #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_AUDIENCE>")]
    pub audience: Vec<Audience>,
    pub source: Option<Source>,
    #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_ATTACHMENTS>")]
    pub attachments: Vec<Attachment>,
    pub lang: Option<Box<str>>,
    pub region: Option<Box<str>>,
    #[serde(deserialize_with = "deserialize_bounded_rows::<_, _, MAX_SEGMENTS>")]
    pub segments: Vec<SegmentSource>,
    /// What kind of content the memory is. Omitted when undeclared.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub source_kind: Option<SourceKindWire>,
    /// What kind of agent `creator` is. Omitted when undeclared.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub creator_kind: Option<AgentKindWire>,
    /// Everyone taking part in the content, at most [`MAX_PARTICIPANTS`].
    /// With no primary `audience` member, the single participant other than
    /// the speaker is the addressee. Omitted when empty.
    #[serde(
        default,
        skip_serializing_if = "Vec::is_empty",
        deserialize_with = "deserialize_bounded_rows::<_, _, MAX_PARTICIPANTS>"
    )]
    pub participants: Vec<String>,
    /// A group the content addresses as its reader, such as "employees" for a
    /// policy. Omitted when undeclared.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub audience_group: Option<String>,
    /// The principal an agent creator acts for. Omitted when undeclared.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub on_behalf_of: Option<String>,
    /// The organization the creator speaks for. Omitted when undeclared.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub organization: Option<String>,
}

/// What kind of content a memory is, as the writer declares it.
///
/// - Chat "I moved to Lyon" → `ConversationTurn`.
/// - System prompt "You answer in French" → `Instructions`.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum SourceKindWire {
    /// One speaker's turn in a conversation.
    ConversationTurn,
    /// An authored document such as a report, article or manual.
    Document,
    Email,
    /// A short note kept by its author.
    Note,
    /// A machine or operator log line.
    Log,
    /// The output a tool returned to an agent.
    ToolOutput,
    /// Instructions given to an agent, such as a system prompt; never facts
    /// about a user.
    Instructions,
    /// A story told by a narrator who is not necessarily the author.
    Narrative,
    /// A filled-in form.
    Form,
}

/// What kind of agent produced a memory.
///
/// - Chat turn by a customer → `Person`.
/// - Thermostat reading → `Device`.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AgentKindWire {
    Person,
    /// A software agent acting for someone, such as an assistant.
    Agent,
    Service,
    Tool,
    Device,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Audience {
    pub agent: String,
    pub primary: bool,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Source {
    pub id: Option<Box<str>>,
    pub title: Option<Box<str>>,
    pub part_of: Option<Box<str>>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct Attachment {
    pub text: String,
    pub media_type: String,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct SegmentSource {
    pub span: Span,
    pub created_at: Option<CreatedAt>,
    pub creator: Option<String>,
}

/// Creation time at the precision and zone supplied by the source.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "CreatedAtFields")]
pub struct CreatedAt {
    pub value: TimePoint,
    pub precision: TimePrecision,
    pub zone: Option<Zone>,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct CreatedAtFields {
    value: TimePoint,
    precision: TimePrecision,
    zone: Option<Zone>,
}

impl TryFrom<CreatedAtFields> for CreatedAt {
    type Error = &'static str;

    fn try_from(fields: CreatedAtFields) -> Result<Self, Self::Error> {
        if !fields.precision.is_creation_precision() {
            return Err("created_at requires a definite precision");
        }
        if matches!(
            (&fields.zone, fields.value),
            (Some(Zone::Floating), TimePoint::Instant(_))
        ) {
            return Err("an instant cannot have a floating zone");
        }
        if matches!(&fields.zone, Some(Zone::Iana(name)) if !valid_zone_name(name)) {
            return Err("invalid IANA zone identifier");
        }
        Ok(Self {
            value: fields.value,
            precision: fields.precision,
            zone: fields.zone,
        })
    }
}

fn valid_zone_name(name: &str) -> bool {
    !name.is_empty()
        && name.len() <= 255
        && name.split('/').all(|part| {
            let mut bytes = part.bytes();
            !matches!(part, "." | "..")
                && bytes
                    .next()
                    .is_some_and(|byte| byte.is_ascii_alphabetic() || matches!(byte, b'.' | b'_'))
                && bytes.all(|byte| {
                    byte.is_ascii_alphanumeric() || matches!(byte, b'.' | b'_' | b'-' | b'+')
                })
        })
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PromotedAssertion {
    pub assertion_id: AssertionId,
    pub time: Option<PromotedTime>,
}

/// The inclusive lower and exclusive upper bounds of the promoting assertion's time.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct PromotedTime {
    pub start: AssertionTimeBound,
    pub end: AssertionTimeBound,
    pub precision: TimePrecision,
    pub approximate: bool,
    pub span: Option<Span>,
    pub anchor: Option<AssertionTimeAnchorView>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub text: Option<String>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionInspectRow {
    pub assertion_id: AssertionId,
    #[serde(with = "schema_generation_id")]
    pub schema_generation_id: SchemaGenerationId,
    pub text: Box<str>,
    pub span: Span,
    pub kind: AssertionKind,
    pub predicate: Option<AssertionPredicateView>,
    roles: BoundedRows<AssertionFillerView, MAX_SLOT_FILLERS>,
    circumstances: BoundedRows<AssertionFillerView, MAX_SLOT_FILLERS>,
    pub polarity: Polarity,
    pub modality: Modality,
    pub recurrence: Recurrence,
    /// The property of the subject whose value the object states; absent
    /// when the assertion states none.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub property: Option<AssertionProperty>,
    attribution: BoundedRows<AttributionView, MAX_ATTRIBUTION>,
    links: BoundedRows<AssertionLinkView, MAX_LINKS>,
    pub nested: bool,
    pub fallback: AssertionFallbackView,
}

impl AssertionInspectRow {
    #[must_use]
    pub fn roles(&self) -> &[AssertionFillerView] {
        &self.roles.0
    }

    #[must_use]
    pub fn circumstances(&self) -> &[AssertionFillerView] {
        &self.circumstances.0
    }

    #[must_use]
    pub fn time(&self) -> Option<&AssertionTimeView> {
        self.circumstances()
            .iter()
            .find_map(|entry| match (entry.slot, &entry.value) {
                (StructuralSlot::Time, AssertionValueView::Time(time)) => Some(time.as_ref()),
                _ => None,
            })
    }

    #[must_use]
    pub fn attribution(&self) -> &[AttributionView] {
        &self.attribution.0
    }

    #[must_use]
    pub fn links(&self) -> &[AssertionLinkView] {
        &self.links.0
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionPredicateView {
    pub base_form: Box<str>,
    pub definition: Box<str>,
    pub text: Option<Box<str>>,
    pub span: Option<Span>,
    pub lang: Box<str>,
    pub resolution: PredicateResolution,
    /// Whether the relation holds the same with its participants swapped.
    pub symmetric: bool,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionFillerView {
    pub slot: StructuralSlot,
    pub value: AssertionValueView,
    pub citation: Citation,
    pub schema_role: Option<Box<str>>,
    /// The composer's label for the filler's words and how their referent
    /// was decided; `None` when the composer labels no words for it.
    pub reference: Option<RoleReferenceView>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub label: Option<Box<str>>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub question: Option<QuestionView>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub purpose: Option<bool>,
}

/// A filler's reference record: the words it cites, the composer's label
/// for them, and how their referent was decided.
///
/// - Chat "I moved" by Nate →
///   `{"span":{..},"label":"speaker","resolution":{"basis":"declared","agent":"creator"}}`.
/// - Retail chat "customers love it" →
///   `{"span":{..},"label":"described","resolution":{"basis":"generic"}}`.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RoleReferenceView {
    /// The cited words; `None` when the composer cites none (an implied
    /// subject).
    pub span: Option<Span>,
    pub label: ReferenceLabelView,
    pub resolution: ReferenceResolutionView,
}

/// What kind of words refer to a filler.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReferenceLabelView {
    Speaker,
    Addressee,
    Reader,
    SpeakerGroup,
    Narrator,
    Named,
    ProForm,
    Described,
}

/// How a filler's referent was decided.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "basis", rename_all = "snake_case", deny_unknown_fields)]
pub enum ReferenceResolutionView {
    /// The source context declares the agent the deictic words denote.
    Declared { agent: DeclaredAgentView },
    /// The composer named the referent and the filler is its entity.
    Composer,
    /// An identity rule bound the words to an entity the composer named
    /// otherwise.
    Identity { rule: IdentityRuleView },
    /// No individual is meant. The cited words refer to a kind or make a
    /// generic mention.
    Generic,
}

/// The rule that bound a filler's words to an entity named otherwise.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum IdentityRuleView {
    /// A one-word person name beginning the name of one declared individual.
    ShortForm,
}

/// The source-context agent a deictic reference denotes.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DeclaredAgentView {
    Creator,
    SegmentCreator,
    Audience,
    AudienceGroup,
    Organization,
    Source,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QuestionView {
    Whether,
    Which(StructuralSlot),
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssertionValueView {
    Entity {
        #[serde(with = "crate::wire::cbor::byte_array16")]
        id: [u8; 16],
        text: Option<Box<str>>,
    },
    Literal(Box<str>),
    Quantity(Box<QuantityView>),
    Time(Box<AssertionTimeView>),
    Assertion(AssertionId),
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct QuantityView {
    pub value: QuantityValue,
    pub unit: QuantityUnit,
    pub property: Box<str>,
    pub of: Option<QuantityOfView>,
    pub bound: QuantityBoundView,
    pub subset_of: Option<QuantityRefView>,
    pub inferred: bool,
    pub derived: bool,
    pub spans: QuantitySpans,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QuantityOfView {
    Entity(#[serde(with = "crate::wire::cbor::byte_array16")] [u8; 16]),
    Role(Box<str>),
}

/// How a quantity's stated amount bounds its value: exactly, roughly, or as
/// a floor or ceiling ("at least 3", "up to 5").
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QuantityBoundView {
    Exact,
    Approximate,
    AtLeast,
    AtMost,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct QuantityRefView {
    pub assertion: AssertionId,
    pub ordinal: u16,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionTimeView {
    pub text: Option<Box<str>>,
    pub span: Option<Span>,
    /// The normalized EDTF level 1 value, or an ISO 8601 time of day.
    pub value: Option<Box<str>>,
    pub precision: TimePrecision,
    pub zone: Zone,
    pub approximate: bool,
    pub anchor: Option<AssertionTimeAnchorView>,
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub explanation: Option<AssertionTimeExplanation>,
    /// How the time repeats, as a canonical RFC 5545 recurrence rule
    /// (`FREQ=MONTHLY;BYDAY=1MO`). A repeating time names no single calendar
    /// date: its value is absent, a time of day, a month or year, or the
    /// period the rule holds over. Absent for a time that does not repeat.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub rule: Option<Box<str>>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionTimeExplanation {
    pub precision: Box<str>,
    pub anchor: Option<Box<str>>,
    /// The clock relative expressions resolved against: the source said-at, or
    /// Brain's ingestion time when the source states none. `None` when the
    /// cited segments state different said-at times.
    pub reference: Option<ReferenceBasis>,
}

/// The clock an assertion's relative time expressions resolved against.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReferenceBasis {
    SaidAt,
    IngestedAt,
}

/// The stated property: its normalized name, and whether the subject holds
/// one value of it at a time or accumulates many.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionProperty {
    pub name: Box<str>,
    pub values: PropertyValues,
}

/// `One`: a later value replaces an earlier one. `Many`: values accumulate.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PropertyValues {
    One,
    Many,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionTimeAnchorView {
    pub target: AssertionId,
    pub relation: AnchorRelation,
    pub offset: Option<AnchorOffsetView>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AnchorOffsetView {
    Exact(Box<str>),
    AtMost(Box<str>),
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssertionFallbackView {
    Declared,
    Open,
    Unstructured { created_at: Option<CreatedAt> },
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AttributionView {
    pub agent: AttributionAgent,
    pub basis: AttributionBasis,
    pub span: Option<Span>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionLinkView {
    pub kind: LinkKind,
    pub target: AssertionId,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssertionTimeBound {
    Known(TimePoint),
    Uncertain(TimePoint),
    Open,
    Unknown,
    Unresolved,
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
    Unavailable,
    InvalidOutput,
    LimitExceeded,
    /// The provider served the call, but the model's reply holds no
    /// composition; the memory settles with no facts from that window.
    Declined,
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
    QuoteNotFound,
    QuoteAmbiguous,
    InvalidPredicate,
    InvalidSource,
    InvalidSchema,
    MalformedCandidate,
    MalformedCitation,
    MalformedTime,
    MalformedQuantity,
    LimitExceeded,
    SchemaMismatch,
    InvalidSlot,
    InvalidReference,
    DuplicateIdentity,
    NounPhraseDecomposition,
    UnsourcedDenial,
    /// The fact is only the turn's own conversational act (a greeting, thanks,
    /// a question asked, a farewell); the memory keeps the act, and no
    /// statement or edge is stored for it.
    SpeechAct,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComposeDisposition {
    Decoded,
    Rejected(ComposeRefusal),
}

/// A rejected compose outcome: its reason, its path and, exactly when the
/// reason is `invalid_reference`, what it refused. `detail` is always on the
/// wire, `null` for every other reason.
///
/// - Clinical note "she objected", a role quoting words cited nowhere →
///   `{"reason":"invalid_reference","path":"facts[0].roles[0]","detail":
///   {"kind":"role","relation":"object","slot":"subject","label":"named",
///   "words":"Ilse Varga","cause":"uncited"}}`.
/// - Ticket quote missing → `{"reason":"quote_not_found","path":"facts[1].quote","detail":null}`.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "ComposeRefusalFields")]
pub struct ComposeRefusal {
    reason: ComposeReason,
    path: FactFieldPath,
    detail: Option<RefusalDetail>,
}

impl ComposeRefusal {
    /// A refusal that carries no detail; `invalid_reference` is refused here,
    /// since it always records what it refused.
    pub fn new(reason: ComposeReason, path: FactFieldPath) -> Result<Self, &'static str> {
        if reason == ComposeReason::InvalidReference {
            return Err("invalid_reference requires its refusal detail");
        }
        Ok(Self {
            reason,
            path,
            detail: None,
        })
    }

    /// The `invalid_reference` refusal at `path`, recording what it refused.
    #[must_use]
    pub const fn unresolved(path: FactFieldPath, detail: RefusalDetail) -> Self {
        Self {
            reason: ComposeReason::InvalidReference,
            path,
            detail: Some(detail),
        }
    }

    #[must_use]
    pub const fn reason(&self) -> ComposeReason {
        self.reason
    }

    #[must_use]
    pub const fn path(&self) -> &FactFieldPath {
        &self.path
    }

    /// What an `invalid_reference` refusal refused; `None` for every other
    /// reason.
    #[must_use]
    pub const fn detail(&self) -> Option<&RefusalDetail> {
        self.detail.as_ref()
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct ComposeRefusalFields {
    reason: ComposeReason,
    path: FactFieldPath,
    #[serde(deserialize_with = "present")]
    detail: Option<RefusalDetail>,
}

impl TryFrom<ComposeRefusalFields> for ComposeRefusal {
    type Error = &'static str;

    fn try_from(fields: ComposeRefusalFields) -> Result<Self, Self::Error> {
        match fields.detail {
            Some(detail) if fields.reason == ComposeReason::InvalidReference => {
                Ok(Self::unresolved(fields.path, detail))
            }
            Some(_) => Err("a refusal detail belongs only to invalid_reference"),
            None => Self::new(fields.reason, fields.path),
        }
    }
}

/// A nullable field that must be present: `null` is absent, a missing field
/// is refused.
fn present<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
    deserializer: D,
) -> Result<Option<T>, D::Error> {
    Option::deserialize(deserializer)
}

/// The longest relation or role words a refusal or opening record keeps, in
/// bytes.
pub const MAX_REFUSED_WORDS: usize = 255;

/// Words a refusal or an opening record keeps: nonblank, with no leading or
/// trailing whitespace, and at most [`MAX_REFUSED_WORDS`] bytes. Any other
/// text is refused, never repaired.
#[derive(Clone, Debug, Eq, PartialEq, Hash, Serialize, Deserialize)]
#[serde(try_from = "String", into = "String")]
pub struct RefusalWords(String);

impl RefusalWords {
    /// `words` exactly as Brain keeps them; `None` when they are blank,
    /// untrimmed or longer than [`MAX_REFUSED_WORDS`] bytes.
    ///
    /// - `"standby generator"` → kept.
    /// - `" She"` → `None`.
    #[must_use]
    pub fn exact(words: &str) -> Option<Self> {
        Self::kept(words).then(|| Self(words.to_owned()))
    }

    fn kept(words: &str) -> bool {
        !words.is_empty() && words.len() <= MAX_REFUSED_WORDS && words.trim() == words
    }

    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl TryFrom<String> for RefusalWords {
    type Error = &'static str;

    fn try_from(words: String) -> Result<Self, Self::Error> {
        if Self::kept(&words) {
            Ok(Self(words))
        } else {
            Err("refusal words are blank, untrimmed or longer than 255 bytes")
        }
    }
}

impl From<RefusalWords> for String {
    fn from(words: RefusalWords) -> Self {
        words.0
    }
}

/// What an `invalid_reference` refusal refused.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
pub enum RefusalDetail {
    /// A referring role whose name or description cannot designate its
    /// referent. `relation` is the refused fact's relation and `words` the
    /// role's spelled words, each `None` when the composer gave none.
    Role {
        #[serde(deserialize_with = "present")]
        relation: Option<RefusalWords>,
        slot: StructuralSlot,
        label: ReferenceLabelView,
        #[serde(deserialize_with = "present")]
        words: Option<RefusalWords>,
        cause: DesignationFailure,
    },
    /// A fact link naming no fact.
    Link {
        #[serde(deserialize_with = "present")]
        relation: Option<RefusalWords>,
        cause: LinkFailure,
    },
}

/// Why a referring role's name and description cannot designate its
/// referent; the role's fact is refused rather than kept open.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DesignationFailure {
    /// A name or a description spelled nowhere it may be cited from.
    Uncited,
}

/// Why a fact's reference to another fact names none.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LinkFailure {
    /// The target names no fact of the compose window.
    NoWindowFact,
    /// The target names no prior fact the follow-up compose carried.
    NoPriorFact,
}

/// One referring role a decoded fact kept open: the compose row's ordinal,
/// where the role stands, its slot and reference label, the kind of key its
/// referent waits under (`None` when it is kept as its words), the key's
/// words else the role's words, and why placement could not place it. A key
/// always carries its words.
///
/// - Ops log "the standby generator tripped" →
///   `{"ordinal":0,"path":"facts[0].roles[0]","slot":"subject","label":"described",
///   "key":"description","words":"standby generator","cause":"no_identity"}`.
/// - Chat "They are so cute" → `{"ordinal":2,"path":"facts[2].roles[0]",
///   "slot":"subject","label":"pro_form","key":null,"words":"They","cause":"no_referent"}`.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "OpenedRoleFields")]
pub struct OpenedRoleView {
    ordinal: u32,
    path: FactFieldPath,
    slot: StructuralSlot,
    label: ReferenceLabelView,
    key: Option<ReferentKey>,
    words: Option<RefusalWords>,
    cause: PlacementFailure,
}

impl OpenedRoleView {
    /// An opened role; a key without words is refused.
    pub fn new(
        ordinal: u32,
        path: FactFieldPath,
        slot: StructuralSlot,
        label: ReferenceLabelView,
        key: Option<ReferentKey>,
        words: Option<RefusalWords>,
        cause: PlacementFailure,
    ) -> Result<Self, &'static str> {
        if key.is_some() && words.is_none() {
            return Err("an opened role's key has no words");
        }
        Ok(Self {
            ordinal,
            path,
            slot,
            label,
            key,
            words,
            cause,
        })
    }

    #[must_use]
    pub const fn ordinal(&self) -> u32 {
        self.ordinal
    }

    #[must_use]
    pub const fn path(&self) -> &FactFieldPath {
        &self.path
    }

    #[must_use]
    pub const fn slot(&self) -> StructuralSlot {
        self.slot
    }

    #[must_use]
    pub const fn label(&self) -> ReferenceLabelView {
        self.label
    }

    /// The kind of key the referent waits under; `None` when it is kept as
    /// its words.
    #[must_use]
    pub const fn key(&self) -> Option<ReferentKey> {
        self.key
    }

    #[must_use]
    pub const fn words(&self) -> Option<&RefusalWords> {
        self.words.as_ref()
    }

    #[must_use]
    pub const fn cause(&self) -> PlacementFailure {
        self.cause
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct OpenedRoleFields {
    ordinal: u32,
    path: FactFieldPath,
    slot: StructuralSlot,
    label: ReferenceLabelView,
    #[serde(deserialize_with = "present")]
    key: Option<ReferentKey>,
    #[serde(deserialize_with = "present")]
    words: Option<RefusalWords>,
    cause: PlacementFailure,
}

impl TryFrom<OpenedRoleFields> for OpenedRoleView {
    type Error = &'static str;

    fn try_from(fields: OpenedRoleFields) -> Result<Self, Self::Error> {
        Self::new(
            fields.ordinal,
            fields.path,
            fields.slot,
            fields.label,
            fields.key,
            fields.words,
            fields.cause,
        )
    }
}

/// The kind of key an open referent waits under.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ReferentKey {
    Name,
    Description,
}

/// Why placement could not place a referring role under an individual, so
/// composition kept it open.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PlacementFailure {
    /// The words name an agent of the utterance the source context does not
    /// declare, or the composer labels them as two different agents.
    NoAgent,
    /// Nothing stated identifies the role and it declares no identity.
    NoIdentity,
    /// The declared identity contradicts what the role states.
    Contradicted,
    /// A known or particular referent has neither an offered entity, a name
    /// nor a description.
    NoReferent,
    /// A plural referent has a member that is no declared agent and no
    /// offered entity, or has no member at all.
    NoMembers,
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
    DuplicateIdentity,
    OutOfScopeReference,
    StaleReference,
    InvalidLink,
    InvalidTimeAnchor,
    InvalidQuantityReference,
    /// Two entity-valued roles of the fact bind the same entity from the same
    /// cited words: the fact relates a mention to itself, is never stored and
    /// counts with the facts refused. Distinct mentions of one entity are a
    /// reflexive fact and are kept.
    SelfRelation,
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

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AssertionKind {
    Event,
    State,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Polarity {
    Positive,
    Negative,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Modality {
    Actual,
    Possible,
    Expected,
    Intended,
    Scheduled,
    Desired,
    Required,
    Permitted,
    Counterfactual,
    Recommended,
    /// The source asks whether the proposition holds and states nothing
    /// about it.
    Asked,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Recurrence {
    Single,
    Recurring,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum PredicateResolution {
    Declared(u32),
    Open,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum StructuralSlot {
    Subject,
    Object,
    Recipient,
    Participant,
    Content,
    Origin,
    Destination,
    Qualifiers,
    About,
    Location,
    Time,
    Reason,
    Manner,
    Condition,
    Quantity,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Citation {
    Span(Span),
    Creator,
    PrimaryAudience,
    Inferred,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum QuantityValue {
    Value(Box<str>),
    Range { low: Box<str>, high: Box<str> },
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct QuantityUnit {
    pub text: Box<str>,
    pub code: Option<Box<str>>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct QuantitySpans {
    pub value: Option<Span>,
    pub unit: Option<Span>,
    pub of: Option<Span>,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Zone {
    Iana(Box<str>),
    Offset(ZoneOffset),
    Floating,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AnchorRelation {
    Before,
    After,
    During,
    Starts,
    Ends,
    Until,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AttributionAgent {
    Entity(#[serde(with = "crate::wire::cbor::byte_array16")] [u8; 16]),
    Literal(Box<str>),
    Creator,
    Audience,
    Source,
    SegmentCreator,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AttributionBasis {
    Stated,
    Observed,
    Reported,
    Recorded,
    Inferred,
    /// The creator shared the source the fact is quoted from, such as an
    /// attachment's description.
    Shared,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum LinkKind {
    Corrects,
    ExceptionTo,
    InsteadOf,
    PartOf,
    Supports,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "AdmissionDiagnosticFields")]
pub struct AdmissionDiagnostic {
    ordinal: u32,
    kind: AdmissionDiagnosticKind,
    path: Option<FactFieldPath>,
}

impl AdmissionDiagnostic {
    pub fn new(
        ordinal: u32,
        kind: AdmissionDiagnosticKind,
        path: Option<FactFieldPath>,
    ) -> Result<Self, &'static str> {
        if matches!(
            kind,
            AdmissionDiagnosticKind::StringifiedFieldRepaired
                | AdmissionDiagnosticKind::QuoteNormalized
                | AdmissionDiagnosticKind::SlotQuoteNotFound
                | AdmissionDiagnosticKind::SlotQuoteAmbiguous
                | AdmissionDiagnosticKind::TimeInvalidEdtf
                | AdmissionDiagnosticKind::TimePrecisionMismatch
                | AdmissionDiagnosticKind::TimeDurationMismatch
                | AdmissionDiagnosticKind::TimeActualAfterCreatedAt
                | AdmissionDiagnosticKind::TimeUnsplitRange
                | AdmissionDiagnosticKind::TimeYearFromReference
                | AdmissionDiagnosticKind::UngroundedValue
                | AdmissionDiagnosticKind::ReplacedValueDenied
                | AdmissionDiagnosticKind::AgentDesignationIgnored
                | AdmissionDiagnosticKind::TimeInvalidRecurrence
                | AdmissionDiagnosticKind::TimeRecurringPoint
                | AdmissionDiagnosticKind::SameAsMalformed
                | AdmissionDiagnosticKind::SameAsNoEntity
        ) && path.is_none()
        {
            return Err("field repair has no path");
        }
        Ok(Self {
            ordinal,
            kind,
            path,
        })
    }

    #[must_use]
    pub const fn ordinal(&self) -> u32 {
        self.ordinal
    }

    #[must_use]
    pub const fn kind(&self) -> AdmissionDiagnosticKind {
        self.kind
    }

    #[must_use]
    pub const fn path(&self) -> Option<&FactFieldPath> {
        self.path.as_ref()
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AdmissionDiagnosticFields {
    ordinal: u32,
    kind: AdmissionDiagnosticKind,
    #[serde(deserialize_with = "Deserialize::deserialize")]
    path: Option<FactFieldPath>,
}

impl TryFrom<AdmissionDiagnosticFields> for AdmissionDiagnostic {
    type Error = &'static str;

    fn try_from(fields: AdmissionDiagnosticFields) -> Result<Self, Self::Error> {
        Self::new(fields.ordinal, fields.kind, fields.path)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AdmissionDiagnosticKind {
    StringifiedFieldRepaired,
    QuoteNormalized,
    MissingFactLink,
    AmbiguousFactLink,
    SelfFactLink,
    InvalidFactLink,
    DeclaredRoleMismatch,
    DeclaredValueMismatch,
    MissingTimeAnchor,
    UnresolvedTimeAnchor,
    SlotQuoteNotFound,
    SlotQuoteAmbiguous,
    TimeInvalidEdtf,
    TimePrecisionMismatch,
    TimeDurationMismatch,
    TimeActualAfterCreatedAt,
    TimeUnsplitRange,
    TimeYearFromReference,
    /// A participant value supplied without a quote names nothing the memory
    /// or its source says; the fact keeps its other fillers and omits it.
    UngroundedValue,
    /// A value the memory replaces or rules out is kept as a denied claim and
    /// never contests the value that holds; the path names the fact's polarity.
    ReplacedValueDenied,
    /// A role labelled as a reference to an agent of the utterance (the
    /// speaker, the addressee, the reader, the speaker's group or the
    /// narrator) also carried a name or a description; the label decides who
    /// the role is, the extra field is ignored and the fact is kept.
    AgentDesignationIgnored,
    /// The proposed recurrence rule is not an RFC 5545 rule; the fact's time
    /// keeps its cited text and value without a rule.
    TimeInvalidRecurrence,
    /// A repeating fact's time or value named one calendar date; the date is
    /// dropped, since a repeating time is never one of its occurrences, and the
    /// time keeps its cited text and its rule.
    TimeRecurringPoint,
    /// A role's claim that its words name another filler of its fact names
    /// no single filler, or its words are not quoted or not name-sized; the
    /// claim is dropped and the fact kept. The path names the role's
    /// `same_as`.
    SameAsMalformed,
    /// A role's claim that its words name another filler of its fact names a
    /// filler that bound no entity (a value, an amount, words kept open); the
    /// claim is dropped and the fact kept. The path names the role's
    /// `same_as`.
    SameAsNoEntity,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct AssertionInspectView {
    pub assertions: InspectPage<AssertionInspectRow>,
    pub receipt: Option<InspectReceiptView>,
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

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct DerivationReceiptView<
    Detect = DetectReceiptView,
    Compose = ComposeReceiptView,
    Admit = AdmitReceiptView,
> {
    /// Schema identity of the settled set, including when it has no assertions.
    #[serde(with = "schema_generation_id")]
    pub schema_generation_id: SchemaGenerationId,
    pub detect: Detect,
    pub compose: Compose,
    pub admit: Admit,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum DetectReceiptView<Findings = ReceiptRows<DetectedSpanView>> {
    NotRun,
    Failed(DetectFailure),
    Completed { findings: Findings },
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum ComposeReceiptView<Spans = ReceiptRows<u32>, Outcomes = ReceiptRows<ComposeReceiptRowView>>
{
    NotRun,
    Failed(ComposeFailure),
    Completed {
        used: Spans,
        unused: Spans,
        outcomes: Outcomes,
        /// The referring roles decoded facts kept open, by ordinal and path:
        /// at most 64 rows and their total, in every receipt form.
        opened: ReceiptRows<OpenedRoleView>,
    },
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum AdmitReceiptView<
    Outcomes = ReceiptRows<AdmitReceiptRowView>,
    Downgrades = ReceiptRows<SlotDowngradeView>,
    Diagnostics = ReceiptRows<AdmissionDiagnostic>,
> {
    NotRun,
    Failed(AdmitFailure),
    Completed {
        outcomes: Outcomes,
        downgrades: Downgrades,
        diagnostics: Diagnostics,
    },
}

#[derive(Clone, Copy, Debug, PartialEq, Serialize, Deserialize)]
pub struct DetectedSpanView {
    pub id: u32,
    /// Declaration ordinal within the receipt's schema generation.
    pub label: u16,
    pub span: Span,
    pub score: f32,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct ComposeReceiptRowView {
    pub ordinal: u32,
    pub outcome: ComposeDisposition,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct AdmitReceiptRowView {
    pub ordinal: u32,
    pub disposition: AdmissionDisposition,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SlotDowngradeView {
    pub ordinal: u32,
    pub slot: StructuralSlot,
    pub filler: u16,
    pub reason: DowngradeReason,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "ReceiptFields<T>")]
#[serde(bound(deserialize = "T: Deserialize<'de>"))]
pub struct ReceiptRows<T> {
    rows: BoundedRows<T, DERIVATION_RECEIPT_MAX_ROWS>,
    total: u32,
    returned: u32,
}

impl<T> ReceiptRows<T> {
    pub fn new(rows: Vec<T>, total: u32) -> Result<Self, AssertionReadError> {
        let rows = BoundedRows::new(rows)?;
        rows.is_truncated(total)?;
        let returned = u32::try_from(rows.0.len()).map_err(|_| AssertionReadError::RowLimit {
            limit: DERIVATION_RECEIPT_MAX_ROWS,
        })?;
        Ok(Self {
            rows,
            total,
            returned,
        })
    }

    #[must_use]
    pub fn rows(&self) -> &[T] {
        &self.rows.0
    }

    #[must_use]
    pub const fn total(&self) -> u32 {
        self.total
    }

    #[must_use]
    pub const fn returned(&self) -> u32 {
        self.returned
    }
}

#[derive(Deserialize)]
struct ReceiptFields<T> {
    rows: BoundedRows<T, DERIVATION_RECEIPT_MAX_ROWS>,
    total: u32,
    returned: u32,
}

impl<T> TryFrom<ReceiptFields<T>> for ReceiptRows<T> {
    type Error = AssertionReadError;

    fn try_from(fields: ReceiptFields<T>) -> Result<Self, Self::Error> {
        let view = Self::new(fields.rows.0, fields.total)?;
        if view.returned != fields.returned {
            return Err(AssertionReadError::Returned);
        }
        Ok(view)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, thiserror::Error)]
pub enum AssertionReadError {
    #[error("read slice exceeds its limit of {limit} rows")]
    RowLimit { limit: usize },
    #[error("read slice has more rows than its total")]
    Total,
    #[error("returned count differs from the read slice length")]
    Returned,
    #[error("inspect continuation requires a nonempty partial page")]
    Page,
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize)]
#[serde(transparent)]
struct BoundedRows<T, const LIMIT: usize>(Vec<T>);

impl<T, const LIMIT: usize> BoundedRows<T, LIMIT> {
    fn new(rows: Vec<T>) -> Result<Self, AssertionReadError> {
        if rows.len() > LIMIT {
            return Err(AssertionReadError::RowLimit { limit: LIMIT });
        }
        Ok(Self(rows))
    }

    fn is_truncated(&self, total: u32) -> Result<bool, AssertionReadError> {
        if self.0.len() > total as usize {
            return Err(AssertionReadError::Total);
        }
        Ok(self.0.len() < total as usize)
    }
}

impl<'de, T: Deserialize<'de>, const LIMIT: usize> Deserialize<'de> for BoundedRows<T, LIMIT> {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct RowsVisitor<T, const LIMIT: usize>(PhantomData<T>);

        impl<'de, T: Deserialize<'de>, const LIMIT: usize> Visitor<'de> for RowsVisitor<T, LIMIT> {
            type Value = BoundedRows<T, LIMIT>;

            fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
                write!(formatter, "a sequence of at most {LIMIT} rows")
            }

            fn visit_seq<A: SeqAccess<'de>>(self, mut seq: A) -> Result<Self::Value, A::Error> {
                let count = seq.size_hint().unwrap_or_default();
                if count > LIMIT {
                    return Err(de::Error::invalid_length(count, &self));
                }
                let mut rows = Vec::with_capacity(count.min(64));
                while rows.len() < LIMIT {
                    let Some(row) = seq.next_element()? else {
                        return Ok(BoundedRows(rows));
                    };
                    rows.push(row);
                }
                if seq.next_element::<de::IgnoredAny>()?.is_some() {
                    return Err(de::Error::invalid_length(LIMIT + 1, &self));
                }
                Ok(BoundedRows(rows))
            }
        }

        deserializer.deserialize_seq(RowsVisitor(PhantomData))
    }
}

fn deserialize_bounded_rows<'de, D, T, const LIMIT: usize>(
    deserializer: D,
) -> Result<Vec<T>, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    BoundedRows::<T, LIMIT>::deserialize(deserializer).map(|rows| rows.0)
}

/// The exact identity of an assertion within a memory's derivation generation.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "AssertionIdFields")]
pub struct AssertionId {
    pub memory_id: WireMemoryId,
    pub generation: u64,
    pub ordinal: u32,
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct AssertionIdFields {
    memory_id: WireMemoryId,
    generation: u64,
    ordinal: u32,
}

impl TryFrom<AssertionIdFields> for AssertionId {
    type Error = &'static str;

    fn try_from(fields: AssertionIdFields) -> Result<Self, Self::Error> {
        if fields.memory_id == 0 || fields.memory_id & 0xffff != 0 {
            return Err("assertion identity requires a nonzero memory ID with zero reserved bits");
        }
        if fields.generation == 0 {
            return Err("assertion identity requires a nonzero generation");
        }
        Ok(Self {
            memory_id: fields.memory_id,
            generation: fields.generation,
            ordinal: fields.ordinal,
        })
    }
}

/// A half-open byte range in the source text.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "SpanBounds")]
pub struct Span {
    pub start: u32,
    pub end: u32,
}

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

/// A local date and time in the Gregorian calendar.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "CivilDateTimeFields")]
pub struct CivilDateTime {
    pub year: i32,
    pub month: u8,
    pub day: u8,
    pub hour: u8,
    pub minute: u8,
    pub second: u8,
    pub nanosecond: u32,
}

#[derive(Deserialize)]
struct CivilDateTimeFields {
    year: i32,
    month: u8,
    day: u8,
    hour: u8,
    minute: u8,
    second: u8,
    nanosecond: u32,
}

impl TryFrom<CivilDateTimeFields> for CivilDateTime {
    type Error = &'static str;

    fn try_from(fields: CivilDateTimeFields) -> Result<Self, Self::Error> {
        let CivilDateTimeFields {
            year,
            month,
            day,
            hour,
            minute,
            second,
            nanosecond,
        } = fields;
        let month_days = match month {
            1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
            4 | 6 | 9 | 11 => 30,
            2 if year % 4 == 0 && (year % 100 != 0 || year % 400 == 0) => 29,
            2 => 28,
            _ => return Err("civil month is out of range"),
        };
        if day == 0
            || day > month_days
            || hour >= 24
            || minute >= 60
            || second >= 60
            || nanosecond >= 1_000_000_000
        {
            return Err("civil date or clock is out of range");
        }
        Ok(Self {
            year,
            month,
            day,
            hour,
            minute,
            second,
            nanosecond,
        })
    }
}

/// Offset in seconds east of UTC.
#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "i32")]
pub struct ZoneOffset(i32);

impl ZoneOffset {
    pub const UTC: Self = Self(0);

    #[must_use]
    pub const fn seconds_east(self) -> i32 {
        self.0
    }
}

impl TryFrom<i32> for ZoneOffset {
    type Error = &'static str;

    fn try_from(seconds_east: i32) -> Result<Self, Self::Error> {
        if seconds_east <= -86_400 || seconds_east >= 86_400 {
            return Err("UTC offset must be less than one day in magnitude");
        }
        Ok(Self(seconds_east))
    }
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
    Unknown,
    UnknownWithinRange,
}

impl TimePrecision {
    /// Whether this precision can describe a source creation clock.
    #[must_use]
    pub const fn is_creation_precision(self) -> bool {
        !matches!(self, Self::Unknown | Self::UnknownWithinRange)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum TimePoint {
    Instant(i128),
    Civil(CivilDateTime),
}
