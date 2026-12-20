use super::*; // no assertion carries a message: a failing test never prints a URL, state, nonce, code or token
use crate::coach_tokens::{RefreshToken, StoreError};
use std::{collections::HashMap, net::{Ipv4Addr, TcpListener, TcpStream}, path::PathBuf, sync::{Arc, Mutex}};
#[derive(Default)] struct Fake(Mutex<Option<Vec<u8>>>, bool); // in-memory stand-in for Credential Manager; .1 makes every read fail
impl SecretStore for Fake { fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { if self.1 { Err(StoreError::Backend) } else { Ok(self.0.lock().unwrap().clone()) } }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { *self.0.lock().unwrap() = Some(secret.to_vec()); Ok(()) } fn delete(&self) -> Result<(), StoreError> { *self.0.lock().unwrap() = None; Ok(()) } }
fn signed(token: Option<&str>) -> TokenStore<Fake> { let s = TokenStore::new(Fake::default()); if let Some(t) = token { s.save(&RefreshToken::new(t.into()).unwrap()).unwrap(); } s }
fn folder(name: &str) -> PathBuf { let d = std::env::temp_dir().join(format!("kitguide-coach-{}-{name}", std::process::id())); let _ = fs::remove_dir_all(&d); fs::create_dir_all(&d).unwrap(); d }
fn names(d: &Path) -> Vec<String> { let mut v: Vec<String> = fs::read_dir(d).unwrap().map(|e| e.unwrap().file_name().to_string_lossy().into_owned()).collect(); v.sort(); v }
fn ids() -> Ids { Ids { client_id: "oaiapp_test".into(), host_id: "urn:uuid:00000000-0000-4000-8000-000000000000".into() } }
fn out(confirmed: bool) -> Result<Value, &'static str> { Ok(json!({"state": "signed_out", "revoke_confirmed": confirmed})) }
fn provider(status: &'static str) -> (Provider, Arc<Mutex<Vec<String>>>) { // a fake on 127.0.0.1 (plain HTTP, tests only) that records each request
    let (listener, seen) = (TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap(), Arc::new(Mutex::new(Vec::new()))); let (base, log) = (format!("http://{}", listener.local_addr().unwrap()), seen.clone());
    std::thread::spawn(move || for mut s in listener.incoming().flatten() { let (mut buf, mut chunk) = (String::new(), [0u8; 4096]);
        let length = |h: &str| h.lines().find_map(|l| l.to_lowercase().strip_prefix("content-length: ").and_then(|v| v.parse().ok())).unwrap_or(0);
        while let Ok(n @ 1..) = s.read(&mut chunk) { buf += &String::from_utf8_lossy(&chunk[..n]); if buf.split_once("\r\n\r\n").is_some_and(|(h, b)| b.len() >= length(h)) { break; } }
        log.lock().unwrap().push(buf); let _ = write!(s, "HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"); }); (Provider::at(&base), seen) }
type Opened = Mutex<Vec<(bool, bool, HashMap<String, String>)>>; // (passed the URL check, listener already bound, query)
fn browser(opened: &Opened, ok: bool) -> impl Fn(&str) -> Result<(), ()> + '_ { move |u: &str| { let q: HashMap<String, String> = url::Url::parse(u).unwrap().query_pairs().into_owned().collect();
    let bound = TcpStream::connect((Ipv4Addr::LOCALHOST, url::Url::parse(&q["redirect_uri"]).unwrap().port().unwrap())).is_ok(); // a fake opener: records, never launches a browser
    opened.lock().unwrap().push((auth_url(u), bound, q)); if ok { Ok(()) } else { Err(()) } } }
#[test] fn the_four_actions_are_answered_here_and_nothing_else_is() {
    for name in ACTIONS { assert!(name.starts_with("coach_signin_") && serde_json::from_value::<crate::Action>(json!(name)).unwrap().name() == name); } assert!(!ACTIONS.contains(&"snapshot") && !ACTIONS.contains(&"coach_shared_log_view")); }
