//! Duplicate map keys refused inside the one typed CBOR decode.
//!
//! [`UniqueKeys`] decodes a `T` through an adapter around the CBOR
//! deserializer, and the decode fails at the second copy of a key in any
//! map, whatever type reads the map. A map read as a struct's named fields
//! refuses a field sent twice through the struct's own decoder (serde's
//! duplicate-field error, which [`is_duplicate_key`] reports as a duplicate
//! key); the adapter files and compares only the keys whose values the
//! struct skips. Every other map files and compares every key as it is
//! read. Skipped values, and the maps nested in them, are walked through
//! the same adapter.
//!
//! Two keys are the same when they are the same CBOR value: the same
//! integer however wide its head, the same text or byte string after
//! indefinite-length chunks are joined, the same float, or compound keys
//! holding the same items in the same order. An integer key and a float key
//! are never the same, nor are a text key and a byte-string key.

#![allow(unreachable_pub)]
#![allow(
    clippy::cast_possible_truncation,
    clippy::cast_sign_loss,
    clippy::inline_always
)]

use serde::de::{
    self, DeserializeSeed, Deserializer, EnumAccess, MapAccess, SeqAccess, VariantAccess, Visitor,
};
use std::fmt;

/// The message a refused duplicate carries out of the deserializer.
const DUPLICATE_KEY: &str = "duplicate map key in CBOR payload";

/// The start of serde's message for a struct field sent twice
/// (`serde::de::Error::duplicate_field`).
const DUPLICATE_FIELD: &str = "duplicate field `";

/// Whether a decode error message reports a map key sent twice.
pub fn is_duplicate_key(message: &str) -> bool {
    message == DUPLICATE_KEY || message.starts_with(DUPLICATE_FIELD)
}

/// A map holding at most this many keys is checked by a linear scan as each
/// key arrives; a larger map's keys are sorted and compared when it ends.
const LINEAR_SCAN_MAX: usize = 32;

/// `T`, decoded with every map inside it checked for a repeated key.
pub struct UniqueKeys<T>(pub T);

impl<'de, T: de::Deserialize<'de>> de::Deserialize<'de> for UniqueKeys<T> {
    #[inline]
    fn deserialize<D: Deserializer<'de>>(deserializer: D) -> Result<Self, D::Error> {
        let mut keys = KeyLog::default();
        T::deserialize(Checked {
            inner: deserializer,
            keys: &mut keys,
        })
        .map(UniqueKeys)
    }
}

/// Markers of the canonical key encoding. Each value kind has its own
/// marker, so values of different kinds never encode alike, and every
/// encoding is self-delimiting.
mod marker {
    pub const FALSE: u8 = 0;
    pub const TRUE: u8 = 1;
    pub const INTEGER: u8 = 2;
    pub const WIDE_INTEGER: u8 = 3;
    pub const BIG_UNSIGNED: u8 = 4;
    pub const FLOAT: u8 = 5;
    pub const SHORT_TEXT: u8 = 6;
    pub const TEXT: u8 = 7;
    pub const SHORT_BYTES: u8 = 8;
    pub const BYTES: u8 = 9;
    pub const NULL: u8 = 10;
    pub const SEQ: u8 = 11;
    pub const SEQ_END: u8 = 12;
    pub const MAP: u8 = 13;
    pub const MAP_END: u8 = 14;
    pub const ENUM: u8 = 15;
}

/// A key whose canonical encoding is at most this long is held whole in its
/// word: the encoding in the low bytes, its length in the top byte.
const PACKED_MAX: usize = 15;

/// Top byte of a word that holds a longer key: a fingerprint of its
/// encoding in bits 64..120 and the key's index in [`KeyLog::spans`] in the
/// low 64 bits.
const LONG: u128 = 0xFF << 120;

/// The longest text payload packed by [`pack`]: its marker and length byte
/// take two of the [`PACKED_MAX`] bytes.
const SHORT_PAYLOAD_MAX: usize = PACKED_MAX - 2;

const FINGERPRINT_BITS: u128 = ((1 << 56) - 1) << 64;

/// The word of a struct key whose encoding is longer than a word; the
/// encoding waits in [`KeyLog::pending`] until the struct reads or skips
/// the key's value.
const PENDING: u128 = 0xFE << 120;

const FILTER_MULTIPLIER: u64 = 0x9e37_79b9_7f4a_7c15;

/// Where one map's keys begin in the [`KeyLog`] stacks.
#[derive(Clone, Copy)]
struct MapStart {
    words: usize,
    spans: usize,
    bytes: usize,
}

/// The keys of every open map in one decode, innermost map last.
#[derive(Default)]
struct KeyLog {
    /// Canonical encoding of the key being read, including every item of a
    /// compound key.
    current: Vec<u8>,
    /// The whole encoding of a key read on its own when it fits a word;
    /// zero when there is none (a packed word's length byte is never zero).
    packed: u128,
    /// Keys being read: above one inside a compound key's own maps.
    reading: usize,
    /// Encoding of the last struct key longer than a word.
    pending: Vec<u8>,
    /// One word per key of each open map.
    words: Vec<u128>,
    /// Where each longer key's encoding sits in `bytes`.
    spans: Vec<(usize, usize)>,
    bytes: Vec<u8>,
}

impl KeyLog {
    /// Record a text item of the key being read.
    #[inline(always)]
    fn text(&mut self, value: &[u8]) {
        if self.reading != 0 {
            if self.alone() && value.len() <= SHORT_PAYLOAD_MAX {
                self.packed = pack(marker::SHORT_TEXT, value);
            } else {
                self.sized(marker::SHORT_TEXT, marker::TEXT, value);
            }
        }
    }

