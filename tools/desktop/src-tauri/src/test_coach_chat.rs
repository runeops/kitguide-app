use super::*;
use super::ChatError::*;
use crate::coach_tokens::{RefreshToken, StoreError};
use crate::coach_session::{turn, Era, Gate};
use std::{cell::Cell, io::{Cursor, Write}, net::{Ipv4Addr, TcpListener}, sync::{Arc, Mutex}, thread};
#[derive(Default)] struct Fake(Mutex<Option<Vec<u8>>>, bool); // in-memory stand-in for Credential Manager (.1 fails every read): no test touches a real credential store
impl SecretStore for Fake {
    fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { if self.1 { Err(StoreError::Backend) } else { Ok(self.0.lock().unwrap().clone()) } }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { *self.0.lock().unwrap() = Some(secret.to_vec()); Ok(()) }
    fn delete(&self) -> Result<(), StoreError> { *self.0.lock().unwrap() = None; Ok(()) } }
const CLIENT: &str = "oaiapp_test"; const SECRETS: [&str; 4] = ["synthetic-access", "synthetic-refresh", "Bearer", "marker"];
const TOKEN: &str = "POST /api/accounts/oauth/token"; const POST: &str = "POST /v1/responses"; const MODELS: &str = "GET /v1/models";
fn store_with(refresh: &str) -> TokenStore<Fake> { let s = TokenStore::new(Fake::default()); s.save(&RefreshToken::new(refresh.into()).unwrap()).unwrap(); s }
fn signed_in() -> TokenStore<Fake> { store_with("synthetic-refresh-0") }
fn saved(s: &TokenStore<Fake>) -> String { s.load().unwrap().unwrap().expose().into() }
fn ok(r: Result<Answer, ChatError>) -> Answer { r.unwrap_or_else(|e| panic!("{}", e.category())) } // a failure prints only the category
const CUT: &str = "HTTP/1.1 400 Bad Request\r\nContent-Length: 64\r\nConnection: close\r\n\r\n{\"error\":{"; // 64 bytes promised, 10 sent
type Reply = (String, u64, String); // written first, a pause in milliseconds (cut short and logged as "hangup <ms>" if the client closes), then the rest
type Seen = Arc<Mutex<Vec<String>>>;
fn http(status: &str, body: &str) -> Reply { (format!("HTTP/1.1 {status}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}", body.len()), 0, String::new()) }
fn events(list: &[Value]) -> String { list.iter().map(|e| format!("event: {}\ndata: {e}\n\n", e["type"].as_str().unwrap_or(""))).collect() }
fn sse(list: &[Value]) -> Reply { (format!("HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\nConnection: close\r\n\r\n{}", events(list)), 0, String::new()) }
fn delta(text: &str) -> Value { json!({"type": "response.output_text.delta", "delta": text}) }
fn done() -> Value { json!({"type": "response.completed", "response": {"status": "completed"}}) }
/// A fake on 127.0.0.1 (plain HTTP, tests only): the token endpoint rotates synthetic tokens; `reply(target, nth)` answers the rest.
/// The chat base ends in /v1 like the production base, so every request path seen here is the real /v1/... path.
fn serve(reply: fn(&str, usize) -> Reply) -> (Chat, Provider, Seen) {
    let (listener, seen) = (TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap(), Seen::default());
    let (base, log) = (format!("http://{}", listener.local_addr().unwrap()), seen.clone());
    thread::spawn(move || for mut s in listener.incoming().flatten() {
        let (mut buf, mut chunk) = (Vec::new(), [0u8; 4096]); // bytes, so a split multi-byte character survives
        while let Ok(n @ 1..) = s.read(&mut chunk) {
            buf.extend_from_slice(&chunk[..n]);
            let Some(end) = buf.windows(4).position(|w| w == b"\r\n\r\n") else { continue };
            let length = String::from_utf8_lossy(&buf[..end]).lines().find_map(|l| l.to_lowercase().strip_prefix("content-length: ").and_then(|v| v.parse().ok())).unwrap_or(0usize);
            if buf.len() >= end + 4 + length { break; }
        }
        let request = String::from_utf8(buf).unwrap_or_default(); let target = request.split(' ').take(2).collect::<Vec<_>>().join(" ");
        let nth = { let mut log = log.lock().unwrap(); let nth = count_in(&log, &target); log.push(request.clone()); nth };
        let (first, pause, rest) = if target != TOKEN { reply(&target, nth) } else if request.contains("refresh_token=synthetic-refresh-revoked") { http("400 Bad Request", r#"{"error":"invalid_grant"}"#) }
            else { http("200 OK", &json!({"access_token": format!("synthetic-access-{}", nth + 1), "refresh_token": format!("synthetic-refresh-{}", nth + 1), "scope": "chatgpt.tokens.use.direct"}).to_string()) };
        let _ = s.write_all(first.as_bytes()); let _ = s.flush(); let stalled = Instant::now();
        if pause > 0 && s.set_read_timeout(Some(Duration::from_millis(pause))).is_ok() { // the request is fully read, so only a close ends this wait early
            let hung_up = match s.read(&mut [0u8; 1]) { Ok(n) => n == 0, Err(e) => !matches!(e.kind(), io::ErrorKind::WouldBlock | io::ErrorKind::TimedOut) };
            if hung_up { log.lock().unwrap().push(format!("hangup {}", stalled.elapsed().as_millis())); }
        }
        let _ = s.write_all(rest.as_bytes());
    });
    (Chat::at(&format!("{base}/v1")), Provider::at(&base), seen) }
fn count_in(log: &[String], target: &str) -> usize { log.iter().filter(|r| r.starts_with(&format!("{target} "))).count() }
fn count(seen: &Seen, target: &str) -> usize { count_in(&seen.lock().unwrap(), target) }
fn heads(seen: &Seen, target: &str) -> Vec<String> { seen.lock().unwrap().iter().filter(|r| r.starts_with(&format!("{target} "))).map(|r| r.split("\r\n\r\n").next().unwrap_or("").to_lowercase() + "\r\n").collect() }
fn bodies(seen: &Seen) -> Vec<Value> { seen.lock().unwrap().iter().filter(|r| r.starts_with(&format!("{POST} "))).map(|r| serde_json::from_str(r.split_once("\r\n\r\n").unwrap().1).unwrap()).collect() }
/// The test-only Access: token() is token() with CLIENT; current() is false from its nth call on (usize::MAX: never) and counts its calls.
struct Direct<'a>(&'a TokenStore<Fake>, &'a Provider, usize, Cell<usize>);
impl Access for Direct<'_> { fn token(&self) -> Result<AccessToken, ChatError> { token(self.0, self.1, CLIENT) } fn current(&self) -> bool { self.3.set(self.3.get() + 1); self.3.get() < self.2 } }
fn direct<'a>(store: &'a TokenStore<Fake>, p: &'a Provider) -> Direct<'a> { Direct(store, p, usize::MAX, Cell::new(0)) }
fn ask(chat: &Chat, store: &TokenStore<Fake>, p: &Provider) -> Result<Answer, ChatError> { chat.ask(&direct(store, p), "synthetic rules", "synthetic question", Some("model-x")) }
fn leased(chat: &Chat, lease: &Lease<'_, Fake>, p: &Provider) -> Result<Answer, ChatError> { chat.ask(&Leased(lease, p), "synthetic rules", "synthetic question", Some("model-x")) }
fn stream(raw: &str) -> Result<String, ChatError> { read_stream(Cursor::new(raw.as_bytes().to_vec())) }

#[test] fn models_lists_ids_in_order_without_repeats_with_the_bearer_token() {
    let (chat, p, seen) = serve(|_, _| http("200 OK", &json!({"object": "list", "data": [{"id": "model-b"}, {"id": "model-a"}, {"id": "model-b"}]}).to_string()));
    let store = signed_in();
    assert!(chat.models(&direct(&store, &p)) == Ok(vec!["model-b".to_string(), "model-a".to_string()]) && saved(&store) == "synthetic-refresh-1");
    let head = &heads(&seen, MODELS); assert!(head.len() == 1 && head[0].starts_with("get /v1/models http/1.1\r\n") && head[0].contains("\r\nauthorization: bearer synthetic-access-1\r\n")); }
#[test] fn models_errors_are_categories_and_nothing_is_retried() {
    let cases: [(fn(&str, usize) -> Reply, ChatError); 11] = [(|_, _| http("200 OK", "not json"), InvalidResponse), (|_, _| http("200 OK", r#"{"data":"x"}"#), InvalidResponse),
        (|_, _| http("200 OK", r#"{"data":[{"id":5}]}"#), InvalidResponse), (|_, _| http("200 OK", r#"{"data":[{"id":"model-a"},{"id":""}]}"#), InvalidResponse), // a malformed entry is never skipped
        (|_, _| http("200 OK", r#"{"data":[{"id":"model-a"},{}]}"#), InvalidResponse), (|_, _| (CUT.into(), 0, String::new()), Network), // an error body cut short
        (|_, _| http("401 Unauthorized", "{}"), Auth), (|_, _| http("429 Too Many Requests", "{}"), Quota), (|_, _| http("503 Service Unavailable", "{}"), Network),
        (|_, _| ("HTTP/1.1 302 Found\r\nLocation: /elsewhere\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(), 0, String::new()), InvalidResponse),
        (|_, _| http("200 OK", &format!(r#"{{"data":[],"pad":"{}"}}"#, "x".repeat(MAX_MODELS_BYTES as usize))), TooLarge)];
    for (i, (reply, want)) in cases.into_iter().enumerate() { let (chat, p, seen) = serve(reply); assert!(chat.models(&direct(&signed_in(), &p)) == Err(want) && count(&seen, MODELS) == 1 && count(&seen, "GET /elsewhere") == 0, "case {i}"); } }
#[test] fn a_completed_stream_returns_the_joined_text_and_sends_the_exact_body() {
    let (chat, p, seen) = serve(|t, _| if t == MODELS { http("200 OK", r#"{"data":[{"id":"model-b"},{"id":"model-a"}]}"#) }
        else { sse(&[json!({"type": "response.created"}), delta("Use "), delta("Kick é 🛡"), json!({"type": "response.output_text.done"}), done(), delta("never read")]) });
    let (input, start) = ("Question 🛡 ü\n  \"quoted\"\r\n".to_string(), "Rules\r\n\t\"q\" é ");
    let instructions = format!("{start}{}", "x".repeat(MAX_INPUT_BYTES - input.len() - start.len())); assert!(instructions.len() + input.len() == MAX_INPUT_BYTES); // the boundary passes
    let answer = ok(chat.ask(&direct(&signed_in(), &p), &instructions, &input, None));
    assert!(answer.text == "Use Kick é 🛡" && answer.model == "model-b" && count(&seen, MODELS) == 1 && count(&seen, TOKEN) == 1);
    assert!(bodies(&seen) == [json!({"model": "model-b", "instructions": instructions, "input": [{"role": "user", "content": input}], "store": false, "stream": true})]); // exactly these keys, text unchanged
    let head = &heads(&seen, POST)[0]; assert!(["authorization: bearer synthetic-access-1\r\n", "content-type: application/json\r\n", "accept: text/event-stream\r\n"].iter().all(|h| head.contains(h)));
    let (chat, p, seen) = serve(|_, _| sse(&[delta("ok"), done()])); // a given model skips /models
    assert!(ok(ask(&chat, &signed_in(), &p)).model == "model-x" && count(&seen, MODELS) == 0 && bodies(&seen)[0]["model"] == "model-x");
    let (chat, p, seen) = serve(|_, _| http("200 OK", r#"{"data":[]}"#)); // no model offered
    assert!(chat.ask(&direct(&signed_in(), &p), "i", "q", Some("")).err() == Some(Unsupported) && count(&seen, POST) == 0); }
#[test] fn a_401_refreshes_once_and_resends_once() {
    let (chat, p, seen) = serve(|_, n| if n == 0 { http("401 Unauthorized", "{}") } else { sse(&[delta("again"), done()]) });
    let store = signed_in(); let answer = ok(ask(&chat, &store, &p)); let (head, sent) = (heads(&seen, POST), bodies(&seen));
    assert!(answer.text == "again" && head.len() == 2 && count(&seen, TOKEN) == 2 && saved(&store) == "synthetic-refresh-2" && sent[0] == sent[1]);
    assert!(head[0].contains("authorization: bearer synthetic-access-1\r\n") && head[1].contains("authorization: bearer synthetic-access-2\r\n"));
    let (chat, p, seen) = serve(|_, n| if n < 2 { http("401 Unauthorized", "{}") } else { sse(&[delta("a third try"), done()]) }); // a third POST would succeed
    assert!(ask(&chat, &signed_in(), &p).err() == Some(Auth) && count(&seen, POST) == 2 && count(&seen, TOKEN) == 2); }
#[test] fn no_retry_on_429_5xx_403_a_redirect_or_a_bad_request() {
    let cases: [(fn(&str, usize) -> Reply, ChatError); 10] = [(|_, _| http("429 Too Many Requests", r#"{"error":{"code":"usage_limit_reached"}}"#), Quota), (|_, _| http("500 Internal Server Error", "{}"), Network),
        (|_, _| http("503 Service Unavailable", "{}"), Network), (|_, _| http("403 Forbidden", "{}"), Auth), (|_, _| http("413 Payload Too Large", "{}"), TooLarge),
        (|_, _| http("400 Bad Request", r#"{"error":{"type":"invalid_request_error","code":"subscription_sharing_unsupported_capability"}}"#), Unsupported),
        (|_, _| http("400 Bad Request", r#"{"error":{"type":"invalid_request_error","code":"usage_limit_reached"}}"#), Quota), (|_, _| http("400 Bad Request", "marker"), InvalidResponse),
        (|_, _| (CUT.into(), 0, String::new()), Network), (|_, _| ("HTTP/1.1 307 Temporary Redirect\r\nLocation: /elsewhere\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".into(), 0, String::new()), InvalidResponse)];
    for (i, (reply, want)) in cases.into_iter().enumerate() { let (chat, p, seen) = serve(reply);
        assert!(ask(&chat, &signed_in(), &p).err() == Some(want) && count(&seen, POST) == 1 && count(&seen, TOKEN) == 1 && count(&seen, "POST /elsewhere") == 0, "case {i}"); } }
#[test] fn timeouts_are_clean_and_not_retried() {
    let cases: [fn(&str, usize) -> Reply; 3] = [|_, _| (String::new(), 2500, String::new()), |_, _| (sse(&[delta("part")]).0, 2500, events(&[done()])), // late headers; a stall mid-stream
        |_, _| (CUT.into(), 2500, "\"code\":\"usage_limit_reached\"}}".into())]; // an error body that stalls is a timeout, not a guess from its first bytes
    for (i, reply) in cases.into_iter().enumerate() { let (chat, p, seen) = serve(reply); let begun = Instant::now();
        assert!(ask(&chat, &signed_in(), &p).err() == Some(Timeout) && count(&seen, POST) == 1 && begun.elapsed() < Duration::from_millis(2400), "case {i}"); }
    let (chat, p, seen) = serve(|_, _| (CUT.into(), 2500, String::new())); let begun = Instant::now(); // the same on GET /v1/models
    assert!(chat.models(&direct(&signed_in(), &p)).err() == Some(Timeout) && count(&seen, MODELS) == 1 && begun.elapsed() < Duration::from_millis(2400));
    let mut late = Timed::new(Cursor::new(vec![1u8]), Instant::now()); assert!(late.read(&mut [0u8; 1]).map_err(failed_read).err() == Some(Timeout)); // the overall deadline
    assert!(read_stream(BufReader::new(Timed::new(Cursor::new(events(&[delta("a"), done()]).into_bytes()), Instant::now()))) == Err(Timeout)); }
struct Stall(Vec<u8>, Duration); // hands out its bytes, then blocks far past any test deadline before it ends
impl Read for Stall {
    fn read(&mut self, buf: &mut [u8]) -> io::Result<usize> {
        if self.0.is_empty() { thread::sleep(self.1); return Ok(0); }
        let n = buf.len().min(self.0.len()); buf[..n].copy_from_slice(&self.0[..n]); self.0.drain(..n); Ok(n) } }
#[test] fn a_stalled_read_stops_at_the_overall_deadline() { // the old Timed checked the deadline only before a read, so these ran to the stall's end or the idle timeout
    let begun = Instant::now(); let mut timed = Timed::new(Stall(b"part".to_vec(), Duration::from_secs(3)), begun + Duration::from_millis(300));
    let mut buf = [0u8; 16]; assert!(timed.read(&mut buf).ok() == Some(4) && &buf[..4] == b"part" && timed.read(&mut []).ok() == Some(0));
    assert!(timed.read(&mut buf).map_err(failed_read).err() == Some(Timeout) && begun.elapsed() >= Duration::from_millis(300) && begun.elapsed() < Duration::from_millis(1500));
    assert!(timed.read(&mut buf).map_err(failed_read).err() == Some(Timeout) && begun.elapsed() < Duration::from_millis(1500)); // and stays timed out
    // End to end, with the idle timeout longer than the overall deadline: only the hard cap can end these reads in time.
    let cases: [fn(&str, usize) -> Reply; 2] = [|_, _| (sse(&[delta("part")]).0, 2500, events(&[done()])), |_, _| (CUT.into(), 2500, String::new())]; // the stream; an error body
    for (i, reply) in cases.into_iter().enumerate() { let (chat, p, seen) = serve(reply); let chat = Chat { idle: Duration::from_secs(2), overall: Duration::from_millis(600), ..chat };
        let begun = Instant::now(); assert!(ask(&chat, &signed_in(), &p).err() == Some(Timeout) && count(&seen, POST) == 1 && begun.elapsed() < Duration::from_millis(1500), "case {i}"); }
    let (chat, p, seen) = serve(|_, _| (http("200 OK", r#"{"data":[{"id":"model-a"}]}"#).0[..60].into(), 2500, String::new())); // the models body
    let (chat, begun) = (Chat { idle: Duration::from_secs(2), overall: Duration::from_millis(600), ..chat }, Instant::now());
    assert!(chat.models(&direct(&signed_in(), &p)).err() == Some(Timeout) && count(&seen, MODELS) == 1 && begun.elapsed() < Duration::from_millis(1500)); }
#[test] fn a_stalled_connection_is_closed_once_the_idle_timeout_ends() { // the caller leaves at the deadline; the helper's read ends at idle (1 s) and drops the response
    let cases: [fn(&str, usize) -> Reply; 3] = [|_, _| (sse(&[delta("part")]).0, 6000, String::new()), |_, _| (CUT.into(), 6000, String::new()),
        |_, _| (http("200 OK", r#"{"data":[{"id":"model-a"}]}"#).0[..60].into(), 6000, String::new())]; // the stream, an error body, the models body
    for (i, reply) in cases.into_iter().enumerate() { let (chat, p, seen) = serve(reply); let chat = Chat { overall: Duration::from_millis(300), ..chat };
        let begun = Instant::now(); let got = if i < 2 { ask(&chat, &signed_in(), &p).err() } else { chat.models(&direct(&signed_in(), &p)).err() };
        assert!(got == Some(Timeout) && begun.elapsed() < Duration::from_millis(900), "case {i}");
        let hangup = || seen.lock().unwrap().iter().find_map(|r| r.strip_prefix("hangup ")?.parse::<u64>().ok());
        while hangup().is_none() && begun.elapsed() < Duration::from_secs(5) { thread::sleep(Duration::from_millis(20)); }
        assert!(hangup().is_some_and(|ms| ms < 3000), "case {i}"); } } // closed near the idle timeout, long before the server's 6 s stall ends
#[test] fn only_response_completed_is_a_success() {
    let mixed = "event: response.created\r\ndata: {\"type\":\"response.created\"}\r\n\r\n: keep-alive\n\ndata:{\"type\":\"response.output_text.delta\",\"delta\":\"a\"}\n\nid: 7\nretry: 5\n\
        data: {\"type\":\"response.output_text.delta\",\ndata: \"delta\":\"b\"}\n\ndata: {\"type\":\"response.unknown\",\"delta\":\"z\"}\n\ndata: {\"no\":\"type\"}\n\ndata: [DONE]\n\n\
        data: {\"type\":\"response.completed\"}\r\n\r\n";
    assert!(stream(mixed) == Ok("ab".into())); // CRLF and LF, comments, ids, multi-line data, unknown events and [DONE] are all fine
    let incomplete = json!({"type": "response.incomplete", "response": {"incomplete_details": {"reason": "max_output_tokens"}}});
    let cases = [(events(&[delta("a")]), InvalidResponse), (events(&[delta("a"), incomplete]), InvalidResponse), (events(&[json!({"type": "response.failed", "response": {"error": {"code": "server_error"}}})]), InvalidResponse),
        (events(&[delta("a"), json!({"type": "response.failed", "response": {"error": {"code": "usage_limit_reached", "message": "marker"}}})]), Quota),
        (events(&[json!({"type": "error", "code": "rate_limit_exceeded", "message": "marker"})]), Quota), (events(&[json!({"type": "error", "error": {"code": "unsupported_parameter"}})]), Unsupported),
        (events(&[json!({"type": "error", "error": null})]), InvalidResponse), ("data: {not json\n\n".into(), InvalidResponse), (events(&[json!({"type": "response.output_text.delta", "delta": 5})]), InvalidResponse),
        (events(&[done()]), InvalidResponse), (format!("data: {}", done()), InvalidResponse)]; // empty answer; the last event never ended
    for (i, (raw, want)) in cases.into_iter().enumerate() { assert!(stream(&raw) == Err(want), "case {i}"); }
    assert!(read_stream(Cursor::new(b"data: {\"type\":\"x\xff\"}\n\n".to_vec())) == Err(InvalidResponse)); }
#[test] fn the_answer_event_and_stream_caps_stop_the_read() {
    let full = "é".repeat(MAX_ANSWER_BYTES / 2);
    assert!(stream(&events(&[delta(&full), done()])).map(|t| t.len()) == Ok(MAX_ANSWER_BYTES));
    assert!(stream(&(events(&[delta(&full), delta("x")]) + "data: {broken\n\n")) == Err(TooLarge)); // stops at the cap, never reads on
    assert!(stream(&format!("data: {}\n\n", "x".repeat(MAX_EVENT_BYTES))) == Err(TooLarge));
    assert!(stream(&format!("data: {0}\ndata: {0}\n\n", "x".repeat(MAX_EVENT_BYTES / 2 + 10))) == Err(TooLarge)); // two short lines, one long event
    let ping = events(&[json!({"type": "response.in_progress", "pad": "x".repeat(4000)})]);
    assert!(stream(&ping.repeat(MAX_STREAM_BYTES / ping.len() + 1)) == Err(TooLarge)); }
#[test] fn oversize_input_and_refresh_failures_stop_before_any_chat_request() {
    let (chat, p, seen) = serve(|_, _| sse(&[delta("x"), done()])); let (store, half) = (signed_in(), "é".repeat(MAX_INPUT_BYTES / 4));
    assert!(chat.ask(&direct(&store, &p), &half, &format!("{half}x"), Some("m")).err() == Some(TooLarge) && seen.lock().unwrap().is_empty() && saved(&store) == "synthetic-refresh-0"); // bytes, not chars
    let (empty, broken) = (TokenStore::new(Fake::default()), TokenStore::new(Fake(Mutex::new(None), true)));
    assert!(ask(&chat, &empty, &p).err() == Some(SignedOut) && chat.models(&direct(&empty, &p)).err() == Some(SignedOut) && seen.lock().unwrap().is_empty());
    assert!(ask(&chat, &broken, &p).err() == Some(Store) && chat.models(&direct(&broken, &p)).err() == Some(Store) && seen.lock().unwrap().is_empty());
    let revoked = store_with("synthetic-refresh-revoked");
    assert!(ask(&chat, &revoked, &p).err() == Some(Auth) && count(&seen, TOKEN) == 1 && count(&seen, POST) == 0 && saved(&revoked) == "synthetic-refresh-revoked"); }
#[test] fn errors_never_carry_tokens_headers_or_body_text() {
    let all = [SignedOut, Auth, Quota, Network, Timeout, InvalidResponse, TooLarge, Store, Unsupported];
    assert!(all.iter().map(ChatError::category).collect::<Vec<_>>() == ["signed_out", "auth", "quota", "network", "timeout", "invalid_response", "too_large", "store", "unsupported"]);
    let (chat, p, _) = serve(|_, _| http("400 Bad Request", r#"{"error":{"code":"marker","message":"synthetic-access-1 Bearer synthetic-refresh-1 marker"}}"#));
    let live = ask(&chat, &signed_in(), &p).err();
    assert!(live == Some(InvalidResponse) && format!("{live:?}") == "Some(InvalidResponse)");
    for e in all { let printed = format!("{e:?} {} {}", e.category(), e.message()); assert!(SECRETS.iter().all(|s| !printed.contains(s)) && e.message().to_lowercase().contains("copy the prompt"), "{}", e.category()); } }
#[test] fn a_leased_ask_refreshes_with_the_leases_client_id_and_a_401_refreshes_through_the_lease_again() {
    let (chat, p, seen) = serve(|_, n| if n == 0 { http("401 Unauthorized", "{}") } else { sse(&[delta("leased"), done()]) });
    let (era, store) = (Era::new(), signed_in());
    let got = turn(&era, &store, || Ok(Some("oaiapp_leased".into())), |lease| leased(&chat, lease, &p));
    let forms: Vec<String> = seen.lock().unwrap().iter().filter(|r| r.starts_with(&format!("{TOKEN} "))).map(|r| r.split_once("\r\n\r\n").map_or("", |(_, b)| b).into()).collect();
    assert!(got.is_ok_and(|r| r.is_ok_and(|a| a.text == "leased")) && count(&seen, POST) == 2 && saved(&store) == "synthetic-refresh-2" && era.now() == 0);
    assert!(forms.len() == 2 && forms.iter().all(|f| f.split('&').any(|kv| kv == "client_id=oaiapp_leased") && !f.contains(CLIENT))); } // both refreshes, under the lock, with the lease's id
#[test] fn after_a_disconnect_a_leased_ask_is_signed_out_and_sends_nothing() {
    let (chat, p, seen) = serve(|_, _| sse(&[delta("x"), done()])); let (era, store) = (Era::new(), signed_in());
    let lease = era.lease(&store, || Ok(Some(CLIENT.into()))).unwrap();
    era.clear(|| store.disconnect()).unwrap(); store.save(&RefreshToken::new("synthetic-refresh-new".into()).unwrap()).unwrap(); // a disconnect, then a new sign-in
    let access = Leased(&lease, &p);
    assert!(!access.current() && access.token().err() == Some(SignedOut) && chat.models(&access).err() == Some(SignedOut) && chat.ask(&access, "i", "q", None).err() == Some(SignedOut));
    assert!(leased(&chat, &lease, &p).err() == Some(SignedOut) && seen.lock().unwrap().is_empty() && saved(&store) == "synthetic-refresh-new"); // the new sign-in is untouched
    assert!(matches!(turn(&era, &store, || Ok(Some(CLIENT.into())), |lease| { era.clear(|| ()); leased(&chat, lease, &p) }), Err(Gate::SignedOut)) && seen.lock().unwrap().is_empty());
    static LATE: Era = Era::new(); // accepted boundary: a disconnect that lands while the POST is with the server lets it complete, and its answer is never returned
    let (chat, p, seen) = serve(|_, _| { LATE.clear(|| ()); sse(&[delta("late"), done()]) });
    assert!(matches!(turn(&LATE, &store, || Ok(Some(CLIENT.into())), |lease| leased(&chat, lease, &p)), Err(Gate::SignedOut)) && count(&seen, POST) == 1 && count(&seen, TOKEN) == 1); }
#[test] fn nothing_is_sent_once_the_sign_in_ended_before_the_models_request_the_post_or_the_resend() {
    let reply: fn(&str, usize) -> Reply = |t, n| if t == MODELS { http("200 OK", r#"{"data":[{"id":"model-a"}]}"#) } else if n == 0 { http("401 Unauthorized", "{}") } else { sse(&[delta("ok"), done()]) };
    let cases = [(1, None, (0, 0, 1)), (2, None, (1, 0, 1)), (1, Some("model-x"), (0, 0, 1)), (2, Some("model-x"), (0, 1, 2)), (3, None, (1, 1, 2))]; // (the check that sees the end, model, (GETs, POSTs, refreshes))
    for (i, (nth, model, want)) in cases.into_iter().enumerate() { let (chat, p, seen) = serve(reply); let store = signed_in(); let access = Direct(&store, &p, nth, Cell::new(0));
        assert!(chat.ask(&access, "synthetic rules", "synthetic question", model).err() == Some(SignedOut) && (count(&seen, MODELS), count(&seen, POST), count(&seen, TOKEN)) == want && access.3.get() == nth, "case {i}"); }
    let (chat, p, seen) = serve(reply); let store = signed_in(); let access = Direct(&store, &p, 1, Cell::new(0));
    assert!(chat.models(&access).err() == Some(SignedOut) && count(&seen, MODELS) == 0 && count(&seen, TOKEN) == 1);
    let (chat, p, seen) = serve(reply); let store = signed_in(); let access = direct(&store, &p); // a whole ask: one check right before each of its three sends
    assert!(ok(chat.ask(&access, "synthetic rules", "synthetic question", None)).text == "ok" && access.3.get() == 3 && (count(&seen, MODELS), count(&seen, POST), count(&seen, TOKEN)) == (1, 2, 2)); }
