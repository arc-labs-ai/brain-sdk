const Q: u8 = b'"'; const S: u8 = b'/';
#[serde(from = "Inner")]
// "
struct WireFields {
    recorded: u32,
}
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
