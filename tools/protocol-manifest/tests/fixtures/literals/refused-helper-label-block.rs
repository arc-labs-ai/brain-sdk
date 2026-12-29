fn g() { 'outer: loop { break 'outer; } } /* " */
#[serde(from = "Inner")]
// "
struct WireFields {
    recorded: u32,
}
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
