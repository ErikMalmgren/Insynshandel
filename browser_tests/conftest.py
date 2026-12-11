"""Browser tests of the chat widget. Local only — CI collects tests/ and never
installs a browser:

    uv run --group browser pytest browser_tests

`frontend/` is served as it ships, with the pages `insyn export-pages` renders
from the fixture JSON copied over it, as the ingest workflow assembles the
site, and the fixture JSON itself under /data. The Anthropic
API is mocked at the network layer, so the pages' own CSP applies: nothing here
may set bypass_csp. Every test fails on a CSP violation or an uncaught error.
"""

from __future__ import annotations

import functools
import json
import os
import shutil
import threading
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import parse_qs, urlsplit

import pytest
import sitedata
from playwright.sync_api import Page, Route, expect, sync_playwright

from insynshandel import export_pages

ROOT = Path(__file__).resolve().parent.parent
API = "https://api.anthropic.com"
KEY = "sk-ant-test-0123456789"

# what the live API answers a browser with
CORS = {
    "access-control-allow-origin": "*",
    "access-control-expose-headers": "*",
}


def _chromium() -> str | None:
    """A Chromium already on the machine, so no download is needed."""
    if os.environ.get("CHROMIUM"):
        return os.environ["CHROMIUM"]
    cached = sorted(Path.home().glob(".cache/ms-playwright/chromium-*/chrome-linux*/chrome"))
    if cached:
        return str(cached[-1])
    return "/usr/bin/chromium" if Path("/usr/bin/chromium").exists() else None


@pytest.fixture(scope="session")
def browser():
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=_chromium())
        yield b
        b.close()


class _Handler(SimpleHTTPRequestHandler):
    data: ClassVar[dict] = {}

    def do_GET(self):
        path = urlsplit(self.path).path
        if path.startswith("/data/"):
            body = self.data.get(path.removeprefix("/data/"))
            if body is None:
                self.send_error(404)
                return
            raw = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json; charset=utf-8")
            self.send_header("content-length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
            return
        super().do_GET()

    def log_message(self, *args):
        pass


def _assemble(tmp: Path) -> Path:
    """frontend/, then the generated pages over it — the workflow's
    "Assemble site" step, less the JSON, which the handler serves."""
    data = tmp / "data"
    for name, body in sitedata.FILES.items():
        (data / name).parent.mkdir(parents=True, exist_ok=True)
        (data / name).write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")
    export_pages.export(data, ROOT / "frontend", tmp / "pages")
    root = tmp / "site"
    shutil.copytree(ROOT / "frontend", root)
    shutil.copytree(tmp / "pages", root, dirs_exist_ok=True)
    return root


@pytest.fixture(scope="session")
def site(tmp_path_factory):
    _Handler.data = sitedata.FILES
    root = _assemble(tmp_path_factory.mktemp("site"))
    server = ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_Handler, directory=str(root)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}"
    server.shutdown()


# ── the mocked API ──────────────────────────────────────────────────────────

def model(id, name, line, *, max_tokens=64000, efforts=("low", "medium", "high"), lifecycle="active"):
    return {
        "type": "model", "id": id, "display_name": name, "line": line, "lifecycle": lifecycle,
        "max_tokens": max_tokens, "max_input_tokens": 200000, "created_at": "2026-01-01T00:00:00Z",
        "capabilities": {"effort": {
            "supported": bool(efforts),
            **{k: {"supported": k in efforts} for k in ("low", "medium", "high", "xhigh", "max")},
        }},
    }


# Newest first, as the API sorts. IDs deliberately do not contain their line:
# reading the line out of the id would pick the wrong model.
MODELS = [
    model("m-fable", "Fable New", "fable"),
    model("m-opus", "Opus New", "opus"),
    model("m-a-sonnet-named", "Haiku New", "haiku"),
    model("m-sonnet", "Sonnet New", "sonnet"),
    model("m-haiku-old", "Haiku Old", "haiku", max_tokens=1000, efforts=()),
    model("m-nolimit", "Sonnet No Limit", "sonnet", max_tokens=None),
    model("m-noline", "No Line", None),
]
NEWEST_HAIKU = "m-a-sonnet-named"


