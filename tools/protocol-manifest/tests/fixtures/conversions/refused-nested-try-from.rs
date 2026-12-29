#[derive(Clone, serde::Serialize, serde::Deserialize)]
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
#[serde(try_from = "Inner")]
struct WireFields {
    recorded: u32,
}
