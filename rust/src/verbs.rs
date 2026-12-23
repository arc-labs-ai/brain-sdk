//! Ergonomic request builders for Brain verbs.
//!
//! The wire structs in [`crate::wire::types`] mirror the protocol exactly —
//! every field present, in wire order. That is what the codec needs, but it is
//! a poor calling convention: most fields have an obvious default and only a
//! few matter per call. These builders fill the defaults,
//! and expose just the knobs a caller tunes. The verbs on [`crate::BrainClient`]
//! accept either the builder (via `.build()`) or a hand-built wire struct.

use crate::wire::types::{
    permissions, ActAs, EncodeRequest, EntityTypeListRequest, ExtractorListRequest, ForgetMode,
    ForgetRequest, MemoryKindWire, MemoryListStateWire, MemorySpeakersRequest, RecallRequest,
    RecallScopeWire, ReextractRequest, ResolvedCell, RestoreRequest, SessionListRequest,
    SourceContext, SpaceListRequest, WaitMode, WantWire, WireMemoryId, WireUuid,
};

/// Builder for an ENCODE request. The default session is 0 and source
/// context is optional.
#[derive(Clone, Debug)]
pub struct EncodeBuilder {
    text: String,
    session_id: u64,
    txn_id: Option<WireUuid>,
    source_context: Option<SourceContext>,
    act_as: Option<ActAs>,
    wait: WaitMode,
    allow_duplicates: bool,
}

impl EncodeBuilder {
    /// Start an ENCODE for one utterance.
    #[must_use]
    pub fn new(text: impl Into<String>) -> Self {
        Self {
            text: text.into(),
            session_id: 0,
            txn_id: None,
            source_context: None,
            act_as: None,
            wait: WaitMode::Ack,
            allow_duplicates: false,
        }
    }

    /// Set the write-completion mode. [`WaitMode::Ack`] (the default) returns
    /// after the durable ack; [`WaitMode::Derived`] blocks until async
    /// derivation completes and returns a populated `trace` on the
    /// [`EncodeResponse`](crate::wire::types::EncodeResponse).
    #[must_use]
    pub fn wait(mut self, wait: WaitMode) -> Self {
        self.wait = wait;
        self
    }

    /// Block until async derivation completes and return the full write trace
    /// — convenience for `.wait(WaitMode::Derived)`.
    #[must_use]
    pub fn wait_derived(mut self) -> Self {
        self.wait = WaitMode::Derived;
        self
    }

    /// Delegate ENCODE to a named subject within the effective space.
    ///
    /// The subject selects the data key used to seal the rows. The delegated
    /// grant requests ENCODE and is limited by the connection principal.
    #[must_use]
    pub fn act_as(
        mut self,
        namespace: impl Into<String>,
        space: impl Into<String>,
        subject: impl Into<String>,
    ) -> Self {
        self.act_as = Some(ActAs {
            namespace: namespace.into(),
            space: space.into(),
            subject: subject.into(),
            grant: permissions::ENCODE,
        });
        self
    }

    /// Set the session (conversation) the memory belongs to.
    #[must_use]
    pub fn session(mut self, session_id: u64) -> Self {
        self.session_id = session_id;
        self
    }

    /// Enroll the write and its source context in an open transaction.
    #[must_use]
    pub fn txn_id(mut self, txn_id: WireUuid) -> Self {
        self.txn_id = Some(txn_id);
        self
    }

    /// Supply provenance and the optional source creation time for this text.
    #[must_use]
    pub fn source_context(mut self, source_context: SourceContext) -> Self {
        self.source_context = Some(source_context);
        self
    }

    /// Opt out of content dedup and force a distinct memory. By default Brain
    /// dedupes by space, session, text and normalized creator and returns the
    /// existing memory (`was_deduplicated = true`) without writing.
    /// Call this when the same text is a genuinely distinct observation that
    /// must coexist (e.g. the same fact recorded at a different source time).
    #[must_use]
    pub fn allow_duplicates(mut self, allow: bool) -> Self {
        self.allow_duplicates = allow;
        self
    }

