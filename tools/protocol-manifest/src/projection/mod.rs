mod attributes;
mod codec_functions;
mod conversions;
mod enums;
mod manual_strings;
mod opcodes;
mod structs;
mod types;

use self::attributes::SerdeAttributes;
use self::codec_functions::CodecFunctions;
use serde_json::{json, Map, Value};
use syn::{Item, Visibility};

type Object = Map<String, Value>;

#[derive(Default)]
pub struct FileProjection {
    structs: Object,
    enums: Object,
    opcodes: Object,
    diagnostics: Vec<String>,
}

impl FileProjection {
    fn record_struct(&mut self, name: String, declaration: Value) {
        self.structs.insert(name, declaration);
    }

    fn record_enum(&mut self, name: String, declaration: Value) {
        self.enums.insert(name, declaration);
    }

    fn replace_opcodes(&mut self, opcodes: Object) {
        self.opcodes = opcodes;
    }

    fn diagnostic(&mut self, diagnostic: String) {
        self.diagnostics.push(diagnostic);
    }
}

#[derive(Default)]
pub struct Manifest {
    structs: Object,
    enums: Object,
    opcodes: Object,
    unparsed: Vec<String>,
}

impl Manifest {
    pub fn merge(&mut self, basename: &str, file: FileProjection) {
        for (name, declaration) in file.structs {
            self.structs.entry(name).or_insert(declaration);
        }
        for (name, declaration) in file.enums {
            self.enums.entry(name).or_insert(declaration);
        }
        self.opcodes.extend(file.opcodes);
        self.unparsed.extend(
            file.diagnostics
                .into_iter()
                .map(|error| format!("{basename}: {error}")),
        );
    }

    pub fn syntax_error(&mut self, basename: &str, error: syn::Error) {
        self.unparsed
            .push(format!("{basename}: Rust syntax error: {error}"));
    }

    pub fn into_json(self) -> Value {
        json!({
            "enums": self.enums,
            "opcodes": self.opcodes,
            "structs": self.structs,
            "unparsed": self.unparsed
        })
    }
}

pub fn project_file(
    source: &str,
    wire_helpers: bool,
    selected: &[String],
) -> syn::Result<FileProjection> {
    let file = attributes::parse_file(source)?;
    let serde = SerdeAttributes::validate(&file, wire_helpers)?;
    let mut items = Vec::new();
    collect_items(&file.items, &mut items);

    let structs = conversions::index_structs(&items);
    let codecs = CodecFunctions::index(&items);

    let mut result = FileProjection::default();
    let mut helpers = attributes::SerdeProjection::new(&serde);
    let requested =
        |ident: &syn::Ident| selected.is_empty() || selected.iter().any(|name| ident == name);
    for &item in &items {
        match item {
            Item::Struct(item)
                if requested(&item.ident)
                    && (is_public(&item.vis)
                        || wire_helpers
                            && (helpers.metadata(&item.attrs).contains_key("remote")
                                || item.ident.to_string().ends_with("View"))) =>
            {
                if !manual_strings::project(item, &items, !selected.is_empty(), &mut result) {
                    structs::project_struct(item, &structs, &codecs, &serde, &mut result);
                }
            }
            Item::Enum(item)
                if requested(&item.ident)
                    && (is_public(&item.vis)
                        || wire_helpers
                            && (helpers.metadata(&item.attrs).contains_key("remote")
                                || item.ident.to_string().ends_with("View"))) =>
            {
                enums::project_enum(item, wire_helpers, &structs, &codecs, &serde, &mut result)?
            }
            Item::Mod(module) if wire_helpers && module.ident == "assertion_id" => {
                if let Some(fields) = module.content.as_ref().and_then(|(_, items)| {
                    items.iter().find_map(|item| match item {
                        Item::Struct(fields) if fields.ident == "Fields" => Some(fields),
                        _ => None,
                    })
                }) {
                    let mut codec = FileProjection::default();
                    structs::project_struct(fields, &structs, &codecs, &serde, &mut codec);
                    if let Some(shape) = codec.structs.remove("Fields") {
                        result.record_struct("AssertionId".to_owned(), shape);
                    }
                    result.diagnostics.extend(codec.diagnostics);
                }
            }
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