def event(type_, **fields):
    return f"event: {type_}\ndata: {json.dumps({'type': type_, **fields}, ensure_ascii=False)}\n\n"


def stream(*blocks, stop="end_turn", usage=None, output=12, end=True):
    """An SSE reply. Blocks: text, ("thinking", text, sig), ("tool", id, name,
    input), ("raw_tool", id, name, partial_json)."""
    usage = {"input_tokens": 100, "cache_creation_input_tokens": 0,
             "cache_read_input_tokens": 0, "output_tokens": 1, **(usage or {})}
    out = [event("message_start", message={
        "id": "msg_1", "type": "message", "role": "assistant", "content": [],
        "stop_reason": None, "usage": usage})]
    for i, block in enumerate(blocks):
        if isinstance(block, str):
            out.append(event("content_block_start", index=i, content_block={"type": "text", "text": ""}))
            out.append(event("ping"))
            for piece in (block[:5], block[5:]):
                if piece:
                    out.append(event("content_block_delta", index=i,
                                     delta={"type": "text_delta", "text": piece}))
        elif block[0] == "thinking":
            out.append(event("content_block_start", index=i,
                             content_block={"type": "thinking", "thinking": "", "signature": ""}))
            out.append(event("content_block_delta", index=i,
                             delta={"type": "thinking_delta", "thinking": block[1]}))
            out.append(event("content_block_delta", index=i,
                             delta={"type": "signature_delta", "signature": block[2]}))
        else:
            kind, id_, name, value = block
            raw = value if kind == "raw_tool" else json.dumps(value)
            out.append(event("content_block_start", index=i,
                             content_block={"type": "tool_use", "id": id_, "name": name, "input": {}}))
            for piece in (raw[:4], raw[4:]):
                out.append(event("content_block_delta", index=i,
                                 delta={"type": "input_json_delta", "partial_json": piece}))
        out.append(event("content_block_stop", index=i))
    if end:
        out.append(event("message_delta", delta={"stop_reason": stop, "stop_sequence": None},
                         usage={"output_tokens": output}))
        out.append(event("something_new", x=1))
        out.append(event("message_stop"))
    return "".join(out)


def error(status, type_, message, code=None, headers=None):
    body = {"type": "error", "error": {"type": type_, "message": message}, "request_id": "req_1"}
    if code:
        body["error"]["details"] = {"error_code": code}
    return (status, body, headers or {})


class FakeAPI:
    def __init__(self):
        self.models: object = MODELS          # a list, a list of pages, or an error()
        self.replies: list = []               # stream() text, error(), "hang" or "drop"
        self.requests: list[dict] = []        # messages requests' bodies
        self.headers: list[dict] = []
        self.model_calls: list[dict] = []     # query strings
        self.model_headers: list[dict] = []

    def handle(self, route: Route):
        req = route.request
        url = urlsplit(req.url)
        if req.method == "OPTIONS":
            route.fulfill(status=200, headers={
                **CORS, "access-control-allow-methods": "GET, POST, OPTIONS",
                "access-control-allow-headers": req.headers.get("access-control-request-headers", "")})
        elif url.path == "/v1/models" and req.method == "GET":
            self.model_calls.append(parse_qs(url.query))
            self.model_headers.append(req.all_headers())
            self._models(route)
        elif url.path == "/v1/messages" and req.method == "POST":
            self.requests.append(json.loads(req.post_data))
            self.headers.append(req.all_headers())
            self._message(route)
        else:
            route.fulfill(status=404, headers=CORS, body="unexpected")

    def _fulfill_error(self, route, err):
        status, body, headers = err
        route.fulfill(status=status, headers={**CORS, **headers, "content-type": "application/json"},
                      body=json.dumps(body))

    def _models(self, route):
        m = self.models
        if m == "drop":
            route.abort()
        elif isinstance(m, tuple):
            self._fulfill_error(route, m)
        else:
            pages = m if m and isinstance(m[0], list) else [m]
            n = len(self.model_calls) - 1 if len(pages) > 1 else 0
            page = pages[min(n, len(pages) - 1)]
            route.fulfill(status=200, headers={**CORS, "content-type": "application/json"}, body=json.dumps({
                "data": page, "has_more": n < len(pages) - 1,
                "first_id": page[0]["id"] if page else None, "last_id": page[-1]["id"] if page else None}))

    def _message(self, route):
        reply = self.replies.pop(0) if self.replies else stream("ok")
        if reply == "hang":
            return                              # never answered
        if reply == "drop":
            route.abort()
        elif isinstance(reply, tuple):
            self._fulfill_error(route, reply)
        else:
            route.fulfill(status=200, headers={**CORS, "content-type": "text/event-stream; charset=utf-8"},
                          body=reply)


