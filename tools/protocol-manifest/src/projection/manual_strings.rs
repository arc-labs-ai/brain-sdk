use super::FileProjection;
use quote::{quote, ToTokens};
use serde_json::json;
use syn::{Expr, FnArg, ImplItem, ImplItemFn, Item, ItemStruct, Pat, Stmt, Type};

/// Records a struct whose hand-written serde impls write and read one string
/// as a `String` newtype, and returns whether the struct was handled. Any
/// other hand-written codec is refused when `refuse_other`, and otherwise
/// left to the declared-shape projection.
pub fn project(
    item: &ItemStruct,
    items: &[&Item],
    refuse_other: bool,
    result: &mut FileProjection,
) -> bool {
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
        ([encode], [decode]) if writes_string(encode) && reads_string(decode) => {
            result.record_struct(
                name,
                json!({ "fields": [], "newtype": "String", "serde": {} }),
            );
        }
        _ if refuse_other => result.diagnostic(format!(
            "struct {name}: unsupported manual serde string codec"
        )),
        _ => return false,
    }
    true
}

/// A serializer that writes one string: its body is a single
/// `collect_str` or `serialize_str` call on its serializer parameter.
fn writes_string(function: &ImplItemFn) -> bool {
    let Some(FnArg::Typed(parameter)) = function.sig.inputs.last() else {
        return false;
    };
    let Pat::Ident(serializer) = parameter.pat.as_ref() else {
        return false;
    };
    let [Stmt::Expr(Expr::MethodCall(call), None)] = function.block.stmts.as_slice() else {
        return false;
    };
    (call.method == "collect_str" || call.method == "serialize_str")
        && call.args.len() == 1
        && is_ident(&call.receiver, &serializer.ident)
}

/// A deserializer whose input is one string: its first statement binds the
/// string its deserializer parameter reads, as a `String` or a `Box<str>`.
/// What it then accepts is decode-side validation; the encoded form is that
/// string.
fn reads_string(function: &ImplItemFn) -> bool {
    let Some(FnArg::Typed(parameter)) = function.sig.inputs.first() else {
        return false;
    };
    let (Pat::Ident(deserializer), Some(Stmt::Local(local))) =
        (parameter.pat.as_ref(), function.block.stmts.first())
    else {
        return false;
    };
    let Some(init) = &local.init else {
        return false;
    };
    let Expr::Try(attempt) = init.expr.as_ref() else {
        return false;
    };
    let Expr::Call(call) = attempt.expr.as_ref() else {
        return false;
    };
    let Expr::Path(callee) = call.func.as_ref() else {
        return false;
    };
    let callee = callee.to_token_stream().to_string();
    let string_reads = [
        quote!(String::deserialize).to_string(),
        quote!(Box::<str>::deserialize).to_string(),
    ];
    string_reads.contains(&callee)
        && call.args.len() == 1
        && is_ident(&call.args[0], &deserializer.ident)
}

fn is_ident(expr: &Expr, ident: &syn::Ident) -> bool {
    matches!(expr, Expr::Path(path) if path.qself.is_none() && path.path.is_ident(ident))
}
