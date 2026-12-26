#![cfg_attr(not(windows), allow(dead_code))] // coach_commands::chat is the caller
//! The coach chat request and reply, as plain data on every platform: the request parsed and size-checked, and replies that
//! hold only ok, a code and a fixed text, or the answer. Nothing here opens a store or the network.
use serde_json::{json, Value};
pub(crate) const MAX_ASK: usize = 16384; // coach_chat::MAX_INPUT_BYTES; coach_chat is Windows-only, so coach_commands asserts the two equal there
// static, not const: coachSignin.test.ts reads every `const NAME: &str` text here as one of the sign-in view's fixed texts
static MALFORMED: &str = "Kitguide couldn't read this chat request, so nothing was sent. Copy the prompt instead.";
/// Each ChatError category with its fixed text, as ChatError::message (the Windows test pins every pair), so the mapping is
/// plain data tested on every platform. Index 5, invalid_response, also answers an unknown category.
static CHAT_TEXTS: [(&str, &str); 9] = [
    ("signed_out", "You aren't signed in with ChatGPT. Sign in, or copy the prompt instead."),
    ("auth", "ChatGPT didn't accept your sign-in. Sign in again, or copy the prompt instead."),
    ("quota", "You've reached your ChatGPT usage limit. Check Manage usage, or copy the prompt instead."),
    ("network", "Couldn't reach ChatGPT. Try again later, or copy the prompt instead."),
    ("timeout", "ChatGPT took too long to answer. Try again, or copy the prompt instead."),
    ("invalid_response", "ChatGPT's answer was incomplete or unreadable, so it isn't shown. Try again, or copy the prompt instead."),
    ("too_large", "This question or its answer is too long for in-app chat. Copy the prompt instead."),
    ("store", "Couldn't read your ChatGPT sign-in from Windows Credential Manager. Try again, or copy the prompt instead."),
    ("unsupported", "In-app chat isn't available with your ChatGPT plan right now. Copy the prompt instead."),
];
pub(crate) fn refused(category: &str) -> Value { let &(code, text) = CHAT_TEXTS.iter().find(|(c, _)| *c == category).unwrap_or(&CHAT_TEXTS[5]); failed(code, text) }
#[cfg(any(test, not(windows)))] pub(crate) fn windows_only() -> Value { failed("unsupported", "In-app Coach chat is available only on Windows.") }
fn failed(code: &'static str, error: &'static str) -> Value { json!({"ok": false, "code": code, "error": error}) }
pub(crate) fn answered(text: &str, model: &str) -> Value { json!({"ok": true, "text": text, "answer": text, "model": model}) } // the renderer reads text
/// coachPack's ChatRequest, borrowed unchanged. No Debug: it holds the member's input.
pub(crate) struct Ask<'a> { pub(crate) instructions: &'a str, pub(crate) input: &'a str, pub(crate) model: Option<&'a str> }
/// Both strings present and not blank, together at most MAX_ASK UTF-8 bytes; a model absent is None, present it must be text
/// that isn't blank (null, a number or "" is malformed, as for the two strings). Other keys are ignored.
pub(crate) fn ask_of(request: &Value) -> Result<Ask<'_>, Value> {
    let text = |key: &'static str| request.get(key).and_then(Value::as_str).filter(|s| !s.trim().is_empty());
    let model = match request.get("model") { None => None, Some(_) => Some(text("model").ok_or_else(|| failed("invalid_response", MALFORMED))?) };
    let (Some(instructions), Some(input)) = (text("instructions"), text("first_input")) else { return Err(failed("invalid_response", MALFORMED)) };
    if instructions.len() + input.len() > MAX_ASK { return Err(refused("too_large")); }
    Ok(Ask { instructions, input, model })
}
#[cfg(test)]
#[path = "test_coach_wire.rs"]
mod tests;
