//! Every HTTP verb, against a running edge, success paths and failure paths.
//!
//! Set `BRAIN_SDK_IT_HTTP` and `BRAIN_SDK_IT_HTTP_KEY` (or
//! `BRAIN_SDK_IT_API_KEY`) to run these. `BRAIN_SDK_IT_REQUIRED=1` turns a
//! missing configuration into a failure, which is what CI wants — a silent
//! skip is how a live suite rots without anyone noticing.
//!
//! # Why this exists alongside `http_edge.rs`
//!
//! That file covers six verbs: whoami, capabilities, encode, recall,
//! memory_list, forget. The client exposes **25**, and the nineteen with no
//! live coverage are exactly where the drift has been found — `include_trace`
//! and the list cursors shipped in one SDK only, and nothing exercising them
//! end to end would have said so.
//!
//! # Failures are asserted, not avoided
//!
//! Half of what an SDK owes its caller is a legible error: the right status, a
//! code to branch on, and no retry of a request that cannot succeed. Each
//! failure below pins a status observed against a real server.

use std::env;
use std::sync::OnceLock;
use std::time::Duration;

use tokio::sync::{Mutex, MutexGuard};

use brain_db_sdk::http::{
    BrainHttpClient, CreateEntityInput, CreateStatementInput, EncodeInput, Endpoint, ForgetInput,
    GetRelationQuery, GetStatementQuery, GraphFetchQuery, HttpRetryPolicy, LinkInput,
    ListEntitiesQuery, ListRelationsQuery, ListStatementsQuery, MemoryListQuery, PlanInput,
    ReasonInput, RecallInput, ResolveEntityInput, SchemaGetQuery, SchemaValidateInput,
    StatementObject, StatementValue, TraverseInput, UnlinkInput,
};

/// `1` is Person in the stock schema. `list_entities` REQUIRES a type filter
/// — the edge answers 400 without one — so this is not cosmetic.
const PERSON_TYPE_ID: u32 = 1;

/// Syntactically valid and certainly absent.
const ABSENT_UUID: &str = "00000000-0000-0000-0000-000000000000";

/// A client tuned for a LIVE suite, not for a hot path.
///
/// The plan's ceiling is 60 requests/minute on Free (`arc_entitlements`), and
/// an all-operations pass makes more than that — so being throttled part-way
/// through is the normal case, not an error. The server answers 429 with
/// `Retry-After`; the default policy clamps that hint to `max_delay` (2s),
/// far short of a 60s fixed window, so the retries burn out and the suite
/// fails on a condition that would have cleared by itself. Raising the cap
/// past the window lets the hint through, which turns throttling into a pause
/// — and exercises the 429 retry path against a real server while it is at it.
fn client() -> Option<BrainHttpClient> {
    let base_url = env::var("BRAIN_SDK_IT_HTTP").ok();
    let api_key = env::var("BRAIN_SDK_IT_HTTP_KEY")
        .or_else(|_| env::var("BRAIN_SDK_IT_API_KEY"))
        .ok();
    match (base_url, api_key) {
        (Some(base_url), Some(api_key)) => Some(
            BrainHttpClient::new(api_key, base_url).with_retry_policy(HttpRetryPolicy::new(
                4,
                Duration::from_millis(500),
                Duration::from_secs(70),
            )),
        ),
        _ if env::var("BRAIN_SDK_IT_REQUIRED").as_deref() == Ok("1") => {
            panic!("live edge tests require BRAIN_SDK_IT_HTTP and BRAIN_SDK_IT_HTTP_KEY");
        }
        _ => None,
    }
}

