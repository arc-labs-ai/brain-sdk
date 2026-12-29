/* example: " */
#[serde(from = "Inner")]
// note
struct WireFields {
    recorded: u32,
}
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {}
