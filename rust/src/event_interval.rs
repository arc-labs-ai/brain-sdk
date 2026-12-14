//! Half-open event windows.
#![allow(missing_docs)]

/// A nonempty half-open range of Unix nanoseconds.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct EventInterval {
    start_unix_nanos: u64,
    end_unix_nanos: u64,
}

impl EventInterval {
    pub fn new(start_unix_nanos: u64, end_unix_nanos: u64) -> Result<Self, &'static str> {
        if start_unix_nanos >= end_unix_nanos {
            return Err("event interval start must precede its end");
        }
        Ok(Self {
            start_unix_nanos,
            end_unix_nanos,
        })
    }
    #[must_use]
    pub const fn start_unix_nanos(self) -> u64 {
        self.start_unix_nanos
    }

    #[must_use]
    pub const fn end_unix_nanos(self) -> u64 {
        self.end_unix_nanos
    }
}
