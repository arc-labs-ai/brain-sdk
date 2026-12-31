#![allow(dead_code)]
pub struct Ordinary<'a, 'r#fn, '_x9> {
    pub incoming: &'a str,
    pub raw: &'r#fn str,
    pub under: &'_x9 [u8],
    pub ch: char,
}
pub fn f<'b>(x: &'b str) -> char { 'outer: loop { break 'outer; } let _c = 'a'; let _d = '\''; let _e = b'"'; if x.is_empty() { '"' } else { '/' } }
