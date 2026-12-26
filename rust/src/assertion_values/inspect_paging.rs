//! Opaque continuations and typed row selectors for MEMORY_INSPECT.

use std::{collections::BTreeMap, fmt};

use serde::{de, Deserialize, Deserializer, Serialize, Serializer};

use super::{
    AdmissionDiagnostic, AdmitReceiptRowView, AdmitReceiptView, AssertionInspectRow,
    AssertionInspectView, AssertionReadError, BoundedRows, ComposeReceiptRowView,
    ComposeReceiptView, DetectReceiptView, DetectedSpanView, SlotDowngradeView,
    ASSERTION_INSPECT_MAX_ROWS,
};

#[derive(Clone, Copy, Debug, Eq, Ord, PartialEq, PartialOrd, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum InspectCollectionKey {
    Assertions,
    DetectFindings,
    ComposeUsed,
    ComposeUnused,
    ComposeOutcomes,
    AdmitOutcomes,
    AdmitDowngrades,
    AdmitDiagnostics,
}

pub type InspectCursors = BTreeMap<InspectCollectionKey, InspectCursor>;

/// An opaque byte string issued by Brain for the next page of one collection.
#[derive(Clone, Copy, Debug, Eq, Hash, PartialEq)]
pub struct InspectCursor([u8; 52]);

impl InspectCursor {
    #[must_use]
    pub const fn new(bytes: [u8; 52]) -> Self {
        Self(bytes)
    }

    #[must_use]
    pub const fn as_bytes(&self) -> &[u8; 52] {
        &self.0
    }
}

impl Serialize for InspectCursor {
    fn serialize<S: Serializer>(&self, serializer: S) -> Result<S::Ok, S::Error> {
        serializer.serialize_bytes(self.as_bytes())
    }
}

impl<'de> Deserialize<'de> for InspectCursor {
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        struct CursorVisitor;

        impl de::Visitor<'_> for CursorVisitor {
            type Value = InspectCursor;

            fn expecting(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
                f.write_str("a 52-byte inspect cursor")
            }

            fn visit_bytes<E: de::Error>(self, bytes: &[u8]) -> Result<InspectCursor, E> {
                bytes
                    .try_into()
                    .map(InspectCursor::new)
                    .map_err(|_| E::invalid_length(bytes.len(), &self))
            }
        }

        deserializer.deserialize_bytes(CursorVisitor)
    }
}

/// One page from a single collection in the memory's inspected publication.
#[derive(Clone, Debug, Eq, PartialEq, Serialize, Deserialize)]
#[serde(try_from = "PageFields<T>", bound(deserialize = "T: Deserialize<'de>"))]
pub struct InspectPage<T> {
    rows: BoundedRows<T, ASSERTION_INSPECT_MAX_ROWS>,
    total: u32,
    #[serde(skip_serializing_if = "Option::is_none")]
    next: Option<InspectCursor>,
}

impl<T> InspectPage<T> {
    pub fn new(
        rows: Vec<T>,
        total: u32,
        next: Option<InspectCursor>,
    ) -> Result<Self, AssertionReadError> {
        let rows = BoundedRows::new(rows)?;
        let partial = rows.is_truncated(total)?;
        if (rows.0.is_empty() && partial) || (next.is_some() && !partial) {
            return Err(AssertionReadError::Page);
        }
        Ok(Self { rows, total, next })
    }

    #[must_use]
    pub fn rows(&self) -> &[T] {
        &self.rows.0
    }

    #[must_use]
    pub fn into_rows(self) -> Vec<T> {
        self.rows.0
    }

    #[must_use]
    pub const fn total(&self) -> u32 {
        self.total
    }

    #[must_use]
    pub const fn next(&self) -> Option<InspectCursor> {
        self.next
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct PageFields<T> {
    rows: BoundedRows<T, ASSERTION_INSPECT_MAX_ROWS>,
    total: u32,
    next: Option<InspectCursor>,
}

impl<T> TryFrom<PageFields<T>> for InspectPage<T> {
    type Error = AssertionReadError;

    fn try_from(fields: PageFields<T>) -> Result<Self, Self::Error> {
        Self::new(fields.rows.0, fields.total, fields.next)
    }
}

/// Selects a collection and carries its concrete row type.
#[derive(Debug)]

pub struct InspectCollection<T> {
    key: InspectCollectionKey,
    page: fn(AssertionInspectView) -> Option<InspectPage<T>>,
}

impl<T> InspectCollection<T> {
    #[must_use]
    pub const fn key(&self) -> InspectCollectionKey {
        self.key
    }

    #[must_use]
    pub fn take_page(&self, view: AssertionInspectView) -> Option<InspectPage<T>> {
        (self.page)(view)
    }
}

impl InspectCollection<AssertionInspectRow> {
    pub const ASSERTIONS: Self = Self {
        key: InspectCollectionKey::Assertions,
        page: |view| Some(view.assertions),
    };
}

impl InspectCollection<DetectedSpanView> {
    pub const DETECT_FINDINGS: Self = Self {
        key: InspectCollectionKey::DetectFindings,
        page: |view| match view.receipt?.detect {
            DetectReceiptView::Completed { findings } => Some(findings),
            _ => None,
        },
    };
}

impl InspectCollection<u32> {
    pub const COMPOSE_USED: Self = Self {
        key: InspectCollectionKey::ComposeUsed,
        page: |view| match view.receipt?.compose {
            ComposeReceiptView::Completed { used, .. } => Some(used),
            _ => None,
        },
    };

    pub const COMPOSE_UNUSED: Self = Self {
        key: InspectCollectionKey::ComposeUnused,
        page: |view| match view.receipt?.compose {
            ComposeReceiptView::Completed { unused, .. } => Some(unused),
            _ => None,
        },
    };
}

impl InspectCollection<ComposeReceiptRowView> {
    pub const COMPOSE_OUTCOMES: Self = Self {
        key: InspectCollectionKey::ComposeOutcomes,
        page: |view| match view.receipt?.compose {
            ComposeReceiptView::Completed { outcomes, .. } => Some(outcomes),
            _ => None,
        },
    };
}

impl InspectCollection<AdmitReceiptRowView> {
    pub const ADMIT_OUTCOMES: Self = Self {
        key: InspectCollectionKey::AdmitOutcomes,
        page: |view| match view.receipt?.admit {
            AdmitReceiptView::Completed { outcomes, .. } => Some(outcomes),
            _ => None,
        },
    };
}

impl InspectCollection<SlotDowngradeView> {
    pub const ADMIT_DOWNGRADES: Self = Self {
        key: InspectCollectionKey::AdmitDowngrades,
        page: |view| match view.receipt?.admit {
            AdmitReceiptView::Completed { downgrades, .. } => Some(downgrades),
            _ => None,
        },
    };
}

impl InspectCollection<AdmissionDiagnostic> {
    pub const ADMIT_DIAGNOSTICS: Self = Self {
        key: InspectCollectionKey::AdmitDiagnostics,
        page: |view| match view.receipt?.admit {
            AdmitReceiptView::Completed { diagnostics, .. } => Some(diagnostics),
            _ => None,
        },
    };
}
