use super::*;
use {base64::engine::general_purpose::STANDARD, serde_json::json, std::{collections::HashMap, sync::{Arc, Mutex}}};
#[derive(Default)] struct Fake(Mutex<Option<Vec<u8>>>); // in-memory stand-in for Credential Manager: no test touches a real credential store
impl SecretStore for Fake {
    fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { Ok(self.0.lock().unwrap().clone()) } fn write(&self, secret: &[u8]) -> Result<(), StoreError> { *self.0.lock().unwrap() = Some(secret.to_vec()); Ok(()) }
    fn delete(&self) -> Result<(), StoreError> { *self.0.lock().unwrap() = None; Ok(()) } }
// Synthetic 2048-bit RSA keys generated for these tests only; they sign nothing real. N is KEY's public modulus.
const N: &str = "xAbY_yzThZZkfDQhK5l8EnWzsm_DCsyg6SaO_mPV_QOOArGuNqelFi12PArg39-d8-EFTtc8GnkshkBB2WlckiuV6OKkGbdFNNvPqDNinp0EaIH8V7eDtP7IipWOmOzz_-fEg7OisNizGCvrCx3nrdCw6jUkL-gh_ezlAI_eAqgU0lFJU_ayZ--AMd7nzxnTiLEnp0dXDhthvPNQSw6rMiTC5xCJgPw-XzjAhxe6HLL7fYirKcGhm2FMzrd0dWUkt1DF1z-gKFuVmUKs9bfhp8P5UsGCkiMD73CSQqqQEVvYZPn3kHIH-p_1mMfU3L_qsoVEY_DiYrnKSGIkAiNeZQ";
const KEY: &str = "MIIEvwIBADANBgkqhkiG9w0BAQEFAASCBKkwggSlAgEAAoIBAQDEBtj/LNOFlmR8NCErmXwSdbOyb8MKzKDpJo7+Y9X9A44Csa42p6UWLXY8CuDf353z4QVO1zwaeSyGQEHZaVySK5Xo4qQZt0U028+oM2KenQRogfxXt4O0/siKlY6Y7PP/58SDs6Kw2LMYK+sLHeet0LDqNSQv6CH97OUAj94CqBTSUUlT9rJn74Ax3ufPGdOIsSenR1cOG2G881BLDqsyJMLnEImA/D5fOMCHF7ocsvt9iKspwaGbYUzOt3R1ZSS3UMXXP6AoW5WZQqz1t+Gnw/lSwYKSIwPvcJJCqpARW9hk+feQcgf6n/WYx9Tcv+qyhURj8OJiucpIYiQCI15lAgMBAAECggEAVeGsI0vX1hCYMKREHg5uAcZodpYpbOtO2ibnAgPqZiGvD3YZ3d8f4DIFuXOIpvyY/paI1UxODEknXR/82YwkHvQShwf4nj2hh/F/rnDo1ZX0Lvc3/5Qqk1sGsFSqt0wk8GpxucOzVOhzunTPUr0E2i1yvQGQO57neZDWmaLuQNnvCjYf73PvP9ofz4rPhkjjnhTbnre7igwWOlsa8Xd4NSeKNI5L/RhX6NiFQMsCx1/huZzR7wk7ndnlELYe/bCIoirZcIwgWJldungd1FyKbV+xmRkSo8WPP3veNSUQNe6KgYKYhUF96UcXOIDV0RO/TOjHLUl4++0fyoDfvKGFRwKBgQDw6IPY4KJXXsmfsA2mTCPx0DPMm/xK5jTjbME7u7n9Zph3E/uuEdt16Hm8pkBcyVdENkhd/5yZTSKGjaJFx6I6pVsX4qrFg9SY+2PXNMvX4o+m9iLhJN9BwtgUKJ7DMNt/ZgZMmI3siL8f2tahmF+5ZRBKPysadHOL5002Z4hcGwKBgQDQTo98O3aRoVKRHiUFWsgJYRK8kP+ba3SiSQh660ufh0fYU3wijsySVVD6TLstEaRBZC286hBlIjM/L2VwDWlpsjTqRd0GgLkpuV0/W+1tLgYkRJ7rELTF1XVzem4K00EiSFV4rLPWzYMfod2CzGNvRGgSCtbRJpmg33W1fJnXfwKBgQCM3zpyMPFda+U1BusEapO+TIRtym0ekz0sHCVmu6DH6B2RzFKo+HI/oYDGauVKHMZ18dQhe15kWrGswte4PEPGTXlWH0rDExLXnnFEn+/vPuHHvTiqNTiEKN7X8uTbuQ8xkURvt+mN/mzcwMgvWH3pWIrND+ExqBUFI22IOcSILwKBgQCym3m6Gr5KlhlWppM1qSY1rI9FMcqI97T05UwpIREhgvweR077zpcnrZGWXC5tsV+2VfBFuChAnvdz6O7ACi/lWdC3QxoF1l9toCuNBQRqBflsJY5hnVxy+NkRH9u02nhRrdXjd6lnt6UDfWWSHi/wGqZlOfgBM2isoI2sBF9gfwKBgQDlRqD+5MqXIuBian5/k9yMXUQXDcS8nlwxs/mP1uVPPVDuK/b+iDmuGRhd0jScygvzOmewRtrMZK66xwjPMTYdeAJ+AkytKpL7Z8B9/6yF+FhH1xgWYfeOOvNOJ9F0P/HWuocINOjxlAYGwLKdp+n3N60eFQkhNWcSdso1veqzTQ==";
const OTHER_KEY: &str = "MIIEvgIBADANBgkqhkiG9w0BAQEFAASCBKgwggSkAgEAAoIBAQCnmsVe5EbWtp61ejiS2S1HXjngsgccE1mUweiL5iUuPcLtTjAmWC1SCRUiFm730FmGTnrxeLJEb0L7nu4MvqJMmCXnb9rtLAjty3YZEWtGOBHcC0NIB+mmWaZu6NZU11OP2EIIPm3NbdRAd0stSwYaINaWVXj+Q+UwZ2oXIRDLp1LnyV5cFWSoY3PRkhZQYVroYzciLb2GBKuY06xK86kkwC5NWDx4TF0+kZZFqGdhkUPXWHpuUkh5bzzcBvHOj3WDp2/OXXQvaUMQVb0eEZyjrt6C08OEjHl2IkMKYHNrLTIStXfguCsFDUhKF0rTgkA3ZfrXim0Hjp3/UlaCT56xAgMBAAECggEAISlFc1KxtGJSEQCDaISpSYVaaLt4niSy9PSPxPxOb3F/W5H8g12va9uJr6KmJoh16hWljBjQFqu34k6N9X4TYRm6aCnwtDvh8WCv92JDqhNGb1XYJEySfVwgCrItVAB9k0ibugNWGM7p765atLWzGaDVLE3xgEdhNZxEeJqNdumL0rR/RY2z1qUclL5HlW4bLcHMN+/V2cr9Or7CYE7Czp/60QKSDZn4rt8Io7/4VPfxWzAOknsha7gc6DWX5s2OeOi1G3V2nVoMBYWgbgumTt1nQhEAjtR72P3soU3QSb/T6nYyVgB4NQd0gZbqPCaySvs8QkkzzOwJ4xv8w2B7VQKBgQDsqBMVP22zXO2XR0wXiJ7HSZRZ5rQdXP8CLgEp88RgPzVl5JehfWmPfKcfPFIePGcuIeKMMPZsGJw9BnwQEOLSpN+HHw8tOxRAoZH+Tu/PFr3L3fc1O5Cwk+0+KhqK856tGk6icz8JFc7K0glp35+ndS2Y1qwzClUYD6089olPfQKBgQC1TdEgW1qQgonzRFeb9qP6Y6d2hUwc33z/KRvNSbFWlKZy2BWSff4T5t7Amjjudnb7RowciSrNSvGPCD84Yl6hw+wVFUQeOAMb5keagjFZLSK0LN6Yww/1VcQoKrCTnbtpSkXbetVA14jj4kWlTvC4Bxt1thK+4CHFfDsgvCyaRQKBgQDTJ8gXHkgYUKMhZpkrKlhZgnpemK0+wdo6rKeXMgyWv+86IfN1QLwuLc/D3AN9PPHnRI6p/Ynxuye0f5O0lgx8XGWhX4IgHmWcoUztNqtcAHOKclt/YM1h8CsvW0vhjSuYUi+1XNTym0WuzCdgEwqV1MTBaVGuHNr+JAazrVmo1QKBgHfUBbsABfxq+qgY7Fp9ieVsxfrUoPiYUXIHhoOJCDd0KgrPfHqE4U/gECt2AtjA3WS4PNSDaBGlTcA+MCKhCXCbIEbS9mGOnadr7LlXASyyYzR4T2rhyYNZ+zqc9HWsE3jEiSVFqvqfOa98FpHqebj3oZOMEhmr40Y2FJJPLJ+NAoGBAKYiIq2gWlSoT9kKatvOPr0ilPoEPbHwuvMm612TRXcJkXq+Xqop6onOaBFHdZpsGJ+K4GVkOTvoQqkrSqS/hF6uI9lJB4W7YsVVU3L5pkfHrFEqwccvi1M6YYcyhQ+KCVqNmN6RtjUvrjbn508BW4VNcfp8mMbEo0wC0IIzO0G8";
const AUD: &str = "oaiapp_test"; const HOST: &str = "urn:uuid:00000000-0000-4000-8000-000000000000"; const FAR: u64 = 4102444800;
fn jwt(alg: &str, kid: &str, claims: Value, key: &str) -> String {
    let (key, rng) = (ring::signature::RsaKeyPair::from_pkcs8(&STANDARD.decode(key).unwrap()).unwrap(), ring::rand::SystemRandom::new());
    let (signed, mut sig) = (format!("{}.{}", URL_SAFE_NO_PAD.encode(json!({"alg": alg, "kid": kid}).to_string()), URL_SAFE_NO_PAD.encode(claims.to_string())), vec![0u8; key.public().modulus_len()]);
    key.sign(&ring::signature::RSA_PKCS1_SHA256, &rng, signed.as_bytes(), &mut sig).unwrap(); format!("{signed}.{}", URL_SAFE_NO_PAD.encode(sig)) }
