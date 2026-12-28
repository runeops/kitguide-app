#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

#[cfg(windows)]
mod coach_chat;
mod coach_commands;
mod coach_session;
#[cfg(windows)]
mod coach_signin;
mod coach_tokens;
mod coach_wire;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::{io::{BufRead, BufReader, Write}, path::PathBuf, process::{Child, ChildStdin, ChildStdout, Command, Stdio}, sync::{Mutex, atomic::{AtomicBool, Ordering}}};
use tauri::{Emitter, Manager, State};
use tauri_plugin_dialog::{DialogExt, MessageDialogButtons, MessageDialogKind};
use tauri_plugin_opener::OpenerExt;
use tauri_plugin_updater::UpdaterExt;

#[derive(Debug, Deserialize)]
#[serde(rename_all = "snake_case")]
enum Action { BrowserPreference, Snapshot, StartJob, JobStatus, JobNotes, ChangeHistory, RetryUpdate, CancelUpdate, StorageSummary, RecoveryStatus, UndoHistory, UndoPreview, UndoApply, Check, Resolve, ReadChanges, Install, Apply, RemovePlan, Recover, Update, ExportCollection, PreviewCollection, PrepareCollection, ApplyCollection, DiscoverExisting, LinkExisting, AdoptionPlan, SwitchSource, FeatureSnapshot, FeatureSave, FeatureDraft, FeatureAccept, FeatureUndo, FeatureExport, FeatureImport, WaypointInbox, WaypointInboxDismiss, WaypointInboxReview, WaypointInboxCreate, GuildSharingStatus, GuildSharingTick, GuildPairingStatus, GuildPairingBeginUrl, GuildPairingPair, GuildPairingCheck, GuildPairingClearKey, GuildConsentStatus, GuildConsentPreview, GuildConsentGrant, GuildConsentRevoke, GuildConsentCheck, GuildForgetStatus, GuildForget, GuildForgetClearLocal, GuildMatrixView, CooldownsView, SkillsView, RaidReadinessView, CoachSharedLogAppend, CoachSharedLogView, CoachSigninStatus, CoachSigninStart, CoachSigninDisconnect, CoachSigninManageUsage, CoachChatSend }
impl Action {
    fn name(&self) -> &'static str {
        match self { Self::BrowserPreference => "browser_preference", Self::Snapshot => "snapshot", Self::StartJob => "start_job", Self::JobStatus => "job_status", Self::JobNotes => "job_notes", Self::ChangeHistory => "change_history", Self::RetryUpdate => "retry_update", Self::CancelUpdate => "cancel_update", Self::StorageSummary => "storage_summary", Self::RecoveryStatus => "recovery_status", Self::UndoHistory => "undo_history", Self::UndoPreview => "undo_preview", Self::UndoApply => "undo_apply", Self::Check => "check", Self::Resolve => "resolve", Self::ReadChanges => "read_changes", Self::Install => "install", Self::Apply => "apply", Self::RemovePlan => "remove_plan", Self::Recover => "recover", Self::Update => "update", Self::ExportCollection => "export_collection", Self::PreviewCollection => "preview_collection", Self::PrepareCollection => "prepare_collection", Self::ApplyCollection => "apply_collection", Self::DiscoverExisting => "discover_existing", Self::LinkExisting => "link_existing", Self::AdoptionPlan => "adoption_plan", Self::SwitchSource => "switch_source", Self::FeatureSnapshot => "feature_snapshot", Self::FeatureSave => "feature_save", Self::FeatureDraft => "feature_draft", Self::FeatureAccept => "feature_accept", Self::FeatureUndo => "feature_undo", Self::FeatureExport => "feature_export", Self::FeatureImport => "feature_import", Self::WaypointInbox => "waypoint_inbox", Self::WaypointInboxDismiss => "waypoint_inbox_dismiss", Self::WaypointInboxReview => "waypoint_inbox_review", Self::WaypointInboxCreate => "waypoint_inbox_create", Self::CooldownsView => "cooldowns_view", Self::SkillsView => "skills_view", Self::RaidReadinessView => "raid_readiness_view", Self::GuildSharingStatus => "guild_sharing_status", Self::GuildSharingTick => "guild_sharing_tick", Self::GuildPairingStatus => "guild_pairing_status", Self::GuildPairingBeginUrl => "guild_pairing_begin_url", Self::GuildPairingPair => "guild_pairing_pair", Self::GuildPairingCheck => "guild_pairing_check", Self::GuildPairingClearKey => "guild_pairing_clear_key", Self::GuildConsentStatus => "guild_consent_status", Self::GuildConsentPreview => "guild_consent_preview", Self::GuildConsentGrant => "guild_consent_grant", Self::GuildConsentRevoke => "guild_consent_revoke", Self::GuildConsentCheck => "guild_consent_check", Self::GuildForgetStatus => "guild_forget_status", Self::GuildForget => "guild_forget", Self::GuildForgetClearLocal => "guild_forget_clear_local", Self::GuildMatrixView => "guild_matrix_view", Self::CoachSharedLogAppend => "coach_shared_log_append", Self::CoachSharedLogView => "coach_shared_log_view", Self::CoachSigninStatus => "coach_signin_status", Self::CoachSigninStart => "coach_signin_start", Self::CoachSigninDisconnect => "coach_signin_disconnect", Self::CoachSigninManageUsage => "coach_signin_manage_usage", Self::CoachChatSend => "coach_chat_send" }
    }
}

struct Bridge {
    child: Child,
    input: ChildStdin,
    output: BufReader<ChildStdout>,
    sequence: u64,
    update_active: bool,
    stopped: bool, // it refused to start (a stopped app ID move); only retry_home_move ends it
}
struct Engine { bridge: Mutex<Option<Bridge>>, closing: AtomicBool }
impl Engine { fn new() -> Self { Self { bridge: Mutex::new(None), closing: AtomicBool::new(false) } } }

const OLD_APP_ID: &str = "io.addonwell.desktop";

/// The old app ID's data folder beside this one; None while the identifier is unchanged. Path logic only.
fn old_home(home: &std::path::Path) -> Option<PathBuf> {
    let old = home.parent()?.join(OLD_APP_ID);
    (old != home).then_some(old)
}

