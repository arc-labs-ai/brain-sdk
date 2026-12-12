impl<'de> Deserialize<'de> for X { fn f<'r#loop>(x: &'r#loop str, y: &'static str, z: &'_ str) -> char { let a = '"'; let b = b'\''; let c = "\\"; let d = r#"a " /* b"#; let e = c"x"; let g = '\u{1F600}'; let h = b'\x7f'; '"' } }
#[serde(from = "Incoming")]
pub struct Ordinary {
    pub incoming: u32,
}