fn claims(nonce: &str) -> Value { json!({"iss": AUTH, "aud": [AUD], "exp": FAR, "nonce": nonce}) } // aud as an array; the bad-aud case uses a string
fn tokens(id: Option<String>, refresh: &str, scope: &str) -> String { json!({"access_token": "synthetic-access", "refresh_token": refresh, "scope": scope, "id_token": id}).to_string() }
fn provider(status: &'static str, body: String) -> (Provider, Arc<Mutex<Vec<String>>>) { // a fake on 127.0.0.1 (plain HTTP, tests only): JWKS + token endpoint
    let (listener, seen) = (TcpListener::bind((Ipv4Addr::LOCALHOST, 0)).unwrap(), Arc::new(Mutex::new(Vec::new())));
    let (base, log) = (format!("http://{}", listener.local_addr().unwrap()), seen.clone());
    std::thread::spawn(move || for mut s in listener.incoming().flatten() {
        let (mut buf, mut chunk) = (String::new(), [0u8; 4096]);
        let length = |h: &str| h.lines().find_map(|l| l.to_lowercase().strip_prefix("content-length: ").and_then(|v| v.parse().ok())).unwrap_or(0);
        while let Ok(n @ 1..) = s.read(&mut chunk) { buf += &String::from_utf8_lossy(&chunk[..n]); if buf.split_once("\r\n\r\n").is_some_and(|(h, b)| b.len() >= length(h)) { break; } }
        let jwks = buf.contains("/.well-known/jwks.json"); let b = if jwks { json!({"keys": [{"kty": "RSA", "kid": "k1", "n": N, "e": "AQAB"}]}).to_string() } else { body.clone() };
        log.lock().unwrap().push(buf); let _ = write!(s, "HTTP/1.1 {}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{b}", if jwks { "200 OK" } else { status }, b.len());
    }); (Provider::at(&base), seen) }
