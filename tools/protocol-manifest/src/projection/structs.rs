use super::attributes::{SerdeAttributes, SerdeProjection};
use super::conversions::{has_conversion, Conversion, StructIndex};
use super::types::{project_field, render_type};
use super::{is_public, FileProjection};
use serde_json::json;
use syn::{Fields, ItemStruct};

pub fn project_struct(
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
                    if let Some(reason) = serde.refusal() {
                        result.diagnostic(format!("struct {name}: {reason}"));
                    }
                    return;
                };
                (fields, own_fields, metadata, false)
            }
            Conversion::Refused(reason) => {
                result.diagnostic(format!("struct {name}: {reason}"));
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
                (fields, helper_fields, helper_metadata, true)
            }
        };

    if let Some(reason) = serde.refusal() {
        result.diagnostic(format!("struct {name}: {reason}"));
        return;
    }

    let mut projected = Vec::new();
    for (field, attrs) in fields.named.iter().zip(field_attrs) {
        let ty = render_type(&field.ty);
        let field_name = field.ident.as_ref().expect("named field").to_string();
        if (!include_private && !is_public(&field.vis)) || field_name.starts_with("r#") {
            result.diagnostic(format!("struct {name}: {field_name}: {ty},"));
        } else {
            projected.push(project_field(field_name, ty, attrs));
        }
    }
    result.record_struct(name, json!({ "fields": projected, "serde": metadata }));
}
