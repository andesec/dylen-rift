pub mod outbound;
pub mod permissions;
pub mod scope;
pub mod scrubber;
pub mod seal;
pub mod vault;

pub use outbound::{OutboundScrubber, ScrubError, SecretNumbers};
pub use permissions::{GateEvaluation, PermissionGate, SecurityError};
pub use scope::{
    ScopeDecision, ScopeEnforcer, is_restricted_ip, validate_scope_policy,
};
pub use scrubber::BaseSecretScrubber;
pub use seal::{SealError, SealingKey};
#[cfg(feature = "os-keychain")]
pub use vault::OsKeychainProvider;
pub use vault::{
    Argon2PassphraseProvider, EncryptedVault, FileFallbackKeyProvider, InMemoryMasterKeyProvider,
    MasterKeyProvider, VaultError,
};
