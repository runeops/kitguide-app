//! Sign in with ChatGPT, slice 5a: the coach_signin_* request actions, answered here and never sent to the engine. Replies
//! are state words and booleans; errors are fixed texts. coach-signin.json holds only the non-secret client and host ids.
//! In-app Coach chat: coach_chat_send is answered here too (chat), through coach_chat::Chat, never by the engine.
#![cfg_attr(not(windows), allow(dead_code))]
use crate::coach_tokens::{RefreshToken, SecretStore, StoreError, TokenStore};
use serde_json::{json, Value};
use std::{fs, io::{ErrorKind, Read, Write}, path::Path, sync::{atomic::{AtomicBool, Ordering}, Mutex, MutexGuard, PoisonError}};
#[cfg(windows)] use std::os::windows::fs::OpenOptionsExt;
#[cfg(windows)] use {crate::coach_signin::{finish, revoke, Attempt, Provider, SignInError}, std::time::Duration};
#[cfg(windows)] use crate::coach_chat::{Chat, ChatError};
pub const ACTIONS: [&str; 4] = ["coach_signin_status", "coach_signin_start", "coach_signin_disconnect", "coach_signin_manage_usage"];
const FILE: &str = "coach-signin.json"; const USAGE: &str = "https://chatgpt.com/settings/usage"; const MAX_FILE: u64 = 4096;
const STORE: &str = "Couldn't read your ChatGPT sign-in from Windows Credential Manager. Your sign-in state isn't shown. Try again.";
const FOLDER: &str = "Couldn't find Kitguide's data folder. Your ChatGPT sign-in can't be used. Try again."; const BUSY: &str = "A ChatGPT sign-in is already waiting in your browser. Finish it there, or wait a few minutes and try again.";
const BROWSER: &str = "Couldn't open your browser. ChatGPT wasn't opened. Try again."; const SIGN_IN: &str = "Couldn't sign in with ChatGPT. You aren't signed in. Try again.";
const TIMEOUT: &str = "The ChatGPT sign-in timed out. You aren't signed in. Try again."; const DENIED: &str = "ChatGPT sign-in was cancelled in the browser. You aren't signed in. Try again if you want to sign in.";
const SAVE: &str = "Couldn't save your ChatGPT sign-in on this PC. You aren't signed in. Try again.";
const DELETE: &str = "Couldn't remove your ChatGPT sign-in from this PC. It may still be saved here. Try again.";
const READ: &str = "Couldn't read your ChatGPT sign-in file on this PC. Your sign-in state isn't shown. Try again."; const STOPPED: &str = "The ChatGPT sign-in stopped because you disconnected. You aren't signed in. Sign in again if you want to.";
const HALF: &str = "Couldn't finish saving your ChatGPT sign-in on this PC. Part of it is still saved here. Disconnect, then try again.";
static SIGNING_IN: AtomicBool = AtomicBool::new(false);
struct Busy; // released on every exit path of start
impl Drop for Busy { fn drop(&mut self) { SIGNING_IN.store(false, Ordering::SeqCst); } }
static EPOCH: Mutex<u64> = Mutex::new(0); // bumped by every disconnect; a start commits only if it is unchanged since the start began
fn epoch() -> MutexGuard<'static, u64> { EPOCH.lock().unwrap_or_else(PoisonError::into_inner) }
#[derive(Default)] struct Hold(Mutex<Option<Vec<u8>>>); // the new refresh token waits here, in memory only, until commit
impl SecretStore for Hold { fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { Ok(self.0.lock().map_err(|_| StoreError::Backend)?.clone()) }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { *self.0.lock().map_err(|_| StoreError::Backend)? = Some(secret.to_vec()); Ok(()) }
    fn delete(&self) -> Result<(), StoreError> { *self.0.lock().map_err(|_| StoreError::Backend)? = None; Ok(()) } }
