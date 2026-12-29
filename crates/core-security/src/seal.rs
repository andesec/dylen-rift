//! Seals what is kept of an engagement's web traffic, so that nothing of it is readable on disk.

use chacha20poly1305::aead::{Aead, KeyInit, OsRng, Payload};
use chacha20poly1305::{ChaCha20Poly1305, Key, Nonce};
use hmac::{Hmac, Mac};
use rand_core::RngCore;
use sha2::Sha256;
use thiserror::Error;
use zeroize::Zeroizing;

const NONCE: usize = 12;

#[derive(Debug, Error)]
#[error("sealing or opening failed")]
pub struct SealError;

/// The key of one engagement. Sealing and naming use keys of their own, both made from the secret
/// in the vault.
pub struct SealingKey {
    sealing: Zeroizing<[u8; 32]>,
    naming: Zeroizing<[u8; 32]>,
}

impl SealingKey {
    pub fn new(secret: &str) -> Self {
        let part = |purpose: &[u8]| Zeroizing::new(keyed_hash(secret.as_bytes(), &[purpose]));
        Self {
            sealing: part(b"seal"),
            naming: part(b"name"),
        }
    }

    /// `place` says where the value belongs, such as engagement, message and field. It can only be
    /// opened as that, so a value moved to another place on disk isn't taken for the one there.
    pub fn seal(&self, plain: &[u8], place: &[&str]) -> Result<Vec<u8>, SealError> {
        let mut sealed = vec![0u8; NONCE];
        OsRng.fill_bytes(&mut sealed);
        let aad = joined(place);
        let content = self
            .cipher()
            .encrypt(Nonce::from_slice(&sealed), Payload { msg: plain, aad: &aad })
            .map_err(|_| SealError)?;
        sealed.extend_from_slice(&content);
        Ok(sealed)
    }

    pub fn open(&self, sealed: &[u8], place: &[&str]) -> Result<Vec<u8>, SealError> {
        if sealed.len() < NONCE {
            return Err(SealError);
        }
        let (nonce, content) = sealed.split_at(NONCE);
        let aad = joined(place);
        self.cipher()
            .decrypt(Nonce::from_slice(nonce), Payload { msg: content, aad: &aad })
            .map_err(|_| SealError)
    }

    /// The same content always gets the same name. Without the key, a name says nothing: a plain
    /// hash could be compared with those of known pages.
    pub fn name(&self, content: &[&[u8]]) -> String {
        hex::encode(keyed_hash(&*self.naming, content))
    }

    fn cipher(&self) -> ChaCha20Poly1305 {
        ChaCha20Poly1305::new(Key::from_slice(&*self.sealing))
    }
}

fn keyed_hash(key: &[u8], parts: &[&[u8]]) -> [u8; 32] {
    let mut mac =
        <Hmac<Sha256> as Mac>::new_from_slice(key).expect("HMAC takes a key of any length");
    for part in parts {
        mac.update(part);
    }
    mac.finalize().into_bytes().into()
}

/// With the length of each part, so that no two places read the same.
fn joined(place: &[&str]) -> Vec<u8> {
    let mut all = Vec::new();
    for part in place {
        all.extend_from_slice(&(part.len() as u64).to_le_bytes());
        all.extend_from_slice(part.as_bytes());
    }
    all
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn a_value_opens_only_with_its_key_and_in_its_place() {
        let key = SealingKey::new("one engagement");
        let place = ["engagement a", "7", "details"];
        let sealed = key.seal(b"session=abc", &place).unwrap();

        assert_eq!(key.open(&sealed, &place).unwrap(), b"session=abc");
        assert!(!sealed.windows(7).any(|part| part == b"session"));
        assert_ne!(sealed, key.seal(b"session=abc", &place).unwrap());

        assert!(SealingKey::new("another").open(&sealed, &place).is_err());
        for other in [
            ["engagement b", "7", "details"],
            ["engagement a", "8", "details"],
            ["engagement a", "7", "body"],
            ["engagement a7", "", "details"],
        ] {
            assert!(key.open(&sealed, &other).is_err());
        }
        assert!(key.open(&sealed[..5], &place).is_err());
    }

    #[test]
    fn names_depend_on_the_key() {
        let key = SealingKey::new("one engagement");
        assert_eq!(key.name(&[b"page"]), key.name(&[b"page"]));
        assert_ne!(key.name(&[b"page"]), SealingKey::new("another").name(&[b"page"]));
    }
}
