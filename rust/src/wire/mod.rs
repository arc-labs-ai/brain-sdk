//! Wire-protocol layer: the 31-byte BRNF frame codec (L1), the CBOR
//! payload codec + trailing raw-vector section (L2), the opcode table,
//! and the typed request/response structs the payloads decode to.

pub mod cbor;
mod checked_answer;
mod event_operator;
pub mod frame;
mod hit_evidence;
mod multihop_trace;
pub mod opcode;
mod opt_byte_array16;
mod recall_paths;
mod time_window;
pub mod types;

pub use crate::assertion_values::*;
pub use frame::{Frame, FrameError};
pub use opcode::Opcode;
pub use types::{
    EncodeRequest, EncodeResponse, EncodeStageRecord, EncodeVectorDirectRequest, ExchangeMember,
    InspectOccurrence, InspectRelationshipDocument, MemoryInspectResponse, MemoryListItem,
    MemoryResult, SchemaGenerationId, SchemaRederivationState, SchemaRederivationStatus,
};

/// Operation envelope and receipt types.
pub mod envelope;
