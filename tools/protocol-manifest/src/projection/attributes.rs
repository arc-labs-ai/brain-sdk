mod arguments;
mod validate;

use std::collections::HashMap;

use serde_json::Value;
use syn::{Attribute, Fields, LitStr};

use self::arguments::{ArgumentValue, SerdeArgument, SerdeAttribute};
pub use self::validate::{parse_file, SerdeAttributes};
use super::{conversions::CONVERSION_KEYS, Object};

pub struct SerdeProjection<'a> {
    attributes: &'a SerdeAttributes<'a>,
    refusal: Option<String>,
    with_literals: HashMap<usize, LitStr>,
}

impl<'a> SerdeProjection<'a> {
    pub fn new(attributes: &'a SerdeAttributes<'a>) -> Self {
        Self {
            attributes,
            refusal: None,
            with_literals: HashMap::new(),
        }
    }

    pub fn metadata(&mut self, attrs: &'a [Attribute]) -> Object {
        let mut metadata = Object::new();
        for attr in attrs {
            match self.attributes.get(attr) {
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
        let key = argument.key();
        let conversion = CONVERSION_KEYS.contains(&key);
        let value = match argument.value() {
            ArgumentValue::Flag
                if matches!(key, "default" | "skip" | "transparent" | "untagged") =>
            {
                Value::Bool(true)
            }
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

    pub fn fields(&mut self, fields: &'a Fields) -> Vec<Object> {
        fields
            .iter()
            .map(|field| self.metadata(&field.attrs))
            .collect()
    }

    pub fn refusal(self) -> Option<String> {
        self.refusal
    }

    pub fn with_literals(&self) -> &HashMap<usize, LitStr> {
        &self.with_literals
    }
}
