//! Serde adapter for `Option<[u8; 16]>`, encoding the `Some` payload as a
//! CBOR byte string (major type 2) rather than an array of `u8`.
//!
//! `serde_bytes` cannot reach through `Option`: applied to an
//! `Option<[u8; 16]>` field it serializes the inner array element-wise,
//! producing a CBOR array. Routing the inner array through
//! `serde_bytes::Bytes` keeps a present id a single 16-byte byte string,
//! so every wire id has one encoding regardless of how it is wrapped. A
//! present id is read through [`crate::wire::cbor::byte_array16`], so the
//! same lengths and shapes are refused. Use via
//! `#[serde(with = "crate::wire::opt_byte_array16")]`.

#![allow(unreachable_pub)]

use serde::de::Deserializer;
use serde::ser::Serializer;

/// One wire id read through the strict 16-byte codec.
#[derive(serde::Deserialize)]
struct Id(#[serde(with = "crate::wire::cbor::byte_array16")] [u8; 16]);

/// Write a present id as one 16-byte CBOR byte string and an absent id as null.
pub fn serialize<S>(v: &Option<[u8; 16]>, serializer: S) -> Result<S::Ok, S::Error>
where
    S: Serializer,
{
    match v {
        None => serializer.serialize_none(),
        Some(id) => serializer.serialize_some(serde_bytes::Bytes::new(id)),
    }
}

/// Read null as absent and a 16-byte CBOR byte string as a present id.
pub fn deserialize<'de, D>(deserializer: D) -> Result<Option<[u8; 16]>, D::Error>
where
    D: Deserializer<'de>,
{
    use serde::Deserialize as _;
    let id = Option::<Id>::deserialize(deserializer)?;
    Ok(id.map(|Id(id)| id))
}

#[cfg(test)]
mod tests {
    use crate::wire::cbor::{from_cbor_bytes, to_cbor_bytes};

    #[derive(serde::Serialize, serde::Deserialize, Debug, PartialEq)]
    struct Holder(#[serde(with = "crate::wire::opt_byte_array16")] Option<[u8; 16]>);

    const ID: [u8; 16] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15];

    #[test]
    fn a_present_id_is_one_sixteen_byte_string_and_round_trips() {
        let bytes = to_cbor_bytes(&Holder(Some(ID)));
        let mut expected = vec![0x50];
        expected.extend_from_slice(&ID);
        assert_eq!(bytes, expected);
        assert_eq!(from_cbor_bytes::<Holder>(&bytes).unwrap(), Holder(Some(ID)));
    }

    #[test]
    fn an_absent_id_is_null_and_round_trips() {
        let bytes = to_cbor_bytes(&Holder(None));
        assert_eq!(bytes, vec![0xf6]);
        assert_eq!(from_cbor_bytes::<Holder>(&bytes).unwrap(), Holder(None));
    }

    #[test]
    fn ids_of_zero_or_seventeen_bytes_are_refused() {
        assert!(from_cbor_bytes::<Holder>(&[0x40]).is_err(), "zero bytes");
        let mut long = vec![0x51];
        long.extend_from_slice(&ID);
        long.push(16);
        assert!(from_cbor_bytes::<Holder>(&long).is_err(), "seventeen bytes");
    }

    #[derive(serde::Deserialize, Debug, PartialEq)]
    struct Defaulted {
        #[serde(default, with = "crate::wire::opt_byte_array16")]
        id: Option<[u8; 16]>,
    }

    #[derive(serde::Deserialize, Debug, PartialEq)]
    struct Required {
        #[serde(with = "crate::wire::opt_byte_array16")]
        id: Option<[u8; 16]>,
    }

    #[test]
    fn an_absent_defaulted_field_decodes_to_none_and_an_undefaulted_one_is_refused() {
        // An empty CBOR map: the field is absent, not null.
        assert_eq!(
            from_cbor_bytes::<Defaulted>(&[0xa0]).unwrap(),
            Defaulted { id: None }
        );
        assert!(from_cbor_bytes::<Required>(&[0xa0]).is_err());
        // `{"id": null}` is absent on both.
        let null = [0xa1, 0x62, b'i', b'd', 0xf6];
        assert_eq!(
            from_cbor_bytes::<Defaulted>(&null).unwrap(),
            Defaulted { id: None }
        );
        assert_eq!(
            from_cbor_bytes::<Required>(&null).unwrap(),
            Required { id: None }
        );
    }

    #[test]
    fn an_id_sent_as_an_integer_array_or_wrong_length_is_refused() {
        let mut array = vec![0x90];
        array.extend(0u8..16);
        assert!(from_cbor_bytes::<Holder>(&array).is_err());

        let mut short = vec![0x4f];
        short.extend_from_slice(&ID[..15]);
        assert!(from_cbor_bytes::<Holder>(&short).is_err());
    }
}
