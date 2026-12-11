"""The widget: key, models, chat, errors, storage, page checks."""

from __future__ import annotations

import json
import re

import pytest
from conftest import KEY, MODELS, NEWEST_HAIKU, error, event, model, stream
from playwright.sync_api import expect
from sitedata import VOLVO

# ── request shape ───────────────────────────────────────────────────────────


def test_request_shape(chat, api):
    chat.start().ask("Hello")
    headers = api.headers[0]
    assert headers["x-api-key"] == KEY
    assert headers["anthropic-version"] == "2026-10-21"
    assert headers["anthropic-dangerous-direct-browser-access"] == "true"
    assert headers["content-type"] == "application/json"
    assert "authorization" not in headers and "cookie" not in headers and "referer" not in headers

    body = api.requests[0]
    assert set(body) == {"model", "max_tokens", "stream", "system", "messages", "tools", "output_config",
                         "cache_control"}
    assert body["stream"] is True
    assert body["model"] == NEWEST_HAIKU
    assert body["max_tokens"] == 4096
    assert body["output_config"] == {"effort": "low"}
    assert body["messages"] == [{"role": "user", "content": [{"type": "text", "text": "Hello"}]}]
    assert body["cache_control"] == {"type": "ephemeral"}

    assert len(body["system"]) == 1
    system = body["system"][0]
    assert system["type"] == "text" and system["cache_control"] == {"type": "ephemeral"}
    assert re.search(r"<site_content>\n# insyn\.malmgren\.dev.*</site_content>", system["text"], re.DOTALL)
    assert re.search(r"Today's date is \d{4}-\d{2}-\d{2}\.$", system["text"])

    for tool in body["tools"]:
        assert set(tool) == {"name", "description", "input_schema"}
        assert tool["input_schema"]["additionalProperties"] is False


def test_models_request(chat, api):
    chat.start()
    assert api.model_calls == [{"limit": ["1000"], "lifecycle[]": ["active"]}]
    assert api.model_headers[0]["x-api-key"] == KEY
    assert api.model_headers[0]["anthropic-version"] == "2026-10-21"
    assert api.model_headers[0]["anthropic-dangerous-direct-browser-access"] == "true"


def test_configured_api_version(chat, api):
    chat.start(config={"apiVersion": "2099-01-01"}).ask("Hello")
    assert api.headers[0]["anthropic-version"] == "2099-01-01"
    assert api.model_headers[0]["anthropic-version"] == "2099-01-01"


def test_missing_context_file_is_not_fatal(chat, api, page):
    chat.start(config={"contextUrl": "/nope.md"}).ask("Hello")
    expect(chat.replies).to_have_text("ok")
    assert "<site_content>" not in api.requests[0]["system"][0]["text"]
    expect(chat.notes.first).to_contain_text("did not load")


# ── key and models ──────────────────────────────────────────────────────────


def test_dropdown_in_api_order_and_filtered(chat):
    chat.start()
    assert chat.model.locator("option").all_text_contents() == [
        "Opus New", "Haiku New", "Sonnet New", "Haiku Old", "Sonnet No Limit"]
    expect(chat.model).to_have_value(NEWEST_HAIKU)


def test_preferred_line_reads_the_line_field(chat):
    # NEWEST_HAIKU's id says sonnet
    chat.start(config={"preferredLine": "sonnet"})
    expect(chat.model).to_have_value("m-sonnet")


def test_preferred_line_without_a_match_takes_the_first(chat):
    chat.start(config={"preferredLine": "mythos"})
    expect(chat.model).to_have_value("m-opus")


def test_allowed_lines_null_shows_all(chat):
    chat.start(config={"allowedLines": None})
    assert chat.model.locator("option").count() == len(MODELS)


def test_pagination(chat, api):
    api.models = [MODELS[:2], MODELS[2:]]
    chat.start()
    assert [c.get("after_id") for c in api.model_calls] == [None, ["m-opus"]]
    assert chat.model.locator("option").count() == 5


