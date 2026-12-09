#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    pub incoming: u32,
}

#[serde(rename = "wire, from = Inner")]
struct WireFields {
    recorded: u32,
}