fn browser(port: u16, target: &str) -> String { let mut s = TcpStream::connect((Ipv4Addr::LOCALHOST, port)).unwrap(); write!(s, "GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n").unwrap(); let mut p = String::new(); let _ = s.read_to_string(&mut p); p }
fn port(a: &Attempt) -> u16 { a.listener.local_addr().unwrap().port() }
fn query(url: &str) -> HashMap<String, String> { url::form_urlencoded::parse(url.split_once('?').unwrap().1.as_bytes()).into_owned().collect() }
#[test] fn pkce_matches_rfc_7636_and_the_authorize_url_is_pinned() {
    assert_eq!(challenge("dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"), "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"); let a = Attempt::begin(HOST).unwrap();
    assert!(a.verifier.len() == 43 && a.verifier != a.state && a.state != a.nonce && format!("{a:?}") == "Attempt(<redacted>)");
    let (url, redirect) = (a.authorize_url(None), format!("http://127.0.0.1:{}/auth/callback", port(&a)));
    let want = [("response_type", "code"), ("client_id", DYNAMIC), ("agent_name_hint", "Kitguide"), ("scope", SCOPE), ("resource", RESOURCE), ("state", &a.state), ("nonce", &a.nonce),
        ("code_challenge_method", "S256"), ("code_challenge", &challenge(&a.verifier)), ("redirect_uri", &redirect), ("ext_agent_host_id", HOST)];
    let q = query(&url); assert!(url.starts_with("https://auth.openai.com/api/accounts/authorize?") && q.len() == want.len() && want.iter().all(|(k, v)| q[*k] == *v)); // no message: url holds the live state and nonce
    let later = query(&a.authorize_url(Some(AUD))); assert!(later["client_id"] == AUD && !later.contains_key("agent_name_hint") && later.len() == want.len() - 1); }