def test_inactive_models_are_dropped(chat, api):
    api.models = [model("old", "Old", "haiku", lifecycle="deprecated"), *MODELS]
    chat.start()
    assert "Old" not in chat.model.locator("option").all_text_contents()


def test_choice_is_remembered(chat, api, page):
    chat.start()
    chat.model.select_option("m-opus")
    page.reload()
    chat.open()
    expect(chat.model).to_have_value("m-opus")
    assert len(api.model_calls) == 1            # the list came from sessionStorage


def test_stale_choice_falls_back(chat, page):
    chat.goto(config={"greeting": ""})
    page.evaluate("localStorage.setItem('claude-chat:model', 'm-gone')")
    chat.open().enter_key()
    expect(chat.model).to_have_value(NEWEST_HAIKU)


def test_refresh_models(chat, api, page):
    chat.start()
    api.models = [model("m-brand-new", "Brand New", "haiku"), *MODELS]
    chat.menu("Refresh models")
    expect(chat.model.locator("option")).to_have_count(6)
    assert len(api.model_calls) == 2


@pytest.mark.parametrize("failure", ["drop", error(500, "api_error", "boom"),
                                     error(403, "permission_error", "nope")])
def test_list_failure_falls_back_to_manual_entry(chat, api, page, failure):
    api.models = failure
    chat.start()
    expect(chat.notes.first).to_contain_text("type a model ID")
    chat.send("Hello")
    expect(chat.notes.last).to_contain_text("Type a model ID first")
    page.get_by_label("Model ID").fill("typed-model")
    chat.input.press("Enter")
    expect(chat.replies).to_have_text("ok")
    body = api.requests[0]
    assert body["model"] == "typed-model" and body["max_tokens"] == 4096
    assert "output_config" not in body          # nothing known about it


def test_401_rejects_the_key(chat, api):
    api.models = error(401, "authentication_error", "invalid x-api-key")
    chat.goto().open().enter_key()
    expect(chat.key_error).to_contain_text("rejected that key")
    expect(chat.input).to_be_hidden()
    assert chat.storage("sessionStorage") == {} and chat.storage("localStorage") == {}
    assert not api.requests


def test_browser_blocked_org_is_not_called_an_invalid_key(chat, api):
    api.models = error(401, "authentication_error",
                       "CORS requests are not allowed for this Organization because of its settings")
    chat.goto().open().enter_key()
    expect(chat.key_error).to_contain_text("does not allow requests from a browser")
    expect(chat.key_error).not_to_contain_text("rejected")


@pytest.mark.parametrize("typed", ["", "   ", "has space", "nyckel-å"])
def test_unusable_keys_send_nothing(chat, api, typed):
    chat.goto().open().enter_key(typed)
    expect(chat.key_error).to_be_visible()
    assert not api.model_calls


def test_key_never_comes_from_the_url(chat, api, page):
    chat.goto("/about.html?key=sk-ant-evil&apiKey=sk-ant-evil&model=m-evil#sk-ant-evil").open()
    expect(chat.key_input).to_be_visible()
    expect(chat.key_input).to_have_value("")
    page.evaluate("window.postMessage({key: 'sk-ant-evil', model: 'm-evil'}, '*')")
    chat.enter_key()
    expect(chat.model).to_have_value(NEWEST_HAIKU)


# ── chatting ────────────────────────────────────────────────────────────────


def test_reply_and_usage(chat, api):
    api.replies = [stream("Hej på dig!", usage={"cache_read_input_tokens": 900}, output=42)]
    chat.start().ask("Hello")
    expect(chat.replies).to_have_text("Hej på dig!")
    expect(chat.page.locator("#claude-chat footer")).to_contain_text("1,000 in (900 from cache")
    expect(chat.page.locator("#claude-chat footer")).to_contain_text("42 out")


