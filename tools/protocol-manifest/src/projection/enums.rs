use super::attributes::{SerdeAttributes, SerdeProjection};
use super::conversions::has_conversion;
use super::opcodes::{discriminant, record_discriminant};
use super::types::{project_field, render_payload, render_type};
use super::{FileProjection, Object};
use quote::ToTokens;
use serde_json::{json, Value};
use syn::punctuated::Punctuated;
use syn::{Attribute, Field, Fields, ItemEnum, Meta, Token};

fn named_variant_field(field: &Field, metadata: Object) -> Value {
    let name = field.ident.as_ref().expect("named field").to_string();
    project_field(name, render_type(&field.ty), metadata)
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

pub fn project_enum(
    item: &ItemEnum,
    attributes: &SerdeAttributes<'_>,
    result: &mut FileProjection,
) -> syn::Result<()> {
    let name = item.ident.to_string();
    let is_opcode = name == "Opcode";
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
                entry.insert(
                    "payload".into(),
                    json!(render_payload(
                        fields.unnamed.to_token_stream(),
                        serde.with_literals()
                    )),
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
        record_discriminant(
            is_opcode,
            &variant_name,
            number,
            &mut entry,
            &mut opcodes,
            &mut refusal,
        );
        variants.push(Value::Object(entry));
    }
    if let Some(reason) = serde.refusal().or(refusal) {
        result.diagnostic(format!("enum {name}: {reason}"));
    } else {
        if is_opcode {
            result.replace_opcodes(opcodes);
        }
        result.record_enum(
            name,
            json!({ "encoding": encoding, "repr": repr, "serde": metadata, "variants": variants }),
        );
    }
    Ok(())
}
