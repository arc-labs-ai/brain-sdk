/* example: " */
#[serde(rename = "wire")]
// #[serde(from = "X")]
pub struct Ordinary {
    pub incoming: u32,
}