    /// Finish into a wire [`EncodeRequest`].
    #[must_use]
    pub fn build(self) -> EncodeRequest {
        EncodeRequest {
            text: self.text,
            session_id: self.session_id,
            txn_id: self.txn_id,
            source_context: self.source_context,
            act_as: self.act_as,
            wait: self.wait,
            allow_duplicates: self.allow_duplicates,
        }
    }
}

/// Builder for a RECALL request. Defaults answer the cue across all of the
/// agent's own memories with text and edges included; the server decides
/// whether the answer is a single memory, many memories, or none.
#[derive(Clone, Debug)]
pub struct RecallBuilder {
    cue_text: String,
    subject_name: String,
    max_results: u32,
    confidence_threshold: f32,
    session_filter: Option<Vec<u64>>,
    age_bound_unix_nanos: Option<u64>,
    as_of_record_time_unix_nanos: Option<u64>,
    kinds: Vec<MemoryKindWire>,
    speaker: Option<String>,
    entity: Option<WireUuid>,
    state: MemoryListStateWire,
    salience_floor: f32,
    include_edges: bool,
    include_graph: bool,
    include_text: bool,
    trace: bool,
    act_as: Option<ActAs>,
    scope: RecallScopeWire,
    want: Option<WantWire>,
    resolved_cell: Option<ResolvedCell>,
    claims_cursor: Vec<u8>,
    event_operator: Option<crate::wire::types::EventOperatorWire>,
    time_window: Option<crate::wire::types::RecallTimeWindowWire>,
}

impl RecallBuilder {
    /// Start a RECALL for `cue_text` (up to 10 results, text + edges, own
    /// agent only, no subject pin).
    #[must_use]
    pub fn new(cue_text: impl Into<String>) -> Self {
        Self {
            cue_text: cue_text.into(),
            subject_name: String::new(),
            max_results: 10,
            confidence_threshold: 0.0,
            session_filter: None,
            age_bound_unix_nanos: None,
            as_of_record_time_unix_nanos: None,
            kinds: Vec::new(),
            speaker: None,
            entity: None,
            state: MemoryListStateWire::Current,
            salience_floor: 0.0,
            include_edges: true,
            include_graph: true,
            include_text: true,
            trace: false,
            act_as: None,
            scope: RecallScopeWire::Space,
            want: None,
            resolved_cell: None,
            claims_cursor: Vec::new(),
            event_operator: None,
            time_window: None,
        }
    }

    /// Ask the answer to take a particular shape.
    ///
    /// Honoured, refused, or displaced by the truth state with that state
    /// named — never approximated. Left unset the answer is `Passages`, and
    /// the response reports that as not-declared rather than as something the
    /// engine worked out about the cue.
    ///
    /// [`WantWire::Singular`] and [`WantWire::Set`] name a claim in a cell, so
    /// they also need [`Self::cell`]; asked for without one they are refused
    /// rather than approximated with `Passages`.
    #[must_use]
    pub fn want(mut self, want: WantWire) -> Self {
        self.want = Some(want);
        self
    }

    /// Declare the `(subject, predicate)` cell the question is about.
    ///
    /// This is the truth-side address — the pair names the claim whose value
    /// is the answer — and is distinct from [`Self::subject`], which only
    /// seeds a rank lane. Both halves or neither: a pair missing either half
    /// addresses nothing.
    #[must_use]
    pub fn cell(mut self, subject: WireUuid, predicate: impl Into<String>) -> Self {
        self.resolved_cell = Some(ResolvedCell {
            subject,
            predicate: predicate.into(),
        });
        self
    }

    /// Resume a [`WantWire::Set`] answer from the `claims_next_cursor` the
    /// previous response carried. A set is complete and paged, never cut by a
    /// candidate bound, and [`Self::max_results`] bounds the page.
    #[must_use]
    pub fn claims_cursor(mut self, cursor: Vec<u8>) -> Self {
        self.claims_cursor = cursor;
        self
    }

