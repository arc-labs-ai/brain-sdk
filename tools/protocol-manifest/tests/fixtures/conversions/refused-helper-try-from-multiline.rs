#[derive(Clone, serde::Serialize, serde::Deserialize)]
#[serde(try_from = "WireFields", into = "WireFields")]
pub struct PublicType {
    private_state: usize,
}
#[derive(serde::Serialize, serde::Deserialize)]
#[serde(try_from = "Inner",
)]
struct WireFields {
    recorded: u32,
}
#[derive(serde::Deserialize)]
struct Inner {
    incoming: String,
}
impl TryFrom<Inner> for WireFields {
    type Error = std::convert::Infallible;
    fn try_from(_: Inner) -> Result<Self, Self::Error> {
        Ok(Self { recorded: 0 })
    }
}
impl From<PublicType> for WireFields {
    fn from(_: PublicType) -> Self {
        Self { recorded: 0 }
    }
}
impl TryFrom<WireFields> for PublicType {
    type Error = std::convert::Infallible;
    fn try_from(value: WireFields) -> Result<Self, Self::Error> {
        Ok(Self { private_state: value.recorded as usize })
    }
}
