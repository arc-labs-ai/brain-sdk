use sha2::{Digest, Sha256};

/// Derive the native key for an HTTP idempotency key scoped to a namespace and space.
#[must_use]
pub fn native_key(namespace: &str, space: &str, key: &str) -> [u8; 16] {
    let mut hash = Sha256::new();
    hash.update(namespace);
    hash.update([0]);
    hash.update(space);
    hash.update([0]);
    hash.update(key);
    let digest = hash.finalize();
    let mut native = [0; 16];
    native.copy_from_slice(&digest[..16]);
    native
}
