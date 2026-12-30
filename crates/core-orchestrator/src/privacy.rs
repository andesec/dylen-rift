//! Knows what to hide from models in an engagement: saved logins and anything like a token
//! everywhere, and personal data in what comes from targets.

use std::net::IpAddr;
use std::sync::{Arc, Mutex};

use core_domain::Engagement;
use core_security::{
    EncryptedVault, OutboundScrubber, PersonalData, ScopeEnforcer, SecretNumbers, VaultError,
};
use core_storage::Storage;
use uuid::Uuid;
use zeroize::Zeroizing;

pub struct Privacy {
    storage: Arc<Storage>,
    vault: Arc<EncryptedVault>,
    /// Held while an engagement's key is made, so two chats can't make two.
    key_guard: Mutex<()>,
}

impl Privacy {
    pub fn new(storage: Arc<Storage>, vault: Arc<EncryptedVault>) -> Arc<Self> {
        Arc::new(Self { storage, vault, key_guard: Mutex::new(()) })
    }

    /// Knows every secret to hide in an engagement. Fails while the saved logins are locked.
    pub fn scrubber(&self, engagement_id: &str) -> Result<Arc<OutboundScrubber>, String> {
        let key = self.key(engagement_id).map_err(|e| e.to_string())?;
        let secrets = self
            .vault
            .list_secret_values_for_scrubber(Some(engagement_id))
            .map_err(|e| e.to_string())?;
        let numbers = self.numbers(engagement_id);
        OutboundScrubber::new(&secrets, Zeroizing::new(key.as_bytes().to_vec()), numbers)
            .map(Arc::new)
            .map_err(|e| e.to_string())
    }

    /// Hides personal data in what comes from targets. `None` when the user turned that off.
    pub fn personal(self: &Arc<Self>, engagement: &Engagement) -> Option<PersonalData> {
        if !engagement.scope.hide_personal_data {
            return None;
        }
        // The user's own test accounts are no secret from the agent: it works with them.
        let logins = self.storage.list_vault_meta(&engagement.id).unwrap_or_else(|err| {
            tracing::error!("could not read the names of the logins: {err}");
            Vec::new()
        });
        let accounts: Vec<String> = logins
            .into_iter()
            .flat_map(|login| [login.username.trim().to_lowercase(), login.label.to_lowercase()])
            .filter(|name| !name.is_empty())
            .collect();
        let scope = engagement.scope.clone();
        let keep = move |value: &str| {
            accounts.contains(&value.to_lowercase())
                || value.parse::<IpAddr>().is_ok()
                || (!value.contains(char::is_whitespace)
                    && !value.contains('@')
                    && ScopeEnforcer::check_dns_host(&scope, value))
        };
        let (privacy, id) = (self.clone(), engagement.id.clone());
        let key = move || match privacy.key(&id) {
            Ok(key) => Some(Zeroizing::new(key.as_bytes().to_vec())),
            Err(err) => {
                tracing::warn!("personal data is hidden without numbers: {err}");
                None
            }
        };
        Some(PersonalData::new(key, self.numbers(&engagement.id), keep))
    }

    fn numbers(&self, engagement_id: &str) -> SecretNumbers {
        let (storage, engagement) = (self.storage.clone(), engagement_id.to_string());
        Arc::new(move |kind: &str, fingerprint: &str| {
            storage
                .secret_number(&engagement, kind, fingerprint)
                .map_err(|err| tracing::error!("could not number a stand-in: {err}"))
                .ok()
        })
    }

    /// The key behind an engagement's stand-ins. Belongs to the engagement and is wiped with it.
    fn key(&self, engagement_id: &str) -> Result<Zeroizing<String>, VaultError> {
        let _guard = self.key_guard.lock().map_err(|_| VaultError::LockPoisoned)?;
        let id = format!("ai-privacy:{engagement_id}");
        match self.vault.get_secret(&id) {
            Err(VaultError::SecretNotFound(_)) => {
                let key = Zeroizing::new(format!(
                    "{}{}",
                    Uuid::new_v4().simple(),
                    Uuid::new_v4().simple()
                ));
                self.vault
                    .set_secret(&id, Some(engagement_id.to_string()), key.to_string())?;
                Ok(key)
            }
            other => other,
        }
    }
}
