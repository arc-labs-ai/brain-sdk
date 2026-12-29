use std::{fmt, str::FromStr};

use serde::{Deserialize, Serialize};

/// A bounded field location in one compose response.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "Box<str>")]
pub struct FactFieldPath(Box<str>);

/// The path is outside the compose response's field and index grammar.
#[derive(Clone, Copy, Debug, Eq, PartialEq, thiserror::Error)]
#[error("invalid compose fact field path")]
pub struct InvalidFactFieldPath;

impl FactFieldPath {
    #[must_use]
    pub fn as_str(&self) -> &str {
        &self.0
    }
}

impl fmt::Display for FactFieldPath {
    fn fmt(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        formatter.write_str(self.as_str())
    }
}

impl FromStr for FactFieldPath {
    type Err = InvalidFactFieldPath;

    fn from_str(text: &str) -> Result<Self, Self::Err> {
        validate(text)?;
        Ok(Self(text.into()))
    }
}

impl TryFrom<Box<str>> for FactFieldPath {
    type Error = InvalidFactFieldPath;

    fn try_from(text: Box<str>) -> Result<Self, Self::Error> {
        validate(&text)?;
        Ok(Self(text))
    }
}

fn split_index(text: &str) -> Option<(u16, &str)> {
    let (digits, tail) = text.strip_prefix('[')?.split_once(']')?;
    if (digits.len() > 1 && digits.starts_with('0'))
        || !digits.bytes().all(|byte| byte.is_ascii_digit())
    {
        return None;
    }
    Some((digits.parse().ok()?, tail))
}

fn validate(text: &str) -> Result<(), InvalidFactFieldPath> {
    let (fact, tail) = text
        .strip_prefix("facts")
        .and_then(split_index)
        .ok_or(InvalidFactFieldPath)?;
    if fact >= 512 {
        return Err(InvalidFactFieldPath);
    }
    let valid = match tail {
        ""
        | ".id"
        | ".quote"
        | ".predicate"
        | ".roles"
        | ".circumstances"
        | ".polarity"
        | ".modality"
        | ".recurrence"
        | ".time"
        | ".source"
        | ".basis"
        | ".links"
        | ".property"
        | ".value_time"
        | ".speech_act"
        | ".holding"
        | ".predicate.base_form"
        | ".predicate.definition"
        | ".predicate.symmetric"
        | ".predicate.text"
        | ".predicate.known"
        | ".property.name"
        | ".property.values"
        | ".property.known"
        | ".time.value"
        | ".time.precision"
        | ".time.anchor"
        | ".time.quote"
        | ".time.rule"
        | ".time.approximate"
        | ".value_time.value"
        | ".value_time.precision"
        | ".value_time.quote"
        | ".value_time.rule"
        | ".value_time.approximate"
        | ".source.who"
        | ".source.relayed_by" => true,
        _ => {
            let bracket = tail.find('[').ok_or(InvalidFactFieldPath)?;
            let (field, indexed) = tail.split_at(bracket);
            let (_, rest) = split_index(indexed).ok_or(InvalidFactFieldPath)?;
            matches!(
                (field, rest),
                (
                    ".roles",
                    "" | ".role"
                        | ".quote"
                        | ".value"
                        | ".name"
                        | ".description"
                        | ".kind"
                        | ".ref"
                        | ".holder"
                        | ".class"
                        | ".quantity"
                        | ".flag"
                        | ".known"
                        | ".identity"
                        | ".members"
                        | ".same_as"
                ) | (
                    ".circumstances",
                    "" | ".kind" | ".quote" | ".value" | ".quantity"
                ) | (".links", "" | ".relation" | ".target")
            )
        }
    };
    valid.then_some(()).ok_or(InvalidFactFieldPath)
}
