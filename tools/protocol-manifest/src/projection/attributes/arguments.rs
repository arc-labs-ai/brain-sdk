use proc_macro2::TokenTree;
use syn::parse::discouraged::Speculative;
use syn::parse::{ParseBuffer, ParseStream};
use syn::{braced, bracketed, parenthesized, token, Expr, Ident, Lit, LitStr, Meta, Token};

pub enum SerdeAttribute {
    Direct(Vec<SerdeArgument>),
    Conditional,
}

pub struct SerdeArgument {
    key: String,
    value: ArgumentValue,
}

impl SerdeArgument {
    pub fn key(&self) -> &str {
        &self.key
    }

    pub fn value(&self) -> &ArgumentValue {
        &self.value
    }
}

pub enum ArgumentValue {
    Flag,
    List,
    Value(Option<LitStr>),
}

#[derive(Clone, Copy)]
enum Arguments {
    DirectSerde,
    NestedSerde,
    Conditional,
}

pub fn parse_serde_attribute(
    meta: &Meta,
    projected_keys: &[&str],
) -> syn::Result<Option<SerdeAttribute>> {
    if meta.path().is_ident("serde") {
        return meta
            .require_list()?
            .parse_args_with(|input: ParseStream<'_>| {
                parse_attribute_arguments(input, Arguments::DirectSerde, projected_keys)
            });
    }
    if let Meta::List(list) = meta {
        if list.path.is_ident("cfg_attr") {
            return list.parse_args_with(|input: ParseStream<'_>| {
                parse_attribute_arguments(input, Arguments::Conditional, projected_keys)
            });
        }
    }
    Ok(None)
}

fn parse_attribute_arguments(
    root: ParseStream<'_>,
    root_kind: Arguments,
    projected_keys: &[&str],
) -> syn::Result<Option<SerdeAttribute>> {
    let mut nested = Vec::<(ParseBuffer<'_>, Arguments)>::new();
    let mut direct = Vec::new();
    let mut contains_serde = false;
    if matches!(root_kind, Arguments::Conditional) {
        parse_cfg_predicate(root)?;
    }
    loop {
        let (input, kind) = nested
            .last()
            .map_or((root, root_kind), |(input, kind)| (input, *kind));
        if input.is_empty() {
            if nested.pop().is_none() {
                break;
            }
            continue;
        }

        let path = if input.peek(Token![unsafe]) {
            let keyword = input.parse::<Token![unsafe]>()?;
            syn::Path::from(Ident::new("unsafe", keyword.span))
        } else {
            input.call(syn::Path::parse_mod_style)?
        };
        let content = attribute_group(input)?;
        let child_kind = match kind {
            Arguments::DirectSerde | Arguments::NestedSerde => Some(Arguments::NestedSerde),
            Arguments::Conditional if path.is_ident("serde") => {
                if content.is_none() {
                    return Err(input.error("expected serde argument list"));
                }
                contains_serde = true;
                Some(Arguments::NestedSerde)
            }
            Arguments::Conditional if path.is_ident("cfg_attr") => Some(Arguments::Conditional),
            Arguments::Conditional => None,
        };
        let value = if content.is_some() {
            ArgumentValue::List
        } else {
            parse_argument_value(input)?
        };
        if matches!(kind, Arguments::DirectSerde) {
            if let Some(key) = path
                .get_ident()
                .map(Ident::to_string)
                .filter(|key| projected_keys.contains(&key.as_str()))
            {
                direct.push(SerdeArgument { key, value });
            }
        }
        if !input.is_empty() {
            input.parse::<Token![,]>()?;
        }
        if let Some(content) = content {
            if let Some(child_kind) = child_kind {
                if matches!(child_kind, Arguments::Conditional) {
                    parse_cfg_predicate(&content)?;
                }
                nested.push((content, child_kind));
            } else {
                while !content.is_empty() {
                    content.parse::<TokenTree>()?;
                }
            }
        }
    }
    Ok(match root_kind {
        Arguments::DirectSerde => Some(SerdeAttribute::Direct(direct)),
        _ => contains_serde.then_some(SerdeAttribute::Conditional),
    })
}

fn attribute_group<'a>(input: &ParseBuffer<'a>) -> syn::Result<Option<ParseBuffer<'a>>> {
    let content;
    if input.peek(token::Paren) {
        parenthesized!(content in input);
    } else if input.peek(token::Bracket) {
        bracketed!(content in input);
    } else if input.peek(token::Brace) {
        braced!(content in input);
    } else {
        return Ok(None);
    }
    Ok(Some(content))
}

fn parse_cfg_predicate(input: ParseStream<'_>) -> syn::Result<()> {
    if input.is_empty() || input.peek(Token![,]) {
        return Err(input.error("expected cfg_attr predicate"));
    }
    while !input.is_empty() && !input.peek(Token![,]) {
        input.parse::<TokenTree>()?;
    }
    input.parse::<Token![,]>()?;
    Ok(())
}

fn parse_argument_value(input: ParseStream<'_>) -> syn::Result<ArgumentValue> {
    if !input.peek(Token![=]) || input.peek(Token![==]) || input.peek(Token![=>]) {
        return Ok(ArgumentValue::Flag);
    }
    input.parse::<Token![=]>()?;
    let ahead = input.fork();
    let literal: Option<Lit> = ahead.parse()?;
    if let (Some(literal), true) = (literal, ahead.is_empty()) {
        input.advance_to(&ahead);
        return Ok(ArgumentValue::Value(match literal {
            Lit::Str(literal) => Some(literal),
            _ => None,
        }));
    }
    if input.peek(Token![#]) && input.peek2(token::Bracket) {
        return Err(input.error("unexpected attribute inside of attribute"));
    }
    let literal = match input.parse::<Expr>()? {
        Expr::Lit(expr) => match expr.lit {
            Lit::Str(literal) => Some(literal),
            _ => None,
        },
        _ => None,
    };
    Ok(ArgumentValue::Value(literal))
}