    /// Record a byte-string item of the key being read.
    #[inline(always)]
    fn bytes(&mut self, value: &[u8]) {
        if self.reading != 0 {
            self.sized(marker::SHORT_BYTES, marker::BYTES, value);
        }
    }

    /// Record an integer item of the key being read.
    #[inline(always)]
    fn integer(&mut self, value: i128) {
        if self.reading != 0 {
            match i64::try_from(value) {
                Ok(narrow) if self.alone() => {
                    self.packed =
                        u128::from(marker::INTEGER) | u128::from(narrow as u64) << 8 | 9 << 120;
                }
                Ok(narrow) => self.record(&[marker::INTEGER], &narrow.to_le_bytes()),
                Err(_) => self.record(&[marker::WIDE_INTEGER], &value.to_le_bytes()),
            }
        }
    }

    #[inline(always)]
    fn unsigned(&mut self, value: u128) {
        if self.reading != 0 {
            match i128::try_from(value) {
                Ok(value) => self.integer(value),
                Err(_) => self.record(&[marker::BIG_UNSIGNED], &value.to_le_bytes()),
            }
        }
    }

    #[inline(always)]
    fn float(&mut self, value: f64) {
        if self.reading != 0 {
            self.record(&[marker::FLOAT], &value.to_bits().to_le_bytes());
        }
    }

    /// Record a value marker of the key being read.
    #[inline(always)]
    fn mark(&mut self, marker: u8) {
        if self.reading != 0 {
            self.record(&[marker], &[]);
        }
    }

    /// The next item is the whole key, read on its own.
    #[inline(always)]
    fn alone(&self) -> bool {
        self.reading == 1 && self.packed == 0 && self.current.is_empty()
    }

    fn sized(&mut self, short: u8, long: u8, payload: &[u8]) {
        match u8::try_from(payload.len()) {
            Ok(len) => self.record(&[short, len], payload),
            Err(_) => {
                let mut header = [long; 9];
                header[1..].copy_from_slice(&(payload.len() as u64).to_le_bytes());
                self.record(&header, payload);
            }
        }
    }

    /// Append one item's encoding to the key being read; a key read on its
    /// own whose encoding fits a word goes to `packed`.
    #[inline(never)]
    fn record(&mut self, header: &[u8], payload: &[u8]) {
        let len = header.len() + payload.len();
        if self.alone() && len <= PACKED_MAX {
            let mut word = [0u8; 16];
            word[..header.len()].copy_from_slice(header);
            word[header.len()..len].copy_from_slice(payload);
            word[15] = len as u8;
            self.packed = u128::from_le_bytes(word);
            return;
        }
        self.spill();
        self.current.extend_from_slice(header);
        self.current.extend_from_slice(payload);
    }

    /// Move a packed encoding into `current`, ahead of further items.
    #[inline]
    fn spill(&mut self) {
        if self.packed != 0 {
            let packed = self.packed.to_le_bytes();
            self.current
                .extend_from_slice(&packed[..usize::from(packed[15])]);
            self.packed = 0;
        }
    }

    #[inline]
    fn open_map(&self) -> MapStart {
        MapStart {
            words: self.words.len(),
            spans: self.spans.len(),
            bytes: self.bytes.len(),
        }
    }

    #[inline]
    fn close_map(&mut self, start: MapStart) {
        self.words.truncate(start.words);
        self.spans.truncate(start.spans);
        self.bytes.truncate(start.bytes);
    }

    #[inline]
    fn begin_key(&mut self) -> usize {
        self.spill();
        self.reading += 1;
        self.current.len()
    }

    fn long_key(&self, word: u128) -> &[u8] {
        let (start, end) = self.spans[(word as u64) as usize];
        &self.bytes[start..end]
    }

    /// The word of the key read since `key_start`.
    #[inline]
    fn end_key(&mut self, key_start: usize) -> u128 {
        self.reading -= 1;
        if self.packed != 0 {
            return std::mem::take(&mut self.packed);
        }
        let word = self.word_of(key_start);
        if self.reading == 0 {
            self.current.clear();
        }
        word
    }

    /// Keep a struct key's encoding longer than a word in `pending`.
    #[inline(never)]
    fn stash(&mut self, short: u8, long: u8, payload: &[u8]) -> u128 {
        self.pending.clear();
        match u8::try_from(payload.len()) {
            Ok(len) => self.pending.extend_from_slice(&[short, len]),
            Err(_) => {
                self.pending.push(long);
                self.pending
                    .extend_from_slice(&(payload.len() as u64).to_le_bytes());
            }
        }
        self.pending.extend_from_slice(payload);
        PENDING
    }

    /// The filed form of a struct key's word.
    #[inline]
    fn settle(&mut self, word: u128) -> u128 {
        if word != PENDING {
            return word;
        }
        let word = LONG
            | (u128::from(fingerprint(&self.pending)) << 64 & FINGERPRINT_BITS)
            | self.spans.len() as u128;
        let start = self.bytes.len();
        self.bytes.extend_from_slice(&self.pending);
        self.spans.push((start, self.bytes.len()));
        word
    }

