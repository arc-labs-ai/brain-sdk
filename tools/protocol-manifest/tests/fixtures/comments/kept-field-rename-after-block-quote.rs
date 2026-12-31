/* example: " */
pub struct Ordinary {
    #[serde(rename = "wire")]
    // #[serde(skip)]
    pub incoming: u32,
}
