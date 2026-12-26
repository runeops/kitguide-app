#![allow(dead_code)] // coach_commands::chat calls ask through the session lease; models has no caller yet.
//! Coach chat (Ring 1, D-032): model discovery and one streamed Responses request per member ask, read to completion. No
//! automatic retry on 429, 5xx, network or timeout; a 401 refreshes once and resends once. Holds no prompt wording. Errors are
//! fixed categories that never carry a token, a header or response text, so the UI can fall back to Copy-Prompt.
use crate::coach_session::Lease;
use crate::coach_signin::{refresh, AccessToken, Provider, SignInError};
use crate::coach_tokens::{SecretStore, TokenStore};
use reqwest::{blocking::{Client, Response}, header::{ACCEPT, CONTENT_TYPE}, StatusCode};
use serde_json::{json, Value};
use std::{io::{self, BufRead, BufReader, Read}, sync::mpsc::{sync_channel, Receiver, RecvTimeoutError, SyncSender}, thread, time::{Duration, Instant}};
const API: &str = "https://api.openai.com/v1"; // the only production base; tests alone use Chat::at
pub const MAX_INPUT_BYTES: usize = 16384; pub const MAX_ANSWER_BYTES: usize = 64 * 1024; // UTF-8 bytes
const MAX_ERROR_BYTES: u64 = 8 * 1024; const MAX_MODELS_BYTES: u64 = 256 * 1024;
const MAX_EVENT_BYTES: usize = 512 * 1024; const MAX_STREAM_BYTES: usize = 8 * 1024 * 1024; const READ_CHUNK: usize = 16 * 1024;
#[derive(Debug, PartialEq, Eq)]
pub enum ChatError { SignedOut, Auth, Quota, Network, Timeout, InvalidResponse, TooLarge, Store, Unsupported }
impl ChatError {
    pub fn category(&self) -> &'static str {
        match self { Self::SignedOut => "signed_out", Self::Auth => "auth", Self::Quota => "quota", Self::Network => "network", Self::Timeout => "timeout",
            Self::InvalidResponse => "invalid_response", Self::TooLarge => "too_large", Self::Store => "store", Self::Unsupported => "unsupported" }
    }
    pub fn message(&self) -> &'static str {
        match self {
            Self::SignedOut => "You aren't signed in with ChatGPT. Sign in, or copy the prompt instead.",
            Self::Auth => "ChatGPT didn't accept your sign-in. Sign in again, or copy the prompt instead.",
            Self::Quota => "You've reached your ChatGPT usage limit. Check Manage usage, or copy the prompt instead.",
            Self::Network => "Couldn't reach ChatGPT. Try again later, or copy the prompt instead.",
            Self::Timeout => "ChatGPT took too long to answer. Try again, or copy the prompt instead.",
            Self::InvalidResponse => "ChatGPT's answer was incomplete or unreadable, so it isn't shown. Try again, or copy the prompt instead.",
            Self::TooLarge => "This question or its answer is too long for in-app chat. Copy the prompt instead.",
            Self::Store => "Couldn't read your ChatGPT sign-in from Windows Credential Manager. Try again, or copy the prompt instead.",
            Self::Unsupported => "In-app chat isn't available with your ChatGPT plan right now. Copy the prompt instead.",
        }
    }
}
/// The whole answer and the model asked. No Debug, so the answer never lands in a log or a panic message.
pub struct Answer { pub text: String, pub model: String }
pub struct Chat { base: String, idle: Duration, overall: Duration }
impl Chat {
    pub fn openai() -> Self { Self { base: API.into(), idle: Duration::from_secs(60), overall: Duration::from_secs(180) } }
    #[cfg(test)]
    pub(crate) fn at(base: &str) -> Self { Self { base: base.into(), idle: Duration::from_secs(1), overall: Duration::from_secs(3) } }
    /// Blocking: call off the async runtime. `timeout` bounds each send and each read (idle); `Timed` adds the overall deadline.
    #[allow(deprecated)] fn client(&self) -> Result<Client, ChatError> {
        if rustls::crypto::CryptoProvider::get_default().is_none() { let _ = rustls::crypto::ring::default_provider().install_default(); } // as coach_signin does
        Client::builder().redirect(reqwest::redirect::Policy::none()).https_only(!cfg!(test))
            .connect_timeout(Duration::from_secs(10)).timeout(self.idle).build().map_err(|_| ChatError::Network)
    }
    /// The model ids this sign-in may use, in the listed order without repeats. One refresh, one GET, no retry.
    pub fn models(&self, access: &impl Access) -> Result<Vec<String>, ChatError> {
        let bearer = access.token()?;
        self.list(&self.client()?, access, &bearer)
    }
    fn list(&self, client: &Client, live: &impl Access, access: &AccessToken) -> Result<Vec<String>, ChatError> {
        let deadline = Instant::now() + self.overall;
        if !live.current() { return Err(ChatError::SignedOut); } // the send check: the sign-in still the one this began with
        let response = client.get(format!("{}/models", self.base)).bearer_auth(access.expose()).send().map_err(sent)?;
        if response.status() != StatusCode::OK { return Err(status(response, deadline)); }
        let mut body = Vec::new(); // bounded: one byte over the limit is enough to refuse
        Timed::new(response, deadline).take(MAX_MODELS_BYTES + 1).read_to_end(&mut body).map_err(failed_read)?;
        if body.len() as u64 > MAX_MODELS_BYTES { return Err(ChatError::TooLarge); }
        let listed: Value = serde_json::from_slice(&body).map_err(|_| ChatError::InvalidResponse)?;
        let mut ids: Vec<String> = Vec::new(); // every entry needs a non-empty string id; one malformed entry spoils the list
        for m in listed.get("data").and_then(Value::as_array).ok_or(ChatError::InvalidResponse)? {
            let id = m.get("id").and_then(Value::as_str).filter(|id| !id.is_empty()).ok_or(ChatError::InvalidResponse)?;
            if !ids.iter().any(|seen| seen == id) { ids.push(id.into()); }
        }
        Ok(ids)
    }
    /// One member ask: `instructions` and `input` (chatRequestForTurn's instructions and first_input) go out unchanged in one
    /// POST /responses. With no model, the first id from GET /models is used. The size check runs before any refresh or request.
    pub fn ask(&self, access: &impl Access, instructions: &str, input: &str, model: Option<&str>) -> Result<Answer, ChatError> {
        if instructions.len() + input.len() > MAX_INPUT_BYTES { return Err(ChatError::TooLarge); }
        let mut bearer = access.token()?; // a fresh access token per ask; this is not a retry of the chat call
        let client = self.client()?;
        let model = match model.filter(|m| !m.is_empty()) { Some(m) => m.to_string(), None => self.list(&client, access, &bearer)?.into_iter().next().ok_or(ChatError::Unsupported)? };
        let body = json!({"model": model, "instructions": instructions, "input": [{"role": "user", "content": input}], "store": false, "stream": true}).to_string();
        let (mut response, mut deadline) = self.post(&client, access, &bearer, &body)?;
        if response.status() == StatusCode::UNAUTHORIZED { // one refresh and one resend; a second 401 is Auth below
            bearer = access.token()?;
            (response, deadline) = self.post(&client, access, &bearer, &body)?;
        }
        if response.status() != StatusCode::OK { return Err(status(response, deadline)); }
        let text = read_stream(BufReader::new(Timed::new(response, deadline)))?;
        Ok(Answer { text, model })
    }
    fn post(&self, client: &Client, live: &impl Access, access: &AccessToken, body: &str) -> Result<(Response, Instant), ChatError> {
        let deadline = Instant::now() + self.overall;
        if !live.current() { return Err(ChatError::SignedOut); } // the send check, before the POST and before the one resend
        let response = client.post(format!("{}/responses", self.base)).bearer_auth(access.expose()).header(CONTENT_TYPE, "application/json")
            .header(ACCEPT, "text/event-stream").body(body.to_string()).send().map_err(sent)?;
        Ok((response, deadline))
    }
}
/// Where an ask gets its access token, and whether the sign-in it began with is still current (checked right before each send).
pub trait Access { fn token(&self) -> Result<AccessToken, ChatError>; fn current(&self) -> bool; }
/// The request route's Access: every refresh (the first and the one after a 401) is one step under the session lock with the
/// lease's client id; once the sign-in changed, nothing is read or sent and the ask is SignedOut.
pub struct Leased<'a, S: SecretStore>(pub &'a Lease<'a, S>, pub &'a Provider);
impl<S: SecretStore> Access for Leased<'_, S> {
    fn token(&self) -> Result<AccessToken, ChatError> { let Self(lease, p) = self; lease.with(|store, client_id| token(store, p, client_id)).unwrap_or(Err(ChatError::SignedOut)) }
    fn current(&self) -> bool { self.0.current() }
}
/// An access token through coach_signin::refresh, which saves the rotated refresh token before handing it back.
fn token<S: SecretStore>(store: &TokenStore<S>, p: &Provider, client_id: &str) -> Result<AccessToken, ChatError> {
    refresh(store, p, client_id).map_err(|e| match e {
        SignInError::SignInAgain => ChatError::SignedOut, SignInError::Store(_) => ChatError::Store, SignInError::Network => ChatError::Network, _ => ChatError::Auth })
}
fn sent(e: reqwest::Error) -> ChatError { if e.is_timeout() { ChatError::Timeout } else { ChatError::Network } }
fn failed_read(e: io::Error) -> ChatError {
    let timed_out = e.kind() == io::ErrorKind::TimedOut || e.get_ref().and_then(|inner| inner.downcast_ref::<reqwest::Error>()).is_some_and(reqwest::Error::is_timeout);
    if timed_out { ChatError::Timeout } else { ChatError::Network }
}
/// The overall deadline is a hard cap for the caller: every read through Timed returns by it. The inner reader runs on a helper
/// thread that reads only when asked, one chunk at a time (no read-ahead). reqwest's blocking client has a single `timeout` that is
/// also each body read's wait (no read_timeout; a per-request timeout would replace the 60 s idle wait), so reqwest can't cut a
/// stalled read at the deadline. Contract: the caller gets Timeout at the deadline; a helper still blocked then ends at the idle
/// timeout, finds the caller gone, quits and drops the response, which closes the connection.
struct Timed { ask: SyncSender<usize>, got: Receiver<io::Result<Vec<u8>>>, deadline: Instant }
impl Timed {
    fn new<R: Read + Send + 'static>(mut inner: R, deadline: Instant) -> Self {
        let ((ask, asked), (give, got)) = (sync_channel::<usize>(1), sync_channel(1));
        let _ = thread::Builder::new().name("coach-chat-read".into()).spawn(move || for n in asked { // a failed spawn drops both ends: Network
            let mut buf = vec![0u8; n];
            let read = match inner.read(&mut buf) { Ok(k) => { buf.truncate(k); Ok(buf) } Err(e) => Err(e) };
            if give.send(read).is_err() { break; }
        });
        Self { ask, got, deadline }
    }
}
impl Read for Timed {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        let left = self.deadline.saturating_duration_since(Instant::now());
        if left.is_zero() { return Err(io::ErrorKind::TimedOut.into()); } // the deadline only moves closer, so a late chunk is never used
        if buf.is_empty() { return Ok(0); }
        self.ask.send(buf.len().min(READ_CHUNK)).map_err(|_| io::Error::from(io::ErrorKind::BrokenPipe))?;
        match self.got.recv_timeout(left) {
            Ok(read) => { let bytes = read?; buf[..bytes.len()].copy_from_slice(&bytes); Ok(bytes.len()) }
            Err(RecvTimeoutError::Timeout) => Err(io::ErrorKind::TimedOut.into()),
            Err(RecvTimeoutError::Disconnected) => Err(io::ErrorKind::BrokenPipe.into()),
        }
    }
}
/// A non-200 reply as a category. Only an unclassified status reads the body, bounded, and only for its error code; a failed
/// read of that body is reported as its own timeout or network category.
fn status(response: Response, deadline: Instant) -> ChatError {
    match response.status().as_u16() {
        401 | 403 => ChatError::Auth, 429 => ChatError::Quota, 413 => ChatError::TooLarge, 500..=599 => ChatError::Network,
        _ => {
            let mut body = Vec::new(); // a stalled or cut body is that read failure (timeout or network), never a guess
            if let Err(e) = Timed::new(response, deadline).take(MAX_ERROR_BYTES).read_to_end(&mut body) { return failed_read(e); }
            serde_json::from_slice::<Value>(&body).ok().and_then(|v| v.get("error").and_then(by_code)).unwrap_or(ChatError::InvalidResponse)
        }
    }
}
/// A usage-limit or unsupported-capability code; anything else is the caller's fallback.
fn by_code(error: &Value) -> Option<ChatError> {
    let code = ["code", "type"].iter().filter_map(|k| error.get(*k)?.as_str()).collect::<Vec<_>>().join(" ").to_ascii_lowercase();
    if ["quota", "usage_limit", "rate_limit"].iter().any(|k| code.contains(k)) { Some(ChatError::Quota) } else if code.contains("unsupported") { Some(ChatError::Unsupported) } else { None }
}
/// Server-sent events: the output_text deltas joined, returned only at response.completed. Each line, the event data, the
/// answer and the whole stream are capped, and the read stops at a cap. The JSON `type` names the event; `event:` is ignored.
fn read_stream(mut reader: impl BufRead) -> Result<String, ChatError> {
    let (mut text, mut data, mut buf, mut total) = (String::new(), String::new(), Vec::new(), 0usize);
    loop {
        buf.clear();
        let n = (&mut reader).take(MAX_EVENT_BYTES as u64 + 1).read_until(b'\n', &mut buf).map_err(failed_read)?;
        if n == 0 { return Err(ChatError::InvalidResponse); } // the stream ended before response.completed
        total += n;
        if buf.len() > MAX_EVENT_BYTES || total > MAX_STREAM_BYTES { return Err(ChatError::TooLarge); }
        let line = std::str::from_utf8(&buf).map_err(|_| ChatError::InvalidResponse)?.trim_end_matches(['\n', '\r']);
        if let Some(rest) = line.strip_prefix("data:") {
            if !data.is_empty() { data.push('\n'); }
            data.push_str(rest.strip_prefix(' ').unwrap_or(rest));
            if data.len() > MAX_EVENT_BYTES { return Err(ChatError::TooLarge); }
            continue;
        }
        if !line.is_empty() || data.is_empty() { continue; } // event:, id:, retry: and ":" comment lines carry nothing needed
        let event = std::mem::take(&mut data);
        if event == "[DONE]" { continue; }
        let v: Value = serde_json::from_str(&event).map_err(|_| ChatError::InvalidResponse)?;
        match v.get("type").and_then(Value::as_str).unwrap_or("") {
            "response.output_text.delta" => {
                text.push_str(v.get("delta").and_then(Value::as_str).ok_or(ChatError::InvalidResponse)?);
                if text.len() > MAX_ANSWER_BYTES { return Err(ChatError::TooLarge); }
            }
            "response.completed" if !text.is_empty() => return Ok(text),
            "response.completed" | "response.incomplete" => return Err(ChatError::InvalidResponse),
            "response.failed" => return Err(v.pointer("/response/error").and_then(by_code).unwrap_or(ChatError::InvalidResponse)),
            "error" => return Err(by_code(v.get("error").unwrap_or(&v)).unwrap_or(ChatError::InvalidResponse)),
            _ => {} // other event kinds add nothing to the answer
        }
    }
}
#[cfg(test)]
#[path = "test_coach_chat.rs"]
mod tests;
