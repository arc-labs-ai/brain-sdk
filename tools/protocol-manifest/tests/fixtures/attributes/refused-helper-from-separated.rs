#[serde(try_from = "Fields", into = "Fields")]
pub struct Ordinary {}
# /* gap */ [serde(from = "Incoming")]
struct Fields {}
