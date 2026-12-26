const B: &[u8] = b"/*"; const R: &[u8] = br#"*/ "#;
#[serde(from = "Inner")]
struct WireFields {
    recorded: u32,
}
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
