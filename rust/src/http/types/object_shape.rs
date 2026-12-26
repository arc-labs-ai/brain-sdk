//! HTTP response objects decode from JSON objects only; a positional array in
//! place of a struct, a struct variant, or an internally tagged or untagged
//! enum is refused.
//!
//! Every type the HTTP tier decodes is declared through [`http_object!`] (or,
//! when decoding ends in a validating conversion, [`validated_by!`]). The
//! macro is the only place a `Deserialize` impl comes from: the declared type
//! gets `Deserialize` through `#[serde(from = "Checked<Self>")]`, and the field
//! decoding is derived on a private mirror whose decoder runs through
//! [`ObjectOnly`]. No unchecked decoder is reachable from outside the macro's
//! expansion. Every type enforces its own shape, so the rule holds at every
//! depth, including inside tagged and untagged enums and `flatten`.
//!
//! A reused wire DTO declares its own `Deserialize`; each HTTP field holding
//! one decodes through [`wire`], which applies the rule to the whole value.

use serde::de::{
    self, DeserializeSeed, Deserializer, EnumAccess, MapAccess, SeqAccess, Unexpected,
    VariantAccess, Visitor,
};
use serde::Deserialize;
use std::fmt;

/// Declares one HTTP type and its object-checked `Deserialize` impl.
///
/// The item is emitted as written, plus `#[derive(Deserialize)]` and
/// `#[serde(from = "object_shape::Checked<Self>")]`. Its serde attributes are
/// repeated on a private mirror that derives the field decoding with
/// `#[serde(remote)]`; the mirror's decoder is private to the expansion and is
/// only ever called through [`ObjectOnly`].
macro_rules! http_object {
    (
        $(#[$attr:meta])*
        $vis:vis $kind:ident $name:ident < $($param:ident $(= $default:ty)?),+ $(,)? > $body:tt
    ) => {
        http_object!(@emit [$(#[$attr])*] [$vis $kind] $name
            [$($param $(= $default)?),+] [$($param),+] $body);
    };
    (
        $(#[$attr:meta])*
        $vis:vis $kind:ident $name:ident $body:tt
    ) => {
        http_object!(@emit [$(#[$attr])*] [$vis $kind] $name [] [] $body);
    };
    (@emit [$($attr:tt)*] [$($head:tt)*] $name:ident [$($generics:tt)*] [$($param:ident),*] $body:tt) => {
        #[derive(::serde::Deserialize)]
        $($attr)*
        #[serde(from = "object_shape::Checked<Self>")]
        $($head)* $name<$($generics)*> $body

        #[allow(dead_code, unreachable_pub, missing_docs)]
        const _: () = {
            type Remote<$($param),*> = $name<$($param),*>;

            #[derive(::serde::Deserialize)]
            $($attr)*
            #[serde(remote = "Remote")]
            $($head)* Mirror<$($generics)*> $body

            impl<'de, $($param: ::serde::Deserialize<'de>),*> ::serde::Deserialize<'de>
                for object_shape::Checked<$name<$($param),*>>
            {
                fn deserialize<D: ::serde::Deserializer<'de>>(
                    decoder: D,
                ) -> ::core::result::Result<Self, D::Error> {
                    Mirror::deserialize(object_shape::ObjectOnly::new(decoder))
                        .map(object_shape::Checked)
                }
            }

            impl<$($param),*> ::core::convert::From<object_shape::Checked<$name<$($param),*>>>
                for $name<$($param),*>
            {
                fn from(checked: object_shape::Checked<Self>) -> Self {
                    checked.0
                }
            }

            impl<$($param),*> object_shape::ObjectChecked for $name<$($param),*> {}
        };
    };
}

/// Implements `Deserialize` for a type that decodes as an [`http_object!`]
/// type and is then built from it with `TryFrom`; a failed conversion is a
/// decode error carrying the conversion's message.
macro_rules! validated_by {
    ($name:ident $(<$($param:ident),+>)? => $fields:ty) => {
        impl<'de $($(, $param: ::serde::Deserialize<'de>)+)?> ::serde::Deserialize<'de>
            for $name $(<$($param),+>)?
        {
            fn deserialize<D: ::serde::Deserializer<'de>>(
                decoder: D,
            ) -> ::core::result::Result<Self, D::Error> {
                object_shape::validated::<$fields, Self, D>(decoder)
            }
        }
    };
}

/// A value decoded through its type's object check. Only [`http_object!`]
/// builds one.
#[allow(unreachable_pub)]
#[derive(Debug)]
pub struct Checked<T>(pub T);

/// Marks a type whose `Deserialize` impl comes from [`http_object!`].
#[allow(unreachable_pub)]
pub trait ObjectChecked {}

/// Decodes `F`, an object-checked type, and converts it into `T`.
#[allow(unreachable_pub)]
pub fn validated<'de, F, T, D>(decoder: D) -> Result<T, D::Error>
where
    F: ObjectChecked + Deserialize<'de>,
    T: TryFrom<F>,
    T::Error: fmt::Display,
    D: Deserializer<'de>,
{
    T::try_from(F::deserialize(decoder)?).map_err(de::Error::custom)
}

/// Decodes a reused wire DTO with the object rule applied to the whole value:
/// no struct, struct variant, or internally tagged or untagged enum anywhere
/// inside it decodes from a positional array. Inside such a value an
/// internally tagged or untagged enum never holds a sequence.
#[allow(unreachable_pub)]
pub fn wire<'de, D, T>(decoder: D) -> Result<T, D::Error>
where
    D: Deserializer<'de>,
    T: Deserialize<'de>,
{
    T::deserialize(Deep(decoder))
}

/// A deserializer that refuses a positional array where an object is
/// expected: a struct, a struct variant, or an internally tagged or untagged
/// enum. Every other request passes through to the inner deserializer, so
/// sequence fields still decode from arrays.
#[allow(unreachable_pub)]
pub struct ObjectOnly<D>(D);

impl<D> ObjectOnly<D> {
    #[allow(unreachable_pub)]
    pub fn new(inner: D) -> Self {
        Self(inner)
    }
}

macro_rules! forward_plain {
    ($($method:ident)*) => {$(
        fn $method<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Self::Error> {
            self.0.$method(visitor)
        }
    )*};
}

impl<'de, D: Deserializer<'de>> Deserializer<'de> for ObjectOnly<D> {
    type Error = D::Error;

    forward_plain! {
        deserialize_bool deserialize_i8 deserialize_i16 deserialize_i32 deserialize_i64
        deserialize_i128 deserialize_u8 deserialize_u16 deserialize_u32 deserialize_u64
        deserialize_u128 deserialize_f32 deserialize_f64 deserialize_char deserialize_str
        deserialize_string deserialize_bytes deserialize_byte_buf deserialize_option
        deserialize_unit deserialize_seq deserialize_map deserialize_identifier
        deserialize_ignored_any
    }

    fn deserialize_any<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Self::Error> {
        self.0.deserialize_any(NoArray(visitor))
    }

    fn deserialize_struct<V: Visitor<'de>>(
        self,
        _name: &'static str,
        _fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_map(visitor)
    }

    fn deserialize_enum<V: Visitor<'de>>(
        self,
        name: &'static str,
        variants: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0
            .deserialize_enum(name, variants, ObjectVariants(visitor))
    }

    fn deserialize_unit_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_unit_struct(name, visitor)
    }

    fn deserialize_newtype_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_newtype_struct(name, visitor)
    }

    fn deserialize_tuple<V: Visitor<'de>>(
        self,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_tuple(len, visitor)
    }

    fn deserialize_tuple_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_tuple_struct(name, len, visitor)
    }

    fn is_human_readable(&self) -> bool {
        self.0.is_human_readable()
    }
}