fn start(app: &tauri::AppHandle) -> Result<Bridge, String> {
    let home = app.path().app_local_data_dir().map_err(|e| e.to_string())?;
    std::fs::create_dir_all(&home).map_err(|e| e.to_string())?;
    let executable = std::env::current_exe().map_err(|e| e.to_string())?;
    let beside = executable.parent().ok_or("Missing executable folder")?.join("addonwell-engine.exe");
    // Development uses the same frozen engine; release never discovers Python or another executable on PATH.
    let bundled = if beside.is_file() { beside } else if cfg!(debug_assertions) {
        PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("binaries/addonwell-engine-x86_64-pc-windows-msvc.exe")
    } else { return Err("Kitguide's bundled engine is missing. Reinstall Kitguide.".into()); };
    let mut command = Command::new(bundled);
    if let Some(old) = old_home(&home) { command.arg("--migrate-from").arg(old); }
    command.arg("--home").arg(home).stdin(Stdio::piped()).stdout(Stdio::piped()).stderr(Stdio::null());
    #[cfg(windows)] { use std::os::windows::process::CommandExt; command.creation_flags(0x08000000); }
    let mut child = command.spawn().map_err(|e| format!("Could not start the bundled engine: {e}"))?;
    let input = child.stdin.take().ok_or("Missing engine input")?;
    let output = BufReader::new(child.stdout.take().ok_or("Missing engine output")?);
    Ok(Bridge { child, input, output, sequence: 0, update_active: false, stopped: false })
}

#[derive(Serialize)]
#[serde(rename_all = "snake_case")]
enum EngineErrorCode { EngineStopped, HomeMigrationStopped }

#[derive(Serialize)]
#[serde(untagged)]
enum ExchangeError {
    Message(String),
    Coded { code: EngineErrorCode, message: &'static str },
    Migration { code: EngineErrorCode, message: String, migration: Value },
}

impl ExchangeError {
    fn engine_stopped(message: &'static str) -> Self {
        Self::Coded { code: EngineErrorCode::EngineStopped, message }
    }

