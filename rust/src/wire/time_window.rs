//! The said-at window a RECALL may carry.

use serde::{Deserialize, Serialize};

/// When the memories a RECALL asks about were said, in one of two forms.
///
/// - **Range**: `from_unix_nanos` (inclusive) and/or `until_unix_nanos`
///   (exclusive), with no `reference_unix_nanos`. The window is exactly this
///   range; numeric dates in the cue are not read.
/// - **Reference**: only `reference_unix_nanos`, the instant the question is
///   asked at. The window is formed from the numeric dates the cue writes, and
///   a date written without a year is placed at its latest occurrence on or
///   before the reference.
///
/// With no window, numeric dates the cue writes with a year still form one. The
/// window raises the memories said inside it in the ranking and never removes a
/// memory. Brain refuses `InvalidArgument` a window naming neither form, both
/// forms, or a `from_unix_nanos` not before `until_unix_nanos`.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq, Serialize, Deserialize)]
#[serde(deny_unknown_fields)]
pub struct RecallTimeWindowWire {
    /// Inclusive lower bound in signed Unix nanoseconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub from_unix_nanos: Option<i64>,
    /// Exclusive upper bound in signed Unix nanoseconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub until_unix_nanos: Option<i64>,
    /// The instant the question is asked at, in signed Unix nanoseconds.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reference_unix_nanos: Option<i64>,
}

impl RecallTimeWindowWire {
    /// Memories said in `[from, until)`; either end may be open.
    #[must_use]
    pub const fn range(from_unix_nanos: Option<i64>, until_unix_nanos: Option<i64>) -> Self {
        Self {
            from_unix_nanos,
            until_unix_nanos,
            reference_unix_nanos: None,
        }
    }

    /// The window the cue's own dates name, read as asked at `reference`.
    #[must_use]
    pub const fn reference(reference_unix_nanos: i64) -> Self {
        Self {
            from_unix_nanos: None,
            until_unix_nanos: None,
            reference_unix_nanos: Some(reference_unix_nanos),
        }
    }
}
