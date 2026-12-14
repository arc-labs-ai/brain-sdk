//! Wire-protocol layer: the 31-byte BRNF frame codec (L1), the CBOR
//! payload codec + trailing raw-vector section (L2), the opcode table,
//! and the typed request/response structs the payloads decode to.

pub mod cbor;
mod event_operator;
pub mod frame;
mod multihop_trace;
pub mod opcode;
pub mod types;

pub use frame::{Frame, FrameError};
pub use opcode::Opcode;
pub use types::{
    AssertionId, AssertionInspectView, CivilDateTime, DerivationReceiptView, Modality, Polarity,
    PromotedEventTime, SchemaGenerationId, SchemaRederivationState, SchemaRederivationStatus,
    SourceAttachment, SourceContext, SourceDocument, SourceTime, TimePrecision,
};

/// Operation envelope and receipt types.
pub mod envelope;
