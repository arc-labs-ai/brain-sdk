use std::collections::HashMap;
use std::marker::PhantomData;

use proc_macro2::TokenStream;
use syn::parse::{ParseStream, Parser};
use syn::spanned::Spanned;
use syn::visit::{self, Visit};
use syn::{braced, parenthesized, token, Attribute, Expr, Ident, Item, Token, Visibility};

use super::super::conversions::PROJECTED_KEYS;
use super::arguments::{parse_serde_attribute, SerdeAttribute};

#[derive(Default)]
pub struct SerdeAttributes<'ast> {
    parsed: HashMap<*const Attribute, SerdeAttribute>,
    file: PhantomData<&'ast syn::File>,
}

impl<'ast> SerdeAttributes<'ast> {
    pub fn validate(file: &'ast syn::File) -> syn::Result<Self> {
        let mut attributes = Self::default();
        let mut validator = AttributeValidator {
            cache: Some(&mut attributes.parsed),
            error: None,
        };
        validator.visit_file(file);
        validator.finish()?;
        Ok(attributes)
    }

    pub fn get(&self, attr: &'ast Attribute) -> Option<&SerdeAttribute> {
        self.parsed.get(&(attr as *const Attribute))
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
        match parse_serde_attribute(&attribute.meta, PROJECTED_KEYS) {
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