    /// Recall reads exactly one space. [`RecallScopeWire::Space`] is the default.
    /// The server rejects [`RecallScopeWire::Namespace`] with `InvalidArgument`.
    #[must_use]
    pub fn scope(mut self, scope: RecallScopeWire) -> Self {
        self.scope = scope;
        self
    }

    /// Run this recall on behalf of another `(namespace, space)` identity.
    /// Requires the connection principal to hold the `can_act_as` grant; set
    /// per request, never on the client, so a pooled client can serve many
    /// effective identities.
    ///
    /// The grant carries [`permissions::RECALL`] and nothing else: a delegated
    /// identity receives exactly `grant & delegator & DELEGABLE` and there is no
    /// floor, so a delegation that names no bit is refused the very capability
    /// this verb needs. The bit is still bounded by the principal's own, so
    /// naming it here can never widen what the connection may do. Build
    /// [`ActAs`] directly for a different set.
    ///
    /// The op's rows name no subject, so nothing can later erase them by end
    /// user; use [`Self::act_as_for_subject`] when the rows belong to one.
    #[must_use]
    pub fn act_as(mut self, namespace: impl Into<String>, space: impl Into<String>) -> Self {
        self.act_as = Some(ActAs {
            namespace: namespace.into(),
            space: space.into(),
            subject: String::new(),
            grant: permissions::RECALL,
        });
        self
    }

    /// Run this op on behalf of another `(namespace, space)` identity, for one
    /// named end user within that space.
    ///
    /// The subject is opaque and is interpreted only inside the effective
    /// space, so it need only be unique among that space's own end users. Its
    /// rows are sealed beneath that subject's own data key, which is what
    /// makes erasing the subject reach them. Delegating without a subject
    /// leaves the op's rows with none, and nothing later can erase by end
    /// user.
    ///
    /// The grant carries this verb's own permission bit, on the same terms as
    /// [`Self::act_as`]. A subject is a partitioning claim and never an
    /// authority one: it chooses the sealing key and widens no capability.
    #[must_use]
    pub fn act_as_for_subject(
        mut self,
        namespace: impl Into<String>,
        space: impl Into<String>,
        subject: impl Into<String>,
    ) -> Self {
        self.act_as = Some(ActAs {
            namespace: namespace.into(),
            space: space.into(),
            subject: subject.into(),
            grant: permissions::RECALL,
        });
        self
    }

    /// Pin the recall to a named subject (anchors fact-shaped lookups).
    #[must_use]
    pub fn subject(mut self, name: impl Into<String>) -> Self {
        self.subject_name = name.into();
        self
    }

    /// Cap the number of results returned.
    #[must_use]
    pub fn max_results(mut self, max_results: u32) -> Self {
        self.max_results = max_results;
        self
    }

    /// Recall as the graph stood at this record time (unix nanos).
    #[must_use]
    pub fn as_of(mut self, as_of_record_time_unix_nanos: u64) -> Self {
        self.as_of_record_time_unix_nanos = Some(as_of_record_time_unix_nanos);
        self
    }

    /// Drop results below this confidence (0.0..=1.0).
    #[must_use]
    pub fn confidence_threshold(mut self, threshold: f32) -> Self {
        self.confidence_threshold = threshold;
        self
    }

    /// Restrict to these sessions.
    #[must_use]
    pub fn sessions(mut self, sessions: Vec<u64>) -> Self {
        self.session_filter = Some(sessions);
        self
    }

    /// Restrict to these memory kinds. An empty list selects all kinds.
    #[must_use]
    pub fn kinds(mut self, kinds: Vec<MemoryKindWire>) -> Self {
        self.kinds = kinds;
        self
    }

    /// Restrict to memories attributed to this speaker.
    #[must_use]
    pub fn speaker(mut self, speaker: impl Into<String>) -> Self {
        self.speaker = Some(speaker.into());
        self
    }

    /// Restrict to memories associated with this entity.
    #[must_use]
    pub fn entity(mut self, entity: WireUuid) -> Self {
        self.entity = Some(entity);
        self
    }

    /// Select the memory lifecycle state. Defaults to current.
    #[must_use]
    pub fn state(mut self, state: MemoryListStateWire) -> Self {
        self.state = state;
        self
    }

