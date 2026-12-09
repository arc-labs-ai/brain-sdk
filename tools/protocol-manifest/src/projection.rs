use proc_macro2::{Delimiter, Spacing, Span, TokenStream, TokenTree};
use quote::ToTokens;
use serde_json::{json, Map, Number, Value};
use std::collections::HashMap;
use std::marker::PhantomData;
use syn::parse::discouraged::Speculative;
use syn::parse::{ParseBuffer, ParseStream, Parser};
use syn::punctuated::Punctuated;
use syn::spanned::Spanned;
use syn::visit::{self, Visit};
use syn::{braced, bracketed, parenthesized, token};
use syn::{
    Attribute, Expr, Field, Fields, Ident, Item, ItemEnum, ItemStruct, Lit, LitStr, Meta, Token,
    Visibility,
};

type Object = Map<String, Value>;
type StructIndex<'a> = HashMap<String, Option<&'a ItemStruct>>;
const CONVERSION_KEYS: [&str; 3] = ["from", "try_from", "into"];

#[derive(Default)]
pub struct FileProjection {
    pub structs: Object,
    pub enums: Object,
    pub opcodes: Object,
    pub diagnostics: Vec<String>,
}

pub fn project_file(source: &str) -> syn::Result<FileProjection> {
    let file = syn::parse_file(source)?;
    let serde = SerdeAttributes::validate(&file)?;
    let mut items = Vec::new();
    collect_items(&file.items, &mut items);

    let mut structs = StructIndex::new();
    for item in &items {
        if let Item::Struct(item) = item {
            structs
                .entry(item.ident.to_string())
                .and_modify(|entry| *entry = None)
                .or_insert(Some(item));
        }
    }

    let mut result = FileProjection::default();
    for item in items {
        match item {
            Item::Struct(item) if is_public(&item.vis) => {
                project_struct(item, &structs, &serde, &mut result)
            }
            Item::Enum(item) if is_public(&item.vis) => project_enum(item, &serde, &mut result)?,
            _ => {}
        }
    }
    Ok(result)
}

fn collect_items<'a>(items: &'a [Item], ordered: &mut Vec<&'a Item>) {
    for item in items {
        ordered.push(item);
        if let Item::Mod(module) = item {
            if let Some((_, children)) = &module.content {
                collect_items(children, ordered);
            }
        }
    }
}

fn is_public(visibility: &Visibility) -> bool {
    matches!(visibility, Visibility::Public(_))
}

#[derive(Default)]
struct SerdeAttributes<'ast> {
    parsed: HashMap<*const Attribute, SerdeAttribute>,
    file: PhantomData<&'ast syn::File>,
}

enum SerdeAttribute {
    Direct(Vec<SerdeArgument>),
    Conditional,
}

impl<'ast> SerdeAttributes<'ast> {
    fn validate(file: &'ast syn::File) -> syn::Result<Self> {
        let mut attributes = Self::default();
        let mut validator = AttributeValidator {
            cache: Some(&mut attributes.parsed),
            error: None,
        };
        validator.visit_file(file);
        validator.finish()?;
        Ok(attributes)
    }
}

#[derive(Default)]
struct AttributeValidator<'cache> {
    cache: Option<&'cache mut HashMap<*const Attribute, SerdeAttribute>>,
    error: Option<syn::Error>,
}

impl AttributeValidator<'_> {
    fn finish(self) -> syn::Result<()> {
        self.error.map_or(Ok(()), Err)
    }

    fn recover(
        &mut self,
        tokens: &TokenStream,
        parse: impl FnOnce(ParseStream, &mut AttributeValidator<'_>) -> syn::Result<()>,
    ) {
        if self.error.is_none() {
            let parser = |input: ParseStream| {
                let mut recovered = AttributeValidator::default();
                for attribute in input.call(Attribute::parse_outer)? {
                    recovered.visit_attribute(&attribute);
                }
                if recovered.error.is_none() {
                    parse(input, &mut recovered)?;
                }
                recovered.finish()
            };
            if let Err(error) = parser.parse2(tokens.clone()) {
                self.error = Some(error);
            }
        }
    }

    fn refuse(&mut self, tokens: &TokenStream, boundary: &str) {
        if self.error.is_none() {
            self.error = Some(syn::Error::new(
                tokens.span(),
                format!("cannot validate attributes in unsupported {boundary} syntax"),
            ));
        }
    }
}

