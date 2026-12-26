use std::collections::BTreeMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

use argon2::{Algorithm, Argon2, Params, Version};
use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use chacha20poly1305::aead::{Aead, KeyInit, OsRng};
use chacha20poly1305::{ChaCha20Poly1305, Key, Nonce};
use rand_core::RngCore;
use serde::{Deserialize, Serialize};
use thiserror::Error;
use zeroize::{Zeroize, Zeroizing};

#[cfg(feature = "os-keychain")]
const KEYRING_SERVICE: &str = "app.dylen.rift";
#[cfg(feature = "os-keychain")]
const KEYRING_MASTER_USER: &str = "vault_master_key_v1";
const VAULT_FILE_VERSION: u8 = 1;

#[derive(Debug, Error)]
pub enum VaultError {
    #[error("OS keychain unavailable: {0}")]
    KeychainUnavailable(String),
    #[error("key derivation failed: {0}")]
    KeyDerivation(String),
    #[error("vault encryption or decryption failed")]
    Crypto,
    #[error("vault I/O error: {0}")]
    Io(#[from] std::io::Error),
    #[error("vault format error: {0}")]
    Format(#[from] serde_json::Error),
    #[error("secret not found: {0}")]
    SecretNotFound(String),
    #[error("vault lock poisoned")]
    LockPoisoned,
}

pub trait MasterKeyProvider: Send + Sync {
    fn load_or_create_master_key(&self, salt: &[u8; 16]) -> Result<Zeroizing<[u8; 32]>, VaultError>;
    fn backend_label(&self) -> &'static str;
}

/// Primary provider: stores a single 32-byte master key (64 hex chars — well below Windows'
/// 2,560-byte `CRED_MAX_CREDENTIAL_BLOB_SIZE` limit) in the OS Native Keychain.
#[cfg(feature = "os-keychain")]
pub struct OsKeychainProvider;

#[cfg(feature = "os-keychain")]
impl MasterKeyProvider for OsKeychainProvider {
    fn load_or_create_master_key(
        &self,
        _salt: &[u8; 16],
    ) -> Result<Zeroizing<[u8; 32]>, VaultError> {
        let entry = keyring::Entry::new(KEYRING_SERVICE, KEYRING_MASTER_USER)
            .map_err(|e| VaultError::KeychainUnavailable(e.to_string()))?;

        match entry.get_password() {
            Ok(mut hex_key) => {
                let decoded = hex::decode(hex_key.trim())
                    .map_err(|_| VaultError::Crypto);
                hex_key.zeroize();
                let mut bytes = decoded?;
                if bytes.len() != 32 {
                    bytes.zeroize();
                    return Err(VaultError::Crypto);
                }
                let mut key = Zeroizing::new([0u8; 32]);
                key.copy_from_slice(&bytes);
                bytes.zeroize();
                Ok(key)
            }
            Err(keyring::Error::NoEntry) => {
                let mut key = Zeroizing::new([0u8; 32]);
                OsRng.fill_bytes(&mut *key);
                let mut encoded = hex::encode(*key);
                let store_res = entry.set_password(&encoded);
                encoded.zeroize();
                store_res.map_err(|e| VaultError::KeychainUnavailable(e.to_string()))?;
                Ok(key)
            }
            Err(e) => Err(VaultError::KeychainUnavailable(e.to_string())),
        }
    }

    fn backend_label(&self) -> &'static str {
        "OS Native Keychain"
    }
}

/// Headless Linux / ChromeOS Crostini fallback deriving the 32-byte master key with Argon2id.
pub struct Argon2PassphraseProvider {
    passphrase: Zeroizing<String>,
}

impl Argon2PassphraseProvider {
    pub fn new(passphrase: String) -> Self {
        Self {
            passphrase: Zeroizing::new(passphrase),
        }
    }
}

impl MasterKeyProvider for Argon2PassphraseProvider {
    fn load_or_create_master_key(&self, salt: &[u8; 16]) -> Result<Zeroizing<[u8; 32]>, VaultError> {
        let params = Params::new(19_456, 3, 1, Some(32))
            .map_err(|e| VaultError::KeyDerivation(e.to_string()))?;
        let argon2 = Argon2::new(Algorithm::Argon2id, Version::V0x13, params);
        let mut key = Zeroizing::new([0u8; 32]);
        argon2
            .hash_password_into(self.passphrase.as_bytes(), salt, &mut *key)
            .map_err(|e| VaultError::KeyDerivation(e.to_string()))?;
        Ok(key)
    }

    fn backend_label(&self) -> &'static str {
        "Argon2id Encrypted Vault Fallback"
    }
}

