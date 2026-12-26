//! SESSION_LIST, SPACE_LIST, ENTITY_TYPE_LIST and EXTRACTOR_LIST page with a
//! `limit` and an opaque `cursor`, and answer with a `next_cursor` that is
//! empty when the listing is exhausted. The hex pins are the bytes the Python
//! and TypeScript SDKs encode for the same values, so the three mirrors put
//! identical bytes on the wire.

use brain_db_sdk::wire::cbor::{from_cbor_bytes, to_cbor_bytes};
use brain_db_sdk::wire::types::{
    permissions, ActAs, EntityTypeListItem, EntityTypeListRequest, EntityTypeListResponseFrame,
    ExtractorListItem, ExtractorListRequest, ExtractorListResponseFrame, SessionListRequest,
    SessionListResponse, SessionView, SpaceListRequest, SpaceListResponse, SpaceView,
    ENTITY_TYPE_LIST_MAX_LIMIT, EXTRACTOR_LIST_MAX_LIMIT, SESSION_LIST_MAX_LIMIT,
    SPACE_LIST_MAX_LIMIT, SPACE_LIST_MAX_SPACES,
};
use serde::de::DeserializeOwned;
use serde::Serialize;
use std::fmt::Debug;

const SESSION_LIST_REQUEST: &str = "a2656c696d6974183266637572736f72820102";
const SPACE_LIST_REQUEST: &str = "a2656c696d69741903e866637572736f728118ff";
const SPACE_LIST_BY_SPACES_REQUEST: &str =
    "a3656c696d69740266637572736f72806673706163657382627331627332";
const ENTITY_TYPE_LIST_REQUEST: &str = "a2656c696d69740766637572736f7283186f18721867";
const EXTRACTOR_LIST_REQUEST: &str = "a2656c696d69740166637572736f7280";
const SESSION_LIST_RESPONSE: &str = "a36873706163655f696450222222222222222222222222222222226873657373696f6e7381a56a73657373696f6e5f69640775637265617465645f61745f756e69785f6e616e6f7301766c6173745f6163746976655f756e69785f6e616e6f7302657469746c6561746c6d656d6f72795f636f756e74036b6e6578745f637572736f72820102";
const SPACE_LIST_RESPONSE: &str = "a36673706163657381a5657370616365617375637265617465645f61745f756e69785f6e616e6f7301766c6173745f6163746976655f756e69785f6e616e6f73026c6d656d6f72795f636f756e74036d73657373696f6e5f636f756e74046b6e6578745f637572736f72807463726f73735f73686172645f636f6d706c657465f5";
const ENTITY_TYPE_LIST_RESPONSE: &str = "a2656974656d7381a46e656e746974795f747970655f6964016a747970655f716e616d656a6f72673a506572736f6e686465636c61726564f575637265617465645f61745f756e69785f6e616e6f73056b6e6578745f637572736f7281186f";
const EXTRACTOR_LIST_RESPONSE: &str = "a2656974656d7381a66c657874726163746f725f696407696e616d657370616365636f7267646e616d656b6f72672e64656661756c74646b696e64026e736368656d615f76657273696f6e0175637265617465645f61745f756e69785f6e616e6f73056b6e6578745f637572736f7280";

fn hex(bytes: &[u8]) -> String {
    use std::fmt::Write;
    bytes.iter().fold(String::new(), |mut out, b| {
        write!(out, "{b:02x}").expect("writing to a String cannot fail");
        out
    })
}

fn unhex(text: &str) -> Vec<u8> {
    (0..text.len())
        .step_by(2)
        .map(|i| u8::from_str_radix(&text[i..i + 2], 16).unwrap())
        .collect()
}

/// `value` encodes to exactly `pin`, and `pin` decodes back to `value`.
fn pinned<T: Serialize + DeserializeOwned + PartialEq + Debug>(value: &T, pin: &str) {
    assert_eq!(hex(&to_cbor_bytes(value)), pin);
    let back: T = from_cbor_bytes(&unhex(pin)).unwrap();
    assert_eq!(&back, value);
}

fn page(limit: u32, cursor: &[u8]) -> (u32, Vec<u8>) {
    (limit, cursor.to_vec())
}

#[test]
fn requests_carry_limit_then_cursor() {
    let mut session = SessionListRequest::new(50);
    session.cursor = vec![1, 2];
    pinned(&session, SESSION_LIST_REQUEST);

    let mut space = SpaceListRequest::new(SPACE_LIST_MAX_LIMIT);
    space.cursor = vec![0xff];
    pinned(&space, SPACE_LIST_REQUEST);

    let mut entity_types = EntityTypeListRequest::new(7);
    entity_types.cursor = b"org".to_vec();
    pinned(&entity_types, ENTITY_TYPE_LIST_REQUEST);

    pinned(&ExtractorListRequest::new(1), EXTRACTOR_LIST_REQUEST);
}

