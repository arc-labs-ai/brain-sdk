#[derive(Serialize, Deserialize)]
#[serde(from = "OnlyRead")]
pub struct PublicOnlyFrom {
    pub a: u32,
}
struct OnlyRead {
    b: u64,
}