    /// File `word` under the map whose keys begin at `map`; true when the map
    /// already holds it. `filter` is the map's one-bit-per-key summary: a
    /// key whose bit is clear is not yet in it.
    #[inline]
    fn file(&mut self, map: MapStart, word: u128, filter: &mut u64) -> bool {
        let probe = if word & LONG == LONG {
            word & FINGERPRINT_BITS
        } else {
            word
        };
        let folded = (probe as u64 ^ (probe >> 64) as u64).wrapping_mul(FILTER_MULTIPLIER);
        let bit = 1u64 << (folded >> 58);
        let own = &self.words[map.words..];
        let duplicate = *filter & bit != 0
            && own.len() < LINEAR_SCAN_MAX
            && own.iter().any(|&seen| self.same_key(seen, word));
        *filter |= bit;
        self.words.push(word);
        duplicate
    }

    /// The word of the key encoded in `current` from `key_start`; a longer
    /// key's encoding is kept in `bytes`.
    #[cold]
    fn word_of(&mut self, key_start: usize) -> u128 {
        let key = &self.current[key_start..];
        if key.len() <= PACKED_MAX {
            let mut packed = [0u8; 16];
            packed[..key.len()].copy_from_slice(key);
            packed[15] = key.len() as u8;
            return u128::from_le_bytes(packed);
        }
        let word = LONG
            | (u128::from(fingerprint(key)) << 64 & FINGERPRINT_BITS)
            | self.spans.len() as u128;
        let start = self.bytes.len();
        self.bytes.extend_from_slice(key);
        self.spans.push((start, self.bytes.len()));
        word
    }

    #[inline]
    fn same_key(&self, a: u128, b: u128) -> bool {
        if a & LONG == LONG {
            same_long(a, b) && self.long_key(a) == self.long_key(b)
        } else {
            a == b
        }
    }

    /// True when the map whose keys begin at `map` holds a key twice that
    /// the per-key scan did not compare. The keys are sorted so that equal
    /// keys are neighbours, in O(n log n) comparisons whatever the keys, and
    /// the pass stops at the first equal pair.
    fn end_map(&mut self, map: MapStart) -> bool {
        if self.words.len() - map.words <= LINEAR_SCAN_MAX {
            return false;
        }
        let KeyLog {
            words,
            spans,
            bytes,
            ..
        } = self;
        let long_key = |word: u128| {
            let (start, end) = spans[(word as u64) as usize];
            &bytes[start..end]
        };
        let own = &mut words[map.words..];
        // Packed words order by value. Long words follow them, ordered by
        // fingerprint and then by encoding, so keys sharing a fingerprint are
        // ordered by their bytes too.
        own.sort_unstable_by(|&a, &b| {
            if same_long(a, b) {
                long_key(a).cmp(long_key(b))
            } else if a & LONG == LONG && b & LONG == LONG {
                (a >> 64).cmp(&(b >> 64))
            } else {
                a.cmp(&b)
            }
        });
        own.windows(2).any(|pair| {
            if same_long(pair[0], pair[1]) {
                long_key(pair[0]) == long_key(pair[1])
            } else {
                pair[0] == pair[1]
            }
        })
    }
}

/// The packed word of a short item: `marker`, the payload length, the
/// payload, and the encoding's length in the top byte. Equal to packing the
/// same encoding byte by byte.
#[inline(always)]
fn pack(marker: u8, payload: &[u8]) -> u128 {
    let len = payload.len();
    debug_assert!(len <= SHORT_PAYLOAD_MAX);
    let load = |at: usize, width: usize| -> u128 {
        let mut word = [0u8; 8];
        word[..width].copy_from_slice(&payload[at..at + width]);
        u128::from(u64::from_le_bytes(word))
    };
    // Two loads, each `width` bytes, from the front and the back; where they
    // overlap they hold the same bytes, so OR-ing them rebuilds the payload.
    let bytes = match len {
        0 => 0,
        1..=3 => {
            load(0, 1) | load(len / 2, 1) << (len / 2 * 8) | load(len - 1, 1) << ((len - 1) * 8)
        }
        4..=7 => load(0, 4) | load(len - 4, 4) << ((len - 4) * 8),
        _ => load(0, 8) | load(len - 8, 8) << ((len - 8) * 8),
    };
    u128::from(marker) | (len as u128) << 8 | bytes << 16 | ((len + 2) as u128) << 120
}

/// Both words hold longer keys with the same fingerprint.
#[inline]
fn same_long(a: u128, b: u128) -> bool {
    a & LONG == LONG && b & LONG == LONG && a & FINGERPRINT_BITS == b & FINGERPRINT_BITS
}

/// A 64-bit fingerprint of a key's canonical bytes; equal keys always share
/// one, and unequal keys sharing one are told apart by their bytes.
fn fingerprint(bytes: &[u8]) -> u64 {
    const MULTIPLIER: u64 = 0x517c_c1b7_2722_0a95;
    let step = |hash: u64, word: u64| (hash.rotate_left(5) ^ word).wrapping_mul(MULTIPLIER);
    let mut chunks = bytes.chunks_exact(8);
    let mut hash = bytes.len() as u64;
    for chunk in &mut chunks {
        let mut word = [0u8; 8];
        word.copy_from_slice(chunk);
        hash = step(hash, u64::from_le_bytes(word));
    }
    let tail = chunks.remainder();
    let mut word = [0u8; 8];
    word[..tail.len()].copy_from_slice(tail);
    step(hash, u64::from_le_bytes(word))
}

#[inline]
fn duplicate<E: de::Error>() -> E {
    E::custom(DUPLICATE_KEY)
}

