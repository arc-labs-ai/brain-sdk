//! Exercise brain-db through the Rust SDK: sizes, context recall, relations,
//! and the failure paths. Run against a live server:
//!   KEYFILE=... cargo run --example live_matrix
use brain_db_sdk::wire::types::{
    EdgeKindWire, EncodeRequest, ExtractionMode, LinkRequest, MemoryInspectRequest,
    MemoryListStateWire, RecallRequest, RecallScopeWire, SpaceCreateRequest, UnlinkRequest,
};
use brain_db_sdk::{Auth, BrainClient};

fn enc_req(text: String) -> EncodeRequest {
    EncodeRequest {
        text,
        session_id: 1,

        txn_id: None,
        source_context: None,
        act_as: None,
        wait: brain_db_sdk::wire::types::WaitMode::Ack,
        allow_duplicates: false,
    }
}

fn recall_req(cue: &str, threshold: f32) -> RecallRequest {
    RecallRequest {
        cue_text: cue.to_string(),
        subject_name: String::new(),
        max_results: 5,
        confidence_threshold: threshold,
        session_filter: None,
        age_bound_unix_nanos: None,
        as_of_record_time_unix_nanos: None,
        kinds: Vec::new(),
        speaker: None,
        entity: None,
        state: MemoryListStateWire::Current,
        salience_floor: 0.0,
        include_edges: false,
        include_graph: false,
        include_text: true,

        txn_id: None,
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

// `c`, `n`, `a`, `b` read fine in a flat script whose whole point is the
// sequence of calls; renaming them to satisfy the lint would add noise, not
// clarity. Scoped to this example, not the library.
#[allow(clippy::many_single_char_names)]
#[tokio::main]
async fn main() -> Result<(), Box<dyn std::error::Error>> {
    let key = std::fs::read_to_string(std::env::var("KEYFILE")?)?
        .trim()
        .to_string();
    let c = BrainClient::connect("127.0.0.1:18092".parse()?, Auth::Token(key.into_bytes())).await?;
    println!("connected: namespace={}", c.connection().namespace);
    // A space refuses every read and write until SPACE_CREATE has run for it.
    c.create_space(
        &SpaceCreateRequest {
            metadata: None,
            act_as: None,
            extraction: ExtractionMode::Enabled,
        },
        &brain_db_sdk::CallOptions::default(),
    )
    .await?;
    let n = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)?
        .as_nanos();

    // ---- sizes ----------------------------------------------------------
    let mut ids = vec![];
    for (label, text) in [
        ("small 24B", format!("Rust tiny {n}")),
        ("medium 4KB", format!("Rust medium {n}. ").repeat(230)),
        ("large 200KB", format!("Rust large {n}. ").repeat(13000)),
    ] {
        match c
            .encode(&enc_req(text), &brain_db_sdk::CallOptions::default())
            .await
        {
            Ok(r) => {
                let r = r.value;
                println!(
                    "{:<22} ok        id={} dedup={} ingested_at={}",
                    label, r.memory_id, r.was_deduplicated, r.ingested_at
                );
                ids.push(r.memory_id);
            }
            Err(e) => println!("{label:<22} ERR       {e}"),
        }
    }
    for (label, text) in [("empty", String::new()), ("2MB", "x".repeat(2_000_000))] {
        match c
            .encode(&enc_req(text), &brain_db_sdk::CallOptions::default())
            .await
        {
            Ok(_) => println!("{label:<22} UNEXPECTED ok"),
            Err(e) => println!(
                "{:<22} rejected  {}",
                label,
                e.to_string().chars().take(78).collect::<String>()
            ),
        }
    }

    // ---- context recall across thresholds --------------------------------
    c.encode(
        &enc_req(format!("Rafael brews kombucha in a Porto garage. {n}")),
        &brain_db_sdk::CallOptions::default(),
    )
    .await?;
    tokio::time::sleep(std::time::Duration::from_secs(2)).await;
    for cue in ["What does Rafael brew?", "How deep is the Mariana Trench?"] {
        for thr in [0.0f32, 0.7] {
            let a = c
                .recall(&recall_req(cue, thr), &brain_db_sdk::CallOptions::default())
                .await?
                .value;
            println!(
                "recall thr={thr:<4} {:<34} {:?} n={}",
                &cue[..cue.len().min(34)],
                a.shape,
                a.memories.len()
            );
            for memory in &a.memories {
                println!(
                    "  id={} ingested_at={}",
                    memory.memory_id, memory.ingested_at
                );
            }
        }
    }

    // ---- relations -------------------------------------------------------
    if ids.len() >= 2 {
        let (a, b) = (ids[0], ids[1]);
        for kind in [EdgeKindWire::Caused, EdgeKindWire::DerivedFrom] {
            let r = c
                .link(
                    &LinkRequest {
                        source: a,
                        target: b,
                        kind,
                        weight: 1.0,

                        txn_id: None,
                        act_as: None,
                    },
                    &brain_db_sdk::CallOptions::default(),
                )
                .await?
                .value;
            println!(
                "link {:<17?} ok        already_existed={}",
                kind, r.already_existed
            );
        }
        let insp = c
            .memory_inspect(
                &MemoryInspectRequest {
                    memory_id: a,
                    section_limit: None,
                    as_of: None,
                    include: Vec::new(),
                    act_as: None,
                    trace: false,
                    limit: None,
                    cursors: None,
                },
                &brain_db_sdk::CallOptions::default(),
            )
            .await?
            .value;
        println!(
            "edges read back        n={} kinds={:?}",
            insp.links.rows.len(),
            insp.links.rows.iter().map(|e| e.kind).collect::<Vec<_>>()
        );
        let peer_ok = insp.links.rows.iter().any(|e| e.peer == b);
        println!("peer matches target    {peer_ok}");

        c.unlink(
            &UnlinkRequest {
                source: a,
                target: b,
                kind: EdgeKindWire::Caused,

                txn_id: None,
                act_as: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await?;
        let after = c
            .memory_inspect(
                &MemoryInspectRequest {
                    memory_id: a,
                    section_limit: None,
                    as_of: None,
                    include: Vec::new(),
                    act_as: None,
                    trace: false,
                    limit: None,
                    cursors: None,
                },
                &brain_db_sdk::CallOptions::default(),
            )
            .await?
            .value;
        let gone = !after
            .links
            .rows
            .iter()
            .any(|e| e.kind == EdgeKindWire::Caused && e.peer == b);
        println!(
            "after unlink           caused_gone={gone} n={}",
            after.links.rows.len()
        );

        match c
            .link(
                &LinkRequest {
                    source: a,
                    target: 99_999_999_999,
                    kind: EdgeKindWire::Caused,
                    weight: 1.0,

                    txn_id: None,
                    act_as: None,
                },
                &brain_db_sdk::CallOptions::default(),
            )
            .await
        {
            Ok(_) => println!("link unknown target    UNEXPECTED ok"),
            Err(e) => println!(
                "link unknown target    rejected  {}",
                e.to_string().chars().take(70).collect::<String>()
            ),
        }
    }
    // An unknown id is a `MemoryNotFound` error now, not a success carrying a
    // flag — the same answer every sibling read gives.
    let miss = c
        .memory_inspect(
            &MemoryInspectRequest {
                memory_id: 12345,
                section_limit: None,
                as_of: None,
                include: Vec::new(),
                act_as: None,
                trace: false,
                limit: None,
                cursors: None,
            },
            &brain_db_sdk::CallOptions::default(),
        )
        .await;
    match miss {
        Ok(_) => println!("inspect unknown id     UNEXPECTED ok"),
        Err(e) => println!("inspect unknown id     rejected: {e}"),
    }
    Ok(())
}