def test_greeting_is_not_sent(chat, api):
    chat.start(config={"greeting": "Welcome"}).ask("Hello")
    expect(chat.replies.first).to_have_text("Welcome")
    assert [m["role"] for m in api.requests[0]["messages"]] == ["user"]


def test_multi_turn_history(chat, api):
    api.replies = [stream("first answer"), stream("second answer")]
    chat.start().ask("one").ask("two")
    texts = [(m["role"], m["content"][0]["text"]) for m in api.requests[1]["messages"]]
    assert texts == [("user", "one"), ("assistant", "first answer"), ("user", "two")]
    assert api.requests[0]["system"] == api.requests[1]["system"]


def test_history_is_trimmed_to_whole_turns(chat, api):
    api.replies = [stream(f"a{i}") for i in range(5)]
    chat.start(config={"maxHistory": 4})
    for i in range(5):
        chat.ask(f"q{i}")
    sent = [m["content"][0]["text"] for m in api.requests[-1]["messages"]]
    assert sent == ["q3", "a3", "q4"]           # 4 would have begun with an answer


def test_max_tokens_clamped_to_the_model(chat, api):
    chat.start()
    chat.model.select_option("m-haiku-old")
    chat.ask("Hello")
    assert api.requests[0]["max_tokens"] == 1000
    assert "output_config" not in api.requests[0]   # this one lists no effort
    chat.model.select_option("m-nolimit")
    chat.ask("Hello")
    assert api.requests[1]["max_tokens"] == 4096


def test_html_is_text(chat, api, page):
    evil = "<img src=x onerror=\"window.__pwned=1\"><script>window.__pwned=1</script><b>bold</b>"
    api.replies = [stream(evil)]
    chat.start().ask("<b>me</b> " + evil)
    expect(chat.replies).to_have_text(evil)
    expect(page.locator("#claude-chat .msg.user")).to_have_text("<b>me</b> " + evil)
    assert page.locator("#claude-chat .msg *").count() == 0
    assert page.evaluate("window.__pwned") is None


def test_shift_enter_adds_a_line(chat, api):
    chat.start()
    chat.input.fill("one")
    chat.input.press("Shift+Enter")
    chat.input.type("two")
    assert not api.requests
    chat.input.press("Enter")
    chat.idle()
    assert api.requests[0]["messages"][0]["content"][0]["text"] == "one\ntwo"


def test_cut_off_reply_is_noted(chat, api):
    api.replies = [stream("half an ans", stop="max_tokens"), stream("rest")]
    chat.start().ask("long")
    expect(chat.notes).to_contain_text("cut off at its length limit")
    chat.ask("go on")
    assert len(api.requests[1]["messages"]) == 3


def test_all_thinking_and_no_answer(chat, api):
    api.replies = [stream(("thinking", "", "sig"), stop="max_tokens"), stream("ok")]
    chat.start().ask("hard")
    expect(chat.notes).to_contain_text("length limit before any answer")
    expect(chat.input).to_have_value("hard")
    chat.ask("easier")
    assert len(api.requests[1]["messages"]) == 1


def test_refusal_is_noted_and_dropped(chat, api):
    api.replies = [stream("I was going to", stop="refusal"), stream("ok")]
    chat.start().ask("bad")
    expect(chat.notes).to_contain_text("declined")
    chat.ask("good")
    assert [m["content"][0]["text"] for m in api.requests[1]["messages"]] == ["good"]


def test_clear_chat(chat, api, page):
    chat.start().ask("one")
    page.get_by_role("button", name="New chat").click()
    expect(chat.log.locator(".msg")).to_have_count(0)
    chat.ask("two")
    assert len(api.requests[1]["messages"]) == 1


# ── errors ──────────────────────────────────────────────────────────────────