/// How a map's keys are checked.
#[derive(Clone, Copy, PartialEq, Eq)]
enum Keys {
    /// Every key is filed and compared as it is read.
    All,
    /// The map holds a struct's named fields, whose visitor refuses a
    /// field it has already read. A key is filed and compared only when the
    /// struct ignores its value.
    Ignored,
}

/// The deserializer adapter: every visitor it is handed is wrapped in
/// [`Watch`].
struct Checked<'k, D> {
    inner: D,
    keys: &'k mut KeyLog,
}

impl<'k, D> Checked<'k, D> {
    #[inline]
    fn watch<V>(self, visitor: V) -> (D, Watch<'k, V>) {
        (
            self.inner,
            Watch {
                inner: visitor,
                keys: self.keys,
                mode: Keys::All,
            },
        )
    }
}

macro_rules! forward_deserialize {
    ($($method:ident)*) => {$(
        #[inline]
        fn $method<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Self::Error> {
            let (inner, visitor) = self.watch(visitor);
            inner.$method(visitor)
        }
    )*};
}

impl<'de, D: Deserializer<'de>> Deserializer<'de> for Checked<'_, D> {
    type Error = D::Error;

    forward_deserialize! {
        deserialize_any deserialize_bool
        deserialize_i8 deserialize_i16 deserialize_i32 deserialize_i64 deserialize_i128
        deserialize_u8 deserialize_u16 deserialize_u32 deserialize_u64 deserialize_u128
        deserialize_f32 deserialize_f64 deserialize_char deserialize_str deserialize_string
        deserialize_bytes deserialize_byte_buf deserialize_option deserialize_unit
        deserialize_seq deserialize_map deserialize_identifier
    }

    #[inline]
    fn deserialize_ignored_any<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, D::Error> {
        let (inner, visitor) = self.watch(visitor);
        inner.deserialize_ignored_any(visitor)
    }

    #[inline]
    fn deserialize_unit_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        let (inner, visitor) = self.watch(visitor);
        inner.deserialize_unit_struct(name, visitor)
    }

    #[inline]
    fn deserialize_newtype_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        let (inner, visitor) = self.watch(visitor);
        inner.deserialize_newtype_struct(name, visitor)
    }

    #[inline]
    fn deserialize_tuple<V: Visitor<'de>>(
        self,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        let (inner, visitor) = self.watch(visitor);
        inner.deserialize_tuple(len, visitor)
    }

    #[inline]
    fn deserialize_tuple_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        let (inner, visitor) = self.watch(visitor);
        inner.deserialize_tuple_struct(name, len, visitor)
    }

    #[inline]
    fn deserialize_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        let (inner, mut visitor) = self.watch(visitor);
        visitor.mode = Keys::Ignored;
        inner.deserialize_struct(name, fields, visitor)
    }

    #[inline]
    fn deserialize_enum<V: Visitor<'de>>(
        self,
        name: &'static str,
        variants: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        let (inner, visitor) = self.watch(visitor);
        inner.deserialize_enum(name, variants, visitor)
    }

    #[inline]
    fn is_human_readable(&self) -> bool {
        self.inner.is_human_readable()
    }
}

/// The visitor adapter: records each value while a key is being read, and
/// hands the inner visitor checked sequence, map and enum access.
struct Watch<'k, V> {
    inner: V,
    keys: &'k mut KeyLog,
    /// How the keys of a map this visitor reads are checked.
    mode: Keys,
}

macro_rules! forward_integer {
    ($($method:ident: $ty:ty => $record:ident,)*) => {$(
        #[inline]
        fn $method<E: de::Error>(self, value: $ty) -> Result<V::Value, E> {
            self.keys.$record(value.into());
            self.inner.$method(value)
        }
    )*};
}

impl<'de, V: Visitor<'de>> Visitor<'de> for Watch<'_, V> {
    type Value = V::Value;

