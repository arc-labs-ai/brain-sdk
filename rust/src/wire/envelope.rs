//! Native operation metadata and exact accounting facts.
#![allow(missing_docs)]

use std::{collections::BTreeMap, num::NonZeroU32};

use serde::{ser::SerializeMap, Deserialize, Deserializer, Serialize, Serializer};

use super::{
    cbor::{from_cbor_prefix, CborError},
    opcode::Opcode,
    types::ClientRequestId,
};

#[derive(Clone, Copy, Debug, Eq, Hash, Ord, PartialEq, PartialOrd)]
pub struct ServerRequestId(pub u128);

#[derive(Serialize)]
struct IdBytes(#[serde(with = "serde_bytes")] [u8; 16]);

impl<'de> Deserialize<'de> for IdBytes {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct ByteId;

        impl serde::de::Visitor<'_> for ByteId {
            type Value = IdBytes;

            fn expecting(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                fmt.write_str("a 16-byte string")
            }

            fn visit_bytes<E: serde::de::Error>(self, bytes: &[u8]) -> Result<Self::Value, E> {
                <[u8; 16]>::try_from(bytes)
                    .map(IdBytes)
                    .map_err(|_| E::invalid_length(bytes.len(), &self))
            }
        }

        deserializer.deserialize_bytes(ByteId)
    }
}

impl From<IdBytes> for ServerRequestId {
    fn from(id: IdBytes) -> Self {
        Self(u128::from_be_bytes(id.0))
    }
}

impl From<ServerRequestId> for IdBytes {
    fn from(id: ServerRequestId) -> Self {
        Self(id.0.to_be_bytes())
    }
}

impl Serialize for ServerRequestId {
    fn serialize<S: serde::Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        if serializer.is_human_readable() {
            serializer.collect_str(self)
        } else {
            IdBytes::from(*self).serialize(serializer)
        }
    }
}

impl<'de> Deserialize<'de> for ServerRequestId {
    fn deserialize<D: serde::Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct RequestIdVisitor {
            human_readable: bool,
        }

        impl serde::de::Visitor<'_> for RequestIdVisitor {
            type Value = ServerRequestId;

            fn expecting(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
                if self.human_readable {
                    fmt.write_str("a string")
                } else {
                    fmt.write_str("a 16-byte string")
                }
            }

            fn visit_str<E: serde::de::Error>(self, id: &str) -> Result<Self::Value, E> {
                if id.len() != 32
                    || !id
                        .bytes()
                        .all(|b| b.is_ascii_digit() || (b'a'..=b'f').contains(&b))
                {
                    return Err(E::custom("expected a 32-character lowercase request id"));
                }
                u128::from_str_radix(id, 16)
                    .map(ServerRequestId)
                    .map_err(E::custom)
            }

            fn visit_bytes<E: serde::de::Error>(self, bytes: &[u8]) -> Result<Self::Value, E> {
                <[u8; 16]>::try_from(bytes)
                    .map(IdBytes)
                    .map(ServerRequestId::from)
                    .map_err(|_| E::invalid_length(bytes.len(), &"a 16-byte string"))
            }
        }

        let human_readable = deserializer.is_human_readable();
        let visitor = RequestIdVisitor { human_readable };
        if human_readable {
            deserializer.deserialize_any(visitor)
        } else {
            deserializer.deserialize_bytes(visitor)
        }
    }
}

impl std::fmt::Display for ServerRequestId {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{:032x}", self.0)
    }
}

pub mod optional_id {
    use super::IdBytes;
    use serde::{Deserialize, Deserializer, Serialize, Serializer};

    pub fn serialize<S: Serializer>(
        id: &Option<[u8; 16]>,
        serializer: S,
    ) -> Result<S::Ok, S::Error> {
        id.as_ref().copied().map(IdBytes).serialize(serializer)
    }
    pub fn deserialize<'de, D: Deserializer<'de>>(
        deserializer: D,
    ) -> Result<Option<[u8; 16]>, D::Error> {
        IdBytes::deserialize(deserializer).map(|id| Some(id.0))
    }
}

fn serialize_trace_id<S: Serializer>(
    id: &Option<[u8; 16]>,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    if serializer.is_human_readable() {
        match id {
            Some(id) => ServerRequestId(u128::from_be_bytes(*id)).serialize(serializer),
            None => serializer.serialize_none(),
        }
    } else {
        optional_id::serialize(id, serializer)
    }
}

fn deserialize_trace_id<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<[u8; 16]>, D::Error> {
    if deserializer.is_human_readable() {
        ServerRequestId::deserialize(deserializer).map(|id| Some(id.0.to_be_bytes()))
    } else {
        optional_id::deserialize(deserializer)
    }
}

