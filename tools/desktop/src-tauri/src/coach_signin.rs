#![allow(dead_code)] // Sign-in slice 5a calls begin, finish and revoke; refresh waits for the coach chat (slice 6).
//! Sign in with ChatGPT (slice 4), Kitguide's own PKCE loopback client. Errors never carry a token, code, verifier, state or URL.
use crate::coach_tokens::{RefreshError, RefreshToken, SecretStore, StoreError, TokenStore};
use base64::{engine::general_purpose::URL_SAFE_NO_PAD, Engine};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::{fmt, io::{Read, Write}, net::{Ipv4Addr, TcpListener, TcpStream}, time::{Duration, Instant}};
const AUTH: &str = "https://auth.openai.com"; // the only production host; tests alone use Provider::at
const CALLBACK_PATH: &str = "/auth/callback";
const SCOPE: &str = "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct";
const PLAN_SCOPE: &str = "chatgpt.tokens.use.direct"; const RESOURCE: &str = "https://api.openai.com/v1"; const DYNAMIC: &str = "dynamic_agent_client";
const PAGE: &str = "<!doctype html><meta charset=utf-8><title>Kitguide</title><p>You can close this tab and return to Kitguide.</p>";
const MAX_REQUEST_BYTES: usize = 8192; const MAX_HTTP_BYTES: u64 = 64 * 1024;
#[derive(Debug, PartialEq, Eq)]
pub enum SignInError { Random, Loopback, Timeout, Denied, BadCallback, State, Network, Response, IdToken, PlanNotGranted, Store(StoreError), SignInAgain }
macro_rules! secret { ($n:ident) => {
    pub struct $n(String); // no Clone, no Display, redacted Debug: the only way out is `expose`
    impl $n { pub fn expose(&self) -> &str { &self.0 } }
    impl fmt::Debug for $n { fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result { f.write_str(concat!(stringify!($n), "(<redacted>)")) } }
}; }
secret!(AccessToken); secret!(IdToken);
fn same(a: &str, b: &str) -> bool { a.len() == b.len() && a.bytes().zip(b.bytes()).fold(0u8, |acc, (x, y)| acc | (x ^ y)) == 0 } // no early exit
fn random() -> Result<String, SignInError> { let mut b = [0u8; 32]; getrandom::fill(&mut b).map_err(|_| SignInError::Random)?; Ok(URL_SAFE_NO_PAD.encode(b)) }
fn challenge(verifier: &str) -> String { URL_SAFE_NO_PAD.encode(Sha256::digest(verifier.as_bytes())) }
fn form(pairs: &[(&str, &str)]) -> String { url::form_urlencoded::Serializer::new(String::new()).extend_pairs(pairs.iter().copied()).finish() }
pub struct Attempt { verifier: String, state: String, nonce: String, redirect_uri: String, host_id: String, listener: TcpListener }
impl fmt::Debug for Attempt { fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result { f.write_str("Attempt(<redacted>)") } }
impl Attempt {
    pub fn begin(host_id: &str) -> Result<Self, SignInError> {
        let listener = TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).map_err(|_| SignInError::Loopback)?;
        let port = listener.local_addr().map_err(|_| SignInError::Loopback)?.port();
        Ok(Self { verifier: random()?, state: random()?, nonce: random()?, redirect_uri: format!("http://127.0.0.1:{port}{CALLBACK_PATH}"), host_id: host_id.into(), listener })
    }
    /// `issued` is the client id from an earlier sign-in; None registers with dynamic_agent_client. Slice 5 opens it.
    pub fn authorize_url(&self, issued: Option<&str>) -> String {
        let code_challenge = challenge(&self.verifier);
        let mut pairs: Vec<(&str, &str)> = vec![("response_type", "code"), ("client_id", issued.unwrap_or(DYNAMIC)), ("redirect_uri", &self.redirect_uri), ("scope", SCOPE),
            ("resource", RESOURCE), ("state", &self.state), ("nonce", &self.nonce), ("code_challenge_method", "S256"), ("code_challenge", &code_challenge), ("ext_agent_host_id", &self.host_id)];
        if issued.is_none() { pairs.push(("agent_name_hint", "Kitguide")); }
        format!("{AUTH}/api/accounts/authorize?{}", form(&pairs))
    }
}
fn read_target(stream: &mut TcpStream, deadline: Instant) -> Option<String> {
    let (mut buf, mut byte) = (Vec::new(), [0u8; 1]);
    while buf.len() < MAX_REQUEST_BYTES && Instant::now() < deadline && matches!(stream.read(&mut byte), Ok(1)) {
        buf.push(byte[0]);
        if buf.ends_with(b"\r\n\r\n") { break; }
    }
    let head = String::from_utf8(buf).ok()?; // the request head, read up to MAX_REQUEST_BYTES or the deadline
    let mut parts = head.lines().next()?.split(' ');
    match (parts.next(), parts.next(), parts.next()) { (Some("GET"), Some(target), Some(v)) if v.starts_with("HTTP/") => Some(target.into()), _ => None }
}
/// Waits for /auth/callback and returns (code, issued client id). Every request gets the same static PAGE.
fn wait_for_callback(attempt: &Attempt, issued: Option<&str>, wait: Duration) -> Result<(String, String), SignInError> {
    let deadline = Instant::now() + wait;
    attempt.listener.set_nonblocking(true).map_err(|_| SignInError::Loopback)?;
    loop {
        if Instant::now() >= deadline { return Err(SignInError::Timeout); }
        let mut stream = match attempt.listener.accept() {
            Ok((stream, peer)) if peer.ip().is_loopback() => stream,
            Ok(_) => continue,
            Err(_) => { std::thread::sleep(Duration::from_millis(50)); continue; } }; // nothing yet, or a client gave up
        let left = deadline.saturating_duration_since(Instant::now()).clamp(Duration::from_millis(1), Duration::from_secs(5));
        let _ = (stream.set_nonblocking(false), stream.set_read_timeout(Some(left)), stream.set_write_timeout(Some(Duration::from_secs(5))));
        let target = read_target(&mut stream, deadline);
        let _ = write!(stream, "HTTP/1.1 200 OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nCache-Control: no-store\r\nConnection: close\r\n\r\n{PAGE}", PAGE.len());
        let Some(target) = target else { continue };
        let (path, query) = target.split_once('?').unwrap_or((target.as_str(), ""));
        if path != CALLBACK_PATH { continue; }
        let get = |k: &str| url::form_urlencoded::parse(query.as_bytes()).find(|(q, _)| q == k).map(|(_, v)| v.into_owned());
        if !same(&get("state").unwrap_or_default(), &attempt.state) { return Err(SignInError::State); }
        if get("error").is_some() { return Err(SignInError::Denied); }
        let code = get("code").filter(|c| !c.is_empty()).ok_or(SignInError::BadCallback)?;
        return match (issued, get("client_id")) {
            (Some(known), got) if got.as_deref().is_none_or(|g| same(known, g)) => Ok((code, known.to_string())),
            (None, Some(got)) if !got.is_empty() && got != DYNAMIC => Ok((code, got)),
            _ => Err(SignInError::BadCallback),
        };
    }
}
pub struct Provider { base: String }
impl Provider {
    pub fn openai() -> Self { Self { base: AUTH.into() } }
    #[cfg(test)]
    pub(crate) fn at(base: &str) -> Self { Self { base: base.into() } }
    /// GET (no body) or form POST; only HTTP 200 with a body up to MAX_HTTP_BYTES is read. Call off the async runtime.
    #[allow(deprecated)] fn send(&self, path: &str, post: Option<String>) -> Result<Vec<u8>, SignInError> {
        if rustls::crypto::CryptoProvider::get_default().is_none() { let _ = rustls::crypto::ring::default_provider().install_default(); } // as the updater plugin does
        let client = reqwest::blocking::Client::builder().redirect(reqwest::redirect::Policy::none()).https_only(!cfg!(test))
            .connect_timeout(Duration::from_secs(10)).timeout(Duration::from_secs(30)).build().map_err(|_| SignInError::Network)?;
        let url = format!("{}{path}", self.base);
        let request = match post { Some(body) => client.post(url).header("content-type", "application/x-www-form-urlencoded").body(body), None => client.get(url) };
        let response = request.send().map_err(|_| SignInError::Network)?;
        if response.status() != reqwest::StatusCode::OK { return Err(SignInError::Response); }
        let mut body = Vec::new(); // bounded: one byte over the limit is enough to refuse
        response.take(MAX_HTTP_BYTES + 1).read_to_end(&mut body).map_err(|_| SignInError::Network)?;
        if body.len() as u64 > MAX_HTTP_BYTES { return Err(SignInError::Response); }
        Ok(body)
    }
    fn fetch(&self, path: &str, post: Option<String>) -> Result<Value, SignInError> { serde_json::from_slice(&self.send(path, post)?).map_err(|_| SignInError::Response) }
}
#[derive(Debug)] // AccessToken and IdToken print redacted; the client id is not a secret
pub struct Session { pub access: AccessToken, pub id: Option<IdToken>, pub client_id: String }
fn field<'a>(v: &'a Value, k: &str) -> Option<&'a str> { v.get(k).and_then(Value::as_str) }
fn b64(s: Option<&str>) -> Result<Vec<u8>, SignInError> { URL_SAFE_NO_PAD.decode(s.ok_or(SignInError::IdToken)?).map_err(|_| SignInError::IdToken) }
fn json_part(s: &str) -> Result<Value, SignInError> { serde_json::from_slice(&b64(Some(s))?).map_err(|_| SignInError::IdToken) }
fn check_id_token(p: &Provider, jwt: &str, client_id: &str, nonce: Option<&str>) -> Result<(), SignInError> {
    let [head, body, sig] = jwt.split('.').collect::<Vec<_>>()[..] else { return Err(SignInError::IdToken) };
    let header = json_part(head)?;
    let kid = field(&header, "kid").filter(|_| field(&header, "alg") == Some("RS256")).ok_or(SignInError::IdToken)?;
    let jwks = p.fetch("/.well-known/jwks.json", None)?;
    let key = jwks.get("keys").and_then(Value::as_array).into_iter().flatten().find(|k| field(k, "kid") == Some(kid) && field(k, "kty") == Some("RSA")).ok_or(SignInError::IdToken)?;
    let (n, e) = (b64(field(key, "n"))?, b64(field(key, "e"))?);
    ring::signature::RsaPublicKeyComponents { n: &n, e: &e }.verify(&ring::signature::RSA_PKCS1_2048_8192_SHA256, format!("{head}.{body}").as_bytes(), &b64(Some(sig))?).map_err(|_| SignInError::IdToken)?;
    let c = json_part(body)?;
    let aud = match c.get("aud") { Some(Value::String(a)) => a == client_id, Some(Value::Array(a)) => a.iter().any(|x| x.as_str() == Some(client_id)), _ => false };
    let now = std::time::SystemTime::now().duration_since(std::time::UNIX_EPOCH).map_or(u64::MAX, |d| d.as_secs());
    let fresh = c.get("exp").and_then(Value::as_u64).is_some_and(|exp| exp > now);
    let nonce_ok = nonce.is_none_or(|want| field(&c, "nonce").is_some_and(|got| same(got, want)));
    if field(&c, "iss") == Some(AUTH) && aud && fresh && nonce_ok { Ok(()) } else { Err(SignInError::IdToken) }
}
/// A token response: the plan scope, the ID token (required on sign-in, when `nonce` is Some), both tokens.
fn session(p: &Provider, v: &Value, client_id: &str, nonce: Option<&str>) -> Result<(Session, RefreshToken), SignInError> {
    if !field(v, "scope").unwrap_or("").split(' ').any(|s| s == PLAN_SCOPE) { return Err(SignInError::PlanNotGranted); }
    let id = match field(v, "id_token") { Some(jwt) => { check_id_token(p, jwt, client_id, nonce)?; Some(IdToken(jwt.into())) } None if nonce.is_some() => return Err(SignInError::IdToken), None => None };
    let need = |k| field(v, k).filter(|s| !s.is_empty()).ok_or(SignInError::Response);
    let refresh = RefreshToken::new(need("refresh_token")?.into()).map_err(SignInError::Store)?;
    Ok((Session { access: AccessToken(need("access_token")?.into()), id, client_id: client_id.into() }, refresh))
}
/// Waits for the callback, exchanges the code and saves only the refresh token. The attempt is used once.
pub fn finish<S: SecretStore>(attempt: Attempt, issued: Option<&str>, p: &Provider, store: &TokenStore<S>, wait: Duration) -> Result<Session, SignInError> {
    let (code, client_id) = wait_for_callback(&attempt, issued, wait)?;
    let body = form(&[("grant_type", "authorization_code"), ("client_id", &client_id), ("code", &code), ("code_verifier", &attempt.verifier), ("redirect_uri", &attempt.redirect_uri), ("resource", RESOURCE)]);
    let (session, refresh) = session(p, &p.fetch("/api/accounts/oauth/token", Some(body))?, &client_id, Some(&attempt.nonce))?;
    store.save(&refresh).map_err(SignInError::Store)?;
    Ok(session)
}
/// A new access token through TokenStore::refresh, which saves the rotated refresh token before returning.
pub fn refresh<S: SecretStore>(store: &TokenStore<S>, p: &Provider, client_id: &str) -> Result<AccessToken, SignInError> {
    store.refresh(|current| {
        let body = form(&[("grant_type", "refresh_token"), ("client_id", client_id), ("refresh_token", current.expose()), ("resource", RESOURCE)]);
        let (s, rotated) = session(p, &p.fetch("/api/accounts/oauth/token", Some(body))?, client_id, None)?;
        Ok((rotated, s.access))
    }).map_err(|e| match e { RefreshError::NotSignedIn => SignInError::SignInAgain, RefreshError::Store(s) => SignInError::Store(s), RefreshError::Exchange(x) => x })
}
/// Revokes the refresh token at the provider; HTTP 200 (an empty body, also for an already invalid token) is Ok.
pub fn revoke(p: &Provider, token: &RefreshToken, client_id: &str) -> Result<(), SignInError> {
    p.send("/api/accounts/oauth/revoke", Some(form(&[("token", token.expose()), ("token_type_hint", "refresh_token"), ("client_id", client_id)]))).map(|_| ())
}
#[cfg(test)]
#[path = "test_coach_signin.rs"]
mod tests;