    #[inline]
    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.inner.expecting(formatter)
    }

    #[inline]
    fn visit_bool<E: de::Error>(self, value: bool) -> Result<V::Value, E> {
        self.keys
            .mark(if value { marker::TRUE } else { marker::FALSE });
        self.inner.visit_bool(value)
    }

    forward_integer! {
        visit_i8: i8 => integer,
        visit_i16: i16 => integer,
        visit_i32: i32 => integer,
        visit_i64: i64 => integer,
        visit_i128: i128 => integer,
        visit_u8: u8 => integer,
        visit_u16: u16 => integer,
        visit_u32: u32 => integer,
        visit_u64: u64 => integer,
        visit_u128: u128 => unsigned,
        visit_f32: f32 => float,
        visit_f64: f64 => float,
    }

    #[inline]
    fn visit_char<E: de::Error>(self, value: char) -> Result<V::Value, E> {
        self.keys.text(value.encode_utf8(&mut [0; 4]).as_bytes());
        self.inner.visit_char(value)
    }

    #[inline]
    fn visit_str<E: de::Error>(self, value: &str) -> Result<V::Value, E> {
        self.keys.text(value.as_bytes());
        self.inner.visit_str(value)
    }

    #[inline]
    fn visit_borrowed_str<E: de::Error>(self, value: &'de str) -> Result<V::Value, E> {
        self.keys.text(value.as_bytes());
        self.inner.visit_borrowed_str(value)
    }

    #[inline]
    fn visit_string<E: de::Error>(self, value: String) -> Result<V::Value, E> {
        self.keys.text(value.as_bytes());
        self.inner.visit_string(value)
    }

    #[inline]
    fn visit_bytes<E: de::Error>(self, value: &[u8]) -> Result<V::Value, E> {
        self.keys.bytes(value);
        self.inner.visit_bytes(value)
    }

    #[inline]
    fn visit_borrowed_bytes<E: de::Error>(self, value: &'de [u8]) -> Result<V::Value, E> {
        self.keys.bytes(value);
        self.inner.visit_borrowed_bytes(value)
    }

    #[inline]
    fn visit_byte_buf<E: de::Error>(self, value: Vec<u8>) -> Result<V::Value, E> {
        self.keys.bytes(&value);
        self.inner.visit_byte_buf(value)
    }

    #[inline]
    fn visit_none<E: de::Error>(self) -> Result<V::Value, E> {
        self.keys.mark(marker::NULL);
        self.inner.visit_none()
    }

    #[inline]
    fn visit_unit<E: de::Error>(self) -> Result<V::Value, E> {
        self.keys.mark(marker::NULL);
        self.inner.visit_unit()
    }

    #[inline]
    fn visit_some<D: Deserializer<'de>>(self, deserializer: D) -> Result<V::Value, D::Error> {
        self.inner.visit_some(Checked {
            inner: deserializer,
            keys: self.keys,
        })
    }

    #[inline]
    fn visit_newtype_struct<D: Deserializer<'de>>(
        self,
        deserializer: D,
    ) -> Result<V::Value, D::Error> {
        self.inner.visit_newtype_struct(Checked {
            inner: deserializer,
            keys: self.keys,
        })
    }

    #[inline]
    fn visit_seq<A: SeqAccess<'de>>(self, seq: A) -> Result<V::Value, A::Error> {
        self.keys.mark(marker::SEQ);
        self.inner.visit_seq(CheckedSeq {
            inner: seq,
            keys: self.keys,
        })
    }

    #[inline]
    fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<V::Value, A::Error> {
        self.keys.mark(marker::MAP);
        let start = self.keys.open_map();
        self.inner.visit_map(CheckedMap {
            inner: map,
            keys: self.keys,
            mode: self.mode,
            start,
            filter: 0,
            last: 0,
        })
    }

    #[inline]
    fn visit_enum<A: EnumAccess<'de>>(self, data: A) -> Result<V::Value, A::Error> {
        self.keys.mark(marker::ENUM);
        self.inner.visit_enum(CheckedEnum {
            inner: data,
            keys: self.keys,
        })
    }
}

/// A value seed decoded through [`Checked`].
struct ValueSeed<'k, S> {
    seed: S,
    keys: &'k mut KeyLog,
}

impl<'de, S: DeserializeSeed<'de>> DeserializeSeed<'de> for ValueSeed<'_, S> {
    type Value = S::Value;

    #[inline]
    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<S::Value, D::Error> {
        self.seed.deserialize(Checked {
            inner: deserializer,
            keys: self.keys,
        })
    }
}

/// A map key seed: records the key into `word`.
struct KeySeed<'k, S> {
    seed: S,
    keys: &'k mut KeyLog,
    mode: Keys,
    word: &'k mut u128,
}

impl<'de, S: DeserializeSeed<'de>> DeserializeSeed<'de> for KeySeed<'_, S> {
    type Value = S::Value;

    #[inline]
    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<S::Value, D::Error> {
        let KeySeed {
            seed,
            keys,
            mode,
            word,
        } = self;
        if mode == Keys::Ignored && keys.reading == 0 {
            return seed.deserialize(FieldKey {
                inner: deserializer,
                keys,
                word,
            });
        }
        let key_start = keys.begin_key();
        let value = seed.deserialize(Checked {
            inner: deserializer,
            keys: &mut *keys,
        })?;
        *word = keys.end_key(key_start);
        Ok(value)
    }
}

/// The deserializer of a struct key outside any other key: a text or byte
/// key is captured straight into `word`; any other key is recorded as
/// [`Checked`] records it.
struct FieldKey<'k, D> {
    inner: D,
    keys: &'k mut KeyLog,
    word: &'k mut u128,
}

macro_rules! forward_field_key {
    ($($method:ident)*) => {$(
        #[inline]
        fn $method<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Self::Error> {
            let FieldKey { inner, keys, word } = self;
            let key_start = keys.begin_key();
            let value = inner.$method(Watch { inner: visitor, keys: &mut *keys, mode: Keys::All })?;
            *word = keys.end_key(key_start);
            Ok(value)
        }
    )*};
}

impl<'de, D: Deserializer<'de>> Deserializer<'de> for FieldKey<'_, D> {
    type Error = D::Error;

    #[inline]
    fn deserialize_identifier<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, D::Error> {
        let FieldKey { inner, keys, word } = self;
        inner.deserialize_identifier(FieldWatch {
            inner: visitor,
            keys,
            word,
        })
    }

    forward_field_key! {
        deserialize_any deserialize_bool
        deserialize_i8 deserialize_i16 deserialize_i32 deserialize_i64 deserialize_i128
        deserialize_u8 deserialize_u16 deserialize_u32 deserialize_u64 deserialize_u128
        deserialize_f32 deserialize_f64 deserialize_char deserialize_str deserialize_string
        deserialize_bytes deserialize_byte_buf deserialize_option deserialize_unit
        deserialize_seq deserialize_map deserialize_ignored_any
    }