#[test] fn status_reads_only_and_needs_the_token_and_both_ids() {
    let d = folder("status"); let st = |s: &TokenStore<Fake>| status(&d, s).unwrap()["state"].clone();
    assert!(st(&signed(None)) == "signed_out" && st(&signed(Some("synthetic-refresh"))) == "sign_in_again" && names(&d).is_empty());
    for bad in [String::new(), "{".into(), "[]".into(), r#"{"client_id": "c"}"#.into(), r#"{"client_id": "", "ext_agent_host_id": "h"}"#.into(), r#"{"client_id": 7, "ext_agent_host_id": "h"}"#.into(),
        format!(r#"{{"client_id": "c", "ext_agent_host_id": "h", "pad": "{}"}}"#, "x".repeat(5000))] { fs::write(d.join(FILE), bad).unwrap(); assert!(st(&signed(Some("r"))) == "sign_in_again"); }
    write_ids(&d, &ids()).unwrap(); let before = fs::read(d.join(FILE)).unwrap();
    assert!(st(&signed(None)) == "signed_out" && st(&signed(Some("r"))) == "signed_in" && fs::read(d.join(FILE)).unwrap() == before && names(&d) == [FILE]);
    let missing = d.join("missing"); assert!(status(&d, &TokenStore::new(Fake(Mutex::default(), true))) == Err(STORE) && status(&missing, &signed(Some("r"))).unwrap()["state"] == "sign_in_again" && !missing.exists()); }
#[test] fn the_id_file_round_trips_replaces_atomically_and_leaves_no_temp() {
    let d = folder("file"); assert!(read_ids(&d).is_none() && delete_ids(&d).is_ok());
    fs::write(d.join(FILE), "old").unwrap(); write_ids(&d, &ids()).unwrap(); assert!(read_ids(&d) == Some(ids()) && names(&d) == [FILE]);
    let other = || Ids { client_id: "oaiapp_é".into(), host_id: "h2".into() }; write_ids(&d, &other()).unwrap(); assert!(read_ids(&d) == Some(other()) && names(&d) == [FILE]);
    fs::remove_file(d.join(FILE)).unwrap(); fs::create_dir(d.join(FILE)).unwrap(); // a folder in the way is refused and the temp file is removed
    let new = d.join("new"); assert!(write_ids(&d, &ids()).is_err() && names(&d) == [FILE] && d.join(FILE).is_dir());
    write_ids(&new, &ids()).unwrap(); assert!(names(&new) == [FILE] && delete_ids(&new).is_ok() && names(&new).is_empty()); }
