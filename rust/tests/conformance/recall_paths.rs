//! A recall frame carries the graph paths a cue's chain of relations walked:
//! a complete path answers with its last edge's far end, a partial one
//! answers nothing and says why the walk stopped. Decoding refuses a path
//! whose completion disagrees with its edges, answer or order, and every
//! path list is capped.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::*;
use ciborium::value::Value;

use super::{cbor_field, cbor_field_mut, cbor_has_key, read_bin};

fn entity(byte: u8, name: &str, kind: &str) -> EntityRefWire {
    EntityRefWire {
        id: [byte; 16],
        name: Some(name.to_owned()),
        kind: Some(kind.to_owned()),
    }
}

fn entity_value(entity: EntityRefWire) -> ClaimValueWire {
    ClaimValueWire::Entity {
        entity,
        classes: Capped::default(),
    }
}

fn edge(from: EntityRefWire, to: ClaimValueWire, memory_id: u128) -> PathEdgeWire {
    PathEdgeWire {
        evidence: PathEdgeEvidenceWire::Claim {
            statement_id: [0x5a; 16],
        },
        relation: ClaimRelationWire {
            label: "prescribes".to_owned(),
            class: RelationClassWire::Sense,
        },
        direction: PathDirectionWire::Forward,
        from,
        to,
        memories: Capped::new(vec![PathMemoryWire {
            memory_id,
            quote: Some(
                OccurrenceQuote::new("Dr. Lena Brandt prescribes apixaban.".to_owned()).unwrap(),
            ),
        }])
        .unwrap(),
    }
}

fn anchor() -> PathAnchorWire {
    PathAnchorWire {
        entity: entity(1, "Maria", "person"),
        operand: 0,
        ambiguous: false,
    }
}

fn chain_edges() -> (PathEdgeWire, PathEdgeWire) {
    let brandt = entity(2, "Dr. Lena Brandt", "person");
    (
        edge(
            entity(1, "Maria", "person"),
            entity_value(brandt.clone()),
            7,
        ),
        edge(brandt, entity_value(entity(3, "apixaban", "drug")), 8),
    )
}

fn chain_paths() -> Paths {
    let (seen, prescribes) = chain_edges();
    let complete = PathView::new(
        anchor(),
        Capped::new(vec![seen.clone(), prescribes]).unwrap(),
        PathCompletionWire::Complete,
        0.4,
        0,
    )
    .unwrap();
    let partial = PathView::new(
        anchor(),
        Capped::new(vec![seen]).unwrap(),
        PathCompletionWire::Partial {
            reached: 1,
            of: 2,
            stop: PathStopWire::NoEdge,
        },
        0.6,
        1,
    )
    .unwrap();
    Paths::new(Capped::new(vec![complete, partial]).unwrap()).unwrap()
}

fn frame_with_paths() -> RecallResponseFrame {
    let mut frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall")).unwrap();
    frame.paths = chain_paths();
    frame
}

fn encoded(frame: &RecallResponseFrame) -> Value {
    from_cbor_bytes(&to_cbor_bytes(frame)).unwrap()
}

fn first_path_mut(frame: &mut Value) -> &mut Value {
    &mut cbor_field_mut(frame, "paths").as_array_mut().unwrap()[0]
}

fn decode(frame: &Value) -> Result<RecallResponseFrame, String> {
    from_cbor_bytes::<RecallResponseFrame>(&to_cbor_bytes(frame)).map_err(|e| e.to_string())
}

#[test]
fn recall_paths_round_trip_and_the_answer_is_the_last_edges_far_end() {
    let frame = frame_with_paths();
    assert_eq!(
        frame.paths[0].answer(),
        Some(&entity_value(entity(3, "apixaban", "drug")))
    );
    assert!(frame.paths[0].is_complete());
    assert_eq!(frame.paths[1].answer(), None);
    assert_eq!(
        frame.paths[1].completion(),
        PathCompletionWire::Partial {
            reached: 1,
            of: 2,
            stop: PathStopWire::NoEdge,
        }
    );
    let value = encoded(&frame);
    let path = &cbor_field(&value, "paths").as_array().unwrap()[1];
    assert!(
        !cbor_has_key(path, "answer"),
        "a partial path omits its answer"
    );
    assert_eq!(decode(&value).unwrap(), frame);

    let answer = brain_db_sdk::RecallAnswer::from_frames(vec![frame.clone()]);
    assert_eq!(answer.paths, frame.paths);
}