    /// Drop results below this salience floor.
    #[must_use]
    pub fn salience_floor(mut self, floor: f32) -> Self {
        self.salience_floor = floor;
        self
    }

    /// Include the per-result local edge set.
    #[must_use]
    pub fn include_edges(mut self, include: bool) -> Self {
        self.include_edges = include;
        self
    }

    /// Enable one-hop graph scoring. Defaults to true.
    #[must_use]
    pub fn include_graph(mut self, include: bool) -> Self {
        self.include_graph = include;
        self
    }

    /// Ask for the per-stage read-pipeline trace on the final frame
    /// (`RecallResponseFrame::trace`). Off by default; costs nothing when off.
    #[must_use]
    pub fn trace(mut self, trace: bool) -> Self {
        self.trace = trace;
        self
    }

    /// Include the stored memory text in each result.
    #[must_use]
    pub fn include_text(mut self, include: bool) -> Self {
        self.include_text = include;
        self
    }

    /// Run an explicit event query instead of retrieving passages.
    #[must_use]
    pub fn event_operator(mut self, operator: crate::wire::types::EventOperatorWire) -> Self {
        self.event_operator = Some(operator);
        self
    }

    /// Raise the memories said inside `window` in the ranking; no memory is
    /// removed. Brain refuses a window that is neither one range nor one
    /// reference instant, or whose range is empty.
    #[must_use]
    pub fn time_window(mut self, window: crate::wire::types::RecallTimeWindowWire) -> Self {
        self.time_window = Some(window);
        self
    }

    /// Finish into a wire [`RecallRequest`].
    #[must_use]
    pub fn build(self) -> RecallRequest {
        RecallRequest {
            cue_text: self.cue_text,
            subject_name: self.subject_name,
            max_results: self.max_results,
            confidence_threshold: self.confidence_threshold,
            session_filter: self.session_filter,
            age_bound_unix_nanos: self.age_bound_unix_nanos,
            as_of_record_time_unix_nanos: self.as_of_record_time_unix_nanos,
            kinds: self.kinds,
            speaker: self.speaker,
            entity: self.entity,
            state: self.state,
            salience_floor: self.salience_floor,
            include_edges: self.include_edges,
            include_graph: self.include_graph,
            include_text: self.include_text,
            txn_id: None,
            trace: self.trace,
            act_as: self.act_as,
            scope: self.scope,
            want: self.want,
            resolved_cell: self.resolved_cell,
            claims_cursor: self.claims_cursor,
            event_operator: self.event_operator,
            time_window: self.time_window,
        }
    }
}

impl RestoreRequest {
    /// Restore a memory under the connection's identity.
    #[must_use]
    pub fn new(memory_id: WireMemoryId) -> Self {
        Self {
            memory_id,
            act_as: None,
        }
    }
}

impl ReextractRequest {
    /// Request extraction for a memory under the connection's identity.
    #[must_use]
    pub fn new(memory_id: WireMemoryId) -> Self {
        Self {
            memory_id,
            act_as: None,
        }
    }
}

impl MemorySpeakersRequest {
    /// The first page of up to `limit` speakers under the connection's
    /// identity; set `cursor` to a page's `next_cursor` to continue.
    #[must_use]
    pub fn new(limit: u32) -> Self {
        Self {
            limit,
            cursor: Vec::new(),
            act_as: None,
        }
    }
}

impl SessionListRequest {
    /// The first page of up to `limit` sessions under the connection's
    /// identity; set `cursor` to a page's `next_cursor` to continue.
    #[must_use]
    pub fn new(limit: u32) -> Self {
        Self {
            limit,
            cursor: Vec::new(),
            act_as: None,
        }
    }
}

impl SpaceListRequest {
    /// The first page of up to `limit` spaces under the connection's
    /// identity; set `cursor` to a page's `next_cursor` to continue, and
    /// `spaces` to list only the named spaces.
    #[must_use]
    pub fn new(limit: u32) -> Self {
        Self {
            limit,
            cursor: Vec::new(),
            spaces: Vec::new(),
            act_as: None,
        }
    }
}