mod keyword {
    syn::custom_keyword!(safe);
}

impl<'ast> Visit<'ast> for AttributeValidator<'_> {
    fn visit_attribute(&mut self, attribute: &'ast Attribute) {
        if self.error.is_some() {
            return;
        }
        match parse_serde_attribute(&attribute.meta) {
            Ok(Some(parsed)) => {
                if let Some(cache) = &mut self.cache {
                    cache.insert(attribute, parsed);
                }
            }
            Ok(None) => {}
            Err(error) => self.error = Some(error),
        }
    }

    fn visit_item(&mut self, item: &'ast Item) {
        let Item::Verbatim(tokens) = item else {
            return visit::visit_item(self, item);
        };
        self.recover(tokens, |input, _| {
            input.parse::<Visibility>()?;
            // The parsed use tree has no attribute positions.
            if input.parse::<Option<Token![use]>>()?.is_some() {
                input.parse::<TokenStream>()?;
                return Ok(());
            }
            if !input.peek(Token![macro]) {
                return Err(input.error("cannot validate attributes in unsupported item syntax"));
            }
            input.parse::<Token![macro]>()?;
            input.parse::<Ident>()?;
            if input.peek(token::Paren) {
                let matcher;
                parenthesized!(matcher in input);
                matcher.parse::<TokenStream>()?;
            }
            let body;
            braced!(body in input);
            body.parse::<TokenStream>()?;
            Ok(())
        });
    }

    fn visit_foreign_item(&mut self, item: &'ast syn::ForeignItem) {
        let syn::ForeignItem::Verbatim(tokens) = item else {
            return visit::visit_foreign_item(self, item);
        };
        self.recover(tokens, |input, recovered| {
            input.parse::<Visibility>()?;
            if input.peek(Token![static])
                || (input.peek(keyword::safe) || input.peek(Token![unsafe]))
                    && input.peek2(Token![static])
            {
                input.parse::<Option<keyword::safe>>()?;
                input.parse::<Option<Token![unsafe]>>()?;
                let declaration = input.parse::<syn::ForeignItemStatic>()?;
                recovered.visit_foreign_item_static(&declaration);
            } else {
                let constness = input.parse::<Option<Token![const]>>()?;
                let asyncness = input.parse::<Option<Token![async]>>()?;
                input.parse::<keyword::safe>()?;
                let mut signature = input.parse::<syn::Signature>()?;
                signature.constness = constness;
                signature.asyncness = asyncness;
                input.parse::<Token![;]>()?;
                recovered.visit_signature(&signature);
            }
            Ok(())
        });
    }

    fn visit_trait_item(&mut self, item: &'ast syn::TraitItem) {
        match item {
            syn::TraitItem::Verbatim(tokens) => self.refuse(tokens, "trait item"),
            _ => visit::visit_trait_item(self, item),
        }
    }

    fn visit_impl_item(&mut self, item: &'ast syn::ImplItem) {
        match item {
            syn::ImplItem::Verbatim(tokens) => self.refuse(tokens, "impl item"),
            _ => visit::visit_impl_item(self, item),
        }
    }

    fn visit_expr(&mut self, expr: &'ast Expr) {
        match expr {
            Expr::Verbatim(tokens) if tokens.is_empty() => {}
            Expr::Verbatim(tokens) => self.refuse(tokens, "expression"),
            _ => visit::visit_expr(self, expr),
        }
    }

    fn visit_pat(&mut self, pat: &'ast syn::Pat) {
        match pat {
            syn::Pat::Verbatim(tokens) => self.refuse(tokens, "pattern"),
            _ => visit::visit_pat(self, pat),
        }
    }

    fn visit_type(&mut self, ty: &'ast syn::Type) {
        match ty {
            syn::Type::Verbatim(tokens) => self.refuse(tokens, "type"),
            _ => visit::visit_type(self, ty),
        }
    }

    fn visit_type_param_bound(&mut self, bound: &'ast syn::TypeParamBound) {
        match bound {
            syn::TypeParamBound::Verbatim(tokens) => self.refuse(tokens, "type bound"),
            _ => visit::visit_type_param_bound(self, bound),
        }
    }
}

