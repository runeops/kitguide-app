//! coach_chat_send: request parsing, the sign-in gate and the disconnect race, and reply shaping. Runs on every platform with an
//! in-memory store and a temp folder; no credential store and no network. Asserts never print a reply, a token or an input.
use super::*;
use crate::coach_tokens::RefreshError;
use std::path::PathBuf;
struct Broken; // a store that can't be read
impl SecretStore for Broken { fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { Err(StoreError::Backend) }
    fn write(&self, _: &[u8]) -> Result<(), StoreError> { Err(StoreError::Backend) } fn delete(&self) -> Result<(), StoreError> { Err(StoreError::Backend) } }
fn folder(name: &str) -> PathBuf { let d = std::env::temp_dir().join(format!("kitguide-chat-{}-{name}", std::process::id())); let _ = fs::remove_dir_all(&d); fs::create_dir_all(&d).unwrap(); d }
fn token(value: &str) -> RefreshToken { RefreshToken::new(value.into()).unwrap() }
/// One credential that every request opens on its own, as Credential Manager is: the chat, a disconnect and a sign-in each get a clone.
#[derive(Clone, Default)] struct Shared(std::sync::Arc<Hold>);
impl SecretStore for Shared { fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { self.0.read() }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { self.0.write(secret) } fn delete(&self) -> Result<(), StoreError> { self.0.delete() } }
fn store(saved: Option<&str>) -> Shared { let s = Shared::default(); if let Some(t) = saved { TokenStore::new(s.clone()).save(&token(t)).unwrap(); } s }
fn ids(client_id: &str) -> Ids { Ids { client_id: client_id.into(), host_id: "urn:uuid:00000000-0000-4000-8000-000000000000".into() } }
fn signed_in(name: &str) -> (PathBuf, Shared) { let d = folder(name); write_ids(&d, &ids("app_synthetic")).unwrap(); (d, store(Some("rt-synthetic"))) }
/// As `disconnect` and `commit` do it, on their own store: try_lock, because the chat never holds the epoch across its call.
fn disconnect_meanwhile(era: &Mutex<u64>, d: &Path, s: &Shared) { let mut e = era.try_lock().unwrap(); *e = e.wrapping_add(1); TokenStore::new(s.clone()).disconnect().unwrap(); delete_ids(d).unwrap(); }
fn sign_in_meanwhile(era: &Mutex<u64>, d: &Path, s: &Shared) { let _e = era.try_lock().unwrap(); TokenStore::new(s.clone()).save(&token("rt-new")).unwrap(); write_ids(d, &ids("app_new")).unwrap(); }
/// The ask's refresh: it read the old token before `meanwhile` (the network exchange), then writes the rotated one back.
fn refresh<S: SecretStore>(s: &TokenStore<S>, meanwhile: impl FnOnce()) -> Result<&'static str, RefreshError<()>> { s.refresh(|_| { meanwhile(); Ok((token("rt-rotated"), "access")) }) }
fn take(request: &Value) -> Ask<'_> { match ask_of(request) { Ok(ask) => ask, Err(_) => panic!("refused") } }
fn refusal(request: &Value) -> Value { match ask_of(request) { Ok(_) => panic!("accepted"), Err(reply) => reply } }
fn keys(reply: &Value) -> Vec<&str> { let mut k: Vec<&str> = reply.as_object().map_or(vec![], |o| o.keys().map(String::as_str).collect()); k.sort_unstable(); k }
fn saved(s: &Shared) -> Option<String> { TokenStore::new(s.clone()).load().unwrap().map(|t| t.expose().to_string()) }