    fn into_message(self) -> String {
        match self {
            Self::Message(message) => message,
            Self::Coded { message, .. } => message.to_owned(),
            Self::Migration { message, .. } => message,
        }
    }
}

impl From<String> for ExchangeError {
    fn from(message: String) -> Self { Self::Message(message) }
}

impl From<&str> for ExchangeError {
    fn from(message: &str) -> Self { message.to_owned().into() }
}

/// The stopped engine's reply (refuse_to_start) carries the move's typed outcome; any other error reply is None.
fn stopped_move(response: &Value) -> Option<ExchangeError> {
    let migration = response.get("migration").filter(|value| value.is_object())?;
    Some(ExchangeError::Migration { code: EngineErrorCode::HomeMigrationStopped,
        message: response["error"].as_str().unwrap_or("Action failed").to_owned(), migration: migration.clone() })
}

fn exchange(app: &tauri::AppHandle, action: &str, payload: Value) -> Result<Value, String> {
    exchange_with_code(app, action, payload).map_err(ExchangeError::into_message)
}

fn exchange_with_code(app: &tauri::AppHandle, action: &str, payload: Value) -> Result<Value, ExchangeError> {
    let state = app.state::<Engine>();
    // Serialize each request and its entire reply, including legacy progress events.
    // Background jobs release this lock as soon as the engine acknowledges the request.
    let mut slot = state.bridge.lock().map_err(|_| "Restart Kitguide to reconnect to its engine.")?;
    if state.closing.load(Ordering::SeqCst) { return Err("Kitguide is closing.".into()); }
    if slot.is_none() { *slot = Some(start(app)?); }
    let bridge = slot.as_mut().ok_or("Engine unavailable")?;
    if bridge.child.try_wait().map_err(|e| e.to_string())?.is_some() {
        bridge.update_active = false;
        return Err(ExchangeError::engine_stopped("The engine stopped. Restart Kitguide; interrupted changes remain recoverable."));
    }
    bridge.sequence += 1;
    let id = bridge.sequence;
    let starts_update = matches!(action, "retry_update" | "resume_update")
        || (action == "start_job" && payload["action"] == "update");
    let text = serde_json::to_string(&json!({"id": id, "action": action, "payload": payload})).map_err(|e| e.to_string())?;
    if text.len() > 390_000 { return Err("This request is too large.".into()); }
    let previous_update = bridge.update_active;
    bridge.update_active |= starts_update;
    writeln!(bridge.input, "{text}").and_then(|_| bridge.input.flush()).map_err(|e| e.to_string())?;
    loop {
        let mut line = String::new();
        let n = bridge.output.read_line(&mut line).map_err(|e| e.to_string())?;
        if n == 0 {
            return Err(ExchangeError::engine_stopped("The engine stopped unexpectedly. Reopen Kitguide to inspect recovery."));
        }
        if n > 8 * 1024 * 1024 { return Err("The engine response exceeded its size limit.".into()); }
        let response: Value = serde_json::from_str(&line).map_err(|_| "The engine returned an unreadable response.")?;
        let progress = response["event"] == "progress";
        let legacy_progress = progress && response.get("id").is_none();
        if !legacy_progress && response["id"].as_u64() != Some(id) {
            return Err("The engine response did not match this action.".into());
        }
        if progress {
            let _ = app.emit("operation-progress", &response["data"]);
            continue;
        }
        if response["ok"] == true {
            let data = response["data"].clone();
            if matches!(action, "start_job" | "job_status" | "retry_update" | "resume_update" | "cancel_update") {
                bridge.update_active = data["action"] == "update" && data["state"] == "running";
            }
            return Ok(data);
        }
        bridge.update_active = previous_update;
        // Kept: it answers every later request the same way, so nothing restarts it or reruns the move without a click.
        if let Some(error) = stopped_move(&response) {
            bridge.stopped = true;
            return Err(error);
        }
        return Err(response["error"].as_str().unwrap_or("Action failed").into());
    }
}

#[tauri::command]
async fn request(app: tauri::AppHandle, action: Action, payload: Value) -> Result<Value, ExchangeError> {
    tauri::async_runtime::spawn_blocking(move || if matches!(action, Action::GuildPairingBeginUrl) { open_begin_url(&app, payload) }
        else if matches!(action, Action::CoachChatSend) { Ok(coach_commands::chat(&app, &payload)) } else { // in-app Coach chat: always an Ok reply, never the engine
        coach_commands::handle(&app, action.name()).map(|reply| reply.map_err(ExchangeError::from)) // never reaches the engine
        .unwrap_or_else(|| exchange_with_code(&app, action.name(), payload)) })
        .await.map_err(|e| ExchangeError::from(e.to_string()))?
}

/// Slice 9b (Option B): the begin URL carries the invite code, so the shell opens it and the renderer gets only a typed state. Valid: https on exactly an
/// allowlisted origin (raw text, so an explicit :443 fails before parsing drops it), no user, password, port or fragment, a host, the kind's exact path and query keys.
fn begin_url_ok(value: &str, kind: &str, origins: &[&str]) -> bool {
    let (path, keys): (&str, &[&str]) = match kind { "enroll" => ("/v1/enroll/begin", &["guild_id", "invite_code"]), "login" => ("/v1/login/begin", &["guild_id"]), _ => return false };
    let bare = |origin: &str| url::Url::parse(origin).ok().and_then(|url| url.host_str().map(|host| format!("https://{host}"))).as_deref() == Some(origin);
    if !origins.iter().any(|&origin| bare(origin) && value.strip_prefix(origin).is_some_and(|rest| rest.starts_with('/'))) { return false; }
    url::Url::parse(value).is_ok_and(|url| {
        let mut found: Vec<String> = url.query_pairs().map(|(key, _)| key.into_owned()).collect(); found.sort();
        url.scheme() == "https" && url.username().is_empty() && url.password().is_none() && url.port().is_none() && url.fragment().is_none()
            && url.host_str().is_some_and(|host| !host.is_empty()) && url.path() == path && found == keys
    })
}
fn pairing_answer(state: &str, reason: Option<&str>) -> Value { json!({"state": state, "reason": reason, "next": null, "member_status": null, "retry_after_s": null}) }
/// Ok(url): a valid begin URL to open. Err(reply): what the renderer gets instead; it never holds a url.
fn begin_reply(mut reply: Value, kind: &str, origins: &[&str]) -> Result<String, Value> {
    let url = reply.as_object_mut().and_then(|fields| fields.remove("url"));
    if reply["state"] != "ready" { return Err(reply); }
    url.as_ref().and_then(Value::as_str).filter(|url| begin_url_ok(url, kind, origins)).map(str::to_owned).ok_or_else(|| pairing_answer("refused", Some("url_invalid")))
}
/// The hub origins the shell opens begin URLs on: empty like tools/guildhub/gate.py HUB_ORIGINS, failing closed until #16 pins both.
const HUB_ORIGINS: &[&str] = &[];
fn open_begin_url(app: &tauri::AppHandle, payload: Value) -> Result<Value, ExchangeError> { begin_and_open(payload, HUB_ORIGINS, |action, payload| exchange_with_code(app, action, payload), |url| app.opener().open_url(url, None::<&str>).is_ok()) }
fn begin_and_open(payload: Value, origins: &[&str], exchange: impl FnOnce(&str, Value) -> Result<Value, ExchangeError>, open: impl FnOnce(String) -> bool) -> Result<Value, ExchangeError> {
    let kind = payload["kind"].as_str().unwrap_or_default().to_owned();
    Ok(begin_reply(exchange("guild_pairing_begin_url", payload)?, &kind, origins).map_or_else(|reply| reply, |url| if open(url) { pairing_answer("opened", None) } else { pairing_answer("error", Some("browser_failed")) }))
}

#[tauri::command]
async fn choose_game(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let folder = app.dialog().file().set_title("Choose World of Warcraft or _forever_").blocking_pick_folder();
        match folder { Some(path) => exchange(&app, "choose_game", json!({"path": path.to_string()})), None => Ok(Value::Null) }
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn import_zip(app: tauri::AppHandle, source: String, package_id: Option<String>) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let file = app.dialog().file().add_filter("Addon ZIP", &["zip"]).set_title("Choose the publisher's downloaded ZIP").blocking_pick_file();
        match file { Some(path) => exchange(&app, "import_zip", json!({"path": path.to_string(), "url": source, "package_id": package_id})), None => Ok(Value::Null) }
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn resume_update(app: tauri::AppHandle, job_id: String, package_id: String) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let file = app.dialog().file().add_filter("Addon ZIP", &["zip"])
            .set_title("Choose the ZIP for this update").blocking_pick_file();
        match file {
            Some(path) => exchange(&app, "resume_update", json!({
                "job_id": job_id, "package_id": package_id, "path": path.to_string()
            })),
            None => Ok(Value::Null),
        }
    }).await.map_err(|e| e.to_string())?
}

fn public_link(value: &str) -> bool {
    url::Url::parse(value).map(|url| {
        let secure = url.scheme() == "https" && url.username().is_empty()
            && url.password().is_none() && url.port().is_none();
        let publisher = matches!(url.host_str(), Some("github.com" | "curseforge.com" | "www.curseforge.com" | "developers.openai.com"));
        let notes = url.host_str() == Some("ellesmereui.com") && url.path() == "/patch-notes" && url.query().is_none();
        secure && (publisher || notes)
    }).unwrap_or(false)
}

#[tauri::command]
fn open_publisher(app: tauri::AppHandle, url: String) -> Result<(), String> {
    if !public_link(&url) { return Err("Only public publisher and Codex help pages can be opened.".into()); }
    app.opener().open_url(url, None::<&str>).map_err(|e| e.to_string())
}