struct SerdeArgument {
    key: String,
    value: ArgumentValue,
}

enum ArgumentValue {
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

fn parse_serde_attribute(meta: &Meta) -> syn::Result<Option<SerdeAttribute>> {
    if meta.path().is_ident("serde") {
        return meta
            .require_list()?
            .parse_args_with(|input: ParseStream<'_>| {
                parse_attribute_arguments(input, Arguments::DirectSerde)
            });
    }
    if let Meta::List(list) = meta {
        if list.path.is_ident("cfg_attr") {
            return list.parse_args_with(|input: ParseStream<'_>| {
                parse_attribute_arguments(input, Arguments::Conditional)
            });
        }
    }
    Ok(None)
}

fn parse_attribute_arguments(
    root: ParseStream<'_>,
    root_kind: Arguments,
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
            if let Some(key) = path.get_ident().map(Ident::to_string).filter(|key| {
                CONVERSION_KEYS.contains(&key.as_str())
                    || matches!(
                        key.as_str(),
                        "with"
                            | "default"
                            | "skip"
                            | "skip_serializing_if"
                            | "rename"
                            | "rename_all"
                    )
            }) {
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

struct SerdeProjection<'a> {
    attributes: &'a SerdeAttributes<'a>,
    refusal: Option<String>,
    with_literals: HashMap<usize, LitStr>,
}

impl<'a> SerdeProjection<'a> {
    fn new(attributes: &'a SerdeAttributes<'a>) -> Self {
        Self {
            attributes,
            refusal: None,
            with_literals: HashMap::new(),
        }
    }

    fn metadata(&mut self, attrs: &'a [Attribute]) -> Object {
        let mut metadata = Object::new();
        for attr in attrs {
            match self.attributes.parsed.get(&(attr as *const Attribute)) {
                Some(SerdeAttribute::Direct(arguments)) => {
                    for argument in arguments {
                        self.insert_argument(&mut metadata, argument);
                    }
                }
                Some(SerdeAttribute::Conditional) => {
                    self.refusal.get_or_insert_with(|| {
                        "serde attribute under cfg_attr is not supported".to_owned()
                    });
                }
                None => {}
            }
        }
        metadata
    }

    fn insert_argument(&mut self, metadata: &mut Object, argument: &SerdeArgument) {
        let key = argument.key.as_str();
        let conversion = CONVERSION_KEYS.contains(&key);
        let value = match &argument.value {
            ArgumentValue::Flag if matches!(key, "default" | "skip") => Value::Bool(true),
            ArgumentValue::List if !conversion => return,
            ArgumentValue::Value(Some(literal)) if key != "skip" => {
                let mut value = literal.value();
                if key == "with" {
                    if let Some((_, terminal)) = value.rsplit_once("::") {
                        value = terminal.to_owned();
                    }
                    let span = literal.span();
                    self.with_literals
                        .insert(span.byte_range().start, LitStr::new(&value, span));
                }
                Value::String(value)
            }
            _ => Value::Null,
        };
        if value.is_null() && !conversion {
            self.refusal
                .get_or_insert_with(|| format!("invalid serde {key} value"));
        } else {
            metadata.insert(key.to_owned(), value);
        }
    }

    fn fields(&mut self, fields: &'a Fields) -> Vec<Object> {
        fields
            .iter()
            .map(|field| self.metadata(&field.attrs))
            .collect()
    }
}

fn has_conversion(metadata: &Object) -> bool {
    CONVERSION_KEYS
        .iter()
        .any(|key| metadata.contains_key(*key))
}

enum Conversion<'a> {
    Ordinary,
    LocalPair(&'a str),
    Refused(&'static str),
}

impl<'a> Conversion<'a> {
    fn select(name: &str, metadata: &'a Object) -> Self {
        if metadata.contains_key("from") {
            return Self::Refused("unsupported serde from on public struct");
        }
        if !has_conversion(metadata) {
            return Self::Ordinary;
        }
        if let (Some(incoming), Some(outgoing)) = (
            metadata.get("try_from").and_then(Value::as_str),
            metadata.get("into").and_then(Value::as_str),
        ) {
            if incoming == outgoing
                && incoming != name
                && syn::parse_str::<Ident>(incoming).is_ok_and(|ident| ident == incoming)
            {
                return Self::LocalPair(incoming);
            }
        }
        Self::Refused("serde try_from and into must name the same local struct")
    }
}

fn project_struct(
    item: &ItemStruct,
    index: &StructIndex<'_>,
    attributes: &SerdeAttributes<'_>,
    result: &mut FileProjection,
) {
    let name = item.ident.to_string();
    let mut serde = SerdeProjection::new(attributes);
    let metadata = serde.metadata(&item.attrs);
    let own_fields = serde.fields(&item.fields);
    let (fields, field_attrs, metadata, include_private) =
        match Conversion::select(&name, &metadata) {
            Conversion::Ordinary => {
                let Fields::Named(fields) = &item.fields else {
                    if let Some(reason) = serde.refusal {
                        result.diagnostics.push(format!("struct {name}: {reason}"));
                    }
                    return;
                };
                (fields, own_fields, metadata, false)
            }
            Conversion::Refused(reason) => {
                result.diagnostics.push(format!("struct {name}: {reason}"));
                return;
            }
            Conversion::LocalPair(target) => {
                let helper = index.get(target).copied().flatten();
                let Some((helper, fields)) = helper.and_then(|helper| match &helper.fields {
                    Fields::Named(fields) if helper.generics.params.is_empty() => {
                        Some((helper, fields))
                    }
                    _ => None,
                }) else {
                    result.diagnostics.push(format!(
                        "struct {name}: cannot resolve serde conversion struct {target}"
                    ));
                    return;
                };
                let helper_metadata = serde.metadata(&helper.attrs);
                let helper_fields = serde.fields(&helper.fields);
                if has_conversion(&helper_metadata) {
                    result.diagnostics.push(format!(
                        "struct {name}: serde conversion struct {target} has its own conversion"
                    ));
                    return;
                }
                (fields, helper_fields, helper_metadata, true)
            }
        };

    if let Some(reason) = serde.refusal {
        result.diagnostics.push(format!("struct {name}: {reason}"));
        return;
    }

    let mut projected = Vec::new();
    for (field, attrs) in fields.named.iter().zip(field_attrs) {
        let ty = render_type(&field.ty);
        let field_name = field.ident.as_ref().expect("named field").to_string();
        if (!include_private && !is_public(&field.vis)) || field_name.starts_with("r#") {
            result
                .diagnostics
                .push(format!("struct {name}: {field_name}: {ty},"));
        } else {
            projected.push(project_field(field_name, ty, attrs));
        }
    }
    result
        .structs
        .insert(name, json!({ "fields": projected, "serde": metadata }));
}

fn project_field(name: String, ty: String, metadata: Object) -> Value {
    json!({ "name": name, "type": ty, "serde": metadata })
}

fn named_variant_field(field: &Field, metadata: Object) -> Value {
    let name = field.ident.as_ref().expect("named field").to_string();
    project_field(name, render_type(&field.ty), metadata)
}

#[derive(Default)]
struct TypeRenderer<'a> {
    with_literals: Option<&'a HashMap<usize, LitStr>>,
    text: String,
    previous_end: Option<usize>,
    pending_space: bool,
}

impl TypeRenderer<'_> {
    fn push(&mut self, span: Span, spelling: &str) {
        self.advance(span);
        if self.pending_space && !self.text.is_empty() {
            self.text.push(' ');
        }
        self.pending_space = false;
        self.text.push_str(spelling);
    }

    fn advance(&mut self, span: Span) {
        let range = span.byte_range();
        self.pending_space |= self.previous_end.is_some_and(|end| end < range.start);
        self.previous_end = Some(range.end);
    }

    fn render(&mut self, tokens: TokenStream, normalize: bool) {
        let tokens: Vec<_> = tokens.into_iter().collect();
        let mut index = 0;
        while let Some(token) = tokens.get(index) {
            let previous = index.checked_sub(1).and_then(|index| tokens.get(index));
            let lifetime = punct(previous, '\'');
            if normalize
                && !lifetime
                && matches!(token, TokenTree::Ident(_))
                && matches!(&tokens.get(index + 1), Some(TokenTree::Punct(colon))
                    if colon.as_char() == ':' && colon.spacing() == Spacing::Joint)
                && punct(tokens.get(index + 2), ':')
            {
                self.advance(token.span());
                self.previous_end = Some(tokens[index + 2].span().byte_range().end);
                index += 3;
                continue;
            }
            match token {
                TokenTree::Group(group) => {
                    let (open, close) = match group.delimiter() {
                        Delimiter::Parenthesis => ("(", ")"),
                        Delimiter::Bracket => ("[", "]"),
                        Delimiter::Brace => ("{", "}"),
                        Delimiter::None => ("", ""),
                    };
                    if !open.is_empty() {
                        self.push(group.span_open(), open);
                    }
                    self.render(
                        group.stream(),
                        normalize
                            && !punct(previous, '#')
                            && !punct(previous, '!')
                            && group.delimiter() != Delimiter::Brace,
                    );
                    if !close.is_empty() {
                        self.push(group.span_close(), close);
                    }
                }
                TokenTree::Ident(ident) if normalize && !lifetime => {
                    let name = ident.to_string();
                    self.push(
                        ident.span(),
                        match name.as_str() {
                            "WireUuid" | "SpaceId" | "RequestId" | "TxnId" => "[u8; 16]",
                            "WireSessionId" => "u64",
                            "WireMemoryId" | "MemoryId" => "u128",
                            _ => &name,
                        },
                    );
                }
                _ => {
                    let span = token.span();
                    let replacement = self
                        .with_literals
                        .and_then(|literals| literals.get(&span.byte_range().start));
                    let spelling = match replacement {
                        Some(literal) => literal.to_token_stream().to_string(),
                        // Tokens without a source slice use their Rust token spelling.
                        None => span.source_text().unwrap_or_else(|| token.to_string()),
                    };
                    self.push(span, &spelling);
                }
            }
            index += 1;
        }
    }
}

