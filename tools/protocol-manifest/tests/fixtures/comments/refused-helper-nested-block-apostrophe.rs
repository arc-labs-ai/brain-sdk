/* it's /* don't */ ok' */
#[serde(from = "Inner")]
// it's
struct WireFields {
    recorded: u32,
}
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
