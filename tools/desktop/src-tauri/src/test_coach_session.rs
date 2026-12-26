//! The session lease race matrix. Every platform, in memory: no network and no credential store. Each party opens its own
//! TokenStore over one shared credential, as every request does; lock state is checked with try_lock. Asserts carry no message.
use super::*;
use crate::coach_tokens::{RefreshError, RefreshToken, StoreError};
use std::{collections::HashMap, sync::{mpsc, atomic::{AtomicBool, AtomicUsize, Ordering}, Arc}, thread, time::Duration};
/// One credential and one ids file, as Credential Manager and coach-signin.json are: each party clones it and opens its OWN store.
#[derive(Clone, Default)] struct Pc { token: Arc<Mutex<Option<Vec<u8>>>>, ids: Arc<Mutex<Option<String>>>, broken: bool }
impl SecretStore for Pc {
    fn read(&self) -> Result<Option<Vec<u8>>, StoreError> { if self.broken { Err(StoreError::Backend) } else { Ok(self.token.lock().unwrap().clone()) } }
    fn write(&self, secret: &[u8]) -> Result<(), StoreError> { *self.token.lock().unwrap() = Some(secret.to_vec()); Ok(()) }
    fn delete(&self) -> Result<(), StoreError> { *self.token.lock().unwrap() = None; Ok(()) }
}
fn token(value: &str) -> RefreshToken { RefreshToken::new(value.into()).unwrap() }
impl Pc {
    fn signed_in() -> Self { let pc = Self::default(); pc.open().save(&token("rt-a0")).unwrap(); *pc.ids.lock().unwrap() = Some("app_a".into()); pc }
    fn open(&self) -> TokenStore<Pc> { TokenStore::new(self.clone()) }
    fn ids(&self) -> impl FnOnce() -> Result<Option<String>, ()> + '_ { move || Ok(self.ids.lock().unwrap().clone()) }
    fn saved(&self) -> Option<String> { self.open().load().unwrap().map(|t| t.expose().to_string()) }
    fn client(&self) -> Option<String> { self.ids.lock().unwrap().clone() }
    /// As coach_commands' disconnect: the token it would revoke, then both deleted, all inside Era::clear.
    fn disconnect(&self, era: &Era) -> Option<String> { era.clear(|| { let s = self.open(); let seen = s.load().unwrap().map(|t| t.expose().to_string()); s.disconnect().unwrap(); *self.ids.lock().unwrap() = None; seen }) }
    /// As coach_commands' commit: the token, then the ids, inside Era::replace.
    fn sign_in(&self, era: &Era, since: u64, value: &str, client: &str) -> bool { era.replace(since, || { self.open().save(&token(value)).unwrap(); *self.ids.lock().unwrap() = Some(client.into()); }).is_some() }
}
/// The ask's refresh: the stored token goes out with the lease's client id and comes back rotated ("+").
type Refreshed = Option<Result<(String, String), RefreshError<()>>>;
fn refresh(lease: &Lease<'_, Pc>) -> Refreshed { lease.with(|store, id| store.refresh(|current| Ok((token(&format!("{}+", current.expose())), (current.expose().to_string(), id.to_string()))))) }
fn sent(r: Refreshed) -> (String, String) { r.unwrap().unwrap() } // (the token sent, the client id sent with it)

#[test] fn a_lease_needs_the_token_and_the_client_id_and_reads_both_under_the_lock() {
    let (era, pc) = (Era::new(), Pc::signed_in()); let store = pc.open();
    let held = era.lease(&store, || { assert!(era.0.try_lock().is_err()); Ok(Some("app_a".into())) }); // the pair is read inside the lock
    assert!(held.is_ok_and(|l| l.client_id == "app_a" && l.current()) && era.0.try_lock().is_ok());
    assert!(era.lease(&store, || Ok(None)).err() == Some(Gate::SignedOut) && era.lease(&store, || Err(())).err() == Some(Gate::Store));
    assert!(era.lease(&Pc::default().open(), pc.ids()).err() == Some(Gate::SignedOut) && era.lease(&Pc::default().open(), || Err(())).err() == Some(Gate::Store));
    assert!(era.lease(&Pc { broken: true, ..pc.clone() }.open(), pc.ids()).err() == Some(Gate::Store) && era.lease(&Pc { broken: true, ..pc.clone() }.open(), || Ok(None)).err() == Some(Gate::Store));
    assert!(pc.saved().as_deref() == Some("rt-a0") && era.now() == 0); // a lease writes nothing and moves nothing
}
#[test] fn a_refresh_is_one_step_under_the_lock_with_the_leases_client_id_and_the_lock_is_free_between_steps() {
    let (era, pc) = (Era::new(), Pc::signed_in()); let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
    let inside = lease.with(|s, id| s.refresh(|t| { assert!(era.0.try_lock().is_err()); Ok::<_, ()>((token("rt-a1"), (t.expose().to_string(), id.to_string()))) }));
    assert!(inside == Some(Ok(("rt-a0".into(), "app_a".into()))) && pc.saved().as_deref() == Some("rt-a1"));
    assert!(era.0.try_lock().is_ok() && lease.current()); // free while the chat request runs
    assert!(sent(refresh(&lease)) == ("rt-a1".into(), "app_a".into()) && pc.saved().as_deref() == Some("rt-a1+")); // a 401's second refresh sees the first one's rotation
}
#[test] fn a_disconnect_before_the_refresh_wins_and_nothing_is_read_sent_or_written() {
    let (era, pc) = (Era::new(), Pc::signed_in()); let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
    assert!(pc.disconnect(&era).as_deref() == Some("rt-a0") && era.now() == 1);
    let mut ran = false;
    assert!(lease.with(|_, _| ran = true).is_none() && !ran && !lease.current() && pc.saved().is_none() && pc.client().is_none());
}
#[test] fn a_disconnect_and_a_new_sign_in_before_the_refresh_leave_the_new_sign_in_untouched() { // review 3's ordering
    let (era, pc) = (Era::new(), Pc::signed_in()); let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
    pc.disconnect(&era); assert!(pc.sign_in(&era, era.now(), "rt-b0", "app_b"));
    assert!(refresh(&lease).is_none() && !lease.current() && pc.saved().as_deref() == Some("rt-b0") && pc.client().as_deref() == Some("app_b"));
    let again = pc.open(); // the next ask, on the new sign-in, refreshes its own pair
    assert!(sent(refresh(&era.lease(&again, pc.ids()).unwrap())) == ("rt-b0".into(), "app_b".into()) && pc.saved().as_deref() == Some("rt-b0+"));
}
#[test] fn a_disconnect_and_a_new_sign_in_between_two_refreshes_of_one_ask_leave_the_new_sign_in_untouched() { // the 401 path
    let (era, pc) = (Era::new(), Pc::signed_in()); let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
    assert!(sent(refresh(&lease)) == ("rt-a0".into(), "app_a".into()) && pc.saved().as_deref() == Some("rt-a0+"));
    assert!(pc.disconnect(&era).as_deref() == Some("rt-a0+")); assert!(pc.sign_in(&era, era.now(), "rt-b0", "app_b"));
    assert!(refresh(&lease).is_none() && pc.saved().as_deref() == Some("rt-b0") && pc.client().as_deref() == Some("app_b"));
}
#[test] fn a_disconnect_during_the_request_sees_the_rotated_token_and_no_answer_is_returned() {
    let (era, pc) = (Era::new(), Pc::signed_in()); let store = pc.open();
    let mut revoked = None;
    let got = turn(&era, &store, pc.ids(), |lease| { let first = sent(refresh(lease)); revoked = pc.disconnect(&era); (first, "answer") });
    assert!(got == Err(Gate::SignedOut) && revoked.as_deref() == Some("rt-a0+") && pc.saved().is_none() && pc.client().is_none()); // the token in use, not the one rotated out
    let kept = Pc::signed_in(); let store = kept.open();
    assert!(turn(&era, &store, kept.ids(), |lease| { sent(refresh(lease)); "answer" }) == Ok("answer") && kept.saved().as_deref() == Some("rt-a0+")); // no disconnect: both kept
    assert!(turn(&era, &Pc::default().open(), kept.ids(), |_| -> u8 { panic!("asked") }) == Err(Gate::SignedOut));
    assert!(turn(&era, &store, || Err(()), |_| -> u8 { panic!("asked") }) == Err(Gate::Store)); // a lease error as is, and nothing asked
}
#[test] fn signing_in_again_without_a_disconnect_also_ends_the_lease() { // a commit moves the generation too
    let (era, pc) = (Era::new(), Pc::signed_in()); let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
    assert!(sent(refresh(&lease)).0 == "rt-a0" && pc.sign_in(&era, era.now(), "rt-b0", "app_a")); // the same client id, as a second sign-in reuses it
    assert!(refresh(&lease).is_none() && !lease.current() && pc.saved().as_deref() == Some("rt-b0"));
}
#[test] fn a_sign_in_that_began_before_a_disconnect_cannot_commit_and_every_commit_or_disconnect_moves_the_generation() {
    let (era, pc) = (Era(Mutex::new(u64::MAX)), Pc::default());
    let began = era.now(); pc.disconnect(&era);
    assert!(era.now() == 0 && !pc.sign_in(&era, began, "rt-late", "app_late") && era.now() == 0 && pc.saved().is_none() && pc.client().is_none()); // wraps; the stale one writes nothing
    let mut wrote = false;
    assert!(era.replace(began, || wrote = true).is_none() && !wrote); // refused before `write` runs
    assert!(era.replace(0, || era.0.try_lock().is_err()) == Some(true) && era.now() == 1); // written under the lock (moved first: see a_poisoned_lock_recovers)
    assert!(pc.sign_in(&era, 1, "rt-b0", "app_b") && era.now() == 2 && !pc.sign_in(&era, 1, "rt-c0", "app_c") && pc.saved().as_deref() == Some("rt-b0"));
    assert!(era.clear(|| era.0.try_lock().is_err()) && era.now() == 3);
}
#[test] fn a_disconnect_waits_for_a_refresh_in_flight_then_deletes_what_it_saved() {
    let (era, pc) = (Arc::new(Era::new()), Pc::signed_in()); let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
    let (going, went) = mpsc::channel(); let done = Arc::new(AtomicBool::new(false));
    let other = { let (era, pc, done) = (era.clone(), pc.clone(), done.clone()); move || { going.send(()).unwrap(); let seen = pc.disconnect(&era); done.store(true, Ordering::SeqCst); seen } };
    let mut handle = None;
    let first = lease.with(|s, _| s.refresh(|t| { handle = Some(thread::spawn(other)); went.recv().unwrap(); thread::sleep(Duration::from_millis(50)); // the exchange is in flight
        assert!(era.0.try_lock().is_err() && !done.load(Ordering::SeqCst)); Ok::<_, ()>((token("rt-a1"), t.expose().to_string())) }));
    assert!(first == Some(Ok("rt-a0".into())));
    assert!(handle.unwrap().join().unwrap().as_deref() == Some("rt-a1") && done.load(Ordering::SeqCst)); // it ran after, on the rotated token
    assert!(pc.saved().is_none() && pc.client().is_none() && !lease.current() && refresh(&lease).is_none());
}
#[test] fn chats_with_their_own_stores_refresh_one_at_a_time_so_no_rotation_is_lost_or_sent_twice() {
    let (era, pc) = (Arc::new(Era::new()), Pc::signed_in());
    let chats: Vec<_> = (0..8).map(|_| { let (era, pc) = (era.clone(), pc.clone()); thread::spawn(move || { let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
        lease.with(|s, _| s.refresh(|t| { thread::sleep(Duration::from_millis(2)); Ok::<_, ()>((token(&format!("{}+", t.expose())), t.expose().to_string())) })).unwrap().unwrap() }) }).collect();
    let mut sent: Vec<String> = chats.into_iter().map(|c| c.join().unwrap()).collect(); sent.sort_by_key(String::len);
    assert!(sent == (0..8).map(|n| format!("rt-a0{}", "+".repeat(n))).collect::<Vec<_>>() && pc.saved().as_deref() == Some("rt-a0++++++++")); // 8 distinct tokens, one chain
}
#[test] fn a_poisoned_lock_recovers() {
    let (era, pc) = (Arc::new(Era::new()), Pc::signed_in()); let store = pc.open(); let lease = era.lease(&store, pc.ids()).unwrap();
    let panicking = era.clone();
    assert!(thread::spawn(move || panicking.clear(|| panic!("synthetic panic"))).join().is_err() && era.0.is_poisoned());
    assert!(!lease.current() && refresh(&lease).is_none() && pc.saved().as_deref() == Some("rt-a0") && era.now() == 1); // the bump stood; nothing was written
    let panicking = era.clone(); // a sign-in commit that panics in its write: the generation had already moved
    assert!(thread::spawn(move || panicking.replace(1, || panic!("synthetic panic"))).join().is_err() && era.now() == 2 && pc.saved().as_deref() == Some("rt-a0"));
    let store = pc.open(); assert!(sent(refresh(&era.lease(&store, pc.ids()).unwrap())).0 == "rt-a0" && era.replace(2, || ()).is_some() && era.now() == 3);
}