/// Headless Linux / ChromeOS Crostini random-key fallback when no OS Keychain or passphrase
/// is available: stores a cryptographically random 32-byte key in an owner-only (0600) file.
pub struct FileFallbackKeyProvider {
    key_path: PathBuf,
}

impl FileFallbackKeyProvider {
    pub fn new(key_path: PathBuf) -> Self {
        Self { key_path }
    }
}

impl MasterKeyProvider for FileFallbackKeyProvider {
    fn load_or_create_master_key(
        &self,
        _salt: &[u8; 16],
    ) -> Result<Zeroizing<[u8; 32]>, VaultError> {
        if self.key_path.exists() {
            let mut raw = fs::read(&self.key_path)?;
            if raw.len() != 32 {
                raw.zeroize();
                return Err(VaultError::Crypto);
            }
            let mut key = Zeroizing::new([0u8; 32]);
            key.copy_from_slice(&raw);
            raw.zeroize();
            return Ok(key);
        }

        if let Some(parent) = self.key_path.parent() {
            fs::create_dir_all(parent)?;
        }
        let mut key = Zeroizing::new([0u8; 32]);
        OsRng.fill_bytes(&mut *key);
        let tmp = temp_sibling(&self.key_path);
        fs::write(&tmp, &*key)?;
        set_owner_only_permissions(&tmp)?;
        replace_file_safely(&tmp, &self.key_path)?;
        Ok(key)
    }

    fn backend_label(&self) -> &'static str {
        "Owner-Only Local Keyfile Fallback"
    }
}

/// Deterministic in-memory key provider for unit tests (never touches host OS Keychain).
pub struct InMemoryMasterKeyProvider {
    key: Zeroizing<[u8; 32]>,
}

impl InMemoryMasterKeyProvider {
    pub fn random() -> Self {
        let mut key = Zeroizing::new([0u8; 32]);
        OsRng.fill_bytes(&mut *key);
        Self { key }
    }
}

impl MasterKeyProvider for InMemoryMasterKeyProvider {
    fn load_or_create_master_key(
        &self,
        _salt: &[u8; 16],
    ) -> Result<Zeroizing<[u8; 32]>, VaultError> {
        Ok(self.key.clone())
    }