#[tauri::command]
async fn save_collection(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let value = exchange(&app, "export_collection", json!({}))?;
        let file = app.dialog().file().set_file_name("My-addons.addonwell.json").add_filter("Collection", &["json"]).blocking_save_file();
        if let Some(file) = file {
            let path = file.into_path().map_err(|e| e.to_string())?;
            // Write the engine's exact text, so collection_digest in a plan export is the sha256 of these bytes.
            let text = value["text"].as_str().ok_or("The collection export was incomplete. Nothing was saved.")?;
            std::fs::write(path, text.as_bytes()).map_err(|e| e.to_string())?;
        }
        Ok(value)
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn read_collection(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let file = app.dialog().file().add_filter("Collection or link list", &["json", "txt"]).blocking_pick_file();
        match file { Some(file) => {
            let path = file.into_path().map_err(|e| e.to_string())?;
            if std::fs::metadata(&path).map_err(|e| e.to_string())?.len() > 262144 { return Err("Choose a collection smaller than 256 KB.".into()); }
            Ok(Value::String(std::fs::read_to_string(path).map_err(|e| e.to_string())?))
        }, None => Ok(Value::Null) }
    }).await.map_err(|e| e.to_string())?
}

/// True when the path is inside a folder named Waypoint directly under a folder named Downloads.
fn in_waypoint_inbox(path: &std::path::Path) -> bool {
    path.ancestors().any(|dir| {
        dir.file_name().is_some_and(|name| name.to_string_lossy().eq_ignore_ascii_case("waypoint"))
            && dir.parent().and_then(|parent| parent.file_name()).is_some_and(|name| name.to_string_lossy().eq_ignore_ascii_case("downloads"))
    })
}

/// The chosen file, then name-2.json, name-3.json, ... beside it.
fn export_targets(path: &std::path::Path, count: usize) -> Vec<PathBuf> {
    let stem = path.file_stem().and_then(|item| item.to_str()).unwrap_or("feature-owner-map").to_string();
    (0..count).map(|index| if index == 0 { path.to_path_buf() } else { path.with_file_name(format!("{stem}-{}.json", index + 1)) }).collect()
}

/// Numbered files that already exist. The chosen file itself was confirmed in the save dialog.
fn existing_siblings(targets: &[PathBuf]) -> Vec<PathBuf> {
    targets.iter().skip(1).filter(|target| target.exists()).cloned().collect()
}

#[tauri::command]
async fn save_feature_plan(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let value = exchange(&app, "feature_export", json!({}))?;
        let document = value.get("document").cloned().filter(|item| item.is_object())
            .ok_or("The feature plan could not be exported.")?;
        let file = app.dialog().file().set_title("Save the feature plan")
            .set_file_name("feature-owner-map.json").add_filter("Feature plan", &["json"]).blocking_save_file();
        let Some(file) = file else { return Ok(json!({"saved": false, "files": 0})); };
        let path = file.into_path().map_err(|e| e.to_string())?;
        // Downloads\Waypoint is Waypoint's inbox for files coming to Kitguide. Never write there.
        let real_parent = path.parent().and_then(|parent| std::fs::canonicalize(parent).ok());
        if in_waypoint_inbox(&path) || real_parent.is_some_and(|parent| in_waypoint_inbox(&parent)) {
            return Err("Save the feature plan outside Downloads\\Waypoint. That folder is the inbox for Waypoint files.".into());
        }
        let documents = value.get("documents").and_then(|item| item.as_array()).cloned().unwrap_or_else(|| vec![document]);
        if documents.is_empty() { return Err("The feature plan could not be exported.".into()); }
        let targets = export_targets(&path, documents.len());
        let existing = existing_siblings(&targets);
        if !existing.is_empty() {
            let names = existing.iter().filter_map(|item| item.file_name().and_then(|name| name.to_str())).collect::<Vec<_>>().join(", ");
            let replace = app.dialog()
                .message(format!("This export has {} files. These files already exist beside the one you chose and would be replaced: {names}", targets.len()))
                .title("Replace existing export files?").kind(MessageDialogKind::Warning).buttons(MessageDialogButtons::OkCancel).blocking_show();
            if !replace { return Ok(json!({"saved": false, "files": 0})); }
        }
        let write_one = |target: &std::path::Path, body: &Value| {
            let mut bytes = serde_json::to_vec_pretty(body).map_err(|e| e.to_string())?;
            bytes.push(b'\n');
            std::fs::write(target, bytes).map_err(|e| e.to_string())
        };
        for (target, body) in targets.iter().zip(documents.iter()) { write_one(target, body)?; }
        Ok(json!({"saved": true, "files": documents.len()}))
    }).await.map_err(|e| e.to_string())?
}

#[tauri::command]
async fn read_waypoint_file(app: tauri::AppHandle) -> Result<Value, String> {
    tauri::async_runtime::spawn_blocking(move || {
        let file = app.dialog().file().set_title("Choose a Waypoint proposals file").add_filter("Waypoint file", &["json"]).blocking_pick_file();
        match file { Some(file) => {
            let path = file.into_path().map_err(|e| e.to_string())?;
            if std::fs::metadata(&path).map_err(|e| e.to_string())?.len() > 262144 {
                return Err("Choose a Waypoint file smaller than 256 KB.".into());
            }
            let text = std::fs::read_to_string(&path).map_err(|_| "This file could not be read as text.".to_string())?;
            Ok(Value::String(text))
        }, None => Ok(Value::Null) }
    }).await.map_err(|e| e.to_string())?
}

/// Step #3: the update the last check found (kept for install_update) and whether an install is running.
struct UpdateState { pending: tauri::async_runtime::Mutex<Option<tauri_plugin_updater::Update>>, installing: AtomicBool }
impl UpdateState { fn new() -> Self { Self { pending: tauri::async_runtime::Mutex::new(None), installing: AtomicBool::new(false) } } }

/// Holds the one install slot; dropping it (on success, error or panic) frees the slot.
struct InstallGuard<'a>(&'a AtomicBool);
impl Drop for InstallGuard<'_> { fn drop(&mut self) { self.0.store(false, Ordering::SeqCst); } }
fn claim_install(flag: &AtomicBool) -> Option<InstallGuard<'_>> {
    flag.compare_exchange(false, true, Ordering::SeqCst, Ordering::SeqCst).ok().map(|_| InstallGuard(flag))
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
struct UpdateInfo { version: String, notes: Option<String>, pub_date: Option<String> }

