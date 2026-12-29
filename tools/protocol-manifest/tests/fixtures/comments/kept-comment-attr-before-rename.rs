/* #[serde(from = "X")] */
// #[serde(from = "Y")]
#[serde(rename = "wire")]
pub struct Ordinary {
    pub incoming: u32,
}