#[test]
fn a_space_list_names_its_spaces_after_the_cursor_and_omits_an_empty_filter() {
    let mut named = SpaceListRequest::new(2);
    named.spaces = vec!["s1".into(), "s2".into()];
    pinned(&named, SPACE_LIST_BY_SPACES_REQUEST);

    named.act_as = Some(ActAs {
        namespace: "tenant".into(),
        space: "main".into(),
        subject: String::new(),
        grant: permissions::RECALL,
    });
    let value: ciborium::value::Value = from_cbor_bytes(&to_cbor_bytes(&named)).unwrap();
    let keys: Vec<_> = value
        .as_map()
        .unwrap()
        .iter()
        .filter_map(|(key, _)| key.as_text())
        .collect();
    assert_eq!(keys, ["limit", "cursor", "spaces", "act_as"]);

    let all = SpaceListRequest::new(2);
    assert_eq!(all.spaces, Vec::<String>::new());
    let back: SpaceListRequest =
        from_cbor_bytes(&unhex("a2656c696d69740266637572736f7280")).unwrap();
    assert_eq!(back, all);
    assert_eq!(SPACE_LIST_MAX_SPACES, 200);
}

#[test]
fn a_new_request_is_the_first_page_under_the_connection_identity() {
    let first = [
        {
            let r = SessionListRequest::new(SESSION_LIST_MAX_LIMIT);
            assert!(r.act_as.is_none());
            page(r.limit, &r.cursor)
        },
        {
            let r = SpaceListRequest::new(SPACE_LIST_MAX_LIMIT);
            assert!(r.act_as.is_none());
            page(r.limit, &r.cursor)
        },
        {
            let r = EntityTypeListRequest::new(ENTITY_TYPE_LIST_MAX_LIMIT);
            assert!(r.act_as.is_none());
            page(r.limit, &r.cursor)
        },
        {
            let r = ExtractorListRequest::new(EXTRACTOR_LIST_MAX_LIMIT);
            assert!(r.act_as.is_none());
            page(r.limit, &r.cursor)
        },
    ];
    assert!(first
        .iter()
        .all(|(limit, cursor)| *limit == 1000 && cursor.is_empty()));
}

#[test]
fn a_request_carries_act_as_after_the_cursor() {
    let mut request = ExtractorListRequest::new(3);
    request.cursor = b"org:a".to_vec();
    request.act_as = Some(ActAs {
        namespace: "tenant".into(),
        space: "main".into(),
        subject: String::new(),
        grant: permissions::RECALL,
    });
    let back: ExtractorListRequest = from_cbor_bytes(&to_cbor_bytes(&request)).unwrap();
    assert_eq!(back, request);
    let value: ciborium::value::Value = from_cbor_bytes(&to_cbor_bytes(&request)).unwrap();
    let keys: Vec<_> = value
        .as_map()
        .unwrap()
        .iter()
        .filter_map(|(key, _)| key.as_text())
        .collect();
    assert_eq!(keys, ["limit", "cursor", "act_as"]);
}

#[test]
fn a_request_without_a_cursor_is_refused() {
    let no_cursor = unhex("a1656c696d69741832");
    assert!(from_cbor_bytes::<SessionListRequest>(&no_cursor).is_err());
    assert!(from_cbor_bytes::<SpaceListRequest>(&no_cursor).is_err());
    assert!(from_cbor_bytes::<EntityTypeListRequest>(&no_cursor).is_err());
    assert!(from_cbor_bytes::<ExtractorListRequest>(&no_cursor).is_err());
}

#[test]
fn responses_carry_next_cursor_empty_or_not() {
    pinned(
        &SessionListResponse {
            space_id: [0x22; 16],
            sessions: vec![SessionView {
                session_id: 7,
                created_at_unix_nanos: 1,
                last_active_unix_nanos: 2,
                title: Some("t".into()),
                memory_count: 3,
            }],
            next_cursor: vec![1, 2],
        },
        SESSION_LIST_RESPONSE,
    );
    pinned(
        &SpaceListResponse {
            spaces: vec![SpaceView {
                space: "s".into(),
                created_at_unix_nanos: 1,
                last_active_unix_nanos: 2,
                memory_count: 3,
                session_count: 4,
            }],
            next_cursor: Vec::new(),
            cross_shard_complete: true,
        },
        SPACE_LIST_RESPONSE,
    );
    pinned(
        &EntityTypeListResponseFrame {
            items: vec![EntityTypeListItem {
                entity_type_id: 1,
                type_qname: "org:Person".into(),
                declared: true,
                created_at_unix_nanos: 5,
            }],
            next_cursor: b"o".to_vec(),
        },
        ENTITY_TYPE_LIST_RESPONSE,
    );
    pinned(
        &ExtractorListResponseFrame {
            items: vec![ExtractorListItem {
                extractor_id: 7,
                namespace: "org".into(),
                name: "org.default".into(),
                kind: 2,
                schema_version: 1,
                created_at_unix_nanos: 5,
            }],
            next_cursor: Vec::new(),
        },
        EXTRACTOR_LIST_RESPONSE,
    );
}

#[test]
fn a_response_without_next_cursor_is_refused() {
    // {"items": [], "total": 0, "is_final": true}: the frame before paging.
    let unpaged = unhex("a3656974656d738065746f74616c006869735f66696e616cf5");
    assert!(from_cbor_bytes::<ExtractorListResponseFrame>(&unpaged).is_err());
    // {"items": []}
    let bare = unhex("a1656974656d7380");
    assert!(from_cbor_bytes::<EntityTypeListResponseFrame>(&bare).is_err());
}