/// Serialises the tests in this file.
///
/// `cargo test` runs test functions on a thread pool, and a dozen of them at
/// once against ONE Brain is not a shape any caller produces: it saturates
/// the engine (`plan` came back 503) and burns the plan's 60 requests/minute
/// in a few seconds, so the suite failed on contention it created itself.
/// Requiring `--test-threads=1` on the command line fixes that only for the
/// person who remembers to type it, so the file holds the line itself.
///
/// The lock is recovered on poisoning: a panic in one test is that test's
/// failure to report, not a reason for every later one to fail differently.
/// An ASYNC mutex, because the guard is held across the test's awaits — a
/// `std::sync` guard there is exactly the hazard clippy names, and it cannot
/// be poisoned by a panicking test either.
async fn serial() -> MutexGuard<'static, ()> {
    static LOCK: OnceLock<Mutex<()>> = OnceLock::new();
    LOCK.get_or_init(|| Mutex::new(())).lock().await
}

fn unique(prefix: &str) -> String {
    format!("{prefix} {}", uuid::Uuid::now_v7())
}

/// Store one memory, run `body`, then forget it — so the suite is re-runnable
/// and leaves the namespace as it found it.
async fn with_memory<F, Fut>(client: &BrainHttpClient, body: F)
where
    F: FnOnce(String, String) -> Fut,
    Fut: std::future::Future<Output = ()>,
{
    let text = unique("all-ops probe: Dana prefers dark mode in the editor.");
    let created = client
        .encode(&EncodeInput {
            text: text.clone(),
            ..Default::default()
        })
        .await
        .expect("encode");
    let id = created.memory_id.clone();
    body(id.clone(), text).await;
    client
        .forget(&ForgetInput {
            memory_id: id,
            hard: false,
        })
        .await
        .expect("forget");
}

// ── identity ────────────────────────────────────────────────────────────────

#[tokio::test]
async fn whoami_reports_named_permission_flags() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let me = client.whoami().await.expect("whoami");
    assert_ne!(me.namespace, "");
    assert_ne!(me.space_id, "");
    // Named flags, not a bitset. The gateway served the latter for a while and
    // this client could not deserialize it at all.
    let _: bool = me.permissions.can_encode;
    let _: bool = me.permissions.can_recall;
}

#[tokio::test]
async fn capabilities_describes_the_shard() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let caps = client.capabilities().await.expect("capabilities");
    assert!(caps.vector_dim > 0);
}

// ── memory lifecycle ────────────────────────────────────────────────────────

#[tokio::test]
async fn encode_recall_inspect_and_list() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let c = &client;
    with_memory(c, |id, text| async move {
        let answer = c
            .recall(&RecallInput {
                query: text,
                max_results: Some(5),
                ..Default::default()
            })
            .await
            .expect("recall");
        // This route cannot declare a `(subject, predicate)` cell, so the
        // engine reports the only shape it can place the question in.
        assert_eq!(answer.shape, "passages");
        assert!(answer.memories.iter().any(|m| m.memory_id == id));

        let inspected = c.memory_inspect(&id).await.expect("inspect");
        assert_eq!(inspected.memory_id, id);

        let page = c
            .memory_list(&MemoryListQuery {
                limit: Some(100),
                ..Default::default()
            })
            .await
            .expect("list");
        assert!(page.items.iter().any(|m| m.memory_id == id));
    })
    .await;
}

#[tokio::test]
async fn recall_returns_the_pipeline_trace_when_asked() {
    // `include_trace` was TypeScript-only until recently; this is the live
    // proof that the field reaches the server and the trace comes back.
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let c = &client;
    with_memory(c, |_id, text| async move {
        let answer = c
            .recall(&RecallInput {
                query: text,
                max_results: Some(5),
                include_trace: Some(true),
                ..Default::default()
            })
            .await
            .expect("recall with trace");
        let trace = answer
            .trace
            .expect("include_trace was requested but no trace came back");
        // A JSON STRING, not a parsed value: the ids inside are 128-bit and a
        // JSON number would round them.
        serde_json::from_str::<serde_json::Value>(&trace).expect("trace is JSON");
    })
    .await;
}

