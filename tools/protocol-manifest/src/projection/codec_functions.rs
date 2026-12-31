use std::collections::HashMap;

use syn::punctuated::Punctuated;
use syn::{
    Attribute, Expr, ExprLit, FnArg, Item, ItemFn, Lit, Local, MetaNameValue, Pat, Path, Stmt,
    Token,
};

use super::conversions::StructIndex;

/// The file's local serde codec functions: a member whose
/// `serialize_with`/`deserialize_with` pair names two of them encodes as the
/// local struct both go through.
pub struct CodecFunctions<'a> {
    functions: HashMap<String, &'a ItemFn>,
}

impl<'a> CodecFunctions<'a> {
    pub fn index(items: &[&'a Item]) -> Self {
        let mut functions = HashMap::new();
        for item in items {
            if let Item::Fn(function) = item {
                functions
                    .entry(function.sig.ident.to_string())
                    .and_modify(|entry: &mut Option<&'a ItemFn>| *entry = None)
                    .or_insert(Some(function));
            }
        }
        Self {
            functions: functions
                .into_iter()
                .filter_map(|(name, function)| Some((name, function?)))
                .collect(),
        }
    }

    /// The local struct a member's codec pair writes and reads, when the
    /// serializer builds that struct and serializes it and the deserializer
    /// first deserializes that struct. `None` for any other member.
    pub fn encoded_struct(&self, attrs: &[Attribute], structs: &StructIndex<'_>) -> Option<String> {
        let (serialize, deserialize) = codec_pair(attrs)?;
        let written = self.serialized_struct(&serialize)?;
        let read = self.deserialized_struct(&deserialize)?;
        (written == read && structs.get(&written).copied().flatten().is_some()).then_some(written)
    }

    fn serialized_struct(&self, name: &str) -> Option<String> {
        let function = self.functions.get(name)?;
        let serializer = parameter(function, function.sig.inputs.len().checked_sub(1)?)?;
        let [Stmt::Expr(Expr::MethodCall(call), None)] = function.block.stmts.as_slice() else {
            return None;
        };
        let Expr::Struct(built) = call.receiver.as_ref() else {
            return None;
        };
        (call.method == "serialize" && call.args.len() == 1 && is_ident(&call.args[0], &serializer))
            .then(|| local_name(&built.path))
            .flatten()
    }

    fn deserialized_struct(&self, name: &str) -> Option<String> {
        let function = self.functions.get(name)?;
        let deserializer = parameter(function, 0)?;
        let Some(Stmt::Local(Local {
            init: Some(init), ..
        })) = function.block.stmts.first()
        else {
            return None;
        };
        let Expr::Try(attempt) = init.expr.as_ref() else {
            return None;
        };
        let Expr::Call(call) = attempt.expr.as_ref() else {
            return None;
        };
        let Expr::Path(callee) = call.func.as_ref() else {
            return None;
        };
        let segments = &callee.path.segments;
        if callee.qself.is_some()
            || segments.len() != 2
            || segments[1].ident != "deserialize"
            || call.args.len() != 1
            || !is_ident(&call.args[0], &deserializer)
            || !segments[0].arguments.is_none()
        {
            return None;
        }
        Some(segments[0].ident.to_string())
    }
}

fn codec_pair(attrs: &[Attribute]) -> Option<(String, String)> {
    let mut serialize = None;
    let mut deserialize = None;
    for attr in attrs.iter().filter(|attr| attr.path().is_ident("serde")) {
        let arguments = attr
            .parse_args_with(Punctuated::<MetaNameValue, Token![,]>::parse_terminated)
            .ok()?;
        for argument in arguments {
            let slot = if argument.path.is_ident("serialize_with") {
                &mut serialize
            } else if argument.path.is_ident("deserialize_with") {
                &mut deserialize
            } else {
                continue;
            };
            let Expr::Lit(ExprLit {
                lit: Lit::Str(literal),
                ..
            }) = argument.value
            else {
                return None;
            };
            *slot = Some(literal.value());
        }
    }
    Some((serialize?, deserialize?))
}

fn parameter(function: &ItemFn, index: usize) -> Option<syn::Ident> {
    let FnArg::Typed(parameter) = function.sig.inputs.iter().nth(index)? else {
        return None;
    };
    let Pat::Ident(binding) = parameter.pat.as_ref() else {
        return None;
    };
    Some(binding.ident.clone())
}

fn is_ident(expr: &Expr, ident: &syn::Ident) -> bool {
    matches!(expr, Expr::Path(path) if path.qself.is_none() && path.path.is_ident(ident))
}

fn local_name(path: &Path) -> Option<String> {
    path.get_ident().map(ToString::to_string)
}