fn serialize_optional_uuid<S: Serializer>(
    id: &Option<[u8; 16]>,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    if serializer.is_human_readable() {
        match id {
            Some(id) => serializer.collect_str(&uuid::Uuid::from_bytes(*id).hyphenated()),
            None => serializer.serialize_none(),
        }
    } else {
        optional_id::serialize(id, serializer)
    }
}

fn deserialize_optional_uuid<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<[u8; 16]>, D::Error> {
    struct UuidVisitor;

    impl serde::de::Visitor<'_> for UuidVisitor {
        type Value = [u8; 16];

        fn expecting(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            fmt.write_str("a lowercase hyphenated UUID or a 16-byte string")
        }

        fn visit_str<E: serde::de::Error>(self, value: &str) -> Result<Self::Value, E> {
            let id = uuid::Uuid::parse_str(value).map_err(E::custom)?;
            if id.hyphenated().to_string() != value {
                return Err(E::custom("expected a lowercase hyphenated UUID"));
            }
            Ok(*id.as_bytes())
        }

        fn visit_bytes<E: serde::de::Error>(self, bytes: &[u8]) -> Result<Self::Value, E> {
            bytes
                .try_into()
                .map_err(|_| E::invalid_length(bytes.len(), &"a 16-byte string"))
        }
    }

    let id = if deserializer.is_human_readable() {
        deserializer.deserialize_any(UuidVisitor)?
    } else {
        deserializer.deserialize_bytes(UuidVisitor)?
    };
    Ok(Some(id))
}

const NAMES: [&str; 12] = [
    "queue", "admit", "route", "embed", "plan", "retrieve", "rank", "wal", "apply", "index",
    "execute", "respond",
];

fn serialize_stages<S: Serializer>(
    stages: &BTreeMap<u8, u64>,
    serializer: S,
) -> Result<S::Ok, S::Error> {
    if !serializer.is_human_readable() {
        return stages.serialize(serializer);
    }
    let mut map = serializer.serialize_map(Some(stages.len()))?;
    for (code, micros) in stages {
        let name = NAMES
            .get(usize::from(*code))
            .ok_or_else(|| serde::ser::Error::custom("unknown receipt stage"))?;
        map.serialize_entry(name, micros)?;
    }
    map.end()
}

fn deserialize_stages<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<BTreeMap<u8, u64>, D::Error> {
    struct StageKey(u8);
    struct StageKeyVisitor;

    impl serde::de::Visitor<'_> for StageKeyVisitor {
        type Value = StageKey;

        fn expecting(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            fmt.write_str("a receipt stage name or an unsigned 8-bit stage code")
        }

        fn visit_str<E: serde::de::Error>(self, name: &str) -> Result<Self::Value, E> {
            NAMES
                .iter()
                .zip(0u8..)
                .find(|(stage, _)| **stage == name)
                .map(|(_, code)| StageKey(code))
                .ok_or_else(|| E::custom("unknown receipt stage"))
        }

        fn visit_u64<E: serde::de::Error>(self, code: u64) -> Result<Self::Value, E> {
            u8::try_from(code)
                .map(StageKey)
                .map_err(|_| E::invalid_value(serde::de::Unexpected::Unsigned(code), &self))
        }
    }

    impl<'de> Deserialize<'de> for StageKey {
        fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
            if deserializer.is_human_readable() {
                deserializer.deserialize_any(StageKeyVisitor)
            } else {
                deserializer.deserialize_u8(StageKeyVisitor)
            }
        }
    }

    struct StagesVisitor;

    impl<'de> serde::de::Visitor<'de> for StagesVisitor {
        type Value = BTreeMap<u8, u64>;

        fn expecting(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            fmt.write_str("a map of receipt stages to microseconds")
        }

        fn visit_map<A: serde::de::MapAccess<'de>>(
            self,
            mut map: A,
        ) -> Result<Self::Value, A::Error> {
            let mut stages = BTreeMap::new();
            while let Some((StageKey(code), micros)) = map.next_entry()? {
                stages.insert(code, micros);
            }
            Ok(stages)
        }
    }

    deserializer.deserialize_map(StagesVisitor)
}

#[derive(Clone, Debug, Default, Eq, PartialEq, Serialize, Deserialize)]
pub struct CallOptions {
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub trace_context: Option<TraceContext>,
    #[serde(default, skip_serializing_if = "Option::is_none", with = "optional_id")]
    pub idempotency_key: Option<[u8; 16]>,
    /// Caller-supplied correlation ID for memory writes.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub client_request_id: Option<ClientRequestId>,
    /// Request deadline duration in milliseconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub timeout_ms: Option<NonZeroU32>,
}