#[tokio::test]
async fn recall_omits_the_trace_by_default() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let c = &client;
    with_memory(c, |_id, text| async move {
        let answer = c
            .recall(&RecallInput {
                query: text,
                max_results: Some(1),
                ..Default::default()
            })
            .await
            .expect("recall");
        assert!(answer.trace.is_none());
    })
    .await;
}

#[tokio::test]
async fn encoding_the_same_text_twice_deduplicates() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let text = unique("all-ops dedup");
    let first = client
        .encode(&EncodeInput {
            text: text.clone(),
            ..Default::default()
        })
        .await
        .expect("encode");
    let second = client
        .encode(&EncodeInput {
            text,
            ..Default::default()
        })
        .await
        .expect("encode again");
    assert!(second.was_deduplicated);
    assert_eq!(second.memory_id, first.memory_id);

    client
        .forget(&ForgetInput {
            memory_id: first.memory_id,
            hard: false,
        })
        .await
        .expect("forget");
}

#[tokio::test]
async fn forget_is_idempotent() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let created = client
        .encode(&EncodeInput {
            text: unique("all-ops forget"),
            ..Default::default()
        })
        .await
        .expect("encode");
    let forget = |id: String| {
        let client = &client;
        async move {
            client
                .forget(&ForgetInput {
                    memory_id: id,
                    hard: false,
                })
                .await
                .expect("forget")
        }
    };
    assert!(
        !forget(created.memory_id.clone())
            .await
            .was_already_forgotten
    );
    assert!(forget(created.memory_id).await.was_already_forgotten);
}

// ── links ───────────────────────────────────────────────────────────────────

#[tokio::test]
async fn link_and_unlink_two_memories() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let encode = |text: String| {
        let client = &client;
        async move {
            client
                .encode(&EncodeInput {
                    text,
                    ..Default::default()
                })
                .await
                .expect("encode")
        }
    };
    let a = encode(unique("all-ops link source")).await;
    let b = encode(unique("all-ops link target")).await;

    let linked = client
        .link(&LinkInput {
            source: a.memory_id.clone(),
            target: b.memory_id.clone(),
            kind: "caused".into(),
            weight: None,
        })
        .await
        .expect("link");
    assert_eq!(linked.source, a.memory_id);

    let unlinked = client
        .unlink(&UnlinkInput {
            source: a.memory_id.clone(),
            target: b.memory_id.clone(),
            kind: "caused".into(),
        })
        .await
        .expect("unlink");
    assert!(unlinked.removed);

    for id in [a.memory_id, b.memory_id] {
        client
            .forget(&ForgetInput {
                memory_id: id,
                hard: false,
            })
            .await
            .expect("forget");
    }
}

// ── typed graph: reads ──────────────────────────────────────────────────────

#[tokio::test]
async fn graph_fetch_returns_a_page() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let page = client
        .graph_fetch(&GraphFetchQuery::default())
        .await
        .expect("graph fetch");
    let _ = page.nodes.len();
    let _ = page.edges.len();
}

#[tokio::test]
async fn list_entities_pages_with_a_cursor() {
    // The cursor fields were TypeScript-only: Rust callers could read the
    // first page and had no way to ask for the next.
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let query = |cursor: Option<String>| ListEntitiesQuery {
        type_id: Some(PERSON_TYPE_ID),
        limit: Some(1),
        cursor,
        ..Default::default()
    };
    let page = client.list_entities(&query(None)).await.expect("list");
    if let Some(cursor) = page.next_cursor.clone() {
        let next = client
            .list_entities(&query(Some(cursor)))
            .await
            .expect("list next page");
        for entity in &next.entities {
            assert!(
                !page
                    .entities
                    .iter()
                    .any(|e| e.entity_id == entity.entity_id),
                "the second page repeated a row from the first"
            );
        }
    }
}

