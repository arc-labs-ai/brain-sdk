#[serde(rename = "x)]
struct Private {
    a: u8,
}
pub struct Good {
    pub x: u8,
}
pub enum Opcode {
    A = 0x01,
}
