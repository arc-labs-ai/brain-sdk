/* outer
 /* #[serde(from = "X")] " */
 #[serde(try_from = "Y")]
*/
#[serde(rename = "wire")]
pub struct Ordinary {
    pub incoming: u32,
}