#[tokio::test]
async fn entity_and_statement_read_verbs() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let page = client
        .list_entities(&ListEntitiesQuery {
            type_id: Some(PERSON_TYPE_ID),
            limit: Some(1),
            ..Default::default()
        })
        .await
        .expect("list entities");

    if let Some(entity) = page.entities.first() {
        let detail = client.get_entity(&entity.entity_id).await.expect("get");
        assert_eq!(detail.entity_id, entity.entity_id);

        let traversed = client
            .traverse_relations(&entity.entity_id, &TraverseInput::default())
            .await
            .expect("traverse");
        let _ = traversed.paths.len();

        let relations = client
            .list_relations(&entity.entity_id, &ListRelationsQuery::default())
            .await
            .expect("list relations");
        if let Some(relation) = relations.relations.first() {
            let fetched = client
                .get_relation(&relation.relation_id, &GetRelationQuery::default())
                .await
                .expect("get relation");
            assert_eq!(fetched.relation_id, relation.relation_id);
        }

        let resolved = client
            .resolve_entity(&ResolveEntityInput {
                candidate_name: entity
                    .canonical_name
                    .clone()
                    .expect("a just-listed entity still has a readable name"),
                ..Default::default()
            })
            .await
            .expect("resolve");
        assert!(
            ["resolved", "created", "ambiguous", "not_found"].contains(&resolved.outcome.as_str()),
            "unexpected resolve outcome {:?}",
            resolved.outcome
        );
    }

    let statements = client
        .list_statements(&ListStatementsQuery {
            limit: Some(5),
            ..Default::default()
        })
        .await
        .expect("list statements");
    if let Some(statement) = statements.statements.first() {
        let fetched = client
            .get_statement(&statement.statement_id, &GetStatementQuery::default())
            .await
            .expect("get statement");
        assert_eq!(fetched.statement_id, statement.statement_id);
    }
}

/// The gateway resolves `subject_name` / `object_name` so a caller does not
/// have to. No SDK exposed them, so every consumer re-queried each id just to
/// print a name — the second call the field exists to remove.
#[tokio::test]
async fn statements_carry_the_display_names_the_server_resolved() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let page = client
        .list_statements(&ListStatementsQuery {
            limit: Some(5),
            ..Default::default()
        })
        .await
        .expect("list statements");
    if page.statements.is_empty() {
        return;
    }
    assert!(
        page.statements.iter().any(|s| s.subject_name.is_some()),
        "the server sends subject_name for a resolvable subject; the SDK must surface it"
    );
}

// ── typed graph: writes ─────────────────────────────────────────────────────

#[tokio::test]
async fn create_entity_then_read_it_back() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let name = format!("AllOps {}", &uuid::Uuid::now_v7().to_string()[..12]);
    let created = client
        .create_entity(&CreateEntityInput {
            entity_type_id: PERSON_TYPE_ID,
            canonical_name: name.clone(),
            ..Default::default()
        })
        .await
        .expect("create entity");
    let detail = client.get_entity(&created.entity_id).await.expect("get");
    assert_eq!(
        detail
            .canonical_name
            .as_deref()
            .expect("the name this test just supplied is still readable")
            .to_lowercase(),
        name.to_lowercase(),
        "the entity read back under a different name"
    );
    // No subject was named, so the entity is the tenant's and nothing has
    // mentioned it yet.
    assert_eq!(detail.mention_count, 0);
}

#[tokio::test]
async fn create_entity_with_aliases_reads_them_back() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let tag = &uuid::Uuid::now_v7().simple().to_string()[20..];
    let created = client
        .create_entity(&CreateEntityInput {
            entity_type_id: PERSON_TYPE_ID,
            canonical_name: format!("AllOps Alias {tag}"),
            aliases: vec![format!("Alias One {tag}"), format!("Alias Two {tag}")],
        })
        .await
        .expect("create entity with aliases");
    let aliases: Vec<String> = client
        .get_entity(&created.entity_id)
        .await
        .expect("get")
        .aliases
        .iter()
        .map(|a| a.to_lowercase())
        .collect();
    for expected in [format!("alias one {tag}"), format!("alias two {tag}")] {
        assert!(aliases.contains(&expected), "{expected} in {aliases:?}");
    }
}