/// A provider that rotates strictly: a refresh token works once, and only with the client id it was issued to.
#[derive(Default)] struct Rotating { live: Mutex<HashMap<String, String>>, spent: Mutex<Vec<String>>, issued: AtomicUsize, reused: AtomicUsize, wrong: AtomicUsize }
impl Rotating {
    fn issue(&self, client: &str) -> String { let t = format!("rt-{}", self.issued.fetch_add(1, Ordering::SeqCst)); self.live.lock().unwrap().insert(t.clone(), client.into()); t }
    fn exchange(&self, sent: &str, client: &str) -> Result<String, ()> {
        let owner = self.live.lock().unwrap().remove(sent);
        thread::sleep(Duration::from_micros(200)); // the exchange is on the wire
        match owner {
            Some(c) if c == client => { self.spent.lock().unwrap().push(sent.into()); Ok(self.issue(client)) }
            Some(_) => { self.wrong.fetch_add(1, Ordering::SeqCst); Err(()) } // a live token with another sign-in's client id
            None if self.spent.lock().unwrap().iter().any(|t| t == sent) => { self.reused.fetch_add(1, Ordering::SeqCst); Err(()) } // rotated out: a reuse
            None => Err(()), // already revoked: harmless
        }
    }
    fn revoke(&self, t: &str) { self.live.lock().unwrap().remove(t); }
    /// No reuse, no wrong client id, the saved token live under the saved client id, and no grant nobody holds.
    fn clean(&self, saved: Option<&String>, client: Option<&String>) -> bool {
        let live = self.live.lock().unwrap();
        self.reused.load(Ordering::SeqCst) == 0 && self.wrong.load(Ordering::SeqCst) == 0 && saved.map_or(client.is_none(), |t| live.get(t) == client) && live.keys().all(|t| Some(t) == saved)
    }
}
#[test] fn any_mix_of_chats_disconnects_and_sign_ins_on_real_threads_never_reuses_a_token_or_leaves_a_grant_behind() {
    let mut dirty = 0;
    for _ in 0..300 {
        let (era, provider, pc) = (Arc::new(Era::new()), Arc::new(Rotating::default()), Pc::default());
        pc.open().save(&token(&provider.issue("app_0"))).unwrap(); *pc.ids.lock().unwrap() = Some("app_0".into());
        let chat = |n: usize| { let (era, provider, pc) = (era.clone(), provider.clone(), pc.clone()); thread::spawn(move || for _ in 0..3 {
            let store = pc.open();
            let _ = turn(&era, &store, pc.ids(), |lease| for _ in 0..(1 + n % 2) { // every other chat also takes the 401 path: a second refresh
                let _ = lease.with(|s, id| s.refresh(|t| provider.exchange(t.expose(), id).map(|next| (token(&next), ()))));
                thread::yield_now();
            });
        }) };
        let lifecycle = { let (era, provider, pc) = (era.clone(), provider.clone(), pc.clone()); thread::spawn(move || for n in 1..3 {
            thread::yield_now();
            era.clear(|| { let s = pc.open(); if let (Ok(Some(t)), Some(_)) = (s.load(), pc.client()) { provider.revoke(t.expose()); } s.disconnect().unwrap(); *pc.ids.lock().unwrap() = None; }); // as disconnect
            let (since, client) = (era.now(), format!("app_{n}")); let fresh = provider.issue(&client); // as start: remember, be issued, commit, revoke if refused
            if !pc.sign_in(&era, since, &fresh, &client) { provider.revoke(&fresh); }
        }) };
        let threads: Vec<_> = (0..3).map(chat).chain([lifecycle]).collect();
        for t in threads { t.join().unwrap(); }
        if !provider.clean(pc.saved().as_ref(), pc.client().as_ref()) { dirty += 1; }
    }
    assert!(dirty == 0);
}
