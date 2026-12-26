#![cfg_attr(not(windows), allow(dead_code))] // the Windows coach chat command (coach_commands::chat) calls turn, with and current
//! The one saved ChatGPT sign-in: the refresh token and the client id are a pair, and this lock is the only thing that keeps two
//! requests apart (each request opens its own TokenStore, so that lock keeps nothing apart across requests). Rules: (1) every
//! change of the pair, a sign-in commit or a disconnect, runs under the lock and moves the generation first; (2) a chat begins
//! with a lease, the generation and the client id read together under the lock; (3) a chat reaches the credential only through
//! Lease::with, under the lock and only while its generation is current, for one whole refresh (read, exchange, write). The lock
//! is never held while a chat request is sent or its answer is read. Lock order: this lock, then a TokenStore's own.
use crate::coach_tokens::{SecretStore, TokenStore};
use std::sync::{Mutex, MutexGuard, PoisonError};
#[derive(Debug, PartialEq, Eq)] pub enum Gate { SignedOut, Store }
/// The lock; the u64 is the generation.
pub struct Era(Mutex<u64>);
impl Era {
    pub const fn new() -> Self { Self(Mutex::new(0)) }
    /// A panic elsewhere poisons the lock but leaves the generation whole; carry on.
    fn lock(&self) -> MutexGuard<'_, u64> { self.0.lock().unwrap_or_else(PoisonError::into_inner) }
    /// A sign-in attempt remembers this before it begins and commits with it.
    pub fn now(&self) -> u64 { *self.lock() }
    /// A sign-in commit: None, and `write` never runs, if the pair changed since `since`; else the generation moves, then `write`.
    pub fn replace<R>(&self, since: u64, write: impl FnOnce() -> R) -> Option<R> {
        let mut now = self.lock();
        if *now != since { return None; }
        *now = now.wrapping_add(1);
        Some(write())
    }
    /// A disconnect: always; the generation moves, then `write`.
    pub fn clear<R>(&self, write: impl FnOnce() -> R) -> R { let mut now = self.lock(); *now = now.wrapping_add(1); write() }
    /// A chat's lease: the generation, the client id and a stored token, read together under the lock. `ids` is Ok(None) when there
    /// are none; either side unreadable is Store, either side missing is SignedOut.
    pub fn lease<'a, S: SecretStore>(&'a self, store: &'a TokenStore<S>, ids: impl FnOnce() -> Result<Option<String>, ()>) -> Result<Lease<'a, S>, Gate> {
        let now = self.lock();
        match (ids(), store.load()) {
            (Err(()), _) | (_, Err(_)) => Err(Gate::Store),
            (Ok(Some(client_id)), Ok(Some(_))) => Ok(Lease { era: self, store, generation: *now, client_id }),
            _ => Err(Gate::SignedOut),
        }
    }
}
/// No Clone: one chat turn's hold on the sign-in it began with.
pub struct Lease<'a, S: SecretStore> { era: &'a Era, store: &'a TokenStore<S>, generation: u64, client_id: String }
impl<S: SecretStore> Lease<'_, S> {
    /// One step on the credential (a refresh) with the lease's client id, under the lock. None, and `step` never runs, once the
    /// sign-in changed.
    pub fn with<R>(&self, step: impl FnOnce(&TokenStore<S>, &str) -> R) -> Option<R> {
        let now = self.era.lock();
        if *now == self.generation { Some(step(self.store, &self.client_id)) } else { None }
    }
    pub fn current(&self) -> bool { *self.era.lock() == self.generation }
}
/// One chat turn: a lease, then `ask`, and its result only if the sign-in is still the one it began with.
pub fn turn<S: SecretStore, T>(era: &Era, store: &TokenStore<S>, ids: impl FnOnce() -> Result<Option<String>, ()>, ask: impl FnOnce(&Lease<'_, S>) -> T) -> Result<T, Gate> {
    let lease = era.lease(store, ids)?;
    let reply = ask(&lease);
    if lease.current() { Ok(reply) } else { Err(Gate::SignedOut) }
}
#[cfg(test)]
#[path = "test_coach_session.rs"]
mod tests;
