#[serde(deny_unknown_fields, from = "WireFields", rename = "wire)")]
pub struct PublicType {
    pub incoming: u32,
}
struct WireFields {
    recorded: u32,
}
