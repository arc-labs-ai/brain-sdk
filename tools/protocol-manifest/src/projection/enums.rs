use super::attributes::{SerdeAttributes, SerdeProjection};
use super::codec_functions::CodecFunctions;
use super::conversions::{has_conversion, StructIndex};
use super::opcodes::{discriminant, record_discriminant};
use super::types::{project_field, render_payload, render_type};
use super::{FileProjection, Object};
use quote::ToTokens;
use serde_json::{json, Value};
use std::collections::HashMap;
use syn::punctuated::Punctuated;
use syn::{Attribute, Field, Fields, FieldsUnnamed, ItemEnum, LitStr, Meta, Token};

fn named_variant_field(
    field: &Field,
    mut metadata: Object,
    index: &StructIndex<'_>,
    codecs: &CodecFunctions<'_>,
) -> Value {
    let name = field.ident.as_ref().expect("named field").to_string();
    let ty = match codecs.encoded_struct(&field.attrs, index) {
        Some(encoded) => {
            metadata.remove("serialize_with");
            encoded
        }
        None => render_type(&field.ty),
    };
    project_field(name, ty, metadata)
}

/// A tuple variant's members as written, except that a member whose local
/// codec pair goes through a local struct is that struct.
fn tuple_payload(
    fields: &FieldsUnnamed,
    index: &StructIndex<'_>,
    codecs: &CodecFunctions<'_>,
    literals: &HashMap<usize, LitStr>,
) -> String {
    let encoded: Vec<_> = fields
        .unnamed
        .iter()
        .map(|field| codecs.encoded_struct(&field.attrs, index))
        .collect();
    if encoded.iter().all(Option::is_none) {
        return render_payload(fields.unnamed.to_token_stream(), literals);
    }
    fields
        .unnamed
        .iter()
        .zip(encoded)
        .map(|(field, encoded)| {
            encoded.unwrap_or_else(|| render_payload(field.to_token_stream(), literals))
        })
        .collect::<Vec<_>>()
        .join(", ")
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

/// Why an enum's serde conversion cannot be projected, if it has one.
///
/// An enum may decode through a local helper struct (`try_from`) and still
/// encode as its own variants, which the projection records with the
/// `try_from` metadata. `from` and `into` replace the encoded shape itself.
fn conversion_refusal<'a>(
    metadata: &Object,
    index: &StructIndex<'a>,
    serde: &mut SerdeProjection<'a>,
) -> Option<String> {
    if !has_conversion(metadata) {
        return None;
    }
    if metadata.contains_key("from") || metadata.contains_key("into") {
        return Some("unsupported serde conversion on public enum".to_owned());
    }
    let target = metadata.get("try_from").and_then(Value::as_str)?;
    let helper = index.get(target).copied().flatten().filter(|helper| {
        helper.generics.params.is_empty() && matches!(helper.fields, Fields::Named(_))
    });
    let Some(helper) = helper else {
        return Some(format!("cannot resolve serde conversion struct {target}"));
    };
    if has_conversion(&serde.metadata(&helper.attrs)) {
        return Some(format!(
            "serde conversion struct {target} has its own conversion"
        ));
    }
    serde.fields(&helper.fields);
    None
}

pub fn project_enum<'a>(
    item: &'a ItemEnum,
    wire_helpers: bool,
    index: &StructIndex<'a>,
    codecs: &CodecFunctions<'a>,
    attributes: &'a SerdeAttributes<'a>,
    result: &mut FileProjection,
) -> syn::Result<()> {
    let name = item.ident.to_string();
    let is_opcode = name == "Opcode";
    let mut serde = SerdeProjection::new(attributes);
    let metadata = serde.metadata(&item.attrs);
    let (encoding, repr) = enum_metadata(&item.attrs)?;
    let mut refusal = conversion_refusal(&metadata, index, &mut serde);
    let mut variants = Vec::new();
    let mut opcodes = Object::new();
    for variant in &item.variants {
        let variant_metadata = serde.metadata(&variant.attrs);
        let attrs = serde.fields(&variant.fields);
        let variant_name = variant.ident.to_string();
        let mut entry = Object::new();
        entry.insert("name".into(), json!(variant_name));
        if wire_helpers && !variant_metadata.is_empty() {
            entry.insert("serde".into(), json!(variant_metadata));
        }
        match &variant.fields {
            Fields::Unit => {}
            Fields::Unnamed(fields) => {
                entry.insert(
                    "payload".into(),
                    json!(tuple_payload(fields, index, codecs, serde.with_literals())),
                );
            }
            Fields::Named(fields) => {
                let projected: Vec<_> = fields
                    .named
                    .iter()
                    .zip(attrs)
                    .map(|(field, attrs)| named_variant_field(field, attrs, index, codecs))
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