def test_401_during_chat_returns_to_the_key_screen(chat, api):
    api.replies = [error(401, "authentication_error", "invalid x-api-key")]
    chat.start(remember=True).send("Hello")
    expect(chat.key_error).to_contain_text("rejected that key")
    assert "claude-chat:key" not in chat.storage("localStorage")
    assert "claude-chat:key" not in chat.storage("sessionStorage")
    assert "claude-chat:models" not in chat.storage("sessionStorage")


@pytest.mark.parametrize("reply, says", [
    (error(402, "billing_error", "pay up"), "out of credit"),
    (error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API."),
     "out of credit"),
    (error(429, "rate_limit_error", "slow down", headers={"retry-after": "17"}), "Try again in 17 s"),
    (error(429, "rate_limit_error", "slow down"), "Wait a moment"),
    (error(429, "rate_limit_error", "limits", code="enforced_spend_limit_reached"), "spending limit"),
    (error(429, "rate_limit_error", "limits", code="contract_spend_limit_reached"), "spending limit"),
    (error(529, "overloaded_error", "Overloaded"), "overloaded"),
    (error(503, "api_error", "x"), "overloaded"),
    (error(500, "api_error", "x"), "temporary problem"),
    (error(504, "timeout_error", "x"), "temporary problem"),
    (error(403, "permission_error", "Blocked in this region."), "Blocked in this region."),
    (error(400, "invalid_request_error", "messages: something specific"), "messages: something specific"),
    (error(401, "authentication_error", "CORS requests are not allowed for this Organization"),
     "does not allow requests from a browser"),
    ("drop", "Could not reach"),
    (stream("partial", end=False) + event("error", error={"type": "overloaded_error", "message": "x"}),
     "overloaded"),
    (stream("partial", end=False), "connection dropped"),
])
def test_friendly_errors(chat, api, reply, says):
    api.replies = [reply, stream("recovered")]
    chat.start().ask("Hello")
    expect(chat.notes.last).to_contain_text(says)
    # the failed turn is out of history, and the question is back for a retry
    expect(chat.input).to_have_value("Hello")
    chat.input.press("Enter")
    expect(chat.replies.last).to_have_text("recovered")
    assert len(api.requests[1]["messages"]) == 1
    assert chat.storage("sessionStorage")["claude-chat:key"] == KEY


@pytest.mark.parametrize("reply", [
    error(404, "not_found_error", "model: m-opus"),
    error(400, "invalid_request_error", "model: unknown model m-opus"),
])
def test_model_unavailable_refreshes_the_list(chat, api, reply):
    api.replies = [reply]
    chat.start()
    chat.model.select_option("m-opus")
    api.models = [m for m in MODELS if m["id"] != "m-opus"]
    chat.ask("Hello")
    expect(chat.notes.last).to_contain_text("not available")
    expect(chat.model).to_have_value(NEWEST_HAIKU)
    assert len(api.model_calls) == 2


# ── streaming and Stop ──────────────────────────────────────────────────────

# route.fulfill hands over the whole body at once, so real chunk boundaries
# need a fetch that deals the bytes out.
CHUNKED = """
(() => {
    const real = window.fetch;
    window.fetch = (url, init) => {
        if (!String(url).endsWith('/v1/messages')) return real(url, init);
        const bytes = Uint8Array.from(window.__reply);
        let at = 0;
        return Promise.resolve(new Response(new ReadableStream({
            async pull(c) {
                await new Promise((r) => setTimeout(r, 1));
                if (init.signal.aborted) { window.__aborted = true; c.error(new DOMException('', 'AbortError')); return; }
                if (at >= window.__upto) {
                    if (at >= bytes.length) { c.close(); return; }
                    await new Promise((r) => {
                        init.signal.addEventListener('abort', r);
                        const t = setInterval(() => { if (window.__upto > at) { clearInterval(t); r(); } }, 5);
                    });
                    if (init.signal.aborted) { window.__aborted = true; c.error(new DOMException('', 'AbortError')); return; }
                }
                c.enqueue(bytes.slice(at, at + window.__size));
                at += window.__size;
            },
        }), { status: 200 }));
    };
})();
"""


