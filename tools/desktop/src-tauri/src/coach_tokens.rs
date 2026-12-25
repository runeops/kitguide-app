#![allow(dead_code)] // Sign-in slice 5a calls load, save and disconnect; refresh waits for the coach chat (slice 6).
//! Sign-in token store (ChatGPT sign-in slice 3). The refresh token is the only secret kept; it lives in Windows
//! Credential Manager and nowhere else (never a file, a log, the webview or an error text). Access and ID tokens stay
//! in memory, so every start refreshes once.
use std::{fmt, sync::Mutex};

/// The credential's name. It holds no app ID, so the app ID migration can never strand it.
pub const CREDENTIAL_NAME: &str = "Kitguide ChatGPT sign-in";
/// Credential Manager keeps at most 2560 bytes per credential; a longer token is refused, never cut.
pub const MAX_SECRET_BYTES: usize = 2400;

/// Failures say what happened, never what the secret was.
#[derive(Debug, PartialEq, Eq)]
pub enum StoreError { Empty, TooLarge, Backend }

#[derive(Debug, PartialEq, Eq)]
pub enum RefreshError<E> { NotSignedIn, Store(StoreError), Exchange(E) }

/// No Clone and no Display: the only way out is `expose`, and Debug is redacted.
pub struct RefreshToken(String);
impl RefreshToken {
    pub fn new(value: String) -> Result<Self, StoreError> {
        if value.is_empty() { Err(StoreError::Empty) } else if value.len() > MAX_SECRET_BYTES { Err(StoreError::TooLarge) } else { Ok(Self(value)) }
    }
    pub fn expose(&self) -> &str { &self.0 }
}
impl fmt::Debug for RefreshToken { fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result { f.write_str("RefreshToken(<redacted>)") } }

pub trait SecretStore: Send {
    fn read(&self) -> Result<Option<Vec<u8>>, StoreError>;
    fn write(&self, secret: &[u8]) -> Result<(), StoreError>;
    fn delete(&self) -> Result<(), StoreError>;
}

/// The one lock: every read, write and refresh goes through it.
pub struct TokenStore<S: SecretStore>(Mutex<S>);
impl<S: SecretStore> TokenStore<S> {
    pub fn new(store: S) -> Self { Self(Mutex::new(store)) }
    /// A panic elsewhere poisons the lock but cannot expose the secret, which is only ever behind it; carry on.
    fn lock(&self) -> std::sync::MutexGuard<'_, S> { self.0.lock().unwrap_or_else(|poisoned| poisoned.into_inner()) }
    pub fn save(&self, token: &RefreshToken) -> Result<(), StoreError> { self.lock().write(token.expose().as_bytes()) }
    pub fn load(&self) -> Result<Option<RefreshToken>, StoreError> { Self::read(&*self.lock()) }
    fn read(store: &S) -> Result<Option<RefreshToken>, StoreError> {
        match store.read()? {
            None => Ok(None),
            Some(bytes) => RefreshToken::new(String::from_utf8(bytes).map_err(|_| StoreError::Backend)?).map(Some),
        }
    }
    /// One refresh at a time. `exchange` gets the stored token and returns the rotated one plus what the caller needs (the
    /// access token); the rotated token is saved BEFORE anything is handed back, so a rotation is never lost or used unsaved.
    /// A failed exchange writes nothing; a failed write drops the value and keeps the old token.
    pub fn refresh<T, E>(&self, exchange: impl FnOnce(&RefreshToken) -> Result<(RefreshToken, T), E>) -> Result<T, RefreshError<E>> {
        let store = self.lock();
        let current = Self::read(&*store).map_err(RefreshError::Store)?.ok_or(RefreshError::NotSignedIn)?;
        let (rotated, value) = exchange(&current).map_err(RefreshError::Exchange)?;
        store.write(rotated.expose().as_bytes()).map_err(RefreshError::Store)?;
        Ok(value)
    }
    /// Sign out: delete the credential. Already gone is fine.
    pub fn disconnect(&self) -> Result<(), StoreError> { self.lock().delete() }
}

/// The single Credential Manager entry (service CREDENTIAL_NAME, user "refresh token"). Platform error text is dropped.
#[cfg(windows)]
pub struct CredentialManager(keyring_core::Entry);
#[cfg(windows)]
impl CredentialManager {
    pub fn open() -> Result<Self, StoreError> {
        keyring_core::set_default_store(windows_native_keyring_store::Store::new().map_err(|_| StoreError::Backend)?);
        // Local persistence (CRED_PERSIST_LOCAL_MACHINE): the library default, Enterprise, may roam with the profile.
        keyring_core::Entry::new_with_modifiers(CREDENTIAL_NAME, "refresh token", &std::collections::HashMap::from([("persistence", "local")]))
            .map(Self).map_err(|_| StoreError::Backend)
    }
}
#[cfg(windows)]
impl SecretStore for CredentialManager {
    fn read(&self) -> Result<Option<Vec<u8>>, StoreError> {
        match self.0.get_secret() { Ok(secret) => Ok(Some(secret)), Err(keyring_core::Error::NoEntry) => Ok(None), Err(_) => Err(StoreError::Backend) }
    }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { self.0.set_secret(secret).map_err(|_| StoreError::Backend) }
    fn delete(&self) -> Result<(), StoreError> {
        match self.0.delete_credential() { Ok(()) | Err(keyring_core::Error::NoEntry) => Ok(()), Err(_) => Err(StoreError::Backend) }
    }
}

#[cfg(test)]
#[path = "test_coach_tokens.rs"]
mod tests;