fn punct(token: Option<&TokenTree>, character: char) -> bool {
    matches!(token, Some(TokenTree::Punct(punct)) if punct.as_char() == character)
}

fn render_type(tokens: &impl ToTokens) -> String {
    let mut renderer = TypeRenderer::default();
    renderer.render(tokens.to_token_stream(), true);
    renderer.text
}

fn enum_metadata(attrs: &[Attribute]) -> syn::Result<(&'static str, Option<String>)> {
    let mut encoding = "tagged";
    let mut repr = None;
    for attr in attrs {
        if attr.path().is_ident("derive") {
            let paths =
                attr.parse_args_with(Punctuated::<syn::Path, Token![,]>::parse_terminated)?;
            if paths.iter().any(|path| {
                path.segments
                    .last()
                    .is_some_and(|part| part.ident == "Serialize_repr")
            }) {
                encoding = "int";
            }
        } else if attr.path().is_ident("repr") {
            let arguments =
                attr.parse_args_with(Punctuated::<Meta, Token![,]>::parse_terminated)?;
            if arguments.len() == 1 {
                if let Some(Meta::Path(path)) = arguments.first() {
                    if let Some(ident) = path.get_ident() {
                        repr = Some(ident.to_string());
                    }
                }
            }
        }
    }
    Ok((encoding, repr))
}