/// A visitor that refuses a sequence and hands every other input to the
/// wrapped visitor.
struct NoArray<V>(V);

macro_rules! forward_visit {
    ($($method:ident($ty:ty))*) => {$(
        fn $method<E: de::Error>(self, value: $ty) -> Result<Self::Value, E> {
            self.0.$method(value)
        }
    )*};
}

impl<'de, V: Visitor<'de>> Visitor<'de> for NoArray<V> {
    type Value = V::Value;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.expecting(formatter)
    }

    forward_visit! {
        visit_bool(bool) visit_i8(i8) visit_i16(i16) visit_i32(i32) visit_i64(i64)
        visit_i128(i128) visit_u8(u8) visit_u16(u16) visit_u32(u32) visit_u64(u64)
        visit_u128(u128) visit_f32(f32) visit_f64(f64) visit_char(char) visit_str(&str)
        visit_borrowed_str(&'de str) visit_string(String) visit_bytes(&[u8])
        visit_borrowed_bytes(&'de [u8]) visit_byte_buf(Vec<u8>)
    }

    fn visit_none<E: de::Error>(self) -> Result<Self::Value, E> {
        self.0.visit_none()
    }

    fn visit_unit<E: de::Error>(self) -> Result<Self::Value, E> {
        self.0.visit_unit()
    }

    fn visit_some<D: Deserializer<'de>>(self, decoder: D) -> Result<Self::Value, D::Error> {
        self.0.visit_some(decoder)
    }

    fn visit_newtype_struct<D: Deserializer<'de>>(
        self,
        decoder: D,
    ) -> Result<Self::Value, D::Error> {
        self.0.visit_newtype_struct(decoder)
    }

    fn visit_seq<A: SeqAccess<'de>>(self, _seq: A) -> Result<Self::Value, A::Error> {
        Err(de::Error::invalid_type(Unexpected::Seq, &self))
    }

    fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Self::Value, A::Error> {
        self.0.visit_map(map)
    }

    fn visit_enum<A: EnumAccess<'de>>(self, data: A) -> Result<Self::Value, A::Error> {
        self.0.visit_enum(data)
    }
}