impl EntityTypeListRequest {
    /// The first page of up to `limit` entity types under the connection's
    /// identity; set `cursor` to a page's `next_cursor` to continue.
    #[must_use]
    pub fn new(limit: u32) -> Self {
        Self {
            limit,
            cursor: Vec::new(),
            act_as: None,
        }
    }
}

impl ExtractorListRequest {
    /// The first page of up to `limit` extractors under the connection's
    /// identity; set `cursor` to a page's `next_cursor` to continue.
    #[must_use]
    pub fn new(limit: u32) -> Self {
        Self {
            limit,
            cursor: Vec::new(),
            act_as: None,
        }
    }
}

/// Builder for a FORGET request. Defaults to a soft forget (tombstone with a
/// grace period); `.hard()` zeroes immediately.
#[derive(Clone, Debug)]
pub struct ForgetBuilder {
    memory_id: WireMemoryId,
    mode: ForgetMode,
    act_as: Option<ActAs>,
}

impl ForgetBuilder {
    /// Start a soft FORGET of `memory_id`.
    #[must_use]
    pub fn new(memory_id: WireMemoryId) -> Self {
        Self {
            memory_id,
            mode: ForgetMode::Soft,
            act_as: None,
        }
    }

    /// Run this forget on behalf of another `(namespace, space)` identity.
    /// Requires the connection principal to hold the `can_act_as` grant; set
    /// per request, never on the client, so a pooled client can serve many
    /// effective identities.
    ///
    /// The grant carries [`permissions::FORGET`] and nothing else: a delegated
    /// identity receives exactly `grant & delegator & DELEGABLE` and there is no
    /// floor, so a delegation that names no bit is refused the very capability
    /// this verb needs. The bit is still bounded by the principal's own, so
    /// naming it here can never widen what the connection may do. Build
    /// [`ActAs`] directly for a different set.
    ///
    /// The op's rows name no subject, so nothing can later erase them by end
    /// user; use [`Self::act_as_for_subject`] when the rows belong to one.
    #[must_use]
    pub fn act_as(mut self, namespace: impl Into<String>, space: impl Into<String>) -> Self {
        self.act_as = Some(ActAs {
            namespace: namespace.into(),
            space: space.into(),
            subject: String::new(),
            grant: permissions::FORGET,
        });
        self
    }

    /// Run this op on behalf of another `(namespace, space)` identity, for one
    /// named end user within that space.
    ///
    /// The subject is opaque and is interpreted only inside the effective
    /// space, so it need only be unique among that space's own end users. Its
    /// rows are sealed beneath that subject's own data key, which is what
    /// makes erasing the subject reach them. Delegating without a subject
    /// leaves the op's rows with none, and nothing later can erase by end
    /// user.
    ///
    /// The grant carries this verb's own permission bit, on the same terms as
    /// [`Self::act_as`]. A subject is a partitioning claim and never an
    /// authority one: it chooses the sealing key and widens no capability.
    #[must_use]
    pub fn act_as_for_subject(
        mut self,
        namespace: impl Into<String>,
        space: impl Into<String>,
        subject: impl Into<String>,
    ) -> Self {
        self.act_as = Some(ActAs {
            namespace: namespace.into(),
            space: space.into(),
            subject: subject.into(),
            grant: permissions::FORGET,
        });
        self
    }

    /// Switch to a hard forget (immediate zeroing, no grace period).
    #[must_use]
    pub fn hard(mut self) -> Self {
        self.mode = ForgetMode::Hard;
        self
    }

    /// Set the forget mode explicitly.
    #[must_use]
    pub fn mode(mut self, mode: ForgetMode) -> Self {
        self.mode = mode;
        self
    }

    /// Finish into a wire [`ForgetRequest`].
    #[must_use]
    pub fn build(self) -> ForgetRequest {
        ForgetRequest {
            memory_id: self.memory_id,
            mode: self.mode,
            txn_id: None,
            act_as: self.act_as,
        }
    }
}
