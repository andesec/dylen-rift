pub mod outbound;
pub mod permissions;
pub mod scope;
pub mod scrubber;
pub mod vault;

pub use outbound::{OutboundScrubber, ScrubError, SecretNumbers};
pub use permissions::{GateEvaluation, PermissionGate, SecurityError};
pub use scope::{
    could_reach_excluded_path, ScopeDecision, ScopeEnforcer, is_restricted_ip, normalize_path, validate_scope_policy,
};
pub use scrubber::BaseSecretScrubber;
#[cfg(feature = "os-keychain")]
pub use vault::OsKeychainProvider;
pub use vault::{
    Argon2PassphraseProvider, EncryptedVault, FileFallbackKeyProvider, InMemoryMasterKeyProvider,
    MasterKeyProvider, VaultError,
};
