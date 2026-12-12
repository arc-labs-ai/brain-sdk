mod attributes;
mod conversions;
mod enums;
mod opcodes;
mod structs;
mod types;

use self::attributes::SerdeAttributes;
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

pub fn project_file(source: &str) -> syn::Result<FileProjection> {
    let file = attributes::parse_file(source)?;
    let serde = SerdeAttributes::validate(&file)?;
    let mut items = Vec::new();
    collect_items(&file.items, &mut items);

    let structs = conversions::index_structs(&items);

    let mut result = FileProjection::default();
    for item in items {
        match item {
            Item::Struct(item) if is_public(&item.vis) => {
                structs::project_struct(item, &structs, &serde, &mut result)
            }
            Item::Enum(item) if is_public(&item.vis) => {
                enums::project_enum(item, &structs, &serde, &mut result)?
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