/// An enum visitor whose struct variants decode from objects only.
struct ObjectVariants<V>(V);

impl<'de, V: Visitor<'de>> Visitor<'de> for ObjectVariants<V> {
    type Value = V::Value;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.expecting(formatter)
    }

    fn visit_enum<A: EnumAccess<'de>>(self, data: A) -> Result<Self::Value, A::Error> {
        self.0.visit_enum(ObjectVariants(data))
    }
}

impl<'de, A: EnumAccess<'de>> EnumAccess<'de> for ObjectVariants<A> {
    type Error = A::Error;
    type Variant = ObjectVariants<A::Variant>;

    fn variant_seed<S: DeserializeSeed<'de>>(
        self,
        seed: S,
    ) -> Result<(S::Value, Self::Variant), Self::Error> {
        let (tag, variant) = self.0.variant_seed(seed)?;
        Ok((tag, ObjectVariants(variant)))
    }
}

impl<'de, A: VariantAccess<'de>> VariantAccess<'de> for ObjectVariants<A> {
    type Error = A::Error;

    fn unit_variant(self) -> Result<(), Self::Error> {
        self.0.unit_variant()
    }

    fn newtype_variant_seed<S: DeserializeSeed<'de>>(
        self,
        seed: S,
    ) -> Result<S::Value, Self::Error> {
        self.0.newtype_variant_seed(seed)
    }

    fn tuple_variant<V: Visitor<'de>>(
        self,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.tuple_variant(len, visitor)
    }

    /// The variant's content is decoded as a map, never as a sequence.
    fn struct_variant<V: Visitor<'de>>(
        self,
        _fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.newtype_variant_seed(MapSeed(visitor))
    }
}

