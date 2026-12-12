# /* gap */ [serde(rename = "container")]
pub struct Ordinary {
  # /* gap */ [serde(rename = "wire")]
  pub incoming: u32,
}
# /* gap */ [serde(rename_all = "snake_case")]
pub enum Example { Variant, }
