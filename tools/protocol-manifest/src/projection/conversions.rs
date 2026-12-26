use std::collections::HashMap;

use serde_json::Value;
use syn::{Ident, Item, ItemStruct};

use super::Object;

pub type StructIndex<'a> = HashMap<String, Option<&'a ItemStruct>>;
pub const CONVERSION_KEYS: [&str; 3] = ["from", "try_from", "into"];

pub const PROJECTED_KEYS: &[&str] = &[
    "from",
    "try_from",
    "into",
    "with",
    "default",
    "skip",
    "skip_serializing_if",
    "rename",
    "rename_all",
    "transparent",
];

pub fn index_structs<'a>(items: &[&'a Item]) -> StructIndex<'a> {
    let mut structs = StructIndex::new();
    for item in items {
        if let Item::Struct(item) = item {
            structs
                .entry(item.ident.to_string())
                .and_modify(|entry| *entry = None)
                .or_insert(Some(item));
        }
    }
    structs
}

pub fn has_conversion(metadata: &Object) -> bool {
    CONVERSION_KEYS
        .iter()
        .any(|key| metadata.contains_key(*key))
}

pub enum Conversion<'a> {
    Ordinary,
    ValidatedStringNewtype,
    ReadOnly(&'a str),
    LocalPair(&'a str),
    Newtype(&'a str),
    Refused(&'static str),
}

impl<'a> Conversion<'a> {
    pub fn select(name: &str, metadata: &'a Object) -> Self {
        if metadata.contains_key("from") {
            return Self::Refused("unsupported serde from on public struct");
        }
        if !has_conversion(metadata) {
            return Self::Ordinary;
        }
        if metadata.get("try_from").and_then(Value::as_str) == Some("String")
            && matches!(
                metadata.get("into").map(Value::as_str),
                None | Some(Some("String"))
            )
        {
            return Self::ValidatedStringNewtype;
        }
        if !metadata.contains_key("into") {
            if let Some(target) = metadata.get("try_from").and_then(Value::as_str) {
                return Self::ReadOnly(target);
            }
        }
        if let (Some(incoming), Some(outgoing)) = (
            metadata.get("try_from").and_then(Value::as_str),
            metadata.get("into").and_then(Value::as_str),
        ) {
            if incoming == outgoing && incoming != name {
                if syn::parse_str::<Ident>(incoming).is_ok_and(|ident| ident == incoming) {
                    return Self::LocalPair(incoming);
                }
                return Self::Newtype(incoming);
            }
        }
        Self::Refused("serde try_from and into must name the same local struct")
    }
}