fn discriminant(expr: &Expr) -> syn::Result<Number> {
    let (operand, negative) = match expr {
        Expr::Unary(unary) if matches!(unary.op, syn::UnOp::Neg(_)) => (&*unary.expr, true),
        _ => (expr, false),
    };
    let Expr::Lit(literal) = operand else {
        return Err(syn::Error::new_spanned(expr, "expected an integer literal"));
    };
    let Lit::Int(integer) = &literal.lit else {
        return Err(syn::Error::new_spanned(expr, "expected an integer literal"));
    };

    let magnitude = integer.base10_parse::<Number>()?;
    if negative && magnitude.as_str() != "0" {
        format!("-{magnitude}")
            .parse()
            .map_err(|error| syn::Error::new_spanned(expr, error))
    } else {
        Ok(magnitude)
    }
}

fn project_enum(
    item: &ItemEnum,
    attributes: &SerdeAttributes<'_>,
    result: &mut FileProjection,
) -> syn::Result<()> {
    let name = item.ident.to_string();
    let mut serde = SerdeProjection::new(attributes);
    let metadata = serde.metadata(&item.attrs);
    let (encoding, repr) = enum_metadata(&item.attrs)?;
    let mut refusal =
        has_conversion(&metadata).then(|| "unsupported serde conversion on public enum".to_owned());
    let mut variants = Vec::new();
    let mut opcodes = Object::new();
    for variant in &item.variants {
        serde.metadata(&variant.attrs);
        let attrs = serde.fields(&variant.fields);
        let variant_name = variant.ident.to_string();
        let mut entry = Object::new();
        entry.insert("name".into(), json!(variant_name));
        match &variant.fields {
            Fields::Unit => {}
            Fields::Unnamed(fields) => {
                let mut renderer = TypeRenderer {
                    with_literals: Some(&serde.with_literals),
                    ..TypeRenderer::default()
                };
                renderer.render(fields.unnamed.to_token_stream(), true);
                entry.insert(
                    "payload".into(),
                    json!(renderer.text.trim_end_matches(',').trim_end()),
                );
            }
            Fields::Named(fields) => {
                let projected: Vec<_> = fields
                    .named
                    .iter()
                    .zip(attrs)
                    .map(|(field, attrs)| named_variant_field(field, attrs))
                    .collect();
                entry.insert("struct".into(), json!(projected));
            }
        }
        let number = variant
            .discriminant
            .as_ref()
            .map(|(_, expr)| discriminant(expr))
            .transpose();
        match number {
            Ok(Some(number)) => {
                if name == "Opcode" {
                    if number.as_str().starts_with('-') {
                        refusal.get_or_insert_with(|| format!("variant {variant_name} requires a nonnegative integer discriminant"));
                    } else {
                        opcodes.insert(variant_name, Value::Number(number.clone()));
                    }
                }
                entry.insert("discriminant".into(), Value::Number(number));
            }
            Ok(None) if name == "Opcode" => {
                refusal.get_or_insert_with(|| {
                    format!("variant {variant_name} requires an explicit integer discriminant")
                });
            }
            Err(error) => {
                refusal.get_or_insert_with(|| {
                    format!("variant {variant_name} has an unsupported discriminant: {error}")
                });
            }
            Ok(None) => {}
        }
        variants.push(Value::Object(entry));
    }
    if let Some(reason) = serde.refusal.or(refusal) {
        result.diagnostics.push(format!("enum {name}: {reason}"));
    } else {
        if name == "Opcode" {
            result.opcodes = opcodes;
        }
        result.enums.insert(
            name,
            json!({ "encoding": encoding, "repr": repr, "serde": metadata, "variants": variants }),
        );
    }
    Ok(())
}