#[tokio::test]
async fn nine_aliases_are_a_400_naming_the_field() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let tag = &uuid::Uuid::now_v7().simple().to_string()[20..];
    let err = client
        .create_entity(&CreateEntityInput {
            entity_type_id: PERSON_TYPE_ID,
            canonical_name: format!("AllOps Nine {tag}"),
            aliases: (0..9).map(|i| format!("Alias {i} {tag}")).collect(),
        })
        .await
        .expect_err("nine aliases are refused");
    assert_eq!(err.status, 400, "{err}");
    assert_eq!(err.code, "bad_request");
    assert_eq!(
        err.message,
        "invalid request: aliases: at most 8, each non-blank and at most 256 bytes"
    );
}

#[tokio::test]
async fn create_statement_about_an_entity_resting_on_a_memory() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let c = &client;
    with_memory(c, |memory_id, _text| async move {
        let subject = c
            .create_entity(&CreateEntityInput {
                entity_type_id: PERSON_TYPE_ID,
                canonical_name: unique("AllOps Dana"),
                ..Default::default()
            })
            .await
            .expect("create the subject");
        let created = c
            .create_statement(&CreateStatementInput {
                kind: "fact".into(),
                subject: subject.entity_id.clone(),
                predicate: "facts:prefers".into(),
                object: StatementObject::Value {
                    value: StatementValue::Text {
                        value: "dark mode".into(),
                    },
                },
                evidence: vec![memory_id],
                ..Default::default()
            })
            .await
            .expect("create statement");
        assert_ne!(created.chain_root, "");
        let read = c
            .get_statement(&created.statement_id, &GetStatementQuery::default())
            .await
            .expect("get statement");
        assert_eq!(read.statement_id, created.statement_id);
        assert_eq!(read.subject, subject.entity_id);
    })
    .await;
}

#[tokio::test]
async fn a_duplicate_entity_name_returns_the_existing_entity() {
    // ENTITY_CREATE is idempotent by name within a space: a same-name create
    // answers with the entity that already holds the name, never a 409.
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let name = format!("AllOps Dup {}", &uuid::Uuid::now_v7().to_string()[..12]);
    let input = CreateEntityInput {
        entity_type_id: PERSON_TYPE_ID,
        canonical_name: name,
        ..Default::default()
    };
    let first = client.create_entity(&input).await.expect("first create");
    let second = client
        .create_entity(&input)
        .await
        .expect("a same-name create succeeds");
    assert_eq!(
        second.entity_id, first.entity_id,
        "a same-name create returns the existing entity_id"
    );
}

// ── reasoning ───────────────────────────────────────────────────────────────

#[tokio::test]
async fn plan_and_reason_are_refused() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let text = "The editor prefers concise headings.";
    let plan_error = client
        .plan(&PlanInput {
            start: Endpoint::text(text),
            goal: Endpoint::text("editor preference"),
            ..Default::default()
        })
        .await
        .expect_err("PLAN must be refused on an exact space");
    assert_eq!(plan_error.status, 400);
    assert_eq!(
        plan_error.engine_code.as_deref(),
        Some("exact_space_unsupported")
    );
    assert!(plan_error.message.contains("PLAN"));

    let reason_error = client
        .reason(&ReasonInput {
            observation: Endpoint::text(text),
            ..Default::default()
        })
        .await
        .expect_err("REASON must be refused on an exact space");
    assert_eq!(reason_error.status, 400);
    assert_eq!(
        reason_error.engine_code.as_deref(),
        Some("exact_space_unsupported")
    );
    assert!(reason_error.message.contains("REASON"));
}

// ── schema ──────────────────────────────────────────────────────────────────

