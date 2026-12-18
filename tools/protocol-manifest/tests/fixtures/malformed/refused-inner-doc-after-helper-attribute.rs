/** doc " */
#[serde(from = "Inner")]
/*! inner " */
struct WireFields {
    recorded: u32,
}
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