    #[inline]
    fn deserialize_unit_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.generic(
            |inner, visitor| inner.deserialize_unit_struct(name, visitor),
            visitor,
        )
    }

    #[inline]
    fn deserialize_newtype_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.generic(
            |inner, visitor| inner.deserialize_newtype_struct(name, visitor),
            visitor,
        )
    }

    #[inline]
    fn deserialize_tuple<V: Visitor<'de>>(
        self,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.generic(
            |inner, visitor| inner.deserialize_tuple(len, visitor),
            visitor,
        )
    }

    #[inline]
    fn deserialize_tuple_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.generic(
            |inner, visitor| inner.deserialize_tuple_struct(name, len, visitor),
            visitor,
        )
    }

    #[inline]
    fn deserialize_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.generic(
            |inner, mut visitor| {
                visitor.mode = Keys::Ignored;
                inner.deserialize_struct(name, fields, visitor)
            },
            visitor,
        )
    }

    #[inline]
    fn deserialize_enum<V: Visitor<'de>>(
        self,
        name: &'static str,
        variants: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.generic(
            |inner, visitor| inner.deserialize_enum(name, variants, visitor),
            visitor,
        )
    }

    #[inline]
    fn is_human_readable(&self) -> bool {
        self.inner.is_human_readable()
    }
}

impl<D> FieldKey<'_, D> {
    /// Decode the key through [`Watch`], recording it as any key is.
    #[inline]
    fn generic<V, R, E>(
        self,
        decode: impl FnOnce(D, Watch<'_, V>) -> Result<R, E>,
        visitor: V,
    ) -> Result<R, E> {
        let FieldKey { inner, keys, word } = self;
        let key_start = keys.begin_key();
        let value = decode(
            inner,
            Watch {
                inner: visitor,
                keys: &mut *keys,
                mode: Keys::All,
            },
        )?;
        *word = keys.end_key(key_start);
        Ok(value)
    }
}

/// The visitor of a struct key's identifier: a text or byte key is
/// captured into `word`, anything else is recorded as [`Watch`] records it.
struct FieldWatch<'k, V> {
    inner: V,
    keys: &'k mut KeyLog,
    word: &'k mut u128,
}

impl<V> FieldWatch<'_, V> {
    #[inline]
    fn capture(&mut self, short: u8, long: u8, payload: &[u8]) {
        *self.word = if payload.len() <= SHORT_PAYLOAD_MAX {
            pack(short, payload)
        } else {
            self.keys.stash(short, long, payload)
        };
    }

    /// The generic path for any other item.
    #[inline]
    fn generic<R, E>(self, visit: impl FnOnce(Watch<'_, V>) -> Result<R, E>) -> Result<R, E> {
        let FieldWatch { inner, keys, word } = self;
        let key_start = keys.begin_key();
        let value = visit(Watch {
            inner,
            keys: &mut *keys,
            mode: Keys::All,
        })?;
        *word = keys.end_key(key_start);
        Ok(value)
    }
}

macro_rules! forward_field_visit {
    ($($method:ident: $ty:ty,)*) => {$(
        #[inline]
        fn $method<E: de::Error>(self, value: $ty) -> Result<V::Value, E> {
            self.generic(|watch| watch.$method(value))
        }
    )*};
}

impl<'de, V: Visitor<'de>> Visitor<'de> for FieldWatch<'_, V> {
    type Value = V::Value;

    #[inline]
    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.inner.expecting(formatter)
    }

    #[inline]
    fn visit_str<E: de::Error>(mut self, value: &str) -> Result<V::Value, E> {
        self.capture(marker::SHORT_TEXT, marker::TEXT, value.as_bytes());
        self.inner.visit_str(value)
    }

    #[inline]
    fn visit_borrowed_str<E: de::Error>(mut self, value: &'de str) -> Result<V::Value, E> {
        self.capture(marker::SHORT_TEXT, marker::TEXT, value.as_bytes());
        self.inner.visit_borrowed_str(value)
    }

    #[inline]
    fn visit_string<E: de::Error>(mut self, value: String) -> Result<V::Value, E> {
        self.capture(marker::SHORT_TEXT, marker::TEXT, value.as_bytes());
        self.inner.visit_string(value)
    }

    #[inline]
    fn visit_bytes<E: de::Error>(mut self, value: &[u8]) -> Result<V::Value, E> {
        self.capture(marker::SHORT_BYTES, marker::BYTES, value);
        self.inner.visit_bytes(value)
    }

    #[inline]
    fn visit_borrowed_bytes<E: de::Error>(mut self, value: &'de [u8]) -> Result<V::Value, E> {
        self.capture(marker::SHORT_BYTES, marker::BYTES, value);
        self.inner.visit_borrowed_bytes(value)
    }

    #[inline]
    fn visit_byte_buf<E: de::Error>(mut self, value: Vec<u8>) -> Result<V::Value, E> {
        self.capture(marker::SHORT_BYTES, marker::BYTES, &value);
        self.inner.visit_byte_buf(value)
    }

    forward_field_visit! {
        visit_bool: bool,
        visit_i8: i8,
        visit_i16: i16,
        visit_i32: i32,
        visit_i64: i64,
        visit_i128: i128,
        visit_u8: u8,
        visit_u16: u16,
        visit_u32: u32,
        visit_u64: u64,
        visit_u128: u128,
        visit_f32: f32,
        visit_f64: f64,
        visit_char: char,
    }

    #[inline]
    fn visit_none<E: de::Error>(self) -> Result<V::Value, E> {
        self.generic(|watch| watch.visit_none())
    }

    #[inline]
    fn visit_unit<E: de::Error>(self) -> Result<V::Value, E> {
        self.generic(|watch| watch.visit_unit())
    }

    #[inline]
    fn visit_some<D: Deserializer<'de>>(self, deserializer: D) -> Result<V::Value, D::Error> {
        self.generic(|watch| watch.visit_some(deserializer))
    }

    #[inline]
    fn visit_newtype_struct<D: Deserializer<'de>>(
        self,
        deserializer: D,
    ) -> Result<V::Value, D::Error> {
        self.generic(|watch| watch.visit_newtype_struct(deserializer))
    }

    #[inline]
    fn visit_seq<A: SeqAccess<'de>>(self, seq: A) -> Result<V::Value, A::Error> {
        self.generic(|watch| watch.visit_seq(seq))
    }

    #[inline]
    fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<V::Value, A::Error> {
        self.generic(|watch| watch.visit_map(map))
    }

    #[inline]
    fn visit_enum<A: EnumAccess<'de>>(self, data: A) -> Result<V::Value, A::Error> {
        self.generic(|watch| watch.visit_enum(data))
    }
}