#[test]
fn a_frame_without_paths_omits_the_key_and_reads_as_empty() {
    let frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall")).unwrap();
    assert!(frame.paths.is_empty());
    assert!(!cbor_has_key(&encoded(&frame), "paths"));
}

#[test]
fn every_path_completion_direction_and_stop_round_trips() {
    let (seen, _) = chain_edges();
    let mut backward = seen.clone();
    backward.direction = PathDirectionWire::Backward;
    backward.memories = Capped::new(vec![PathMemoryWire {
        memory_id: u128::MAX,
        quote: None,
    }])
    .unwrap();
    for stop in [
        PathStopWire::Deadline,
        PathStopWire::Rows,
        PathStopWire::NoEdge,
    ] {
        let path = PathView::new(
            anchor(),
            Capped::new(vec![backward.clone()]).unwrap(),
            PathCompletionWire::Partial {
                reached: 1,
                of: 3,
                stop,
            },
            0.0,
            0,
        )
        .unwrap();
        let bytes = to_cbor_bytes(&path);
        assert_eq!(from_cbor_bytes::<PathView>(&bytes).unwrap(), path);
    }
    let kind_mismatch = PathView::new(
        PathAnchorWire {
            ambiguous: true,
            operand: 1,
            ..anchor()
        },
        Capped::new(vec![seen]).unwrap(),
        PathCompletionWire::Partial {
            reached: 1,
            of: 1,
            stop: PathStopWire::KindMismatch,
        },
        0.5,
        0,
    )
    .expect("a path reaching every relation may stop on a kind mismatch");
    assert_eq!(kind_mismatch.answer(), None);
    let value: Value = from_cbor_bytes(&to_cbor_bytes(&kind_mismatch)).unwrap();
    let completion = value
        .as_map()
        .unwrap()
        .iter()
        .find(|(key, _)| key.as_text() == Some("completion"))
        .map(|(_, value)| value.clone())
        .unwrap();
    let Value::Map(partial) = completion else {
        panic!("a partial completion is a tagged map");
    };
    assert_eq!(partial[0].0, Value::Text("partial".to_owned()));
    let stop = brain_db_sdk::wire::cbor::to_cbor_bytes(&PathStopWire::KindMismatch);
    assert_eq!(
        from_cbor_bytes::<Value>(&stop).unwrap(),
        Value::Text("kind_mismatch".to_owned())
    );
}

#[test]
fn a_path_whose_completion_disagrees_with_its_edges_is_refused() {
    let paths = chain_paths();
    let edges = paths[0].edges().to_vec();
    let claims_more = PathView::new(
        anchor(),
        Capped::new(edges.clone()).unwrap(),
        PathCompletionWire::Partial {
            reached: 1,
            of: 3,
            stop: PathStopWire::Deadline,
        },
        0.1,
        0,
    );
    assert_eq!(claims_more, Err(EvidenceBoundError::PathShape));
    let complete_without_edges = PathView::new(
        anchor(),
        Capped::default(),
        PathCompletionWire::Complete,
        0.1,
        0,
    );
    assert_eq!(complete_without_edges, Err(EvidenceBoundError::PathShape));
    let reached_all_without_mismatch = PathView::new(
        anchor(),
        Capped::new(edges[..1].to_vec()).unwrap(),
        PathCompletionWire::Partial {
            reached: 1,
            of: 1,
            stop: PathStopWire::NoEdge,
        },
        0.1,
        0,
    );
    assert_eq!(
        reached_all_without_mismatch,
        Err(EvidenceBoundError::PathShape)
    );
    let non_finite = PathView::new(
        anchor(),
        Capped::new(edges.clone()).unwrap(),
        PathCompletionWire::Complete,
        f32::NAN,
        0,
    );
    assert_eq!(non_finite, Err(EvidenceBoundError::PathShape));
    let truncated_past_edges = PathView::new(
        anchor(),
        Capped::new(edges).unwrap(),
        PathCompletionWire::Complete,
        0.1,
        3,
    );
    assert_eq!(truncated_past_edges, Err(EvidenceBoundError::PathShape));
    let partial_first = Paths::new(Capped::new(vec![paths[1].clone(), paths[0].clone()]).unwrap());
    assert_eq!(partial_first, Err(EvidenceBoundError::PathShape));
}