def _chunked(chat, text, size, upto=None):
    raw = list(text.encode())
    chat.page.add_init_script(
        f"window.__reply = {json.dumps(raw)}; window.__size = {size};"
        f"window.__upto = {len(raw) if upto is None else upto};" + CHUNKED)
    return len(raw)


@pytest.mark.parametrize("size", [1, 3, 7, 64])
@pytest.mark.parametrize("crlf", [False, True])
def test_any_chunk_boundary(chat, size, crlf):
    text = stream("Åke äter öl — 100 % 🐟")
    _chunked(chat, text.replace("\n", "\r\n") if crlf else text, size)
    chat.start().ask("Hej")
    expect(chat.replies).to_have_text("Åke äter öl — 100 % 🐟")


def test_text_shows_while_streaming_then_stop(chat, page):
    reply = stream("Hello there", "never shown")
    cut = reply.encode().index(b"never")
    _chunked(chat, reply, 16, upto=cut - 200)
    chat.start().send("Hi")
    expect(chat.replies).to_contain_text("Hello")       # before the stream has ended
    expect(chat.model).to_be_disabled()
    chat.stop_button.click()
    chat.idle()
    expect(chat.notes).to_have_text("Stopped.")
    assert page.evaluate("window.__aborted") is True
    expect(chat.model).to_be_enabled()


def test_stop_before_the_first_byte(chat, api):
    api.replies = ["hang", stream("ok")]
    chat.start().send("Hi")
    expect(chat.notes).to_have_text("Thinking…")
    chat.stop_button.click()
    chat.idle()
    expect(chat.notes).to_have_text("Stopped.")
    expect(chat.input).to_have_value("Hi")
    chat.ask("again")
    assert [m["content"][0]["text"] for m in api.requests[1]["messages"]] == ["again"]


def test_clear_while_streaming(chat, api, page):
    api.replies = ["hang", stream("fresh")]
    chat.start().send("Hi")
    expect(chat.notes).to_have_text("Thinking…")
    page.get_by_role("button", name="New chat").click()
    chat.idle()
    expect(chat.log.locator("*")).to_have_count(0)
    chat.ask("new")
    expect(chat.replies).to_have_text("fresh")
    assert len(api.requests[1]["messages"]) == 1


# ── storage ─────────────────────────────────────────────────────────────────


def test_key_is_session_only_by_default(chat):
    chat.start()
    assert chat.storage("sessionStorage")["claude-chat:key"] == KEY
    assert KEY not in json.dumps(chat.storage("localStorage"))


def test_remember_me(chat, page, context, api, site):
    chat.start(remember=True)
    assert KEY not in json.dumps(chat.storage("sessionStorage"))
    saved = json.loads(chat.storage("localStorage")["claude-chat:key"])
    assert saved["key"] == KEY and saved["savedAt"] > 0
    page.evaluate("sessionStorage.clear()")
    page.reload()
    chat.open()
    expect(chat.input).to_be_visible()


@pytest.mark.parametrize("age_days, kept", [(29, True), (31, False), (-1, False)])
def test_remember_me_expires(chat, page, age_days, kept):
    chat.goto(config={"greeting": ""})
    page.evaluate("""([key, age]) => localStorage.setItem('claude-chat:key',
        JSON.stringify({ key, savedAt: Date.now() - age * 864e5 }))""", [KEY, age_days])
    chat.open()
    if kept:
        expect(chat.input).to_be_visible()
    else:
        expect(chat.key_input).to_be_visible()
        assert "claude-chat:key" not in chat.storage("localStorage")