/// The request command asks here first; None means the action is the engine's. The payload is never looked at.
pub fn handle(app: &tauri::AppHandle, action: &str) -> Option<Result<Value, &'static str>> { ACTIONS.contains(&action).then(|| answer(app, action)) }
#[cfg(not(windows))] fn answer(_: &tauri::AppHandle, _: &str) -> Result<Value, &'static str> { Err("Sign in with ChatGPT is available only on Windows.") }
#[cfg(windows)] fn answer(app: &tauri::AppHandle, action: &str) -> Result<Value, &'static str> {
    use {crate::coach_tokens::CredentialManager, tauri::Manager, tauri_plugin_opener::OpenerExt};
    let open = |url: &str| app.opener().open_url(url, None::<&str>).map_err(|_| ());
    if action == "coach_signin_manage_usage" { return manage_usage(open); }
    let (dir, store) = (app.path().app_local_data_dir().ok(), CredentialManager::open().map(TokenStore::new).ok());
    if action == "coach_signin_disconnect" { return disconnect(dir.as_deref(), store.as_ref(), &Provider::openai()); } // clears what it can reach
    let (dir, store) = (dir.ok_or(FOLDER)?, store.ok_or(STORE)?);
    if action == "coach_signin_status" { return status(&dir, &store); }
    start(&dir, &store, &Provider::openai(), open, |a, issued, held| finish(a, issued, &Provider::openai(), held, Duration::from_secs(300)).map(|s| s.client_id))
}
/// coach_chat_send (Ring 1, D-032), always an Ok reply so its code survives: { ok: true, text, answer, model }, or { ok: false,
/// code, error } with a fixed text. No request text, token, path or upstream text goes into a reply; the request goes out unchanged.
#[cfg(not(windows))] pub fn chat(_: &tauri::AppHandle, _: &Value) -> Value { windows_only() }
#[cfg(windows)] pub fn chat(app: &tauri::AppHandle, request: &Value) -> Value {
    use {crate::coach_tokens::CredentialManager, tauri::Manager};
    let ask = match ask_of(request) { Ok(ask) => ask, Err(refused) => return refused };
    let (Some(dir), Ok(credential)) = (app.path().app_local_data_dir().ok(), CredentialManager::open()) else { return chat_failed(&ChatError::Store) };
    match converse(&dir, credential, &EPOCH, |s, id| Chat::openai().ask(s, &Provider::openai(), id, ask.instructions, ask.input, ask.model)) {
        Ok(Ok(answer)) => answered(&answer.text, &answer.model), Ok(Err(e)) => chat_failed(&e),
        Err(gate) => gate.refusal(),
    }
}
#[cfg(windows)] fn chat_failed(e: &ChatError) -> Value { refused(e.category()) }
const MAX_ASK: usize = 16384; // coach_chat::MAX_INPUT_BYTES; coach_chat is Windows-only, so the Windows test pins the two equal
// static, not const: coachSignin.test.ts reads every `const NAME: &str` text here as one of the sign-in view's fixed texts
static MALFORMED: &str = "Kitguide couldn't read this chat request, so nothing was sent. Copy the prompt instead.";
/// Each ChatError category with its fixed text, as ChatError::message (the Windows test pins every pair), so the mapping is
/// plain data tested on every platform. Index 5, invalid_response, also answers an unknown category.
static CHAT_TEXTS: [(&str, &str); 9] = [
    ("signed_out", "You aren't signed in with ChatGPT. Sign in, or copy the prompt instead."),
    ("auth", "ChatGPT didn't accept your sign-in. Sign in again, or copy the prompt instead."),
    ("quota", "You've reached your ChatGPT usage limit. Check Manage usage, or copy the prompt instead."),
    ("network", "Couldn't reach ChatGPT. Try again later, or copy the prompt instead."),
    ("timeout", "ChatGPT took too long to answer. Try again, or copy the prompt instead."),
    ("invalid_response", "ChatGPT's answer was incomplete or unreadable, so it isn't shown. Try again, or copy the prompt instead."),
    ("too_large", "This question or its answer is too long for in-app chat. Copy the prompt instead."),
    ("store", "Couldn't read your ChatGPT sign-in from Windows Credential Manager. Try again, or copy the prompt instead."),
    ("unsupported", "In-app chat isn't available with your ChatGPT plan right now. Copy the prompt instead."),
];
fn refused(category: &str) -> Value { let &(code, text) = CHAT_TEXTS.iter().find(|(c, _)| *c == category).unwrap_or(&CHAT_TEXTS[5]); failed(code, text) }
#[cfg(any(test, not(windows)))] fn windows_only() -> Value { failed("unsupported", "In-app Coach chat is available only on Windows.") }
fn failed(code: &'static str, error: &'static str) -> Value { json!({"ok": false, "code": code, "error": error}) }
fn answered(text: &str, model: &str) -> Value { json!({"ok": true, "text": text, "answer": text, "model": model}) } // the renderer reads text
/// coachPack's ChatRequest, borrowed unchanged. No Debug: it holds the member's input.
struct Ask<'a> { instructions: &'a str, input: &'a str, model: Option<&'a str> }
/// Both strings present and not blank, together at most MAX_ASK UTF-8 bytes; a model absent is None, present it must be text
/// that isn't blank (null, a number or "" is malformed, as for the two strings). Other keys are ignored.
fn ask_of(request: &Value) -> Result<Ask<'_>, Value> {
    let text = |key: &'static str| request.get(key).and_then(Value::as_str).filter(|s| !s.trim().is_empty());
    let model = match request.get("model") { None => None, Some(_) => Some(text("model").ok_or_else(|| failed("invalid_response", MALFORMED))?) };
    let (Some(instructions), Some(input)) = (text("instructions"), text("first_input")) else { return Err(failed("invalid_response", MALFORMED)) };
    if instructions.len() + input.len() > MAX_ASK { return Err(refused("too_large")); }
    Ok(Ask { instructions, input, model })
}
#[derive(Debug, PartialEq, Eq)] enum Gate { SignedOut, Store }
impl Gate { fn refusal(&self) -> Value { refused(match self { Self::SignedOut => "signed_out", Self::Store => "store" }) } }
/// The chat's own view of the credential. Each request opens its own store, so the store locks don't exclude a disconnect or a
/// sign-in; instead a write or delete (the ask's refresh rotating the token) lands only under the epoch lock, held just for that
/// local write, and only if no disconnect came since `mine`. So an old token can never undo a disconnect or replace a newer
/// sign-in's token (commit writes under the same lock, after the bump). Reads pass through.
struct Fenced<'e, S> { inner: S, era: &'e Mutex<u64>, mine: u64 }
impl<S: SecretStore> Fenced<'_, S> {
    fn fenced<R>(&self, change: impl FnOnce(&S) -> Result<R, StoreError>) -> Result<R, StoreError> {
        let now = self.era.lock().unwrap_or_else(PoisonError::into_inner); if *now != self.mine { return Err(StoreError::Backend); }
        change(&self.inner)
    }
}
impl<S: SecretStore> SecretStore for Fenced<'_, S> { fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { self.inner.read() }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { self.fenced(|s| s.write(secret)) } fn delete(&self) -> Result<(), StoreError> { self.fenced(S::delete) } }
/// The ids and the stored token first (no network, as status), then `ask` with the client id and the fenced store. `era` (EPOCH) is
/// read before and checked after, never held across the call. Changed: a disconnect came meanwhile, so SignedOut and the result is dropped.
fn converse<'e, S: SecretStore, T>(dir: &Path, credential: S, era: &'e Mutex<u64>, ask: impl FnOnce(&TokenStore<Fenced<'e, S>>, &str) -> T) -> Result<T, Gate> {
    let mine = *era.lock().unwrap_or_else(PoisonError::into_inner);
    let store = TokenStore::new(Fenced { inner: credential, era, mine });
    let client_id = match (read_ids(dir), store.load()) { (Err(()), _) | (_, Err(_)) => return Err(Gate::Store), (Ok(Some(ids)), Ok(Some(_))) => ids.client_id, _ => return Err(Gate::SignedOut) };
    let reply = ask(&store, &client_id);
    if *era.lock().unwrap_or_else(PoisonError::into_inner) != mine { return Err(Gate::SignedOut); }
    Ok(reply)
}
#[derive(Debug, PartialEq, Eq)]
struct Ids { client_id: String, host_id: String }
/// Ok(None): missing, linked, non-plain, oversized or invalid; Err: there but unreadable. Opened without following a link.
fn read_ids(dir: &Path) -> Result<Option<Ids>, ()> {
    let (path, mut bytes, mut options) = (dir.join(FILE), Vec::new(), fs::OpenOptions::new());
    match fs::symlink_metadata(&path) { Ok(m) if m.file_type().is_file() => {} Err(e) if e.kind() != ErrorKind::NotFound => return Err(()), _ => return Ok(None) }
    #[cfg(windows)] options.custom_flags(0x0020_0000); // FILE_FLAG_OPEN_REPARSE_POINT: a link swapped in is opened as itself
    let file = match options.read(true).open(&path) { Ok(f) => f, Err(e) if e.kind() == ErrorKind::NotFound => return Ok(None), Err(_) => return Err(()) };
    if !file.metadata().map_err(|_| ())?.file_type().is_file() { return Ok(None); } // a link swapped in after the check
    file.take(MAX_FILE + 1).read_to_end(&mut bytes).map_err(|_| ())?;
    let v: Option<Value> = serde_json::from_slice(&bytes).ok().filter(|_| bytes.len() as u64 <= MAX_FILE);
    let get = |k: &str| v.as_ref()?.get(k).and_then(Value::as_str).filter(|s| !s.is_empty()).map(String::from);
    Ok(get("client_id").zip(get("ext_agent_host_id")).map(|(client_id, host_id)| Ids { client_id, host_id }))
}
/// A create_new temp file in the same folder, synced, renamed over a missing or plain target (never a link or folder); removed on failure.
fn write_ids(dir: &Path, ids: &Ids) -> Result<(), ()> {
    fs::create_dir_all(dir).map_err(|_| ())?;
    let nanos = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(0, |d| d.as_nanos());
    let (path, temp) = (dir.join(FILE), dir.join(format!("{FILE}.{}-{nanos}.tmp", std::process::id())));
    let mut file = fs::OpenOptions::new().write(true).create_new(true).open(&temp).map_err(|_| ())?;
    let written = file.write_all(json!({"client_id": ids.client_id, "ext_agent_host_id": ids.host_id}).to_string().as_bytes()).and_then(|()| file.sync_all());
    drop(file);
    let plain = fs::symlink_metadata(&path).map_or(true, |m| m.file_type().is_file());
    if written.is_ok() && plain && fs::rename(&temp, &path).is_ok() { return Ok(()); }
    let _ = fs::remove_file(&temp);
    Err(())
}
/// remove_file removes a link itself, never its target. Missing is fine.
fn delete_ids(dir: &Path) -> Result<(), ()> {
    let path = dir.join(FILE);
    if fs::symlink_metadata(&path).is_err_and(|e| e.kind() == ErrorKind::NotFound) { return Ok(()); }
    fs::remove_file(&path).map_err(|_| ())
}
/// Only the URL Rust built: https, host exactly auth.openai.com, no user, password or port.
fn auth_url(value: &str) -> bool {
    url::Url::parse(value).is_ok_and(|u| u.scheme() == "https" && u.host_str() == Some("auth.openai.com") && u.username().is_empty() && u.password().is_none() && u.port().is_none())
}
/// No network and no write.
fn status<S: SecretStore>(dir: &Path, store: &TokenStore<S>) -> Result<Value, &'static str> {
    let state = match store.load().map_err(|_| STORE)? { None => "signed_out", Some(_) if read_ids(dir).map_err(|()| READ)?.is_some() => "signed_in", Some(_) => "sign_in_again" };
    Ok(json!({"state": state}))
}
fn manage_usage(open: impl Fn(&str) -> Result<(), ()>) -> Result<Value, &'static str> { open(USAGE).map(|()| json!({})).map_err(|()| BROWSER) }
/// Under the epoch lock, only if no disconnect came since `mine`: the token, then the ids; failed ids take the token back out.
fn commit<S: SecretStore>(dir: &Path, store: &TokenStore<S>, mine: u64, token: &RefreshToken, ids: &Ids) -> Result<Value, &'static str> {
    let now = epoch(); if *now != mine { return Err(STOPPED); }
    store.save(token).map_err(|_| SAVE)?;
    if write_ids(dir, ids).is_err() { return Err(if store.disconnect().is_ok() { SAVE } else { HALF }); }
    Ok(json!({"state": "signed_in"}))
}
#[cfg(windows)] fn new_host_id() -> Result<String, &'static str> {
    let mut b = [0u8; 16];
    getrandom::fill(&mut b).map_err(|_| SIGN_IN)?;
    (b[6], b[8]) = ((b[6] & 0x0f) | 0x40, (b[8] & 0x3f) | 0x80); // version 4, RFC 4122 variant
    let h: String = b.iter().map(|x| format!("{x:02x}")).collect();
    Ok(format!("urn:uuid:{}-{}-{}-{}-{}", &h[..8], &h[8..12], &h[12..16], &h[16..20], &h[20..]))
}
/// `finish` waits for the browser and saves the new refresh token in `held`; it returns the issued client id.
#[cfg(windows)] fn start<S: SecretStore>(dir: &Path, store: &TokenStore<S>, p: &Provider, open: impl Fn(&str) -> Result<(), ()>,
    finish: impl FnOnce(Attempt, Option<&str>, &TokenStore<Hold>) -> Result<String, SignInError>) -> Result<Value, &'static str> {
    if SIGNING_IN.swap(true, Ordering::SeqCst) { return Err(BUSY); }
    let (_busy, mine) = (Busy, *epoch());
    let saved = read_ids(dir).map_err(|()| READ)?;
    let host_id = match &saved { Some(ids) => ids.host_id.clone(), None => new_host_id()? };
    let issued = saved.as_ref().map(|ids| ids.client_id.as_str());
    let fail = |e: SignInError| match e { SignInError::Timeout => TIMEOUT, SignInError::Denied => DENIED, _ => SIGN_IN };
    let attempt = Attempt::begin(&host_id).map_err(fail)?; // the loopback listener is bound before the browser opens
    let url = attempt.authorize_url(issued);
    if !auth_url(&url) || open(&url).is_err() { return Err(BROWSER); }
    let held = TokenStore::new(Hold::default());
    let client_id = finish(attempt, issued, &held).map_err(fail)?; // the access and ID tokens are dropped in there
    let (token, ids) = (held.load().ok().flatten().ok_or(SIGN_IN)?, Ids { client_id, host_id });
    let done = commit(dir, store, mine, &token, &ids);
    if done == Err(STOPPED) { let _ = revoke(p, &token, &ids.client_id); } // a disconnect came while the browser waited
    done
}
/// Bumps the epoch, holding its lock to the end, so a waiting start never commits after this. A None side is still reported.
#[cfg(windows)] fn disconnect<S: SecretStore>(dir: Option<&Path>, store: Option<&TokenStore<S>>, p: &Provider) -> Result<Value, &'static str> {
    let mut now = epoch(); *now = now.wrapping_add(1);
    let confirmed = match (store.map(TokenStore::load), dir.and_then(|d| read_ids(d).ok().flatten())) { (Some(Ok(Some(token))), Some(ids)) => revoke(p, &token, &ids.client_id).is_ok(), _ => false };
    let (credential, file) = (store.is_some_and(|s| s.disconnect().is_ok()), dir.is_some_and(|d| delete_ids(d).is_ok())); // always, whatever the revoke did
    if !credential || !file { return Err(DELETE); }
    Ok(json!({"state": "signed_out", "revoke_confirmed": confirmed}))
}
#[cfg(all(test, windows))]
#[path = "test_coach_commands.rs"]
mod tests;
#[cfg(test)]
#[path = "test_coach_chat_command.rs"]
mod chat_tests;