#[test] fn the_callback_checks_path_state_error_code_and_client_id_and_never_echoes_the_query() {
    let (ok, bad) = (|code: &str| Some(Ok((code.to_string(), AUD.to_string()))), |e| Some(Err(e)));
    let cases: [(&str, Option<&'static str>, Option<Result<(String, String), SignInError>>); 11] = [("/favicon.ico?state={s}&code=marker", None, None), ("/auth/callback/x?state={s}&code=marker", None, None),
        ("/auth/callback?code=synthetic-code&state={s}&client_id=oaiapp_test", None, ok("synthetic-code")), ("/auth/callback?code=marker&state=wrong&client_id=oaiapp_test", None, bad(SignInError::State)),
        ("/auth/callback?error=access_denied&error_description=marker", None, bad(SignInError::State)), ("/auth/callback?error=access_denied&error_description=marker&state={s}", None, bad(SignInError::Denied)),
        ("/auth/callback?code=&state={s}&client_id=oaiapp_test", None, bad(SignInError::BadCallback)), ("/auth/callback?code=c&state={s}&client_id=dynamic_agent_client", None, bad(SignInError::BadCallback)),
        ("/auth/callback?code=c&state={s}&client_id=oaiapp_other", Some(AUD), bad(SignInError::BadCallback)), ("/auth/callback?code=c&state={s}", Some(AUD), ok("c")),
        ("/auth/callback?code=c&state={s}", None, bad(SignInError::BadCallback))];
    for (target, issued, want) in cases {
        let a = Attempt::begin("h").unwrap(); let (port, state) = (port(&a), a.state.clone());
        let h = std::thread::spawn(move || wait_for_callback(&a, issued, Duration::from_secs(10))); let page = browser(port, &target.replace("{s}", &state));
        assert!(page.starts_with("HTTP/1.1 200 OK") && page.ends_with(PAGE) && !page.contains("marker") && !page.contains(&state), "{target}");
        if want.is_none() { assert!(!h.is_finished(), "{target}"); browser(port, &format!("/auth/callback?code=c&state={state}&client_id={AUD}")); }
        assert!(h.join().unwrap() == want.or(ok("c")).unwrap(), "{target}");
    } assert!(wait_for_callback(&Attempt::begin("h").unwrap(), None, Duration::from_millis(150)) == Err(SignInError::Timeout)); }
fn sign_in(status: &'static str, body: impl FnOnce(&str) -> String) -> (Result<Session, SignInError>, Option<RefreshToken>, Vec<String>) { // whole flow, fake browser
    let (a, store) = (Attempt::begin(HOST).unwrap(), TokenStore::new(Fake::default()));
    let (port, state, (p, seen)) = (port(&a), a.state.clone(), provider(status, body(&a.nonce)));
    let h = std::thread::spawn(move || browser(port, &format!("/auth/callback?code=synthetic-code&state={state}&client_id={AUD}"))); let result = finish(a, None, &p, &store, Duration::from_secs(10));
    h.join().unwrap(); let seen = seen.lock().unwrap().clone(); (result, store.load().unwrap(), seen) }
