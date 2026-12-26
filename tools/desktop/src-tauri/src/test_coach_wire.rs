//! The coach chat request and reply shapes: parsing, the size limit and the fixed texts. Every platform, no network and no
//! store. Asserts never print a reply, a token or an input.
use super::*;
fn take(request: &Value) -> Ask<'_> { match ask_of(request) { Ok(ask) => ask, Err(_) => panic!("refused") } }
fn refusal(request: &Value) -> Value { match ask_of(request) { Ok(_) => panic!("accepted"), Err(reply) => reply } }
fn keys(reply: &Value) -> Vec<&str> { let mut k: Vec<&str> = reply.as_object().map_or(vec![], |o| o.keys().map(String::as_str).collect()); k.sort_unstable(); k }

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
#[test] fn every_chat_error_category_is_its_code_with_its_fixed_text_on_every_platform() {
    let codes = ["signed_out", "auth", "quota", "network", "timeout", "invalid_response", "too_large", "store", "unsupported"];
    assert!(CHAT_TEXTS.map(|(c, _)| c) == codes && CHAT_TEXTS[5].0 == "invalid_response");
    let mut texts: Vec<&str> = CHAT_TEXTS.iter().map(|&(_, t)| t).collect(); texts.sort_unstable(); texts.dedup();
    assert!(texts.len() == 9 && texts.iter().all(|t| t.ends_with("instead.") && !t.contains("Kitguide") && t.len() < 120));
    for (code, text) in CHAT_TEXTS { assert!(refused(code) == json!({"ok": false, "code": code, "error": text}) && keys(&refused(code)) == ["code", "error", "ok"]); }
    for unknown in ["", "Quota", "rate_limit", "signed_out "] { assert!(refused(unknown) == refused("invalid_response")); }
    assert!(refused("too_large")["error"] == "This question or its answer is too long for in-app chat. Copy the prompt instead.");
    assert!(refused("signed_out")["error"] == "You aren't signed in with ChatGPT. Sign in, or copy the prompt instead.");
}
