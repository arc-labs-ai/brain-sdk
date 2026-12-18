#[derive(Clone, serde::Serialize, serde::Deserialize)]
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
struct WireFields { recorded: u32, unknown: u64 }
