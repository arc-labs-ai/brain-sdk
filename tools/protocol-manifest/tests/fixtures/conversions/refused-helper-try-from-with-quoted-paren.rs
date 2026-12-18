#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    pub incoming: u32,
}

#[serde(deny_unknown_fields,
    try_from = "Inner",
    rename = "wire)"
)]

struct WireFields {
    recorded: u32,
}