/// What the notice gets: a new value from trimmed fields. A blank or oversized version is no update; blank notes are null (see reply_of for dates).
fn build_update_info(version: &str, notes: Option<&str>, pub_date: Option<&str>) -> Option<UpdateInfo> {
    let version = version.trim();
    if version.is_empty() || version.len() > 64 { return None; }
    let text = |value: Option<&str>| value.map(str::trim).filter(|value| !value.is_empty()).map(str::to_owned);
    Some(UpdateInfo { version: version.to_owned(), notes: text(notes), pub_date: text(pub_date) })
}

/// pub_date as RFC 3339 in UTC, the form the manifest writes and the notice accepts (time's Display form is not RFC 3339).
fn utc_stamp(year: i32, month: u8, day: u8, hour: u8, minute: u8, second: u8) -> Option<String> {
    (1000..=9999).contains(&year).then(|| format!("{year:04}-{month:02}-{day:02}T{hour:02}:{minute:02}:{second:02}Z"))
}

/// The plugin parses the manifest before we see it, so a blank or non-semver version, a blank or non-RFC 3339 pub_date or a
/// missing field is refused there: that is no update (null). A network or server error stays an error. Both leave the notice idle.
fn reply_of<T>(found: tauri_plugin_updater::Result<Option<T>>) -> Result<Option<T>, String> {
    use tauri_plugin_updater::Error::{Semver, Serialization};
    match found { Err(Serialization(_) | Semver(_)) => Ok(None), other => other.map_err(|e| format!("Update check failed: {e}")) }
}

/// The notice's one startup check. It only asks: the plugin's default rule offers a release only when it is newer.
#[tauri::command]
async fn check_for_update(app: tauri::AppHandle) -> Result<Option<UpdateInfo>, String> {
    let found = reply_of(app.updater().map_err(|e| format!("Update check failed: {e}"))?.check().await)?;
    let info = found.as_ref().and_then(|update| {
        let date = match update.date { None => None, Some(date) => Some(date.checked_to_utc() // a date it can't write is no update
            .and_then(|u| utc_stamp(u.year(), u.month().into(), u.day(), u.hour(), u.minute(), u.second()))?) };
        build_update_info(&update.version, update.body.as_deref(), date.as_deref())
    });
    let state = app.state::<UpdateState>();
    *state.pending.lock().await = if info.is_some() { found } else { None };
    Ok(info)
}

const BUSY_REFUSAL: &str = "An addon update is still running. Wait for it to finish, then try Install update again.";

/// The close guard's rule: an addon update runs only while the engine bridge exists, its child has not exited and
/// update_active is set. Takes (exited, update_active); no bridge, or an exited child, is not running.
fn addon_update_running(bridge: Option<(bool, bool)>) -> bool { matches!(bridge, Some((false, true))) }

/// Calls install only while holding the lock, after busy said no, so nothing that needs the lock (an engine request that
/// could start an addon update) runs between the check and install. A poisoned lock refuses: fail closed.
fn install_unless_busy<T, R>(lock: &Mutex<T>, busy: impl FnOnce(&mut T) -> bool, install: impl FnOnce() -> Result<R, String>) -> Result<R, String> {
    let mut slot = lock.lock().map_err(|_| BUSY_REFUSAL.to_owned())?;
    if busy(&mut slot) { return Err(BUSY_REFUSAL.to_owned()); }
    install()
}

/// Only from the notice's Install update click, one at a time. On Windows the installer closes Kitguide itself, skipping the
/// close guard, so install never runs while an addon update does. A refusal drops the pending update and frees the slot.
#[tauri::command]
async fn install_update(app: tauri::AppHandle) -> Result<(), String> {
    let state = app.state::<UpdateState>();
    let _slot = claim_install(&state.installing).ok_or("An update install is already in progress.")?;
    let cached = state.pending.lock().await.take();
    let update = match cached { Some(update) => update, None => reply_of(app.updater().map_err(|e| format!("Update check failed: {e}"))?
        .check().await)?.ok_or("No update is currently available.")? };
    let bytes = update.download(|_, _| {}, || {}).await.map_err(|e| format!("Update install failed: {e}"))?;
    let handle = app.clone(); // blocking: the bridge lock can wait on a long engine request, so off the async workers
    tauri::async_runtime::spawn_blocking(move || { let engine = handle.state::<Engine>();
        install_unless_busy(&engine.bridge, |slot| addon_update_running(slot.as_mut().map(|bridge|
            (matches!(bridge.child.try_wait(), Ok(Some(_))), bridge.update_active))), // a try_wait error is no exit: fail closed
            || update.install(bytes).map_err(|e| format!("Update install failed: {e}")))
    }).await.map_err(|e| format!("Update install failed: {e}"))??;
    app.restart()
}

/// Try again drops an engine only when it refused to start; no engine, or a running one, is left alone.
fn retry_drops(stopped: Option<bool>) -> bool { stopped == Some(true) }

/// Only from the banner's Try again click. Ends the engine this shell spawned and marked stopped, by its Child handle
/// (never by name or process id), so the next request starts a fresh engine that runs the move again.
#[tauri::command]
async fn retry_home_move(app: tauri::AppHandle) -> Result<(), String> {
    tauri::async_runtime::spawn_blocking(move || -> Result<(), String> {
        let state = app.state::<Engine>();
        let mut slot = state.bridge.lock().map_err(|_| "Restart Kitguide to reconnect to its engine.".to_string())?;
        if !retry_drops(slot.as_ref().map(|bridge| bridge.stopped)) { return Ok(()); }
        if let Some(bridge) = slot.as_mut() { let _ = bridge.child.kill(); let _ = bridge.child.wait(); }
        *slot = None;
        Ok(())
    }).await.map_err(|e| e.to_string())?
}