#[test] fn sign_in_sends_the_right_form_checks_the_id_token_and_saves_only_the_refresh_token() {
    let (result, saved, seen) = sign_in("200 OK", |n| tokens(Some(jwt("RS256", "k1", claims(n), KEY)), "synthetic-refresh-1", SCOPE));
    let session = result.unwrap(); assert!((session.client_id.as_str(), session.access.expose(), saved.unwrap().expose()) == (AUD, "synthetic-access", "synthetic-refresh-1"));
    assert!(format!("{session:?}") == "Session { access: AccessToken(<redacted>), id: Some(IdToken(<redacted>)), client_id: \"oaiapp_test\" }");
    let post = seen.iter().find(|r| r.starts_with("POST /api/accounts/oauth/token")).unwrap();
    for part in ["grant_type=authorization_code", "code=synthetic-code", "client_id=oaiapp_test", "code_verifier=", "redirect_uri=http%3A%2F%2F127.0.0.1%3A", "resource=https%3A%2F%2Fapi.openai.com%2Fv1"] { assert!(post.contains(part), "{part}"); } }
#[test] fn sign_in_refuses_bad_id_tokens_a_missing_plan_scope_and_non_200_and_saves_nothing() {
    const ID: SignInError = SignInError::IdToken; let ok = "200 OK";
    let cases: [(&'static str, fn(&str) -> String, SignInError); 11] = [(ok, |n| tokens(Some(jwt("RS256", "k1", claims(n), OTHER_KEY)), "r", SCOPE), ID), (ok, |n| tokens(Some(jwt("RS256", "k1", claims(&format!("{n}x")), KEY)), "r", SCOPE), ID),
        (ok, |n| tokens(Some(jwt("RS256", "k1", json!({"iss": AUTH, "aud": "oaiapp_other", "exp": FAR, "nonce": n}), KEY)), "r", SCOPE), ID), (ok, |n| tokens(Some(jwt("RS256", "k1", json!({"iss": "https://auth.example.invalid", "aud": AUD, "exp": FAR, "nonce": n}), KEY)), "r", SCOPE), ID),
        (ok, |n| tokens(Some(jwt("RS256", "k1", json!({"iss": AUTH, "aud": AUD, "exp": 1000, "nonce": n}), KEY)), "r", SCOPE), ID), (ok, |n| tokens(Some(jwt("none", "k1", claims(n), KEY)), "r", SCOPE), ID),
        (ok, |n| tokens(Some(jwt("RS256", "k9", claims(n), KEY)), "r", SCOPE), ID), (ok, |_| tokens(None, "r", SCOPE), ID), (ok, |n| tokens(Some(jwt("RS256", "k1", claims(n), KEY)), "r", "openid profile"), SignInError::PlanNotGranted),
        (ok, |n| tokens(Some(jwt("RS256", "k1", claims(n), KEY)), "", SCOPE), SignInError::Response), ("400 Bad Request", |n| tokens(Some(jwt("RS256", "k1", claims(n), KEY)), "r", SCOPE), SignInError::Response)];
    for (i, (status, body, want)) in cases.into_iter().enumerate() { let (result, saved, _) = sign_in(status, body); assert!(result.err() == Some(want) && saved.is_none(), "case {i}"); } }
#[test] fn refresh_goes_through_the_store_saves_the_rotation_and_keeps_the_old_token_on_failure() {
    let store = TokenStore::new(Fake::default()); assert_eq!(refresh(&store, &Provider::at("http://127.0.0.1:9"), AUD).err(), Some(SignInError::SignInAgain));
    store.save(&RefreshToken::new("synthetic-refresh-1".into()).unwrap()).unwrap(); let (p, seen) = provider("200 OK", tokens(None, "synthetic-refresh-2", SCOPE));
    assert!(refresh(&store, &p, AUD).unwrap().expose() == "synthetic-access" && store.load().unwrap().unwrap().expose() == "synthetic-refresh-2");
    for part in ["grant_type=refresh_token", "refresh_token=synthetic-refresh-1", "client_id=oaiapp_test", "resource="] { assert!(seen.lock().unwrap()[0].contains(part), "{part}"); }
    for (status, body) in [("400 Bad Request", r#"{"error":"invalid_grant"}"#.to_string()), ("200 OK", tokens(None, "synthetic-refresh-3", SCOPE) + &" ".repeat(MAX_HTTP_BYTES as usize))] {
        assert!(refresh(&store, &provider(status, body).0, AUD).err() == Some(SignInError::Response) && store.load().unwrap().unwrap().expose() == "synthetic-refresh-2"); } }
