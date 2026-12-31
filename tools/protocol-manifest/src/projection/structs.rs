use super::attributes::{SerdeAttributes, SerdeProjection};
use super::codec_functions::CodecFunctions;
use super::conversions::{has_conversion, Conversion, StructIndex};
use super::types::{project_field, render_type};
use super::{FileProjection, Object};
use quote::ToTokens;
use serde_json::json;
use syn::punctuated::Punctuated;
use syn::{Fields, FieldsNamed, ItemStruct, MetaNameValue, Path, Token, Type};

fn derives_serde(item: &ItemStruct) -> bool {
    item.attrs.iter().any(|attr| {
        attr.path().is_ident("derive")
            && attr
                .parse_args_with(Punctuated::<Path, Token![,]>::parse_terminated)
                .is_ok_and(|traits| {
                    traits.iter().any(|path| {
                        path.segments.last().is_some_and(|part| {
                            part.ident == "Serialize" || part.ident == "Deserialize"
                        })
                    })
                })
    })
}

fn validate_read_helper<'a>(
    item: &'a ItemStruct,
    fields: &FieldsNamed,
    metadata: &Object,
    field_attrs: &[Object],
    target: &Type,
    index: &StructIndex<'a>,
    serde: &mut SerdeProjection<'a>,
) -> Result<(), String> {
    let helper = match target {
        Type::Path(path) if path.qself.is_none() && path.path.leading_colon.is_none() => path
            .path
            .segments
            .first()
            .filter(|_| path.path.segments.len() == 1)
            .filter(|segment| segment.ident != item.ident)
            .and_then(|segment| {
                let helper = index.get(&segment.ident.to_string()).copied().flatten()?;
                let Fields::Named(fields) = &helper.fields else {
                    return None;
                };
                let (_, own_args, _) = item.generics.split_for_impl();
                let (_, helper_args, _) = helper.generics.split_for_impl();
                let args = segment.arguments.to_token_stream().to_string();
                (args == own_args.to_token_stream().to_string()
                    && args == helper_args.to_token_stream().to_string())
                .then_some((helper, fields))
            }),
        _ => None,
    };
    let target = render_type(target);
    let (helper, read_fields) =
        helper.ok_or_else(|| format!("cannot resolve serde conversion struct {target}"))?;
    let read_metadata = serde.metadata(&helper.attrs);
    if has_conversion(&read_metadata) {
        return Err(format!(
            "serde conversion struct {target} has its own conversion"
        ));
    }
    let mut read_attrs = serde.fields(&helper.fields);
    let mut write_attrs = field_attrs.to_vec();
    for attrs in read_attrs.iter_mut().chain(&mut write_attrs) {
        attrs.remove("serialize_with");
        attrs.remove("skip_serializing_if");
    }
    let same_fields = fields.named.len() == read_fields.named.len()
        && fields
            .named
            .iter()
            .zip(&read_fields.named)
            .all(|(write, read)| {
                write.ident == read.ident
                    && write.ty.to_token_stream().to_string()
                        == read.ty.to_token_stream().to_string()
            });
    if !same_fields
        || metadata.get("rename_all") != read_metadata.get("rename_all")
        || write_attrs != read_attrs
    {
        return Err(format!(
            "serde conversion struct {target} has a different field shape"
        ));
    }
    Ok(())
}