struct CheckedSeq<'k, A> {
    inner: A,
    keys: &'k mut KeyLog,
}

impl<'de, A: SeqAccess<'de>> SeqAccess<'de> for CheckedSeq<'_, A> {
    type Error = A::Error;

    #[inline]
    fn next_element<T: de::Deserialize<'de>>(&mut self) -> Result<Option<T>, A::Error> {
        self.next_element_seed(std::marker::PhantomData)
    }

    #[inline]
    fn next_element_seed<T: DeserializeSeed<'de>>(
        &mut self,
        seed: T,
    ) -> Result<Option<T::Value>, A::Error> {
        let element = self.inner.next_element_seed(ValueSeed {
            seed,
            keys: &mut *self.keys,
        })?;
        if element.is_none() {
            self.keys.mark(marker::SEQ_END);
        }
        Ok(element)
    }

    #[inline]
    fn size_hint(&self) -> Option<usize> {
        self.inner.size_hint()
    }
}

/// Map access whose keys are checked; the map's filed keys are dropped
/// when it is.
struct CheckedMap<'k, A> {
    inner: A,
    keys: &'k mut KeyLog,
    mode: Keys,
    start: MapStart,
    filter: u64,
    /// The word of the key last read.
    last: u128,
}

impl<'de, A: MapAccess<'de>> MapAccess<'de> for CheckedMap<'_, A> {
    type Error = A::Error;

    #[inline]
    fn next_key<K: de::Deserialize<'de>>(&mut self) -> Result<Option<K>, A::Error> {
        self.next_key_seed(std::marker::PhantomData)
    }

    #[inline]
    fn next_value<T: de::Deserialize<'de>>(&mut self) -> Result<T, A::Error> {
        self.next_value_seed(std::marker::PhantomData)
    }

    #[inline]
    fn next_key_seed<K: DeserializeSeed<'de>>(
        &mut self,
        seed: K,
    ) -> Result<Option<K::Value>, A::Error> {
        let key = self.inner.next_key_seed(KeySeed {
            seed,
            keys: &mut *self.keys,
            mode: self.mode,
            word: &mut self.last,
        })?;
        match key {
            Some(_) if self.mode == Keys::All => {
                if self.keys.file(self.start, self.last, &mut self.filter) {
                    return Err(duplicate());
                }
            }
            Some(_) => {}
            None => {
                if self.keys.end_map(self.start) {
                    return Err(duplicate());
                }
                self.keys.mark(marker::MAP_END);
            }
        }
        Ok(key)
    }

    #[inline]
    fn next_value_seed<T: DeserializeSeed<'de>>(&mut self, seed: T) -> Result<T::Value, A::Error> {
        match self.mode {
            Keys::All => self.inner.next_value_seed(ValueSeed {
                seed,
                keys: &mut *self.keys,
            }),
            Keys::Ignored => self.inner.next_value_seed(FieldValueSeed {
                seed,
                keys: &mut *self.keys,
                map: self.start,
                filter: &mut self.filter,
                word: self.last,
            }),
        }
    }

    #[inline]
    fn size_hint(&self) -> Option<usize> {
        self.inner.size_hint()
    }
}

impl<A> Drop for CheckedMap<'_, A> {
    #[inline]
    fn drop(&mut self) {
        self.keys.close_map(self.start);
    }
}

/// The value seed of a struct field.
struct FieldValueSeed<'k, S> {
    seed: S,
    keys: &'k mut KeyLog,
    map: MapStart,
    filter: &'k mut u64,
    /// The field's key.
    word: u128,
}

impl<'de, S: DeserializeSeed<'de>> DeserializeSeed<'de> for FieldValueSeed<'_, S> {
    type Value = S::Value;

    #[inline]
    fn deserialize<D: Deserializer<'de>>(self, deserializer: D) -> Result<S::Value, D::Error> {
        let FieldValueSeed {
            seed,
            keys,
            map,
            filter,
            word,
        } = self;
        seed.deserialize(FieldValue {
            inner: Checked {
                inner: deserializer,
                keys,
            },
            map,
            filter,
            word,
        })
    }
}

/// The deserializer of a struct field's value. A struct skips the value of
/// a key it does not know; that key is filed and compared when it does.
struct FieldValue<'k, D> {
    inner: Checked<'k, D>,
    map: MapStart,
    filter: &'k mut u64,
    word: u128,
}