#[test] fn links_are_never_followed_on_read_write_or_delete() {
    let (d, target) = (folder("link"), folder("link-target").join("real.json")); fs::write(&target, r#"{"client_id": "c", "ext_agent_host_id": "h"}"#).unwrap();
    if std::os::windows::fs::symlink_file(&target, d.join(FILE)).is_err() { return; } // making a link needs a privilege on some PCs
    assert!(read_ids(&d).is_none() && write_ids(&d, &ids()).is_err() && fs::symlink_metadata(d.join(FILE)).unwrap().file_type().is_symlink() && names(&d) == [FILE]);
    assert!(delete_ids(&d).is_ok() && names(&d).is_empty() && fs::read_to_string(&target).unwrap().contains(r#""c""#)); }
#[test] fn only_the_checked_auth_url_and_the_usage_constant_are_opened() {
    assert!(auth_url("https://auth.openai.com/api/accounts/authorize?client_id=x"));
    for bad in ["http://auth.openai.com/", "https://auth.openai.com.evil.invalid/", "https://evil.invalid/auth.openai.com", "https://user\u{40}auth.openai.com/", "https://u:p\u{40}auth.openai.com/",
        "https://auth.openai.com:8443/", "https://chatgpt.com/settings/usage", "not a url"] { assert!(!auth_url(bad)); }
    let seen = Mutex::new(Vec::new()); assert!(manage_usage(|u: &str| { seen.lock().unwrap().push(u.to_string()); Ok(()) }) == Ok(json!({})));
    assert!(*seen.lock().unwrap() == ["https://chatgpt.com/settings/usage"] && manage_usage(|_: &str| Err(())) == Err(BROWSER)); }
#[test] fn start_binds_first_opens_only_the_checked_url_and_writes_nothing_on_failure() {
    let (d, store, p, opened) = (folder("start"), signed(None), Provider::at("http://127.0.0.1:9"), Opened::default());
    SIGNING_IN.store(true, Ordering::SeqCst); assert!(start(&d, &store, &p, browser(&opened, true), Duration::from_secs(5)) == Err(BUSY)); SIGNING_IN.store(false, Ordering::SeqCst);
    assert!(start(&d, &store, &p, browser(&opened, false), Duration::from_secs(5)) == Err(BROWSER));
    assert!(start(&d, &store, &p, browser(&opened, true), Duration::from_millis(200)) == Err(TIMEOUT) && names(&d).is_empty());
    write_ids(&d, &ids()).unwrap(); // the saved client id and host id are used again
    assert!(start(&d, &store, &p, browser(&opened, true), Duration::from_millis(200)) == Err(TIMEOUT) && read_ids(&d) == Some(ids()) && store.load().unwrap().is_none());
    let opened = opened.into_inner().unwrap(); let host = |i: usize| opened[i].2["ext_agent_host_id"].clone();
    assert!(opened.len() == 3 && opened.iter().all(|(checked, bound, _)| *checked && *bound) && host(0) != host(1) && host(2) == ids().host_id && !SIGNING_IN.load(Ordering::SeqCst));
    assert!(host(0).len() == 45 && host(0).starts_with("urn:uuid:") && &host(0)[23..24] == "4" && "89ab".contains(&host(0)[28..29]) && opened[0].2["client_id"] == "dynamic_agent_client" && opened[2].2["client_id"] == "oaiapp_test"); }
#[test] fn a_failed_id_save_removes_the_new_refresh_token() {
    let (d, store) = (folder("keep"), signed(Some("synthetic-refresh"))); fs::create_dir(d.join(FILE)).unwrap();
    assert!(keep_ids(&d, &store, &ids()) == Err(SAVE) && store.load().unwrap().is_none()); fs::remove_dir(d.join(FILE)).unwrap(); let store = signed(Some("r"));
    assert!(keep_ids(&d, &store, &ids()) == Ok(json!({"state": "signed_in"})) && status(&d, &store) == Ok(json!({"state": "signed_in"}))); }
#[test] fn disconnect_revokes_then_always_deletes_locally() {
    for (line, confirmed) in [("200 OK", true), ("400 Bad Request", false)] {
        let (d, store, (p, seen)) = (folder(line), signed(Some("synthetic-refresh")), provider(line)); write_ids(&d, &ids()).unwrap();
        assert!(disconnect(&d, &store, &p) == out(confirmed) && store.load().unwrap().is_none() && names(&d).is_empty());
        let seen = seen.lock().unwrap(); let request = seen[0].to_lowercase();
        assert!(seen.len() == 1 && request.starts_with("post /api/accounts/oauth/revoke http/1.1") && request.contains("content-type: application/x-www-form-urlencoded")
            && request.ends_with("\r\n\r\ntoken=synthetic-refresh&token_type_hint=refresh_token&client_id=oaiapp_test")); }
    let (d, store, (p, seen)) = (folder("offline"), signed(Some("r")), provider("200 OK")); write_ids(&d, &ids()).unwrap();
    assert!(disconnect(&d, &store, &Provider::at("http://127.0.0.1:9")) == out(false) && store.load().unwrap().is_none() && names(&d).is_empty());
    let store = signed(Some("r")); // a token without a saved client id: nothing to revoke with
    assert!(disconnect(&d, &store, &p) == out(false) && seen.lock().unwrap().is_empty() && store.load().unwrap().is_none() && disconnect(&d, &signed(None), &p) == out(false));
    write_ids(&d, &ids()).unwrap(); assert!(disconnect(&d, &TokenStore::new(Fake(Mutex::default(), true)), &p) == out(false) && names(&d).is_empty());
    fs::create_dir(d.join(FILE)).unwrap(); let store = signed(Some("r")); assert!(disconnect(&d, &store, &p) == Err(DELETE) && store.load().unwrap().is_none()); }