#[tokio::test]
async fn get_schema_is_either_a_document_or_a_clean_404() {
    // A namespace with no schema is a normal state, not a fault — so the shape
    // of BOTH answers is asserted rather than one being required.
    let _serial = serial().await;
    let Some(client) = client() else { return };
    match client.get_schema(&SchemaGetQuery::default()).await {
        Ok(schema) => assert_ne!(schema.namespace, ""),
        Err(err) => assert_eq!(err.status, 404, "{err}"),
    }
}

#[tokio::test]
async fn validate_schema_rejects_a_malformed_document() {
    // `validate` is the one schema verb safe to exercise for real: `upload`
    // merges and `replace` DROPS every declaration the document omits, so
    // neither is run against a live namespace from a test suite.
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let result = client
        .validate_schema(&SchemaValidateInput {
            schema_document: "this is not a schema".into(),
            scope: None,
        })
        .await
        .expect("schema validation result");
    assert_eq!(result.would_be_version, 0);
    assert!(
        !result.validation_errors.is_empty(),
        "a document that cannot be parsed must come back with validation errors"
    );
}

// ── failures ────────────────────────────────────────────────────────────────

#[tokio::test]
async fn a_rejected_key_is_401() {
    let _serial = serial().await;
    let Some(base_url) = env::var("BRAIN_SDK_IT_HTTP").ok() else {
        return;
    };
    // Deliberately NOT the patient policy: a 401 is terminal, and retrying it
    // would only slow the suite down to prove the same thing.
    let bad = BrainHttpClient::new("brain_not_a_real_key", base_url)
        .with_retry_policy(HttpRetryPolicy::none());
    let err = bad.whoami().await.expect_err("a bad key must be refused");
    assert_eq!(err.status, 401, "{err}");
}

#[tokio::test]
async fn an_empty_query_is_refused() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let err = client
        .recall(&RecallInput {
            query: "   ".into(),
            ..Default::default()
        })
        .await
        .expect_err("an empty query must be refused");
    assert!([400, 422].contains(&err.status), "{err}");
}

#[tokio::test]
async fn listing_entities_without_a_type_is_refused() {
    // Brain requires the type filter; the SDK makes it optional, so the
    // refusal has to be legible rather than a surprise 500.
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let err = client
        .list_entities(&ListEntitiesQuery::default())
        .await
        .expect_err("a missing type filter must be refused");
    assert_eq!(err.status, 400, "{err}");
}

#[tokio::test]
async fn an_unknown_entity_is_404_and_carries_a_code() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    let err = client
        .get_entity(ABSENT_UUID)
        .await
        .expect_err("an absent entity must be a 404");
    assert_eq!(err.status, 404, "{err}");
    // The caller branches on this. An error with only a message forces
    // string-matching, which is how error handling rots.
    assert_ne!(err.code, "");
}

#[tokio::test]
async fn forgetting_an_unknown_memory_refuses_with_not_found() {
    let _serial = serial().await;
    let Some(client) = client() else { return };
    // `inspect` is a single-resource read, so an id that does not exist (or
    // belongs to another tenant, which the engine deliberately reports the
    // same way) is a 404 — the same answer `/v1/entities/{id}` and friends
    // give. It used to answer 200 with a `found: false` body, which made it
    // the one read where a caller had to look inside a success to find out
    // the resource was missing.
    let err = client
        .memory_inspect("1")
        .await
        .expect_err("an unknown memory must not read as a success");
    assert_eq!(err.status, 404, "got {err}");

    let err = client
        .forget(&ForgetInput {
            memory_id: "1".into(),
            hard: false,
        })
        .await
        .expect_err("forgetting an unknown memory must be refused");
    assert_eq!(err.status, 404, "{err}");
    assert_eq!(err.code, "not_found");
    assert_eq!(err.engine_code.as_deref(), Some("memory_not_found"));
}