fn main() {
    tauri::Builder::default()
        .plugin(tauri_plugin_single_instance::init(|app, _, _| { if let Some(window) = app.get_webview_window("main") { let _ = window.unminimize(); let _ = window.set_focus(); } }))
        .plugin(tauri_plugin_dialog::init()).plugin(tauri_plugin_opener::init())
        // Default builder: installs a release only when its version is newer, so replays and downgrades are refused.
        .plugin(tauri_plugin_updater::Builder::new().build())
        .manage(Engine::new())
        .manage(UpdateState::new())
        .invoke_handler(tauri::generate_handler![request, choose_game, import_zip, resume_update, open_publisher, save_collection, read_collection, save_feature_plan, read_waypoint_file, check_for_update, install_update, retry_home_move])
        .on_window_event(|window, event| {
            if let tauri::WindowEvent::CloseRequested { api, .. } = event {
                let state = window.state::<Engine>();
                if let Ok(slot) = state.bridge.try_lock() {
                    if !slot.as_ref().is_some_and(|bridge| bridge.update_active) {
                        // Reject any queued exchange before it can send a new request.
                        state.closing.store(true, Ordering::SeqCst);
                        return;
                    }
                    let app = window.app_handle().clone();
                    // Refresh the guard even when the page is reloading or polling stopped.
                    tauri::async_runtime::spawn_blocking(move || {
                        let _ = exchange(&app, "job_status", json!({}));
                    });
                }
                api.prevent_close();
                let _ = window.emit("close-deferred", "An action is still running. Wait for its result before closing Kitguide.");
            }
        })
        .run(tauri::generate_context!()).expect("Could not start Kitguide");
}