    fn backend_label(&self) -> &'static str {
        "In-Memory Test Provider"
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct VaultDiskEnvelope {
    version: u8,
    salt_b64: String,
    nonce_b64: String,
    ciphertext_b64: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct VaultSecretEntry {
    engagement_id: Option<String>,
    secret: String,
}

impl Drop for VaultSecretEntry {
    fn drop(&mut self) {
        self.secret.zeroize();
    }
}

#[derive(Debug, Default, Serialize, Deserialize)]
struct VaultPlaintextMap {
    entries: BTreeMap<String, VaultSecretEntry>,
}

/// Local authenticated ChaCha20-Poly1305 vault sealed by a master key held in OS Keychain
/// (or Argon2id fallback). Supports arbitrary-size credentials and atomic per-engagement wipe.
pub struct EncryptedVault {
    path: PathBuf,
    provider: Box<dyn MasterKeyProvider>,
    guard: Mutex<()>,
}

impl EncryptedVault {
    pub fn open(path: PathBuf, provider: Box<dyn MasterKeyProvider>) -> Result<Self, VaultError> {
        if let Some(parent) = path.parent() {
            fs::create_dir_all(parent)?;
        }
        let vault = Self {
            path,
            provider,
            guard: Mutex::new(()),
        };
        if !vault.path.exists() {
            let mut salt = [0u8; 16];
            OsRng.fill_bytes(&mut salt);
            let key = vault.provider.load_or_create_master_key(&salt)?;
            vault.write_map_locked(&salt, &key, &VaultPlaintextMap::default())?;
        }
        Ok(vault)
    }

    pub fn backend_label(&self) -> &'static str {
        self.provider.backend_label()
    }

    pub fn set_secret(
        &self,
        secret_id: &str,
        engagement_id: Option<String>,
        secret_value: String,
    ) -> Result<(), VaultError> {
        let _lock = self.guard.lock().map_err(|_| VaultError::LockPoisoned)?;
        let (salt, key, mut map) = self.read_map_locked()?;
        map.entries.insert(
            secret_id.to_string(),
            VaultSecretEntry {
                engagement_id,
                secret: secret_value,
            },
        );
        self.write_map_locked(&salt, &key, &map)
    }

    pub fn get_secret(&self, secret_id: &str) -> Result<Zeroizing<String>, VaultError> {
        let _lock = self.guard.lock().map_err(|_| VaultError::LockPoisoned)?;
        let (_, _, map) = self.read_map_locked()?;
        map.entries
            .get(secret_id)
            .map(|e| Zeroizing::new(e.secret.clone()))
            .ok_or_else(|| VaultError::SecretNotFound(secret_id.to_string()))
    }

    pub fn delete_secret(&self, secret_id: &str) -> Result<bool, VaultError> {
        let _lock = self.guard.lock().map_err(|_| VaultError::LockPoisoned)?;
        let (salt, key, mut map) = self.read_map_locked()?;
        let removed = map.entries.remove(secret_id).is_some();
        if removed {
            self.write_map_locked(&salt, &key, &map)?;
        }
        Ok(removed)
    }

    /// Atomically removes every stored credential owned by `engagement_id`.
    pub fn delete_engagement_secrets(&self, engagement_id: &str) -> Result<usize, VaultError> {
        let _lock = self.guard.lock().map_err(|_| VaultError::LockPoisoned)?;
        let (salt, key, mut map) = self.read_map_locked()?;
        let before = map.entries.len();
        map.entries
            .retain(|_, v| v.engagement_id.as_deref() != Some(engagement_id));
        let removed = before - map.entries.len();
        if removed > 0 {
            self.write_map_locked(&salt, &key, &map)?;
        }
        Ok(removed)
    }

    /// Returns all known secret values (for populating the Secret Scrubber in memory only).
    pub fn list_secret_values_for_scrubber(
        &self,
        engagement_id: Option<&str>,
    ) -> Result<Vec<Zeroizing<String>>, VaultError> {
        let _lock = self.guard.lock().map_err(|_| VaultError::LockPoisoned)?;
        let (_, _, map) = self.read_map_locked()?;
        let values = map
            .entries
            .values()
            .filter(|e| match engagement_id {
                Some(eng) => e.engagement_id.is_none() || e.engagement_id.as_deref() == Some(eng),
                None => true,
            })
            .map(|e| Zeroizing::new(e.secret.clone()))
            .collect();
        Ok(values)
    }

    fn read_map_locked(
        &self,
    ) -> Result<([u8; 16], Zeroizing<[u8; 32]>, VaultPlaintextMap), VaultError> {
        let raw = fs::read(&self.path)?;
        let env: VaultDiskEnvelope = serde_json::from_slice(&raw)?;
        if env.version != VAULT_FILE_VERSION {
            return Err(VaultError::Crypto);
        }
        let salt_vec = B64.decode(&env.salt_b64).map_err(|_| VaultError::Crypto)?;
        if salt_vec.len() != 16 {
            return Err(VaultError::Crypto);
        }
        let mut salt = [0u8; 16];
        salt.copy_from_slice(&salt_vec);

        let nonce_vec = B64.decode(&env.nonce_b64).map_err(|_| VaultError::Crypto)?;
        if nonce_vec.len() != 12 {
            return Err(VaultError::Crypto);
        }
        let ciphertext = B64
            .decode(&env.ciphertext_b64)
            .map_err(|_| VaultError::Crypto)?;

        let key = self.provider.load_or_create_master_key(&salt)?;
        let cipher = ChaCha20Poly1305::new(Key::from_slice(&*key));
        let mut plaintext = cipher
            .decrypt(Nonce::from_slice(&nonce_vec), ciphertext.as_ref())
            .map_err(|_| VaultError::Crypto)?;

        let parsed: VaultPlaintextMap = serde_json::from_slice(&plaintext)?;
        plaintext.zeroize();
        Ok((salt, key, parsed))
    }

    fn write_map_locked(
        &self,
        salt: &[u8; 16],
        key: &Zeroizing<[u8; 32]>,
        map: &VaultPlaintextMap,
    ) -> Result<(), VaultError> {
        let mut plaintext = serde_json::to_vec(map)?;
        let mut nonce_bytes = [0u8; 12];
        OsRng.fill_bytes(&mut nonce_bytes);

        let cipher = ChaCha20Poly1305::new(Key::from_slice(&**key));
        let ciphertext = cipher
            .encrypt(Nonce::from_slice(&nonce_bytes), plaintext.as_ref())
            .map_err(|_| VaultError::Crypto);
        plaintext.zeroize();
        let ciphertext = ciphertext?;

        let env = VaultDiskEnvelope {
            version: VAULT_FILE_VERSION,
            salt_b64: B64.encode(salt),
            nonce_b64: B64.encode(nonce_bytes),
            ciphertext_b64: B64.encode(ciphertext),
        };
        let encoded = serde_json::to_vec(&env)?;

        // Crash-safe write via sibling temp file + cross-platform replace.
        let tmp_path = temp_sibling(&self.path);
        fs::write(&tmp_path, &encoded)?;
        set_owner_only_permissions(&tmp_path)?;
        replace_file_safely(&tmp_path, &self.path)?;
        Ok(())
    }
}

/// Replaces `dest` with `src` across platforms.
/// On Unix `fs::rename` replaces atomically; on Windows `fs::rename` fails if `dest` exists,
/// so we swap through a sibling `.bak` file and restore on failure.
fn replace_file_safely(src: &Path, dest: &Path) -> Result<(), std::io::Error> {
    #[cfg(not(windows))]
    {
        fs::rename(src, dest)
    }

    #[cfg(windows)]
    {
        if !dest.exists() {
            return fs::rename(src, dest);
        }
        let mut bak_name = dest
            .file_name()
            .map(|n| n.to_os_string())
            .unwrap_or_else(|| "vault.enc".into());
        bak_name.push(".bak");
        let bak_path = dest.with_file_name(bak_name);
        let _ = fs::remove_file(&bak_path);
        fs::rename(dest, &bak_path)?;
        match fs::rename(src, dest) {
            Ok(()) => {
                let _ = fs::remove_file(&bak_path);
                Ok(())
            }
            Err(err) => {
                let _ = fs::rename(&bak_path, dest);
                Err(err)
            }
        }
    }
}

fn temp_sibling(path: &Path) -> PathBuf {
    let mut name = path
        .file_name()
        .map(|n| n.to_os_string())
        .unwrap_or_else(|| "vault.enc".into());
    name.push(".tmp");
    path.with_file_name(name)
}

#[cfg(unix)]
fn set_owner_only_permissions(path: &Path) -> Result<(), std::io::Error> {
    use std::os::unix::fs::PermissionsExt;
    fs::set_permissions(path, fs::Permissions::from_mode(0o600))
}

#[cfg(not(unix))]
fn set_owner_only_permissions(_path: &Path) -> Result<(), std::io::Error> {
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn vault_encrypts_large_secrets_and_wipes_engagement_atomically() {
        let dir = std::env::temp_dir().join(format!("rift_vault_test_{}", uuid::Uuid::new_v4()));
        let path = dir.join("vault.enc");

        let vault = EncryptedVault::open(
            path.clone(),
            Box::new(InMemoryMasterKeyProvider::random()),
        )
        .unwrap();

        // Exceeds Win32 CRED_MAX_CREDENTIAL_BLOB_SIZE (2560 bytes) cleanly.
        let big_jwt = format!("eyJhbGciOiJSUzI1NiJ9.{}", "A".repeat(4096));
        vault
            .set_secret("sec-a", Some("eng-a".into()), big_jwt.clone())
            .unwrap();
        vault
            .set_secret("sec-b", Some("eng-b".into()), "super-secret-beta".into())
            .unwrap();

        // On-disk file must NEVER contain plaintext secrets.
        let raw_disk = fs::read_to_string(&path).unwrap();
        assert!(!raw_disk.contains("eyJhbGciOiJSUzI1NiJ9"));
        assert!(!raw_disk.contains("super-secret-beta"));

        assert_eq!(*vault.get_secret("sec-a").unwrap(), big_jwt);
        assert_eq!(vault.delete_engagement_secrets("eng-a").unwrap(), 1);
        assert!(vault.get_secret("sec-a").is_err());
        assert_eq!(*vault.get_secret("sec-b").unwrap(), "super-secret-beta");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn argon2_fallback_provider_round_trips() {
        let dir = std::env::temp_dir().join(format!("rift_vault_a2_{}", uuid::Uuid::new_v4()));
        let path = dir.join("vault.enc");

        {
            let v1 = EncryptedVault::open(
                path.clone(),
                Box::new(Argon2PassphraseProvider::new("correct-horse-battery".into())),
            )
            .unwrap();
            v1.set_secret("k1", None, "api-secret-value".into()).unwrap();
        }

        let v2 = EncryptedVault::open(
            path.clone(),
            Box::new(Argon2PassphraseProvider::new("correct-horse-battery".into())),
        )
        .unwrap();
        assert_eq!(*v2.get_secret("k1").unwrap(), "api-secret-value");

        let wrong = EncryptedVault::open(
            path.clone(),
            Box::new(Argon2PassphraseProvider::new("wrong-passphrase".into())),
        )
        .unwrap();
        assert!(wrong.get_secret("k1").is_err());

        let _ = fs::remove_dir_all(&dir);
    }
}