#[test]
fn a_path_answer_that_is_not_its_last_edges_far_end_is_refused_on_decode() {
    let mut without_answer = encoded(&frame_with_paths());
    if let Value::Map(path) = first_path_mut(&mut without_answer) {
        path.retain(|(key, _)| key.as_text() != Some("answer"));
    }
    assert!(
        decode(&without_answer).is_err(),
        "a complete path without its answer"
    );

    let mut wrong_answer = encoded(&frame_with_paths());
    *cbor_field_mut(first_path_mut(&mut wrong_answer), "answer") =
        from_cbor_bytes(&to_cbor_bytes(&ClaimValueWire::Literal {
            text: "warfarin".to_owned(),
        }))
        .unwrap();
    assert!(
        decode(&wrong_answer).is_err(),
        "an answer other than the far end"
    );

    let mut out_of_order = encoded(&frame_with_paths());
    cbor_field_mut(&mut out_of_order, "paths")
        .as_array_mut()
        .unwrap()
        .reverse();
    assert!(
        decode(&out_of_order).is_err(),
        "a partial path before a complete one"
    );
}

#[test]
fn path_lists_are_capped_per_frame_path_and_edge() {
    let paths = chain_paths();
    let mut over_paths = encoded(&frame_with_paths());
    let partial = cbor_field_mut(&mut over_paths, "paths").as_array().unwrap()[1].clone();
    let list = cbor_field_mut(&mut over_paths, "paths")
        .as_array_mut()
        .unwrap();
    while list.len() <= MAX_PATHS {
        list.push(partial.clone());
    }
    assert!(decode(&over_paths).is_err(), "more than {MAX_PATHS} paths");

    let edge = paths[0].edges()[0].clone();
    assert!(
        Capped::<PathEdgeWire, MAX_PATH_EDGES>::new(vec![edge.clone(); MAX_PATH_EDGES + 1])
            .is_err()
    );
    let mut over_memories = to_cbor_bytes(&edge);
    let mut value: Value = from_cbor_bytes(&over_memories).unwrap();
    let memories = cbor_field_mut(&mut value, "memories")
        .as_array_mut()
        .unwrap();
    let memory = memories[0].clone();
    while memories.len() <= MAX_EDGE_MEMORIES {
        memories.push(memory.clone());
    }
    over_memories = to_cbor_bytes(&value);
    assert!(from_cbor_bytes::<PathEdgeWire>(&over_memories).is_err());

    let mut unknown_key = encoded(&frame_with_paths());
    if let Value::Map(path) = first_path_mut(&mut unknown_key) {
        path.push((Value::Text("weight".to_owned()), Value::Integer(1.into())));
    }
    assert!(decode(&unknown_key).is_err(), "an undeclared path key");
}