macro_rules! forward_field_value {
    ($($method:ident)*) => {$(
        #[inline]
        fn $method<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Self::Error> {
            self.inner.$method(visitor)
        }
    )*};
}

impl<'de, D: Deserializer<'de>> Deserializer<'de> for FieldValue<'_, D> {
    type Error = D::Error;

    forward_field_value! {
        deserialize_any deserialize_bool
        deserialize_i8 deserialize_i16 deserialize_i32 deserialize_i64 deserialize_i128
        deserialize_u8 deserialize_u16 deserialize_u32 deserialize_u64 deserialize_u128
        deserialize_f32 deserialize_f64 deserialize_char deserialize_str deserialize_string
        deserialize_bytes deserialize_byte_buf deserialize_option deserialize_unit
        deserialize_seq deserialize_map deserialize_identifier
    }

    #[inline]
    fn deserialize_ignored_any<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, D::Error> {
        let FieldValue {
            inner,
            map,
            filter,
            word,
        } = self;
        let word = inner.keys.settle(word);
        if inner.keys.file(map, word, filter) {
            return Err(duplicate());
        }
        inner.deserialize_ignored_any(visitor)
    }

    #[inline]
    fn deserialize_unit_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.inner.deserialize_unit_struct(name, visitor)
    }

    #[inline]
    fn deserialize_newtype_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.inner.deserialize_newtype_struct(name, visitor)
    }

    #[inline]
    fn deserialize_tuple<V: Visitor<'de>>(
        self,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.inner.deserialize_tuple(len, visitor)
    }

    #[inline]
    fn deserialize_tuple_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.inner.deserialize_tuple_struct(name, len, visitor)
    }

    #[inline]
    fn deserialize_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.inner.deserialize_struct(name, fields, visitor)
    }

    #[inline]
    fn deserialize_enum<V: Visitor<'de>>(
        self,
        name: &'static str,
        variants: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, D::Error> {
        self.inner.deserialize_enum(name, variants, visitor)
    }

    #[inline]
    fn is_human_readable(&self) -> bool {
        self.inner.is_human_readable()
    }
}

struct CheckedEnum<'k, A> {
    inner: A,
    keys: &'k mut KeyLog,
}

impl<'de, 'k, A: EnumAccess<'de>> EnumAccess<'de> for CheckedEnum<'k, A> {
    type Error = A::Error;
    type Variant = CheckedVariant<'k, A::Variant>;

    #[inline]
    fn variant_seed<T: DeserializeSeed<'de>>(
        self,
        seed: T,
    ) -> Result<(T::Value, Self::Variant), A::Error> {
        let CheckedEnum { inner, keys } = self;
        let (value, variant) = inner.variant_seed(ValueSeed {
            seed,
            keys: &mut *keys,
        })?;
        Ok((
            value,
            CheckedVariant {
                inner: variant,
                keys,
            },
        ))
    }
}

struct CheckedVariant<'k, A> {
    inner: A,
    keys: &'k mut KeyLog,
}

impl<'de, A: VariantAccess<'de>> VariantAccess<'de> for CheckedVariant<'_, A> {
    type Error = A::Error;

    #[inline]
    fn unit_variant(self) -> Result<(), A::Error> {
        self.inner.unit_variant()
    }

    #[inline]
    fn newtype_variant_seed<T: DeserializeSeed<'de>>(self, seed: T) -> Result<T::Value, A::Error> {
        self.inner.newtype_variant_seed(ValueSeed {
            seed,
            keys: self.keys,
        })
    }

    #[inline]
    fn tuple_variant<V: Visitor<'de>>(self, len: usize, visitor: V) -> Result<V::Value, A::Error> {
        self.inner.tuple_variant(
            len,
            Watch {
                inner: visitor,
                keys: self.keys,
                mode: Keys::All,
            },
        )
    }

    #[inline]
    fn struct_variant<V: Visitor<'de>>(
        self,
        fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, A::Error> {
        self.inner.struct_variant(
            fields,
            Watch {
                inner: visitor,
                keys: self.keys,
                mode: Keys::Ignored,
            },
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_packed_text_key_matches_its_encoding_packed_byte_by_byte() {
        let text = b"abcdefghijklm";
        for len in 0..=SHORT_PAYLOAD_MAX {
            let payload = &text[..len];
            let mut by_bytes = KeyLog {
                reading: 2,
                ..KeyLog::default()
            };
            by_bytes.sized(marker::SHORT_TEXT, marker::TEXT, payload);
            let mut word = [0u8; 16];
            word[..by_bytes.current.len()].copy_from_slice(&by_bytes.current);
            word[15] = by_bytes.current.len() as u8;
            assert_eq!(
                pack(marker::SHORT_TEXT, payload),
                u128::from_le_bytes(word),
                "{len}"
            );
        }
    }

    #[test]
    fn a_packed_integer_key_matches_its_encoding_packed_byte_by_byte() {
        for value in [0i64, 1, -1, 255, i64::MIN, i64::MAX] {
            let mut alone = KeyLog {
                reading: 1,
                ..KeyLog::default()
            };
            alone.integer(value.into());
            let mut by_bytes = KeyLog {
                reading: 1,
                current: vec![marker::NULL],
                ..KeyLog::default()
            };
            by_bytes.integer(value.into());
            let mut word = [0u8; 16];
            word[..9].copy_from_slice(&by_bytes.current[1..]);
            word[15] = 9;
            assert_eq!(alone.packed, u128::from_le_bytes(word), "{value}");
        }
    }
}
