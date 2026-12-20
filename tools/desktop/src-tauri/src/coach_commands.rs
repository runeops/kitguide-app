//! Sign in with ChatGPT, slice 5a: the coach_signin_* request actions, answered here and never sent to the engine. Replies
//! are state words and booleans; errors are fixed texts. coach-signin.json holds only the non-secret client and host ids.
#![cfg_attr(not(windows), allow(dead_code))]
use crate::coach_tokens::{SecretStore, TokenStore};
use serde_json::{json, Value};
use std::{fs, io::{ErrorKind, Read, Write}, path::Path, sync::atomic::{AtomicBool, Ordering}};
#[cfg(windows)] use {crate::coach_signin::{finish, revoke, Attempt, Provider, SignInError}, std::time::Duration};
pub const ACTIONS: [&str; 4] = ["coach_signin_status", "coach_signin_start", "coach_signin_disconnect", "coach_signin_manage_usage"];
const FILE: &str = "coach-signin.json"; const USAGE: &str = "https://chatgpt.com/settings/usage"; const MAX_FILE: u64 = 4096;
const STORE: &str = "Couldn't read your ChatGPT sign-in from Windows Credential Manager. Your sign-in state isn't shown. Try again.";
const FOLDER: &str = "Couldn't find Kitguide's data folder. Your ChatGPT sign-in can't be used. Try again."; const BUSY: &str = "A ChatGPT sign-in is already waiting in your browser. Finish it there, or wait a few minutes and try again.";
const BROWSER: &str = "Couldn't open your browser. ChatGPT wasn't opened. Try again."; const SIGN_IN: &str = "Couldn't sign in with ChatGPT. You aren't signed in. Try again.";
const TIMEOUT: &str = "The ChatGPT sign-in timed out. You aren't signed in. Try again."; const DENIED: &str = "ChatGPT sign-in was cancelled in the browser. You aren't signed in. Try again if you want to sign in.";
const SAVE: &str = "Couldn't save your ChatGPT sign-in on this PC. You aren't signed in. Try again.";
const DELETE: &str = "Couldn't remove your ChatGPT sign-in from this PC. It may still be saved here. Try again.";
static SIGNING_IN: AtomicBool = AtomicBool::new(false);
struct Busy; // released on every exit path of start
impl Drop for Busy { fn drop(&mut self) { SIGNING_IN.store(false, Ordering::SeqCst); } }
/// The request command asks here first; None means the action is the engine's. The payload is never looked at.
pub fn handle(app: &tauri::AppHandle, action: &str) -> Option<Result<Value, &'static str>> { ACTIONS.contains(&action).then(|| answer(app, action)) }
#[cfg(not(windows))] fn answer(_: &tauri::AppHandle, _: &str) -> Result<Value, &'static str> { Err("Sign in with ChatGPT is available only on Windows.") }
#[cfg(windows)] fn answer(app: &tauri::AppHandle, action: &str) -> Result<Value, &'static str> {
    use {crate::coach_tokens::CredentialManager, tauri::Manager, tauri_plugin_opener::OpenerExt};
    let open = |url: &str| app.opener().open_url(url, None::<&str>).map_err(|_| ());
    if action == "coach_signin_manage_usage" { return manage_usage(open); }
    let dir = app.path().app_local_data_dir().map_err(|_| FOLDER)?;
    let store = TokenStore::new(CredentialManager::open().map_err(|_| STORE)?);
    match action {
        "coach_signin_status" => status(&dir, &store),
        "coach_signin_start" => start(&dir, &store, &Provider::openai(), open, Duration::from_secs(300)),
        _ => disconnect(&dir, &store, &Provider::openai()),
    }
}
#[derive(Debug, PartialEq, Eq)]
struct Ids { client_id: String, host_id: String }
/// None for a missing, linked, non-plain, oversized or invalid file. A link is never opened.
fn read_ids(dir: &Path) -> Option<Ids> {
    let (path, mut bytes) = (dir.join(FILE), Vec::new());
    if !fs::symlink_metadata(&path).ok()?.file_type().is_file() { return None; }
    fs::File::open(&path).ok()?.take(MAX_FILE + 1).read_to_end(&mut bytes).ok()?;
    let v: Value = serde_json::from_slice(&bytes).ok().filter(|_| bytes.len() as u64 <= MAX_FILE)?;
    let get = |k: &str| v.get(k).and_then(Value::as_str).filter(|s| !s.is_empty()).map(String::from);
    Some(Ids { client_id: get("client_id")?, host_id: get("ext_agent_host_id")? })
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
    let state = match (store.load().map_err(|_| STORE)?, read_ids(dir)) { (None, _) => "signed_out", (Some(_), None) => "sign_in_again", (Some(_), Some(_)) => "signed_in" };
    Ok(json!({"state": state}))
}
fn manage_usage(open: impl Fn(&str) -> Result<(), ()>) -> Result<Value, &'static str> { open(USAGE).map(|()| json!({})).map_err(|()| BROWSER) }
/// Saves the ids after finish saved the refresh token; if that fails the new token goes too, so status never shows half a sign-in.
fn keep_ids<S: SecretStore>(dir: &Path, store: &TokenStore<S>, ids: &Ids) -> Result<Value, &'static str> {
    if write_ids(dir, ids).is_err() { let _ = store.disconnect(); return Err(SAVE); }
    Ok(json!({"state": "signed_in"}))
}
#[cfg(windows)] fn new_host_id() -> Result<String, &'static str> {
    let mut b = [0u8; 16];
    getrandom::fill(&mut b).map_err(|_| SIGN_IN)?;
    (b[6], b[8]) = ((b[6] & 0x0f) | 0x40, (b[8] & 0x3f) | 0x80); // version 4, RFC 4122 variant
    let h: String = b.iter().map(|x| format!("{x:02x}")).collect();
    Ok(format!("urn:uuid:{}-{}-{}-{}-{}", &h[..8], &h[8..12], &h[12..16], &h[16..20], &h[20..]))
}
#[cfg(windows)] fn start<S: SecretStore>(dir: &Path, store: &TokenStore<S>, p: &Provider, open: impl Fn(&str) -> Result<(), ()>, wait: Duration) -> Result<Value, &'static str> {
    if SIGNING_IN.swap(true, Ordering::SeqCst) { return Err(BUSY); }
    let (_busy, saved) = (Busy, read_ids(dir));
    let host_id = match &saved { Some(ids) => ids.host_id.clone(), None => new_host_id()? };
    let issued = saved.as_ref().map(|ids| ids.client_id.as_str());
    let fail = |e: SignInError| match e { SignInError::Timeout => TIMEOUT, SignInError::Denied => DENIED, _ => SIGN_IN };
    let attempt = Attempt::begin(&host_id).map_err(fail)?; // the loopback listener is bound before the browser opens
    let url = attempt.authorize_url(issued);
    if !auth_url(&url) || open(&url).is_err() { return Err(BROWSER); }
    let session = finish(attempt, issued, p, store, wait).map_err(fail)?; // saves only the refresh token
    keep_ids(dir, store, &Ids { client_id: session.client_id, host_id }) // the access and ID tokens are dropped here
}
#[cfg(windows)] fn disconnect<S: SecretStore>(dir: &Path, store: &TokenStore<S>, p: &Provider) -> Result<Value, &'static str> {
    let confirmed = match (store.load(), read_ids(dir)) { (Ok(Some(token)), Some(ids)) => revoke(p, &token, &ids.client_id).is_ok(), _ => false };
    let (credential, file) = (store.disconnect(), delete_ids(dir)); // always, whatever the revoke did
    if credential.is_err() || file.is_err() { return Err(DELETE); }
    Ok(json!({"state": "signed_out", "revoke_confirmed": confirmed}))
}
#[cfg(all(test, windows))]
#[path = "test_coach_commands.rs"]
mod tests;
