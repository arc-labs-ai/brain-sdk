use super::Object;
use proc_macro2::{Delimiter, Spacing, Span, TokenStream, TokenTree};
use quote::ToTokens;
use serde_json::{json, Value};
use std::collections::HashMap;
use syn::LitStr;

pub fn project_field(name: String, ty: String, metadata: Object) -> Value {
    json!({ "name": name, "type": ty, "serde": metadata })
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

pub fn render_type(tokens: &impl ToTokens) -> String {
    let mut renderer = TypeRenderer::default();
    renderer.render(tokens.to_token_stream(), true);
    renderer.text
}

pub fn render_payload(tokens: TokenStream, with_literals: &HashMap<usize, LitStr>) -> String {
    let mut renderer = TypeRenderer {
        with_literals: Some(with_literals),
        ..TypeRenderer::default()
    };
    renderer.render(tokens, true);
    renderer.text.trim_end_matches(',').trim_end().to_owned()
}