pub fn project_struct(
    item: &ItemStruct,
    index: &StructIndex<'_>,
    codecs: &CodecFunctions<'_>,
    attributes: &SerdeAttributes<'_>,
    result: &mut FileProjection,
) {
    let name = item.ident.to_string();
    let mut serde = SerdeProjection::new(attributes);
    let metadata = serde.metadata(&item.attrs);
    let own_fields = serde.fields(&item.fields);
    let (fields, field_attrs, metadata) = match Conversion::select(&name, &metadata) {
        Conversion::Ordinary => {
            let transparent = metadata.get("transparent") == Some(&json!(true));
            if transparent && matches!(&item.fields, Fields::Named(_)) {
                result.diagnostic(format!(
                    "struct {name}: named transparent fields are unsupported"
                ));
                return;
            }
            let Fields::Named(fields) = &item.fields else {
                if let Some(reason) = serde.refusal() {
                    result.diagnostic(format!("struct {name}: {reason}"));
                } else if transparent {
                    match (&item.fields, own_fields.as_slice()) {
                        (Fields::Unnamed(fields), [attrs]) if attrs.is_empty() => {
                            result.record_struct(
                                name,
                                json!({
                                    "fields": [],
                                    "newtype": render_type(&fields.unnamed[0].ty),
                                    "serde": metadata,
                                }),
                            );
                        }
                        _ => result.diagnostic(format!(
                            "struct {name}: transparent tuple needs one plain field"
                        )),
                    }
                }
                return;
            };
            (fields, own_fields, metadata)
        }
        Conversion::ReadOnly(target) => {
            let target_type = syn::parse_str::<Type>(target);
            match (&item.fields, target_type) {
                (Fields::Named(fields), Ok(target_type)) => {
                    if let Err(reason) = validate_read_helper(
                        item,
                        fields,
                        &metadata,
                        &own_fields,
                        &target_type,
                        index,
                        &mut serde,
                    ) {
                        result.diagnostic(format!("struct {name}: {reason}"));
                        return;
                    }
                    (fields, own_fields, metadata)
                }
                (Fields::Unnamed(_), Ok(target_type)) => {
                    project_conversion_newtype(
                        item,
                        &target_type,
                        &own_fields,
                        &metadata,
                        serde,
                        result,
                    )
                    .unwrap_or_else(|| {
                        result.diagnostic(format!(
                            "struct {name}: cannot project serde try_from {target}"
                        ));
                    });
                    return;
                }
                _ => {
                    result.diagnostic(format!(
                        "struct {name}: cannot project serde try_from {target}"
                    ));
                    return;
                }
            }
        }
        Conversion::Newtype(target) => {
            let projected = syn::parse_str::<Type>(target).ok().and_then(|target_type| {
                project_conversion_newtype(
                    item,
                    &target_type,
                    &own_fields,
                    &metadata,
                    serde,
                    result,
                )
            });
            if projected.is_none() {
                result.diagnostic(format!(
                    "struct {name}: serde try_from and into {target} must name the newtype's field type"
                ));
            }
            return;
        }
        Conversion::Refused(reason) => {
            result.diagnostic(format!("struct {name}: {reason}"));
            return;
        }
        Conversion::ValidatedStringNewtype => {
            if let Some(reason) = serde.refusal() {
                result.diagnostic(format!("struct {name}: {reason}"));
            } else if is_validated_string_newtype(item) {
                result.record_struct(
                    name,
                    json!({
                        "kind": "validated_string_newtype",
                        "fields": [],
                        "serde": metadata,
                    }),
                );
            } else {
                result.diagnostic(format!(
                    "struct {name}: serde try_from String requires a plain String newtype"
                ));
            }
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
                result.diagnostic(format!(
                    "struct {name}: cannot resolve serde conversion struct {target}"
                ));
                return;
            };
            let helper_metadata = serde.metadata(&helper.attrs);
            let helper_fields = serde.fields(&helper.fields);
            if has_conversion(&helper_metadata) {
                result.diagnostic(format!(
                    "struct {name}: serde conversion struct {target} has its own conversion"
                ));
                return;
            }
            (fields, helper_fields, helper_metadata)
        }
    };

    if let Some(reason) = serde.refusal() {
        result.diagnostic(format!("struct {name}: {reason}"));
        return;
    }

    let mut projected = Vec::new();
    for (field, mut attrs) in fields.named.iter().zip(field_attrs) {
        let ty = match codecs.encoded_struct(&field.attrs, index) {
            Some(encoded) => {
                attrs.remove("serialize_with");
                encoded
            }
            None => render_type(&field.ty),
        };
        let field_name = field.ident.as_ref().expect("named field").to_string();
        if field_name.starts_with("r#") {
            result.diagnostic(format!("struct {name}: {field_name}: {ty},"));
        } else {
            projected.push(project_field(field_name, ty, attrs));
        }
    }
    result.record_struct(name, json!({ "fields": projected, "serde": metadata }));
}

/// Records a one-field tuple struct whose serde conversion type is its field
/// type: it encodes as that type. `None` when the struct is not such a newtype.
fn project_conversion_newtype(
    item: &ItemStruct,
    target: &Type,
    own_fields: &[Object],
    metadata: &Object,
    serde: SerdeProjection<'_>,
    result: &mut FileProjection,
) -> Option<()> {
    let Fields::Unnamed(fields) = &item.fields else {
        return None;
    };
    let field = fields.unnamed.first()?;
    let matches = fields.unnamed.len() == 1
        && derives_serde(item)
        && field.ty.to_token_stream().to_string() == target.to_token_stream().to_string()
        && own_fields.first().is_some_and(Object::is_empty);
    if !matches {
        return None;
    }
    let name = item.ident.to_string();
    if let Some(reason) = serde.refusal() {
        result.diagnostic(format!("struct {name}: {reason}"));
    } else {
        result.record_struct(
            name,
            json!({ "fields": [], "newtype": render_type(&field.ty), "serde": metadata }),
        );
    }
    Some(())
}

fn is_validated_string_newtype(item: &ItemStruct) -> bool {
    let Fields::Unnamed(fields) = &item.fields else {
        return false;
    };
    let Some(field) = fields.unnamed.first() else {
        return false;
    };
    item.generics.params.is_empty()
        && fields.unnamed.len() == 1
        && matches!(&field.ty, Type::Path(ty) if ty.qself.is_none() && ty.path.is_ident("String"))
        && field.attrs.iter().all(|attr| attr.path().is_ident("doc"))
        && item.attrs.iter().all(|attr| {
            !attr.path().is_ident("cfg_attr")
                && (!attr.path().is_ident("serde")
                    || attr
                        .parse_args_with(Punctuated::<MetaNameValue, Token![,]>::parse_terminated)
                        .is_ok_and(|arguments| {
                            arguments.iter().all(|argument| {
                                argument.path.is_ident("try_from") || argument.path.is_ident("into")
                            })
                        }))
        })
}