# ── the page ────────────────────────────────────────────────────────────────

WATCH = """
window.__csp = [];
document.addEventListener('securitypolicyviolation', (e) => {
    window.__csp.push(`${e.violatedDirective} ${e.blockedURI}`);
});
"""


class Chat:
    def __init__(self, page: Page, api: FakeAPI, base: str):
        self.page, self.api, self.base = page, api, base
        self.panel = page.locator("#claude-chat .panel")
        self.input = page.get_by_label("Message", exact=True)
        self.model = page.get_by_label("Model", exact=True)
        self.log = page.locator("#claude-chat .log")
        self.replies = page.locator("#claude-chat .msg.assistant")
        self.notes = page.locator("#claude-chat .note")
        self.lookups = page.locator("#claude-chat .lookup")
        self.key_error = page.locator("#claude-chat .key .error")
        self.key_input = page.get_by_label("API key")
        self.send_button = page.get_by_role("button", name="Send", exact=True)
        self.stop_button = page.get_by_role("button", name="Stop", exact=True)

    def goto(self, path="/about.html", config=None):
        if config is not None:
            # overrides land between chat-config.js and the widget
            override = f"Object.assign(window.ClaudeChatConfig, {json.dumps(config)});"
            src = (ROOT / "frontend/js/chat-config.js").read_text()
            self.page.route("**/js/chat-config.js*", lambda r: r.fulfill(
                status=200, content_type="text/javascript", body=src + "\n" + override))
        self.page.goto(self.base + path)
        return self

    def open(self):
        self.page.locator("#claude-chat .launcher").click()
        return self

    def enter_key(self, key=KEY, remember=False):
        self.key_input.fill(key)
        if remember:
            self.page.get_by_label("Remember on this device").check()
        self.page.get_by_role("button", name="Start", exact=True).click()
        return self

    def start(self, path="/about.html", config=None, **kw):
        """Page, panel, key: ready to type. No greeting, so .msg counts are plain."""
        self.goto(path, {"greeting": "", **(config or {})}).open().enter_key(**kw)
        expect(self.input).to_be_visible()
        return self

    def send(self, text):
        self.input.fill(text)
        self.input.press("Enter")
        return self

    def idle(self):
        expect(self.send_button).to_be_visible()
        return self

    def ask(self, text):
        return self.send(text).idle()

    def menu(self, item):
        """Choose an item behind the header's ⋯ button."""
        self.page.get_by_role("button", name="More options").click()
        self.page.get_by_role("button", name=item, exact=True).click()
        return self

    def storage(self, area):
        return self.page.evaluate(f"Object.fromEntries(Object.entries({area}))")


@pytest.fixture
def api():
    return FakeAPI()


@pytest.fixture
def context_args():
    return {}


@pytest.fixture
def context(browser, api, context_args):
    ctx = browser.new_context(**context_args)
    ctx.add_init_script(WATCH)
    ctx.route(f"{API}/**", api.handle)
    yield ctx
    ctx.close()


@pytest.fixture
def allowed_violations():
    """Tests that provoke a violation on purpose list it here."""
    return []


@pytest.fixture
def page(context, allowed_violations):
    p = context.new_page()
    p.set_default_timeout(5000)
    console, errors = [], []
    p.on("console", lambda m: console.append(m.text) if "Content Security Policy" in m.text else None)
    p.on("pageerror", lambda e: errors.append(str(e)))
    yield p
    violations = p.evaluate("window.__csp || []")
    unexpected = [v for v in violations if v not in allowed_violations]
    assert not unexpected, unexpected
    if not allowed_violations:
        assert not console, console
    assert not errors, errors


@pytest.fixture
def chat(page, api, site):
    return Chat(page, api, site)
