use super::*;
use std::{sync::{Arc, atomic::{AtomicBool, Ordering}}, thread, time::Duration};
#[derive(Clone, Default)] // in-memory stand-in for Credential Manager: no test touches a real credential store
struct Fake { value: Arc<Mutex<Option<Vec<u8>>>>, fail_writes: Arc<AtomicBool> }
impl SecretStore for Fake {
    fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { Ok(self.value.lock().unwrap().clone()) }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { if self.fail_writes.load(Ordering::SeqCst) { Err(StoreError::Backend) } else { *self.value.lock().unwrap() = Some(secret.to_vec()); Ok(()) } }
    fn delete(&self) -> Result<(), StoreError> { *self.value.lock().unwrap() = None; Ok(()) }
}
fn token(text: &str) -> RefreshToken { RefreshToken::new(text.to_string()).unwrap() }
fn stored(store: &TokenStore<Fake>) -> String { store.load().unwrap().unwrap().expose().to_string() }

#[test] fn the_credential_name_holds_no_app_id_and_the_token_never_prints() {
    let name = CREDENTIAL_NAME.to_lowercase();
    assert!(!name.contains("addonwell") && !name.contains("io.") && !name.contains("desktop"));
    assert_eq!(format!("{:?}", token("synthetic-secret")), "RefreshToken(<redacted>)");
    assert_eq!(format!("{:?}", RefreshToken::new(String::new()).unwrap_err()), "Empty");
    assert_eq!(RefreshToken::new("x".repeat(MAX_SECRET_BYTES)).unwrap().expose().len(), MAX_SECRET_BYTES);
    for too_long in ["x".repeat(MAX_SECRET_BYTES + 1), "é".repeat(MAX_SECRET_BYTES / 2 + 1)] { assert_eq!(RefreshToken::new(too_long).unwrap_err(), StoreError::TooLarge); } // bytes, not chars
}
#[test] fn save_load_and_disconnect() {
    let store = TokenStore::new(Fake::default());
    assert!(store.load().unwrap().is_none());
    store.save(&token("one")).unwrap(); assert_eq!(stored(&store), "one");
    store.disconnect().unwrap(); assert!(store.load().unwrap().is_none());
    store.disconnect().unwrap(); // already gone is fine
}
#[test] fn a_rotated_token_is_saved_before_the_access_token_is_handed_back() {
    let fake = Fake::default();
    let store = TokenStore::new(fake.clone());
    assert_eq!(store.refresh(|_| -> Result<(RefreshToken, ()), ()> { panic!("exchange must not run") }), Err(RefreshError::NotSignedIn));
    store.save(&token("old")).unwrap();
    assert_eq!(store.refresh(|current| { assert_eq!(current.expose(), "old"); Ok::<_, ()>((token("new"), "access")) }), Ok("access"));
    assert_eq!(stored(&store), "new");
    fake.fail_writes.store(true, Ordering::SeqCst); let (marker, held) = { let marker = Arc::new(()); (marker.clone(), marker) };
    assert_eq!(store.refresh(move |_| Ok::<_, ()>((token("newer"), held))), Err(RefreshError::Store(StoreError::Backend)));
    assert_eq!(Arc::strong_count(&marker), 1); // the value was dropped, not handed back
    fake.fail_writes.store(false, Ordering::SeqCst); assert_eq!(stored(&store), "new");
    assert_eq!(store.refresh(|_| Err::<(RefreshToken, ()), _>("denied")), Err(RefreshError::Exchange("denied")));
    assert_eq!(stored(&store), "new");
}
#[test] fn refreshes_run_one_at_a_time() {
    let store = Arc::new(TokenStore::new(Fake::default()));
    store.save(&token("t0")).unwrap();
    let handles: Vec<_> = (0..8).map(|_| { let store = store.clone(); thread::spawn(move || store.refresh(|current| {
        thread::sleep(Duration::from_millis(2)); Ok::<_, ()>((token(&format!("{}x", current.expose())), ())) }).unwrap()) }).collect();
    for handle in handles { handle.join().unwrap(); }
    assert_eq!(stored(&store), "t0xxxxxxxx");
}
#[test] fn a_poisoned_lock_recovers() {
    let store = Arc::new(TokenStore::new(Fake::default()));
    store.save(&token("kept")).unwrap();
    let panicking = store.clone();
    assert!(thread::spawn(move || panicking.refresh(|_| -> Result<(RefreshToken, ()), ()> { panic!("synthetic exchange panic") })).join().is_err());
    assert!(store.0.is_poisoned()); assert_eq!(stored(&store), "kept");
}
#[test] fn an_unreadable_empty_or_oversized_stored_value_is_an_error_not_a_token() {
    let fake = Fake::default();
    let store = TokenStore::new(fake.clone());
    let load = |bytes: Vec<u8>| { *fake.value.lock().unwrap() = Some(bytes); store.load().unwrap_err() };
    assert_eq!(load(vec![0xff, 0xfe]), StoreError::Backend);
    assert_eq!(load(Vec::new()), StoreError::Empty);
    assert_eq!(load(vec![b'a'; MAX_SECRET_BYTES + 1]), StoreError::TooLarge);
    assert_eq!(store.refresh(|_| Ok::<_, ()>((token("unused"), ()))), Err(RefreshError::Store(StoreError::TooLarge)));
}