#[test] fn a_chat_request_is_both_strings_unchanged_with_an_optional_model_and_unknown_keys_ignored() {
    let request = json!({"instructions": "  rules\r\n", "first_input": "brief\n\nask \u{e9}\u{1f600}", "pack_id": "x", "stream": false, "store": true});
    let ask = take(&request);
    assert!(ask.instructions == "  rules\r\n" && ask.input == "brief\n\nask \u{e9}\u{1f600}" && ask.model.is_none());
    assert!(request["first_input"].as_str().is_some_and(|s| std::ptr::eq(s, ask.input))); // borrowed, never rebuilt or reworded
    assert!(take(&json!({"instructions": "i", "first_input": "f", "model": " gpt-synthetic"})).model == Some(" gpt-synthetic")); // unchanged too
}
#[test] fn a_malformed_or_blank_request_is_invalid_response_with_a_fixed_text() {
    for request in [json!(null), json!([]), json!(["i", "f"]), json!("instructions"), json!(7), json!(true), json!({}), json!({"instructions": "i"}), json!({"first_input": "f"}),
        json!({"instructions": 1, "first_input": "f"}), json!({"instructions": "i", "first_input": null}), json!({"instructions": "i", "first_input": {"text": "f"}}),
        json!({"instructions": "", "first_input": "f"}), json!({"instructions": "i", "first_input": " \n\t\r"}), json!({"instructions": "\u{3000}\u{a0}", "first_input": "f"}),
        json!({"Instructions": "i", "first_input": "f"}), json!({"instructions": "i", "first_input": "f", "model": 7}), json!({"instructions": "i", "first_input": "f", "model": ["m"]}),
        json!({"instructions": "i", "first_input": "f", "model": null}), json!({"instructions": "i", "first_input": "f", "model": ""}), json!({"instructions": "i", "first_input": "f", "model": " \t"}),
        json!({"instructions": " ", "first_input": "a".repeat(MAX_ASK + 1)})] {
        assert!(refusal(&request) == failed("invalid_response", MALFORMED));
    }
    assert!(failed("invalid_response", MALFORMED) == json!({"ok": false, "code": "invalid_response", "error": "Kitguide couldn't read this chat request, so nothing was sent. Copy the prompt instead."}));
}
#[test] fn over_16384_utf8_bytes_is_too_large_and_exactly_16384_is_accepted() {
    let (ascii, accented) = ("a".repeat(8192), "\u{e9}".repeat(4096)); // 8192 bytes each; 4096 chars in the second
    assert!(MAX_ASK == 16384 && take(&json!({"instructions": ascii, "first_input": accented})).input.len() == 8192);
    let too_large = refused("too_large");
    assert!(refusal(&json!({"instructions": ascii, "first_input": accented.clone() + "a"})) == too_large);
    assert!(refusal(&json!({"instructions": "i", "first_input": "\u{1f600}".repeat(4096)})) == too_large); // 4096 chars, 16385 bytes in all
    assert!(too_large == json!({"ok": false, "code": "too_large", "error": "This question or its answer is too long for in-app chat. Copy the prompt instead."}));
}
#[test] fn a_success_reply_has_text_equal_to_answer_and_no_code_or_error() {
    let reply = answered("Use the synthetic plan.\n- one", "gpt-synthetic");
    assert!(reply == json!({"ok": true, "text": "Use the synthetic plan.\n- one", "answer": "Use the synthetic plan.\n- one", "model": "gpt-synthetic"}));
    assert!(keys(&reply) == ["answer", "model", "ok", "text"] && reply["text"] == reply["answer"]);
}
#[test] fn failure_replies_hold_only_ok_code_and_a_fixed_error_never_an_input() {
    assert!(keys(&failed("quota", "fixed")) == ["code", "error", "ok"] && failed("quota", "fixed")["ok"] == false);
    assert!(windows_only() == json!({"ok": false, "code": "unsupported", "error": "In-app Coach chat is available only on Windows."}));
    for request in [json!({"instructions": "Authorization: Bearer rt-synthetic", "first_input": "C:\\Synthetic\\coach-signin.json ".repeat(600)}),
        json!({"instructions": "Authorization: Bearer rt-synthetic", "first_input": 7})] {
        let said = refusal(&request).to_string();
        assert!(!said.contains("rt-synthetic") && !said.contains("Bearer") && !said.contains("Synthetic") && !said.contains("coach-signin"));
    }
}
#[test] fn the_ask_runs_only_when_signed_in_and_gets_the_saved_client_id() {
    let (era, (d, s)) = (Mutex::new(0), signed_in("ok"));
    let mut seen = None;
    assert!(converse(&d, s.clone(), &era, |_, id| { seen = Some(id.to_string()); "answer" }) == Ok("answer") && seen.as_deref() == Some("app_synthetic"));
    let never = |_: &TokenStore<Fenced<'_, Shared>>, _: &str| -> u8 { panic!("asked") };
    assert!(converse(&folder("no-ids"), s.clone(), &era, never) == Err(Gate::SignedOut) && converse(&d, store(None), &era, never) == Err(Gate::SignedOut));
    assert!(converse(&d, Broken, &era, |_, _| -> u8 { panic!("asked") }) == Err(Gate::Store));
    assert!(saved(&s).as_deref() == Some("rt-synthetic") && *era.lock().unwrap() == 0);
    assert!(converse(&d, s.clone(), &era, |s, _| refresh(s, || ())) == Ok(Ok("access")) && saved(&s).as_deref() == Some("rt-rotated")); // no disconnect: the rotation is kept
    let _ = fs::remove_dir_all(&d);
}
#[test] fn a_disconnect_during_the_ask_wins_and_its_refresh_cannot_write_the_token_back() {
    let (era, (d, s)) = (Mutex::new(7), signed_in("race"));
    let got = converse(&d, s.clone(), &era, |c, _| refresh(c, || disconnect_meanwhile(&era, &d, &s)));
    assert!(got == Err(Gate::SignedOut) && saved(&s).is_none() && read_ids(&d) == Ok(None));
    let _ = fs::remove_dir_all(&d);
}
#[test] fn after_a_disconnect_and_a_new_sign_in_during_the_ask_the_new_token_stays_and_no_answer_is_returned() {
    let (era, (d, s)) = (Mutex::new(u64::MAX), signed_in("again"));
    let mut wrote = None;
    let got = converse(&d, s.clone(), &era, |c, _| { let r = refresh(c, || { disconnect_meanwhile(&era, &d, &s); sign_in_meanwhile(&era, &d, &s); });
        wrote = Some((r, c.disconnect())); "answer" });
    assert!(got == Err(Gate::SignedOut) && wrote == Some((Err(RefreshError::Store(StoreError::Backend)), Err(StoreError::Backend)))); // the fence refused both
    assert!(saved(&s).as_deref() == Some("rt-new") && read_ids(&d).unwrap().is_some_and(|i| i.client_id == "app_new")); // the new account, not the old rotation
    assert!(converse(&d, s.clone(), &era, |_, id| id == "app_new") == Ok(true)); // the next ask, with no disconnect, answers
    let _ = fs::remove_dir_all(&d);
}
#[test] fn every_chat_error_category_is_its_code_with_its_fixed_text_on_every_platform() {
    let codes = ["signed_out", "auth", "quota", "network", "timeout", "invalid_response", "too_large", "store", "unsupported"];
    assert!(CHAT_TEXTS.map(|(c, _)| c) == codes && CHAT_TEXTS[5].0 == "invalid_response");
    let mut texts: Vec<&str> = CHAT_TEXTS.iter().map(|&(_, t)| t).collect(); texts.sort_unstable(); texts.dedup();
    assert!(texts.len() == 9 && texts.iter().all(|t| t.ends_with("instead.") && !t.contains("Kitguide") && t.len() < 120));
    for (code, text) in CHAT_TEXTS { assert!(refused(code) == json!({"ok": false, "code": code, "error": text}) && keys(&refused(code)) == ["code", "error", "ok"]); }
    for unknown in ["", "Quota", "rate_limit", "signed_out "] { assert!(refused(unknown) == refused("invalid_response")); }
    assert!(refused("too_large")["error"] == "This question or its answer is too long for in-app chat. Copy the prompt instead.");
    assert!(Gate::SignedOut.refusal() == refused("signed_out") && Gate::Store.refusal() == refused("store"));
    assert!(refused("signed_out")["error"] == "You aren't signed in with ChatGPT. Sign in, or copy the prompt instead.");
}
#[cfg(windows)]
#[test] fn every_chat_error_is_its_category_with_its_fixed_text_and_the_local_limits_match_coach_chat() {
    use crate::coach_chat::{ChatError as E, MAX_INPUT_BYTES};
    for (e, code) in [(E::SignedOut, "signed_out"), (E::Auth, "auth"), (E::Quota, "quota"), (E::Network, "network"), (E::Timeout, "timeout"),
        (E::InvalidResponse, "invalid_response"), (E::TooLarge, "too_large"), (E::Store, "store"), (E::Unsupported, "unsupported")] {
        assert!(e.category() == code && chat_failed(&e) == json!({"ok": false, "code": code, "error": e.message()})); // CHAT_TEXTS == ChatError, pair by pair
    }
    assert!(MAX_ASK == MAX_INPUT_BYTES);
}