def test_forget_key(chat, page, api):
    chat.start(remember=True).ask("secret question")
    chat.menu("Forget key")
    expect(chat.key_input).to_be_visible()
    expect(chat.key_input).to_have_value("")
    everything = json.dumps([chat.storage("localStorage"), chat.storage("sessionStorage")])
    assert KEY not in everything and "claude-chat:models" not in everything
    expect(chat.log.locator(".msg")).to_have_count(0)


def test_a_new_key_reloads_the_models(chat, page, api):
    chat.start()
    chat.menu("Forget key")
    chat.enter_key("sk-ant-another")
    expect(chat.input).to_be_visible()
    assert [h["x-api-key"] for h in api.model_headers] == [KEY, "sk-ant-another"]


def test_a_cached_list_is_not_reused_for_a_typed_key(chat, page, api):
    chat.goto(config={"greeting": ""})
    page.evaluate("sessionStorage.setItem('claude-chat:models', JSON.stringify("
                  "[{id: 'someone-elses', name: 'X', line: 'haiku', efforts: []}]))")
    chat.open().enter_key()
    expect(chat.model).to_have_value(NEWEST_HAIKU)
    assert len(api.model_calls) == 1


def test_works_without_storage(chat, page):
    page.add_init_script("""
        for (const name of ['localStorage', 'sessionStorage']) {
            Object.defineProperty(window, name, { get() { throw new DOMException('no', 'SecurityError'); } });
        }""")
    chat.start(remember=True).ask("Hello")
    expect(chat.replies).to_have_text("ok")


# ── the page ────────────────────────────────────────────────────────────────

# the last one is generated by export-pages, with a JSON-LD block in its head
PAGES = ["/index.html", "/transactions.html", "/company.html", "/excluded.html", "/about.html",
         f"/company/{VOLVO}/"]


@pytest.mark.parametrize("path", PAGES)
def test_every_page_under_its_own_csp(chat, path, page):
    chat.start(path).ask("Hello")               # teardown fails on any violation
    expect(chat.replies).to_have_text("ok")
    policy = page.locator("meta[http-equiv='Content-Security-Policy']")
    expect(policy).to_have_attribute("content", (
        "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
        "connect-src 'self' https://api.anthropic.com; img-src 'self' data:; "
        "base-uri 'none'; form-action 'none'"))
    # governs what follows it, so nothing but the charset may come first
    assert page.evaluate("[...document.head.children].indexOf("
                         "document.querySelector('meta[http-equiv]'))") == 1


def test_404_has_no_widget(chat, page):
    chat.goto("/404.html")
    assert page.locator("script").count() == 0


@pytest.mark.parametrize("allowed_violations", [["connect-src https://example.com/"]])
def test_csp_blocks_other_hosts(chat, page, allowed_violations):
    chat.goto()
    blocked = page.evaluate("fetch('https://example.com/').then(() => false, () => true)")
    assert blocked


@pytest.mark.parametrize("context_args", [
    {"viewport": {"width": 390, "height": 844}, "is_mobile": True, "has_touch": True}])
def test_phone_width(chat, page, context_args):
    long = "ord " * 200 + "x" * 300
    chat.api.replies = [stream(long)]
    chat.start().ask("y" * 300)
    box = chat.panel.bounding_box()
    assert (box["x"], box["y"], box["width"], box["height"]) == (0, 0, 390, 844)
    for control in (chat.input, chat.send_button, chat.model):
        b = control.bounding_box()
        assert b["x"] >= 0 and b["x"] + b["width"] <= 390 and b["y"] + b["height"] <= 844
    assert chat.log.evaluate("n => n.scrollWidth <= n.clientWidth")
    assert page.evaluate("document.documentElement.scrollWidth") <= 390


def test_site_css_stays_out(chat, page):
    page.add_init_script("""document.addEventListener('DOMContentLoaded', () => {
        const s = document.createElement('style');
        s.textContent = 'button{display:none!important} *{font-size:99px!important;letter-spacing:9px}';
        document.head.append(s);
    });""")
    chat.start().ask("Hello")
    expect(chat.replies).to_have_text("ok")
    assert chat.replies.evaluate("n => getComputedStyle(n).fontSize") in ("15px", "16px")