pub type RequestEnvelope = CallOptions;

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct TraceContext {
    #[serde(
        serialize_with = "serialize_traceparent_text",
        deserialize_with = "deserialize_traceparent_text"
    )]
    pub traceparent: [u8; 55],
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "deserialize_tracestate"
    )]
    pub tracestate: Option<String>,
}

fn serialize_traceparent_text<S: Serializer>(
    bytes: &[u8; 55],
    serializer: S,
) -> Result<S::Ok, S::Error> {
    let text = std::str::from_utf8(bytes).map_err(serde::ser::Error::custom)?;
    serializer.serialize_str(text)
}

fn deserialize_traceparent_text<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<[u8; 55], D::Error> {
    let text = String::deserialize(deserializer)?;
    if !text.is_ascii() {
        return Err(serde::de::Error::custom("traceparent must be ASCII"));
    }
    text.as_bytes().try_into().map_err(serde::de::Error::custom)
}

fn deserialize_tracestate<'de, D: Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<String>, D::Error> {
    let state = String::deserialize(deserializer)?;
    if state.len() > 512 {
        return Err(serde::de::Error::custom("tracestate exceeds 512 bytes"));
    }
    Ok(Some(state))
}

impl CallOptions {
    /// Allocate reusable metadata for the attempts of one logical call.
    #[must_use]
    pub fn for_retry() -> Self {
        Self {
            idempotency_key: Some(*uuid::Uuid::new_v4().as_bytes()),
            trace_context: crate::otel::current_context(),
            client_request_id: None,
            timeout_ms: None,
        }
    }

    pub fn encode(&self, opcode: Opcode, body: Vec<u8>) -> Result<Vec<u8>, CborError> {
        let trace_context = self
            .trace_context
            .clone()
            .or_else(crate::otel::current_context);
        if trace_context.as_ref().is_some_and(|context| {
            !context.traceparent.is_ascii()
                || context
                    .tracestate
                    .as_ref()
                    .is_some_and(|state| state.len() > 512)
        }) {
            return Err(CborError::Decode("invalid trace context".into()));
        }
        let envelope = Self {
            trace_context,
            client_request_id: self.client_request_id.clone(),
            timeout_ms: self.timeout_ms,
            idempotency_key: self
                .idempotency_key
                .or_else(|| is_mutating(opcode, &body).then(|| *uuid::Uuid::new_v4().as_bytes())),
        };
        let mut payload = super::cbor::to_cbor_bytes(&envelope);
        payload.extend(body);
        Ok(payload)
    }
}

/// Check replay eligibility using the metadata that was sent on the wire.
#[must_use]
pub fn can_retry_overload(opcode: Opcode, payload: &[u8]) -> bool {
    from_cbor_prefix::<CallOptions>(payload).is_ok_and(|(options, consumed)| {
        options.idempotency_key.is_some() || !is_mutating(opcode, &payload[consumed..])
    })
}

fn is_mutating(opcode: Opcode, body: &[u8]) -> bool {
    if opcode == Opcode::EntityResolveReq {
        return super::cbor::from_cbor_bytes::<super::types::EntityResolveRequest>(body)
            .is_ok_and(|request| request.allow_create);
    }
    matches!(
        opcode,
        Opcode::EncodeReq
            | Opcode::EncodeVectorDirectReq
            | Opcode::ForgetReq
            | Opcode::LinkReq
            | Opcode::UnlinkReq
            | Opcode::MemoryFeedbackReq
            | Opcode::MaterializeProceduralReq
            | Opcode::EntityCreateReq
            | Opcode::EntityUpdateReq
            | Opcode::EntityRenameReq
            | Opcode::EntityMergeReq
            | Opcode::EntityUnmergeReq
            | Opcode::EntityTombstoneReq
            | Opcode::RelationCreateReq
            | Opcode::RelationSupersedeReq
            | Opcode::RelationTombstoneReq
            | Opcode::StatementCreateReq
            | Opcode::StatementSupersedeReq
            | Opcode::StatementTombstoneReq
            | Opcode::StatementRetractReq
            | Opcode::StatementResolveConflictReq
            | Opcode::StatementVoidReq
            | Opcode::StatementRetierReq
            | Opcode::SchemaUploadReq
            | Opcode::SchemaReplaceReq
            | Opcode::SchemaDropReq
            | Opcode::AdminApproveMergeReq
            | Opcode::AdminRejectMergeReq
            | Opcode::TxnBegin
            | Opcode::TxnCommit
            | Opcode::TxnAbort
            | Opcode::SpaceCreateReq
            | Opcode::SpaceDeleteReq
            | Opcode::SessionCreateReq
            | Opcode::SessionDeleteReq
            | Opcode::LlmCredentialPutReq
            | Opcode::LlmCredentialDeleteReq
            | Opcode::EmbedCredentialPutReq
            | Opcode::EmbedCredentialDeleteReq
    )
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ResponseEnvelope {
    pub server_request_id: ServerRequestId,
    pub receipt: Receipt,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        serialize_with = "serialize_trace_id",
        deserialize_with = "deserialize_trace_id"
    )]
    pub trace_id: Option<[u8; 16]>,
}