/// Decodes its visitor's value from a map.
struct MapSeed<V>(V);

impl<'de, V: Visitor<'de>> DeserializeSeed<'de> for MapSeed<V> {
    type Value = V::Value;

    fn deserialize<D: Deserializer<'de>>(self, decoder: D) -> Result<Self::Value, D::Error> {
        decoder.deserialize_map(self.0)
    }
}

/// A deserializer that applies the object rule at its own position and to
/// everything decoded inside it: a struct decodes from a map only, struct
/// variants decode from maps, and `deserialize_any` refuses a sequence.
struct Deep<D>(D);

macro_rules! forward_deep {
    ($($method:ident)*) => {$(
        fn $method<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Self::Error> {
            self.0.$method(DeepVisitor(visitor))
        }
    )*};
}

impl<'de, D: Deserializer<'de>> Deserializer<'de> for Deep<D> {
    type Error = D::Error;

    forward_plain! {
        deserialize_bool deserialize_i8 deserialize_i16 deserialize_i32 deserialize_i64
        deserialize_i128 deserialize_u8 deserialize_u16 deserialize_u32 deserialize_u64
        deserialize_u128 deserialize_f32 deserialize_f64 deserialize_char deserialize_str
        deserialize_string deserialize_bytes deserialize_byte_buf deserialize_unit
        deserialize_identifier deserialize_ignored_any
    }

    forward_deep! { deserialize_option deserialize_seq deserialize_map }

    fn deserialize_any<V: Visitor<'de>>(self, visitor: V) -> Result<V::Value, Self::Error> {
        self.0.deserialize_any(NoArray(DeepVisitor(visitor)))
    }

    fn deserialize_struct<V: Visitor<'de>>(
        self,
        _name: &'static str,
        _fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_map(DeepVisitor(visitor))
    }

    fn deserialize_enum<V: Visitor<'de>>(
        self,
        name: &'static str,
        variants: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0
            .deserialize_enum(name, variants, DeepVisitor(visitor))
    }

    fn deserialize_unit_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_unit_struct(name, visitor)
    }

    fn deserialize_newtype_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0
            .deserialize_newtype_struct(name, DeepVisitor(visitor))
    }

    fn deserialize_tuple<V: Visitor<'de>>(
        self,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.deserialize_tuple(len, DeepVisitor(visitor))
    }

    fn deserialize_tuple_struct<V: Visitor<'de>>(
        self,
        name: &'static str,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0
            .deserialize_tuple_struct(name, len, DeepVisitor(visitor))
    }

    fn is_human_readable(&self) -> bool {
        self.0.is_human_readable()
    }
}

/// A visitor whose nested values decode through [`Deep`].
struct DeepVisitor<V>(V);

impl<'de, V: Visitor<'de>> Visitor<'de> for DeepVisitor<V> {
    type Value = V::Value;

    fn expecting(&self, formatter: &mut fmt::Formatter<'_>) -> fmt::Result {
        self.0.expecting(formatter)
    }

    forward_visit! {
        visit_bool(bool) visit_i8(i8) visit_i16(i16) visit_i32(i32) visit_i64(i64)
        visit_i128(i128) visit_u8(u8) visit_u16(u16) visit_u32(u32) visit_u64(u64)
        visit_u128(u128) visit_f32(f32) visit_f64(f64) visit_char(char) visit_str(&str)
        visit_borrowed_str(&'de str) visit_string(String) visit_bytes(&[u8])
        visit_borrowed_bytes(&'de [u8]) visit_byte_buf(Vec<u8>)
    }

    fn visit_none<E: de::Error>(self) -> Result<Self::Value, E> {
        self.0.visit_none()
    }

    fn visit_unit<E: de::Error>(self) -> Result<Self::Value, E> {
        self.0.visit_unit()
    }

    fn visit_some<D: Deserializer<'de>>(self, decoder: D) -> Result<Self::Value, D::Error> {
        self.0.visit_some(Deep(decoder))
    }

    fn visit_newtype_struct<D: Deserializer<'de>>(
        self,
        decoder: D,
    ) -> Result<Self::Value, D::Error> {
        self.0.visit_newtype_struct(Deep(decoder))
    }

    fn visit_seq<A: SeqAccess<'de>>(self, seq: A) -> Result<Self::Value, A::Error> {
        self.0.visit_seq(DeepAccess(seq))
    }

    fn visit_map<A: MapAccess<'de>>(self, map: A) -> Result<Self::Value, A::Error> {
        self.0.visit_map(DeepAccess(map))
    }

    fn visit_enum<A: EnumAccess<'de>>(self, data: A) -> Result<Self::Value, A::Error> {
        self.0.visit_enum(DeepAccess(data))
    }
}