#[cfg(test)]
mod tests {
    use super::*;
    fn parts(items: &[&str]) -> PathBuf { items.iter().collect() }
    #[test] fn the_old_data_folder_is_asked_for_only_when_this_folder_has_another_name() {
        assert_eq!(old_home(&parts(&["data", "new-id"])), Some(parts(&["data", OLD_APP_ID])));
        assert_eq!(old_home(&parts(&["data", OLD_APP_ID])), None);
    }
    #[test] fn engine_exit_errors_have_a_stable_code_and_keep_their_messages() {
        for message in [
            "The engine stopped. Restart Kitguide; interrupted changes remain recoverable.",
            "The engine stopped unexpectedly. Reopen Kitguide to inspect recovery.",
        ] {
            let error = ExchangeError::engine_stopped(message);
            assert_eq!(serde_json::to_value(error).unwrap(), json!({"code": "engine_stopped", "message": message}));
        }
        assert_eq!(serde_json::to_value(ExchangeError::Message("Temporary error".into())).unwrap(), json!("Temporary error"));
    }
    #[test] fn rust_r1_r2_a_stopped_move_keeps_its_typed_outcome_and_other_error_replies_do_not() {
        let migration = json!({"status": "conflict", "files": 0});
        let reply = json!({"id": 1, "ok": false, "error": "Stopped.", "migration": migration});
        assert_eq!(serde_json::to_value(stopped_move(&reply).unwrap()).unwrap(), json!({"code": "home_migration_stopped", "message": "Stopped.", "migration": migration}));
        assert_eq!(stopped_move(&reply).unwrap().into_message(), "Stopped.");
        assert_eq!(serde_json::to_value(stopped_move(&json!({"ok": false, "migration": migration})).unwrap()).unwrap()["message"], "Action failed");
        for other in [json!({"ok": false, "error": "x"}), json!({"ok": false, "error": "x", "migration": null}), json!({"ok": false, "error": "x", "migration": "conflict"}), json!({"ok": false, "error": "x", "migration": [1]})] {
            assert!(stopped_move(&other).is_none());
        }
    }
    #[test] fn rust_r3_r4_try_again_drops_only_an_engine_marked_stopped() {
        assert!(retry_drops(Some(true)));
        assert!(!retry_drops(Some(false)) && !retry_drops(None));
    }
    #[test] fn update_info_is_rebuilt_from_trimmed_fields_and_a_blank_version_is_no_update() {
        assert_eq!(build_update_info(" 0.7.0 ", Some("  Faster.  "), Some(" ")), Some(UpdateInfo { version: "0.7.0".into(), notes: Some("Faster.".into()), pub_date: None }));
        let huge = "9".repeat(65);
        for version in ["", "   ", "\t\n", huge.as_str()] { assert_eq!(build_update_info(version, Some("x"), None), None); }
        assert_eq!(serde_json::to_value(build_update_info("1.0.0", None, Some("2026-12-27"))).unwrap(), json!({"version": "1.0.0", "notes": null, "pub_date": "2026-12-27"}));
    }
    #[test] fn the_plugins_parse_decides_first_a_manifest_it_refuses_is_no_update_and_blank_notes_or_no_date_is_null() {
        let reply = |change: Value| { let mut m = json!({"version": "0.7.0", "platforms": {"windows-x86_64": {"url": "https://example.invalid/k.zip", "signature": "s"}}});
            m.as_object_mut().unwrap().extend(change.as_object().unwrap().clone());
            reply_of(serde_json::from_value::<tauri_plugin_updater::RemoteRelease>(m).map(Some).map_err(Into::into))
                .map(|r| r.and_then(|r| build_update_info(&r.version.to_string(), r.notes.as_deref(), r.pub_date.map(|_| "dated"))))
        };
        let info = |notes: Option<&str>, pub_date: Option<&str>| -> Result<Option<UpdateInfo>, String> { Ok(Some(UpdateInfo { version: "0.7.0".into(), notes: notes.map(Into::into), pub_date: pub_date.map(Into::into) })) };
        for (change, expected) in [(json!({}), info(None, None)), (json!({"notes": " \n ", "pub_date": null}), info(None, None)), (json!({"notes": " Faster.\r\n "}), info(Some("Faster."), None)),
            (json!({"pub_date": "2026-12-27T10:00:00Z"}), info(None, Some("dated"))), (json!({"version": format!("1.0.0-{}", "a".repeat(59))}), Ok(None))] { assert_eq!(reply(change), expected); }
        for change in [json!({"version": ""}), json!({"version": "  "}), json!({"version": "v"}), json!({"version": "1.2"}), json!({"version": null}), json!({"version": 7}),
            json!({"pub_date": ""}), json!({"pub_date": "  "}), json!({"pub_date": "2026-12-27"}), json!({"pub_date": "2026-13-01T00:00:00Z"}), json!({"platforms": null})] { assert_eq!(reply(change), Ok(None)); }
        assert_eq!(reply_of::<()>(Err(tauri_plugin_updater::Error::ReleaseNotFound)), Err("Update check failed: Could not fetch a valid release JSON from the remote".into()));
    }
    #[test] fn pub_date_is_written_as_rfc3339_utc_and_an_unwritable_year_is_none() {
        assert_eq!(utc_stamp(2026, 2, 3, 4, 5, 6).as_deref(), Some("2026-02-03T04:05:06Z"));
        for year in [-1, 0, 999, 10000] { assert_eq!(utc_stamp(year, 1, 1, 0, 0, 0), None); }
    }
    #[test] fn one_install_at_a_time_and_the_slot_frees_on_drop_even_after_a_panic() {
        let flag = AtomicBool::new(false);
        let held = claim_install(&flag).expect("a free slot");
        assert!(claim_install(&flag).is_none() && flag.load(Ordering::SeqCst));
        drop(held); assert!(!flag.load(Ordering::SeqCst));
        assert!(claim_install(&flag).is_some()); assert!(!flag.load(Ordering::SeqCst)); // a retry gets the slot again, then frees it
        assert!(std::panic::catch_unwind(|| { let _held = claim_install(&flag); if flag.load(Ordering::SeqCst) { panic!("install failed") } }).is_err());
        assert!(!flag.load(Ordering::SeqCst));
    }
    #[test] fn install_runs_only_while_no_addon_update_runs_and_only_under_the_held_lock() {
        // (exited, update_active): no bridge, idle, running, exited while flagged, exited and idle
        for (bridge, running) in [(None, false), (Some((false, false)), false), (Some((false, true)), true), (Some((true, true)), false), (Some((true, false)), false)] {
            assert_eq!(addon_update_running(bridge), running, "{bridge:?}");
            let (lock, mut installs) = (Mutex::new(bridge), 0);
            let reply = install_unless_busy(&lock, |slot| addon_update_running(*slot), || { installs += 1; assert!(lock.try_lock().is_err(), "held"); Ok(7) });
            assert_eq!((reply, installs), (if running { Err(BUSY_REFUSAL.to_owned()) } else { Ok(7) }, usize::from(!running)), "{bridge:?}");
            assert!(lock.try_lock().is_ok(), "released after");
        }
        let lock = Mutex::new(None::<(bool, bool)>);
        assert_eq!(install_unless_busy(&lock, |_| false, || Err::<(), _>("Update install failed: x".to_owned())), Err("Update install failed: x".to_owned()));
        assert!(std::panic::catch_unwind(|| { let _held = lock.lock(); panic!("poison") }).is_err() && lock.is_poisoned());
        assert_eq!(install_unless_busy(&lock, |_| false, || -> Result<(), String> { panic!("no install on a poisoned lock") }), Err(BUSY_REFUSAL.to_owned()));
        assert_eq!(BUSY_REFUSAL, "An addon update is still running. Wait for it to finish, then try Install update again.");
    }
    #[test] fn feature_plan_exports_never_go_into_the_waypoint_inbox() {
        assert!(in_waypoint_inbox(&parts(&["Users", "x", "Downloads", "Waypoint", "feature-owner-map.json"])));
        assert!(in_waypoint_inbox(&parts(&["Users", "x", "downloads", "WAYPOINT", "sub", "feature-owner-map.json"])));
        assert!(!in_waypoint_inbox(&parts(&["Users", "x", "Downloads", "feature-owner-map.json"])));
        assert!(!in_waypoint_inbox(&parts(&["Users", "x", "Waypoint", "feature-owner-map.json"])));
        assert!(!in_waypoint_inbox(&parts(&["Users", "x", "Downloads", "Waypoint-old", "feature-owner-map.json"])));
    }
    #[test] fn numbered_export_files_and_the_ones_that_would_be_replaced() {
        let dir = std::env::temp_dir().join(format!("kitguide-export-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let chosen = dir.join("plan.json");
        let targets = export_targets(&chosen, 3);
        assert_eq!(targets, vec![chosen.clone(), dir.join("plan-2.json"), dir.join("plan-3.json")]);
        assert_eq!(export_targets(&chosen, 1), vec![chosen.clone()]);
        assert!(existing_siblings(&targets).is_empty());
        std::fs::write(&chosen, b"{}").unwrap();
        std::fs::write(dir.join("plan-3.json"), b"{}").unwrap();
        // The chosen file was already confirmed by the save dialog. Only its numbered siblings need asking.
        assert_eq!(existing_siblings(&targets), vec![dir.join("plan-3.json")]);
        std::fs::remove_dir_all(&dir).unwrap();
    }
    #[test] fn only_supported_public_links() {
        assert!(public_link("https://github.com/owner/addon/releases"));
        assert!(public_link("https://www.curseforge.com/wow/addons/example"));
        assert!(public_link("https://ellesmereui.com/patch-notes"));
        assert!(!public_link("https://ellesmereui.com/patch-notes?private=data"));
        assert!(!public_link("https://ellesmereui.com/other"));
        for url in ["file:///C:/Windows", "https://github.com.evil.invalid/", "https://user:secret@github.com", "http://github.com", "https://127.0.0.1"] { assert!(!public_link(url)); }
    }
    const GUILD: &str = "guild_id=0123456789abcdef0123456789abcdef";
    const HUB: &[&str] = &["https://hub.example.org"];
    #[test] fn begin_urls_open_only_over_https_at_the_kinds_exact_path_with_its_query_keys() {
        assert!(begin_url_ok(&format!("https://hub.example.org/v1/enroll/begin?{GUILD}&invite_code=SYNTH%20CODE"), "enroll", HUB));
        assert!(begin_url_ok(&format!("https://hub.example.org/v1/enroll/begin?invite_code=x&{GUILD}"), "enroll", HUB));
        assert!(begin_url_ok(&format!("https://hub.example.org/v1/login/begin?{GUILD}"), "login", HUB));
        for (url, kind) in [("http://H/v1/enroll/begin?Q&invite_code=x", "enroll"), ("https://H/v1/enroll/begin?Q", "enroll"), ("https://H/v1/login/begin?Q&invite_code=x", "login"),
            ("https://H/v1/login/begin?Q", "enroll"), ("https://H/v1/enroll/begin?Q&invite_code=x", "login"), ("https://H/v1/login/begin?Q", "other"), ("https://H/v1/login/begin/?Q", "login"),
            ("https://H/v1/pair?Q", "login"), ("https://H/v1/login/begin?Q&Q", "login"), ("https://H/v1/login/begin?Q&next=x", "login"), ("https://H/v1/login/begin", "login"),
            ("https://member\u{40}H/v1/login/begin?Q", "login"), ("https://member:secret\u{40}H/v1/login/begin?Q", "login"), ("https://H:8443/v1/login/begin?Q", "login"),
            ("https://H/v1/login/begin?Q#x", "login"), ("https:///v1/login/begin?Q", "login"), ("file:///v1/login/begin?Q", "login"), ("not a url", "login")] {
            assert!(!begin_url_ok(&url.replace('Q', GUILD).replace('H', "hub.example.org"), kind, HUB), "{url} {kind}");
        }
    }
    #[test] fn begin_urls_open_only_on_exactly_an_allowlisted_bare_origin() {
        let login = format!("/v1/login/begin?{GUILD}");
        assert!(HUB_ORIGINS.is_empty() && !begin_url_ok(&format!("https://hub.example.org{login}"), "login", HUB_ORIGINS)); // fails closed until #16
        for host in ["hub.example.org:443", "HUB.example.org", "other.example.org", "hub.example.org.evil.invalid", "evil.invalid", "hub.example.org.", "sub.hub.example.org"] { assert!(!begin_url_ok(&format!("https://{host}{login}"), "login", HUB), "{host}"); }
        for origin in ["https://hub.example.org:443", "https://hub.example.org/", "http://hub.example.org", "https://HUB.example.org", "hub.example.org", ""] { assert!(!begin_url_ok(&format!("{origin}{login}"), "login", &[origin]), "{origin}"); }
        assert!(begin_url_ok(&format!("https://hub.example.org{login}"), "login", &["https://other.example.org", "https://hub.example.org"]));
    }
    #[test] fn the_renderer_never_gets_a_begin_url() {
        let url = format!("https://hub.example.org/v1/login/begin?{GUILD}");
        assert_eq!(begin_reply(json!({"state": "ready", "reason": null, "url": url}), "login", HUB), Ok(url.clone()));
        let refused = pairing_answer("refused", Some("url_invalid"));
        assert_eq!(begin_reply(json!({"state": "ready", "url": url}), "enroll", HUB), Err(refused.clone()));
        assert_eq!(begin_reply(json!({"state": "ready", "url": 7}), "login", HUB), Err(refused.clone()));
        assert_eq!(begin_reply(json!({"state": "ready"}), "login", HUB), Err(refused));
        assert_eq!(begin_reply(json!({"state": "refused", "reason": "invite_invalid", "url": url}), "login", HUB), Err(json!({"state": "refused", "reason": "invite_invalid"})));
        assert_eq!(begin_reply(json!(null), "login", HUB), Err(json!(null)));
        assert_eq!(pairing_answer("opened", None), json!({"state": "opened", "reason": null, "next": null, "member_status": null, "retry_after_s": null}));
        assert_eq!(serde_json::from_value::<Action>(json!("guild_pairing_begin_url")).unwrap().name(), "guild_pairing_begin_url");
    }
    #[test] fn open_begin_url_asks_the_engine_opens_only_a_valid_url_and_returns_no_url() {
        let url = format!("https://hub.example.org/v1/enroll/begin?{GUILD}&invite_code=SYNTH");
        let payload = json!({"kind": "enroll", "guild_id": "0123456789abcdef0123456789abcdef", "invite_code": "SYNTH"});
        let run = |reply: Value, origins: &[&str], opens: bool| {
            let (mut asked, mut opened) = (None, None);
            let answer = begin_and_open(payload.clone(), origins, |action, sent| { asked = Some((action.to_owned(), sent)); Ok(reply) }, |url| { opened = Some(url); opens });
            (answer.ok(), asked, opened)
        };
        let (asked, wrong_port) = (Some(("guild_pairing_begin_url".to_owned(), payload.clone())), url.replace("example.org/", "example.org:443/"));
        assert_eq!(run(json!({"state": "ready", "url": url}), HUB, true), (Some(pairing_answer("opened", None)), asked.clone(), Some(url.clone())));
        assert_eq!(run(json!({"state": "ready", "url": url}), HUB, false), (Some(pairing_answer("error", Some("browser_failed"))), asked.clone(), Some(url.clone())));
        assert_eq!(run(json!({"state": "ready", "url": url}), HUB_ORIGINS, true), (Some(pairing_answer("refused", Some("url_invalid"))), asked.clone(), None));
        assert_eq!(run(json!({"state": "ready", "url": wrong_port}), HUB, true), (Some(pairing_answer("refused", Some("url_invalid"))), asked.clone(), None));
        assert_eq!(run(json!({"state": "refused", "reason": "hub_not_configured", "url": url}), HUB, true), (Some(json!({"state": "refused", "reason": "hub_not_configured"})), asked, None));
        assert_eq!(begin_and_open(payload, HUB, |_, _| Err("Engine busy".into()), |_| panic!("no browser")).map_err(ExchangeError::into_message), Err("Engine busy".to_owned()));
    }
    #[test] fn commands_cannot_invoke_arbitrary_files_or_processes() {
        for action in ["update", "start_job", "job_status", "job_notes", "change_history", "retry_update", "cancel_update", "feature_export", "feature_import", "waypoint_inbox", "waypoint_inbox_review", "guild_sharing_status", "guild_sharing_tick", "cooldowns_view", "skills_view", "raid_readiness_view", "coach_shared_log_append", "coach_shared_log_view", "coach_chat_send"] {
            assert_eq!(serde_json::from_value::<Action>(json!(action)).unwrap().name(), action);
        }
        for action in ["execute", "delete_file", "choose_game", "import_zip", "resume_update", "shell", "guild_sharing_upload", "guild_sharing_heartbeat", "coach_chat_models", "CoachChatSend"] {
            assert!(serde_json::from_value::<Action>(json!(action)).is_err());
        }
    }
}