impl ResponseEnvelope {
    pub fn decode_prefix(payload: &[u8]) -> Result<(Self, &[u8]), CborError> {
        let (envelope, consumed) = from_cbor_prefix(payload)?;
        Ok((envelope, &payload[consumed..]))
    }

    pub fn answer<T>(self, value: T) -> Answered<T> {
        Answered {
            value,
            server_request_id: self.server_request_id,
            receipt: self.receipt,
            trace_id: self.trace_id,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq)]
pub struct Answered<T> {
    pub value: T,
    pub server_request_id: ServerRequestId,
    pub receipt: Receipt,
    pub trace_id: Option<[u8; 16]>,
}

impl<T> Answered<T> {
    pub fn map<U>(self, map: impl FnOnce(T) -> U) -> Answered<U> {
        Answered {
            value: map(self.value),
            server_request_id: self.server_request_id,
            receipt: self.receipt,
            trace_id: self.trace_id,
        }
    }
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct Receipt {
    pub op: u16,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        serialize_with = "serialize_optional_uuid",
        deserialize_with = "deserialize_optional_uuid"
    )]
    pub namespace: Option<[u8; 16]>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        serialize_with = "serialize_optional_uuid",
        deserialize_with = "deserialize_optional_uuid"
    )]
    pub space: Option<[u8; 16]>,
    pub server_request_id: ServerRequestId,
    pub replayed: bool,
    #[serde(
        serialize_with = "serialize_stages",
        deserialize_with = "deserialize_stages"
    )]
    pub stages_us: BTreeMap<u8, u64>,
    pub total_us: u64,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub memories_read: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub memories_written: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub rows_scanned: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub bytes_read: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub bytes_written: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub provider_calls: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub embed_tokens: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub cache_hits: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub cache_misses: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Vec::is_empty",
        deserialize_with = "provider_usages"
    )]
    pub provider_usage: Vec<ProviderUsage>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub schema_version: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub schema_decl: Option<SchemaDecl>,
    pub outcome: ReceiptOutcome,
}

fn present<'de, D: Deserializer<'de>, T: Deserialize<'de>>(
    deserializer: D,
) -> Result<Option<T>, D::Error> {
    T::deserialize(deserializer).map(Some)
}

fn provider_usages<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Vec<ProviderUsage>, D::Error> {
    struct UsageVisitor;

    impl<'de> serde::de::Visitor<'de> for UsageVisitor {
        type Value = Vec<ProviderUsage>;

        fn expecting(&self, fmt: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            fmt.write_str("one to four provider usage entries")
        }

        fn visit_seq<A: serde::de::SeqAccess<'de>>(
            self,
            mut sequence: A,
        ) -> Result<Self::Value, A::Error> {
            let mut usage = Vec::new();
            while usage.len() < 4 {
                let Some(entry) = sequence.next_element()? else {
                    return if usage.is_empty() {
                        Err(serde::de::Error::invalid_length(0, &self))
                    } else {
                        Ok(usage)
                    };
                };
                usage.push(entry);
            }
            if sequence.next_element::<serde::de::IgnoredAny>()?.is_some() {
                return Err(serde::de::Error::invalid_length(usage.len(), &self));
            }
            Ok(usage)
        }
    }

    deserializer.deserialize_seq(UsageVisitor)
}

#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct ProviderUsage {
    pub model: String,
    pub calls: u64,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub prompt_tokens: Option<u64>,
    #[serde(
        default,
        skip_serializing_if = "Option::is_none",
        deserialize_with = "present"
    )]
    pub completion_tokens: Option<u64>,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub struct SchemaDecl {
    pub kind: u8,
    pub id: u64,
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(tag = "kind", rename_all = "snake_case")]
pub enum ReceiptOutcome {
    Ok,
    Refused { code: u16 },
    Failed { code: u16 },
}
