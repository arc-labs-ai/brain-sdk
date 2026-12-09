#[derive(serde::Deserialize)]
#[serde(from = "Raw")]
pub struct Pub {
    pub shown: u32,
}
struct Raw {
    wire: String,
}
