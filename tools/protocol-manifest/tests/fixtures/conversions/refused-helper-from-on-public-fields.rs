#[derive(Serialize, Deserialize)]
#[serde(try_from = "PublicFields", into = "PublicFields")]
pub struct PublicType {
    pub a: u32,
}
#[derive(Serialize, Deserialize)]
#[serde(from = "Inner")]
struct PublicFields {
    recorded: u32,
}