def test_escape_closes_and_returns_focus(chat, page):
    chat.start()
    chat.input.press("Escape")
    expect(chat.panel).to_be_hidden()
    launcher = page.locator("#claude-chat .launcher")
    expect(launcher).to_be_focused()
    launcher.click()
    expect(chat.input).to_be_visible()


@pytest.mark.parametrize("position, side", [("bottom-right", "right"), ("bottom-left", "left")])
def test_position(chat, page, position, side):
    chat.goto(config={"position": position})
    box = page.locator("#claude-chat .launcher").bounding_box()
    middle = page.viewport_size["width"] / 2
    assert (box["x"] > middle) == (side == "right")


# ── look and feel ───────────────────────────────────────────────────────────


@pytest.mark.parametrize("context_args", [{"color_scheme": "dark"}, {"color_scheme": "light"}])
def test_panel_stands_apart_from_the_page(chat, page, context_args):
    chat.start()
    page_bg = page.evaluate("getComputedStyle(document.body).backgroundColor")
    panel = chat.panel.evaluate("""n => {
        const s = getComputedStyle(n);
        return [s.backgroundColor, s.borderLeftColor, s.boxShadow];
    }""")
    background, edge, shadow = panel
    assert background != page_bg
    assert edge not in (background, page_bg)
    assert shadow != "none"


def test_transcript_labels_are_generated(chat, api, page):
    chat.start().ask("Hello")
    expect(page.locator("#claude-chat .msg.user")).to_have_attribute("data-who", "you")
    expect(chat.replies).to_have_attribute("data-who", "claude")
    label = chat.replies.evaluate("n => getComputedStyle(n, '::before').content")
    assert label == '"claude ›"'
    assert page.locator("#claude-chat .msg *").count() == 0


def test_menu_escape_and_outside_click(chat, page):
    chat.start()
    more = page.get_by_role("button", name="More options")
    forget = page.get_by_role("button", name="Forget key")
    expect(forget).to_be_hidden()
    more.click()
    expect(more).to_have_attribute("aria-expanded", "true")
    expect(forget).to_be_visible()
    page.keyboard.press("Escape")
    expect(forget).to_be_hidden()
    expect(more).to_be_focused()
    expect(chat.panel).to_be_visible()          # the first Escape is the menu's
    more.click()
    chat.log.click()
    expect(forget).to_be_hidden()
    expect(more).to_have_attribute("aria-expanded", "false")


def test_no_menu_on_the_key_screen(chat, page):
    chat.goto().open()
    expect(chat.key_input).to_be_visible()
    expect(page.get_by_role("button", name="More options")).to_be_hidden()


def test_message_box_grows_and_shrinks(chat):
    chat.start()
    one = chat.input.evaluate("n => n.offsetHeight")
    chat.input.fill("a\nb\nc")
    grown = chat.input.evaluate("n => n.offsetHeight")
    assert grown > one * 2
    chat.input.press("Enter")
    chat.idle()
    expect(chat.input).to_have_value("")
    assert chat.input.evaluate("n => n.offsetHeight") == one


def test_hint_until_the_first_question(chat, page):
    chat.start()
    hint = page.locator("#claude-chat .hint")
    expect(hint).to_be_visible()
    chat.ask("Hello")
    expect(hint).to_be_hidden()
    page.get_by_role("button", name="New chat").click()
    expect(hint).to_be_visible()


def test_stop_button_looks_different(chat, api):
    api.replies = ["hang"]
    chat.start().send("Hi")
    expect(chat.stop_button).to_have_class(re.compile(r"\bstop\b"))
    chat.stop_button.click()
    chat.idle()
    expect(chat.send_button).not_to_have_class(re.compile(r"\bstop\b"))