#[test]
fn a_traced_recall_records_its_graph_walk() {
    let walk = RecallTraceWalk {
        depths: vec![RecallTraceWalkDepth {
            rows_allowed: 64,
            rows_read: 12,
            states_expanded: 3,
            pruned: 1,
            truncated: 0,
        }],
        refused: RecallTraceWalkRefusals {
            superseded: 1,
            denied: 2,
            modality: 3,
            unbound: 4,
            not_admitted: 5,
            out_of_window: 6,
        },
        cycles_skipped: 1,
        witness_rejects: 2,
        stop: Some(RecallTraceWalkStop {
            reason: PathStopWire::Deadline,
            depth: 2,
        }),
        reads: 9,
        elapsed_us: 1_250,
        slowest_read_us: 400,
        paths: vec![
            RecallTraceWalkPath {
                complete: true,
                reserved: 2,
            },
            RecallTraceWalkPath {
                complete: false,
                reserved: 0,
            },
        ],
    };
    let mut frame: RecallResponseFrame = from_cbor_bytes(&read_bin("resp_recall_trace")).unwrap();
    assert!(
        frame.trace.as_ref().unwrap().walk.is_none(),
        "a recall that planned no chain carries no walk"
    );
    assert!(!cbor_has_key(
        &from_cbor_bytes::<Value>(&to_cbor_bytes(frame.trace.as_ref().unwrap())).unwrap(),
        "walk"
    ));
    frame.trace.as_mut().unwrap().walk = Some(walk.clone());
    frame.degraded = Some(RecallDegradedWire::GraphWalk);
    let decoded = decode(&encoded(&frame)).unwrap();
    assert_eq!(decoded.trace.unwrap().walk, Some(walk));
    assert_eq!(decoded.degraded, Some(RecallDegradedWire::GraphWalk));
    assert_eq!(
        from_cbor_bytes::<Value>(&to_cbor_bytes(&RecallDegradedWire::GraphWalk)).unwrap(),
        Value::Integer(1.into())
    );
}

#[test]
fn a_premise_held_only_by_another_subject_is_unknown_with_other_holder() {
    assert_eq!(
        from_cbor_bytes::<PremiseUnknownWire>(&to_cbor_bytes(&Value::Integer(5.into()))).unwrap(),
        PremiseUnknownWire::OtherHolder
    );
    assert!(
        from_cbor_bytes::<PremiseUnknownWire>(&to_cbor_bytes(&Value::Integer(6.into()))).is_err()
    );
}

#[test]
fn a_path_edge_names_the_claim_or_the_projected_relation_it_crossed() {
    let text = |value: &str| Value::Text(value.to_owned());
    let role = |slot: &str| Value::Map(vec![(text("slot"), text(slot))]);
    let relation = Value::Map(vec![(
        text("assertion_relation"),
        Value::Map(vec![
            (text("relation_id"), Value::Bytes(vec![0x3c; 16])),
            (text("from_role"), role("participant")),
            (text("to_role"), role("object")),
            (
                text("time"),
                Value::Map(vec![(
                    text("unknown"),
                    Value::Map(vec![(text("axis"), text("occurred"))]),
                )]),
            ),
        ]),
    )]);
    let mut frame = encoded(&frame_with_paths());
    let first = &mut cbor_field_mut(first_path_mut(&mut frame), "edges")
        .as_array_mut()
        .unwrap()[0];
    *cbor_field_mut(first, "evidence") = relation;
    let decoded = decode(&frame).unwrap();
    let edge = &decoded.paths[0].edges()[0];
    let PathEdgeEvidenceWire::AssertionRelation(projected) = &edge.evidence else {
        panic!("a projected relation edge: {:?}", edge.evidence);
    };
    assert_eq!(projected.relation_id, [0x3c; 16]);
    assert_eq!(projected.from_role.slot, GenericRelationSlot::Participant);
    assert_eq!(projected.to_role.slot, GenericRelationSlot::Object);
    assert_eq!(
        projected.time,
        ProjectedAssertionTime::Unknown {
            axis: AssertionTimeAxis::Occurred
        }
    );
    let claim = &decoded.paths[0].edges()[1];
    assert_eq!(
        claim.evidence,
        PathEdgeEvidenceWire::Claim {
            statement_id: [0x5a; 16]
        }
    );
    assert_eq!(encoded(&decoded), frame);
}