/// Sequence, map, enum and variant access whose values decode through
/// [`Deep`]; struct variants decode from maps only.
struct DeepAccess<A>(A);

/// A seed that decodes its value through [`Deep`].
struct DeepSeed<S>(S);

impl<'de, S: DeserializeSeed<'de>> DeserializeSeed<'de> for DeepSeed<S> {
    type Value = S::Value;

    fn deserialize<D: Deserializer<'de>>(self, decoder: D) -> Result<Self::Value, D::Error> {
        self.0.deserialize(Deep(decoder))
    }
}

impl<'de, A: SeqAccess<'de>> SeqAccess<'de> for DeepAccess<A> {
    type Error = A::Error;

    fn next_element_seed<S: DeserializeSeed<'de>>(
        &mut self,
        seed: S,
    ) -> Result<Option<S::Value>, Self::Error> {
        self.0.next_element_seed(DeepSeed(seed))
    }

    fn size_hint(&self) -> Option<usize> {
        self.0.size_hint()
    }
}

impl<'de, A: MapAccess<'de>> MapAccess<'de> for DeepAccess<A> {
    type Error = A::Error;

    fn next_key_seed<K: DeserializeSeed<'de>>(
        &mut self,
        seed: K,
    ) -> Result<Option<K::Value>, Self::Error> {
        self.0.next_key_seed(seed)
    }

    fn next_value_seed<S: DeserializeSeed<'de>>(
        &mut self,
        seed: S,
    ) -> Result<S::Value, Self::Error> {
        self.0.next_value_seed(DeepSeed(seed))
    }

    fn size_hint(&self) -> Option<usize> {
        self.0.size_hint()
    }
}

impl<'de, A: EnumAccess<'de>> EnumAccess<'de> for DeepAccess<A> {
    type Error = A::Error;
    type Variant = DeepAccess<A::Variant>;

    fn variant_seed<S: DeserializeSeed<'de>>(
        self,
        seed: S,
    ) -> Result<(S::Value, Self::Variant), Self::Error> {
        let (tag, variant) = self.0.variant_seed(seed)?;
        Ok((tag, DeepAccess(variant)))
    }
}

impl<'de, A: VariantAccess<'de>> VariantAccess<'de> for DeepAccess<A> {
    type Error = A::Error;

    fn unit_variant(self) -> Result<(), Self::Error> {
        self.0.unit_variant()
    }

    fn newtype_variant_seed<S: DeserializeSeed<'de>>(
        self,
        seed: S,
    ) -> Result<S::Value, Self::Error> {
        self.0.newtype_variant_seed(DeepSeed(seed))
    }

    fn tuple_variant<V: Visitor<'de>>(
        self,
        len: usize,
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.tuple_variant(len, DeepVisitor(visitor))
    }

    /// The variant's content is decoded as a map, never as a sequence.
    fn struct_variant<V: Visitor<'de>>(
        self,
        _fields: &'static [&'static str],
        visitor: V,
    ) -> Result<V::Value, Self::Error> {
        self.0.newtype_variant_seed(MapSeed(DeepVisitor(visitor)))
    }
}
