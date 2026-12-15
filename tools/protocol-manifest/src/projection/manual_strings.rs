use super::FileProjection;
use quote::{quote, ToTokens};
use serde_json::json;
use syn::{FnArg, ImplItem, ImplItemFn, Item, ItemStruct, Pat, Stmt, Type};

pub fn project(item: &ItemStruct, items: &[&Item], result: &mut FileProjection) -> bool {
    let mut serialize = Vec::new();
    let mut deserialize = Vec::new();
    for candidate in items {
        let Item::Impl(implementation) = candidate else {
            continue;
        };
        let Type::Path(target) = implementation.self_ty.as_ref() else {
            continue;
        };
        if !target.path.is_ident(&item.ident) {
            continue;
        }
        let Some((None, implemented, _)) = &implementation.trait_ else {
            continue;
        };
        let Some(trait_name) = implemented.segments.last() else {
            continue;
        };
        let (methods, method) = match trait_name.ident.to_string().as_str() {
            "Serialize" => (&mut serialize, "serialize"),
            "Deserialize" => (&mut deserialize, "deserialize"),
            _ => continue,
        };
        methods.extend(implementation.items.iter().filter_map(|item| match item {
            ImplItem::Fn(function) if function.sig.ident == method => Some(function),
            _ => None,
        }));
    }
    if serialize.is_empty() && deserialize.is_empty() {
        return false;
    }
    let name = item.ident.to_string();
    match (serialize.as_slice(), deserialize.as_slice()) {
        ([encode], [decode]) if collects_display(encode) && parses_string(decode) => {
            result.record_struct(
                name,
                json!({ "fields": [], "newtype": "String", "serde": {} }),
            );
        }
        _ => result.diagnostic(format!(
            "struct {name}: unsupported manual serde string codec"
        )),
    }
    true
}

fn collects_display(function: &ImplItemFn) -> bool {
    let Some(FnArg::Typed(parameter)) = function.sig.inputs.last() else {
        return false;
    };
    let Pat::Ident(serializer) = parameter.pat.as_ref() else {
        return false;
    };
    let serializer = &serializer.ident;
    function.block.to_token_stream().to_string()
        == quote!({ #serializer.collect_str(self) }).to_string()
}

fn parses_string(function: &ImplItemFn) -> bool {
    let Some(FnArg::Typed(parameter)) = function.sig.inputs.first() else {
        return false;
    };
    let (Pat::Ident(deserializer), Some(Stmt::Local(local))) =
        (parameter.pat.as_ref(), function.block.stmts.first())
    else {
        return false;
    };
    let deserializer = &deserializer.ident;
    let text = &local.pat;
    function.block.to_token_stream().to_string()
        == quote!({
            let #text = String::deserialize(#deserializer)?;
            #text.parse().map_err(serde::de::Error::custom)
        })
        .to_string()
}
