/* claude-chat.js — a bring-your-own-key chat widget.
 *
 * A classic script with no dependencies: load chat-config.js (and anything
 * that adds to it, such as chat-tools.js) first, then this, all with `defer`.
 * Requests go from the visitor's browser straight to the provider. There is no
 * backend, and nothing here reads the key or any setting from the URL, the
 * hash or postMessage.
 *
 * Two layers. A *provider* owns everything about one vendor's API: URLs, auth,
 * the request body, the stream format, tool-call wire format, the model list
 * and what its errors mean. The *widget* below it deals only in the neutral
 * shapes the provider hands over, so a second provider is a second object, not
 * a second widget. Only Anthropic is implemented.
 *
 * Everything a model, a visitor or a data file wrote reaches the page through
 * textContent. There is no innerHTML in this file; keep it that way.
 */
(function () {
    'use strict';

    if (window.__claudeChatLoaded) return;
    window.__claudeChatLoaded = true;

    /* ---------- errors ----------
     *
     * `kind` is what the widget acts on; `message` is what the visitor reads.
     *   invalid_key | browser_blocked | no_access | model_unavailable |
     *   out_of_credit | spend_cap | rate_limited | overloaded | temporary |
     *   network | api
     */
    class ChatError extends Error {
        constructor(kind, message) {
            super(message);
            this.kind = kind;
        }
    }

    const isAbort = (err) => Boolean(err) && err.name === 'AbortError';

    /* ---------- server-sent events ---------- */

    /* Yields the data of each event. Buffers across chunks and decodes as a
     * stream: a chunk boundary can fall inside an event, between the \r and
     * the \n of a line ending, or inside a multi-byte character. */
    async function* sseData(body) {
        const reader = body.getReader();
        const decoder = new TextDecoder();
        let buffer = '';

        const dataOf = (block) => block.split(/\r\n|\n|\r/)
            .filter((line) => line.startsWith('data:'))
            .map((line) => line.slice(5).replace(/^ /, ''))
            .join('\n');

        try {
            for (;;) {
                const { done, value } = await reader.read();
                buffer += done ? decoder.decode() : decoder.decode(value, { stream: true });
                for (;;) {
                    const end = /\r\n\r\n|\n\n|\r\r/.exec(buffer);
                    if (!end) break;
                    const data = dataOf(buffer.slice(0, end.index));
                    buffer = buffer.slice(end.index + end[0].length);
                    if (data) yield data;
                }
                if (done) {
                    const data = dataOf(buffer);
                    if (data) yield data;
                    return;
                }
            }
        } finally {
            reader.cancel().catch(() => {});
        }
    }

    /* ---------- the Anthropic provider ----------
     *
     * Interface, for whoever writes the next one:
     *   label, assistantLabel, keyUrl, keyHint, defaultApiVersion
     *   listModels({key, apiVersion, signal})
     *       -> [{id, name, line, maxTokens, efforts}]
     *   streamReply({key, apiVersion, model, maxTokens, effort, system,
     *                messages, tools, noMoreTools, signal})
     *       -> async iterator of
     *          {type: 'text', text}
     *          {type: 'toolCall', call: {id, name, input}}   input null = unreadable
     *          {type: 'usage', usage: {input, cacheRead, cacheWrite, output}}
     *              this request's totals so far; may come more than once
     *          {type: 'stop', reason, reply}
     *              reason: end | tools | length | context | refusal | other
     *              reply:  opaque, handed back to assistantMessage()
     *   userMessage(text, extra), assistantMessage(reply, {dropCalls}),
     *   assistantText(text), toolResults([{id, content, isError}])
     *       -> opaque wire messages
     *   finalizeTurn(messages) -> what a completed turn looks like in history
     * All of it throws ChatError, or AbortError when the signal fires.
     */
    const anthropicProvider = {
        label: 'Anthropic',
        assistantLabel: 'Claude',
        baseUrl: 'https://api.anthropic.com',
        defaultApiVersion: '2026-10-21',
        keyUrl: 'https://platform.claude.com/settings/keys',
        keyHint: 'sk-ant-…',

        headers(key, apiVersion, json) {
            const headers = {
                'x-api-key': key,
                'anthropic-version': apiVersion || this.defaultApiVersion,
                'anthropic-dangerous-direct-browser-access': 'true',
            };
            if (json) headers['content-type'] = 'application/json';
            return headers;
        },

        /* fetch, with every way it can fail turned into a ChatError */
        async request(path, init) {
            let res;
            try {
                res = await fetch(this.baseUrl + path, {
                    ...init,
                    credentials: 'omit',
                    referrerPolicy: 'no-referrer',
                });
            } catch (err) {
                if (isAbort(err)) throw err;
                throw new ChatError('network', `Could not reach ${this.label}. Check your `
                    + 'connection, and any content blocker.');
            }
            if (res.ok) return res;
            let body = null;
            try {
                body = await res.json();
            } catch (err) {
                if (isAbort(err)) throw err;
                /* not JSON: a gateway error page */
            }
            throw this.translateError(res.status, body, res.headers.get('retry-after'));
        },

        /* Read `type` and `details.error_code`, not prose, wherever the API
         * gives a code. `status` is null for an error inside a stream. */
        translateError(status, body, retryAfter) {
            const error = (body && body.error) || {};
            const type = error.type || '';
            const text = error.message || '';
            const code = (error.details && error.details.error_code) || '';
            const said = text || (status ? `${this.label} returned error ${status}.`
                : `${this.label} returned an error.`);

            if (status === 401 || type === 'authentication_error') {
                /* a *valid* key whose organization forbids browser requests */
                if (text.startsWith('CORS requests are not allowed')) {
                    return new ChatError('browser_blocked', 'The key may be fine, but its '
                        + 'organization or workspace does not allow requests from a browser '
                        + '(zero data retention and customer-managed encryption keys both block '
                        + 'them). Use a key from an organization without those settings.');
                }
                return new ChatError('invalid_key', `${this.label} rejected that key. It may be `
                    + 'mistyped, expired or revoked.');
            }
            if (status === 402 || type === 'billing_error' || /credit balance/i.test(text)) {
                return new ChatError('out_of_credit', 'This account is out of credit, or has a '
                    + `billing problem. Add credit in the ${this.assistantLabel} Console, then try again.`);
            }
            if (code === 'enforced_spend_limit_reached' || code === 'contract_spend_limit_reached') {
                return new ChatError('spend_cap', 'This account has reached its spending limit. '
                    + `Waiting a moment will not help; see the limits in the ${this.assistantLabel} Console.`);
            }
            if (status === 403 || type === 'permission_error') {
                return new ChatError('no_access', `This key is not allowed to do that. ${said}`);
            }
            const aboutModel = /^model\b|\bmodel\b.{0,80}\b(not found|does not exist|unknown|invalid|not available|retired)\b/i;
            if (type === 'not_found_error' || status === 404
                || (status === 400 && aboutModel.test(text))) {
                return new ChatError('model_unavailable', 'That model is not available to this '
                    + 'key. Pick another one.');
            }
            if (status === 429 || type === 'rate_limit_error') {
                const wait = /^\d+$/.test(retryAfter || '') ? ` Try again in ${retryAfter} s.`
                    : ' Wait a moment and try again.';
                return new ChatError('rate_limited', `Too many requests for this account.${wait}`);
            }
            if (status === 529 || status === 503 || type === 'overloaded_error') {
                return new ChatError('overloaded', `${this.label} is overloaded right now. Try again later.`);
            }
            if (status >= 500 || type === 'api_error' || type === 'timeout_error') {
                return new ChatError('temporary', `${this.label} had a temporary problem. Try again.`);
            }
            return new ChatError('api', said);
        },

        async listModels({ key, apiVersion, signal }) {
            const models = [];
            let after = null;
            for (let page = 0; page < 20; page += 1) {
                /* `lifecycle` is an array parameter; the official SDKs send
                 * arrays with brackets */
                const query = new URLSearchParams({ limit: '1000', 'lifecycle[]': 'active' });
                if (after) query.set('after_id', after);
                const res = await this.request(`/v1/models?${query}`, {
                    headers: this.headers(key, apiVersion, false), signal,
                });
                let body;
                try {
                    body = await res.json();
                } catch (err) {
                    if (isAbort(err)) throw err;
                    throw new ChatError('api', 'The model list could not be read.');
                }
                for (const m of (Array.isArray(body.data) ? body.data : [])) {
                    if (typeof m.id !== 'string') continue;
                    if (m.lifecycle && m.lifecycle !== 'active') continue;
                    models.push(this.model(m));
                }
                if (!body.has_more || !body.last_id) break;
                after = body.last_id;
            }
            return models;
        },

        model(m) {
            const effort = (m.capabilities && m.capabilities.effort) || {};
            return {
                id: m.id,
                name: m.display_name || m.id,
                line: m.line || null,
                maxTokens: m.max_tokens > 0 ? m.max_tokens : null,
                efforts: effort.supported
                    ? Object.keys(effort).filter((k) => effort[k] && effort[k].supported === true)
                    : [],
            };
        },

        /* `thinking` and the sampling parameters are never sent: which values
         * a model accepts varies, and leaving them out is valid on all. */
        requestBody({ model, maxTokens, effort, system, messages, tools, noMoreTools }) {
            const body = {
                model,
                max_tokens: maxTokens,
                stream: true,
                messages,
                /* automatic caching: the API puts a breakpoint on the last
                 * block and moves it along, so each tool round reads the turn
                 * so far from cache and no sent message is ever edited */
                cache_control: { type: 'ephemeral' },
            };
            if (system) {
                /* tools render before system, so this caches both */
                body.system = [{ type: 'text', text: system, cache_control: { type: 'ephemeral' } }];
            }
            if (tools.length) {
                body.tools = tools.map((t) => ({
                    name: t.name, description: t.description, input_schema: t.input_schema,
                }));
                if (noMoreTools) body.tool_choice = { type: 'none' };
            }
            if (effort) body.output_config = { effort };
            return body;
        },

        async* streamReply(options) {
            const res = await this.request('/v1/messages', {
                method: 'POST',
                headers: this.headers(options.key, options.apiVersion, true),
                body: JSON.stringify(this.requestBody(options)),
                signal: options.signal,
            });
            yield* this.readStream(res);
        },

        async* readStream(res) {
            const blocks = [];
            const partialJson = [];
            const usage = { input: 0, cacheRead: 0, cacheWrite: 0, output: 0 };
            let stop = null;

            /* message_delta repeats some counts as cumulative totals, and may
             * leave others out or null */
            const count = (u) => {
                if (!u) return;
                if (u.input_tokens >= 0 && u.input_tokens !== null) usage.input = u.input_tokens;
                if (u.cache_read_input_tokens > 0) usage.cacheRead = u.cache_read_input_tokens;
                if (u.cache_creation_input_tokens > 0) usage.cacheWrite = u.cache_creation_input_tokens;
                if (u.output_tokens > 0) usage.output = u.output_tokens;
            };

            try {
                for await (const data of sseData(res.body)) {
                    let ev;
                    try {
                        ev = JSON.parse(data);
                    } catch {
                        continue;
                    }
                    if (ev.type === 'message_start') {
                        count(ev.message && ev.message.usage);
                        yield { type: 'usage', usage: { ...usage } };
                    } else if (ev.type === 'content_block_start') {
                        const block = { ...ev.content_block };
                        blocks[ev.index] = block;
                        partialJson[ev.index] = '';
                        if (block.type === 'text' && block.text) yield { type: 'text', text: block.text };
                    } else if (ev.type === 'content_block_delta') {
                        const block = blocks[ev.index];
                        const d = ev.delta || {};
                        if (!block) continue;
                        if (d.type === 'text_delta') {
                            block.text = (block.text || '') + d.text;
                            yield { type: 'text', text: d.text };
                        } else if (d.type === 'input_json_delta') {
                            partialJson[ev.index] += d.partial_json;
                        } else if (d.type === 'thinking_delta') {
                            block.thinking = (block.thinking || '') + d.thinking;
                        } else if (d.type === 'signature_delta') {
                            block.signature = (block.signature || '') + d.signature;
                        }
                    } else if (ev.type === 'content_block_stop') {
                        const block = blocks[ev.index];
                        if (block && block.type === 'tool_use') {
                            let input = null;
                            try {
                                input = partialJson[ev.index] ? JSON.parse(partialJson[ev.index])
                                    : (block.input || {});
                            } catch {
                                /* unreadable: the widget answers with an error result */
                            }
                            block.input = input || {};
                            yield { type: 'toolCall', call: { id: block.id, name: block.name, input } };
                        }
                    } else if (ev.type === 'message_delta') {
                        count(ev.usage);
                        if (ev.delta && ev.delta.stop_reason) stop = ev.delta.stop_reason;
                    } else if (ev.type === 'error') {
                        throw this.translateError(null, ev, null);
                    }
                    /* ping, message_stop and anything new: nothing to do */
                }
            } catch (err) {
                if (isAbort(err) || err instanceof ChatError) throw err;
                throw new ChatError('network', 'The connection dropped before the reply finished. Try again.');
            }
            if (!stop) {
                throw new ChatError('network', 'The connection dropped before the reply finished. Try again.');
            }

            yield { type: 'usage', usage: { ...usage } };
            const reasons = {
                end_turn: 'end', stop_sequence: 'end', tool_use: 'tools', max_tokens: 'length',
                model_context_window_exceeded: 'context', refusal: 'refusal',
            };
            yield { type: 'stop', reason: reasons[stop] || 'other', reply: blocks.filter(Boolean) };
        },

        /* `extra`, if given, goes first as a block of its own */
        userMessage: (text, extra) => ({
            role: 'user',
            content: [...(extra ? [{ type: 'text', text: extra }] : []), { type: 'text', text }],
        }),

        assistantText: (text) => ({ role: 'assistant', content: [{ type: 'text', text }] }),

        /* Blocks go back as they came, thinking included: within a turn the
         * API requires it. Only an empty text block has to go, which it would
         * reject. */
        assistantMessage(reply, { dropCalls = false } = {}) {
            return {
                role: 'assistant',
                content: reply.filter((b) => !(b.type === 'text' && !b.text)
                    && !(dropCalls && b.type === 'tool_use')),
            };
        },

        toolResults: (results) => ({
            role: 'user',
            content: results.map((r) => ({
                type: 'tool_result',
                tool_use_id: r.id,
                content: r.content,
                ...(r.isError ? { is_error: true } : {}),
            })),
        }),

        /* Thinking blocks are tied to the exact conversation before them, and
         * history gets trimmed, so a completed turn keeps none of them. */
        finalizeTurn: (messages) => messages
            .map((m) => (m.role === 'assistant' ? {
                ...m,
                content: m.content.filter((b) => b.type !== 'thinking' && b.type !== 'redacted_thinking'),
            } : m))
            .filter((m) => m.content.length > 0),
    };

    const provider = anthropicProvider;

    /* ---------- config ---------- */

    const given = window.ClaudeChatConfig || {};
    const positive = (v, fallback) => (Number.isFinite(v) && v > 0 ? Math.floor(v) : fallback);

    const cfg = {
        title: given.title || 'Chat',
        greeting: given.greeting || '',
        systemPrompt: given.systemPrompt || 'You are a helpful assistant on this website.',
        contextUrl: given.contextUrl || '',
        timeZone: given.timeZone || undefined,
        preferredLine: given.preferredLine === undefined ? 'haiku' : given.preferredLine,
        allowedLines: given.allowedLines === undefined ? ['haiku', 'sonnet', 'opus'] : given.allowedLines,
        maxTokens: positive(given.maxTokens, 4096),
        effort: given.effort === undefined ? 'low' : given.effort,
        maxHistory: positive(given.maxHistory, 20),
        tools: Array.isArray(given.tools) ? given.tools : [],
        /* [{id, label, description}]; a tool joins one with `group: id` */
        toolGroups: Array.isArray(given.toolGroups)
            ? given.toolGroups.filter((g) => g && typeof g.id === 'string' && typeof g.label === 'string') : [],
        /* `## ` sections of the context file the visitor may not turn off */
        lockedSections: Array.isArray(given.lockedSections) ? given.lockedSections : [],
        /* async ({signal}) -> {label, text} | null: what the visitor has open */
        pageContext: typeof given.pageContext === 'function' ? given.pageContext : null,
        maxInstructions: positive(given.maxInstructions, 2000),
        maxToolRounds: positive(given.maxToolRounds, 4),
        maxToolCalls: positive(given.maxToolCalls, 6),       // per round
        maxToolChars: positive(given.maxToolChars, 20000),   // per result
        keyNotes: Array.isArray(given.keyNotes) ? given.keyNotes : [],
        position: given.position === 'bottom-left' ? 'bottom-left' : 'bottom-right',
        accent: given.accent || '',
        apiVersion: given.apiVersion || '',
    };

    /* Turns whose lookups are sent again word for word. Older ones shrink to
     * the question and the answer. */
    const RAW_TURNS = 2;

    /* ---------- storage ----------
     *
     * The key sits in sessionStorage unless the visitor asked to be
     * remembered, and then for 30 days. Any access can throw (private
     * windows, blocked site data), and the widget works without it. The
     * visitor's context settings are kept in localStorage, key or no key.
     */

    const KEY = 'claude-chat:key';
    const MODELS = 'claude-chat:models';
    const CHOICE = 'claude-chat:model';
    const SETTINGS = 'claude-chat:settings';
    const KEY_LIFETIME_MS = 30 * 24 * 60 * 60 * 1000;

    function read(area, name) {
        try {
            return window[area].getItem(name);
        } catch {
            return null;
        }
    }

    function write(area, name, value) {
        try {
            window[area].setItem(name, value);
        } catch {
            /* not stored: it lasts as long as the page does */
        }
    }

    function remove(area, name) {
        try {
            window[area].removeItem(name);
        } catch {
            /* nothing to remove */
        }
    }

    function parse(text) {
        try {
            return JSON.parse(text);
        } catch {
            return null;
        }
    }

    function storedKey() {
        const session = read('sessionStorage', KEY);
        if (session) return session;
        const saved = parse(read('localStorage', KEY));
        if (!saved) return null;
        const age = Date.now() - saved.savedAt;
        if (typeof saved.key === 'string' && saved.key && age >= 0 && age < KEY_LIFETIME_MS) return saved.key;
        remove('localStorage', KEY);
        return null;
    }

    function storeKey(key, rememberIt) {
        dropKey();
        if (rememberIt) write('localStorage', KEY, JSON.stringify({ key, savedAt: Date.now() }));
        else write('sessionStorage', KEY, key);
    }

    function dropKey() {
        remove('sessionStorage', KEY);
        remove('localStorage', KEY);
    }

    /* What is *off* is stored, so a group or section added later starts on. */
    function storedSettings() {
        const saved = parse(read('localStorage', SETTINGS));
        const s = saved && typeof saved === 'object' ? saved : {};
        const strings = (v) => (Array.isArray(v) ? v.filter((x) => typeof x === 'string') : []);
        return {
            offGroups: strings(s.offGroups),
            offSections: strings(s.offSections),
            page: s.page !== false,
            instructions: typeof s.instructions === 'string' ? s.instructions.slice(0, cfg.maxInstructions) : '',
        };
    }

    function storedModels() {
        const list = parse(read('sessionStorage', MODELS));
        return Array.isArray(list) && list.length
            && list.every((m) => m && typeof m.id === 'string' && Array.isArray(m.efforts)) ? list : null;
    }

    /* ---------- DOM ---------- */

    function h(tag, attrs, ...children) {
        const node = document.createElement(tag);
        for (const [k, v] of Object.entries(attrs || {})) {
            if (v === null || v === undefined || v === false) continue;
            if (k === 'text') node.textContent = v;
            else if (k === 'class') node.className = v;
            else if (k.startsWith('on')) node.addEventListener(k.slice(2), v);
            else node.setAttribute(k, v === true ? '' : String(v));
        }
        node.append(...children.flat().filter((c) => c !== null && c !== undefined && c !== false));
        return node;
    }

    /* The colours are the page's own custom properties, which inherit through
     * the shadow boundary, so the widget follows the site's theme. The panel
     * and the launcher float over the page, so they sit on --raised, inside a
     * --frame edge and a --shadow darker than the page: on the site's dark
     * background neither a grey border nor a black shadow would show. What the
     * visitor types into sits inset, on the page's own --bg. */
    const CSS = `
:host {
    all: initial;
    --cc-accent: var(--prompt, #7ee787);
    --cc-surface: var(--raised, #161b22);
    --cc-inset: var(--bg, #0d1117);
    --cc-fg: var(--fg, #c9d1d9);
    --cc-muted: var(--muted, #8b949e);
    --cc-link: var(--link, #79c0ff);
    --cc-rule: var(--rule, #21262d);
    --cc-frame: var(--frame, color-mix(in srgb, var(--cc-accent) 50%, var(--cc-surface)));
    --cc-shadow: var(--shadow, #010409);
    --cc-err: var(--err, #ff7b72);
    --cc-focus: var(--focus, #f0883e);
}
*, *::before, *::after { box-sizing: border-box; }
[hidden] { display: none !important; }
.launcher, .panel {
    position: fixed;
    z-index: 1000;
    font: 15px/1.5 ui-monospace, SFMono-Regular, Menlo, Consolas, "DejaVu Sans Mono", monospace;
    color: var(--cc-fg);
    background: var(--cc-surface);
    border: 1px solid var(--cc-frame);
    box-shadow: 0 1rem 3rem var(--cc-shadow), 0 .2rem .6rem var(--cc-shadow);
}
.launcher {
    bottom: 1rem;
    padding: .55rem 1rem;
    color: var(--cc-accent);
    border-color: var(--cc-accent);
    font-weight: 700;
    box-shadow: 0 .4rem 1.2rem var(--cc-shadow);
    cursor: pointer;
}
.launcher:hover { background: var(--cc-inset); }
.glyph { margin-right: 1ch; }
.right { right: 1rem; }
.left { left: 1rem; }
.panel {
    bottom: 1rem;
    display: flex;
    flex-direction: column;
    width: 27rem;
    max-width: calc(100vw - 2rem);
    height: 40rem;
    max-height: calc(100vh - 2rem);
    max-height: calc(100dvh - 2rem);
    border-top: 2px solid var(--cc-accent);
    /* the second line is dropped where display cannot transition: those
     * browsers fade nothing out, but still fade in */
    transition: opacity .15s ease-out, transform .15s ease-out;
    transition: opacity .15s ease-out, transform .15s ease-out, display .15s allow-discrete;
}
.panel[hidden] { opacity: 0; transform: translateY(.5rem); pointer-events: none; }
@starting-style {
    .panel:not([hidden]) { opacity: 0; transform: translateY(.5rem); }
}
button, input, select, textarea { font: inherit; color: inherit; }
:focus-visible { outline: 2px solid var(--cc-focus); outline-offset: 1px; }
a { color: var(--cc-link); }
header {
    position: relative;
    display: flex;
    align-items: center;
    gap: .4rem;
    padding: .35rem .4rem .35rem .9rem;
    background: var(--cc-inset);
    border-bottom: 1px solid var(--cc-frame);
}
h2 {
    flex: 1;
    min-width: 0;
    margin: 0;
    font: inherit;
    font-weight: 700;
    color: var(--cc-accent);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
}
.icon {
    min-width: 2rem;
    height: 2rem;
    padding: 0 .4rem;
    border: 1px solid transparent;
    background: none;
    color: var(--cc-muted);
    font-size: 1.15em;
    line-height: 1;
    cursor: pointer;
}
.icon:hover, .icon[aria-expanded="true"] { color: var(--cc-fg); border-color: var(--cc-rule); }
.more { position: relative; display: flex; }
.menu {
    position: absolute;
    top: calc(100% + .35rem);
    right: 0;
    z-index: 2;
    display: flex;
    flex-direction: column;
    min-width: 13rem;
    padding: .3rem 0;
    background: var(--cc-surface);
    border: 1px solid var(--cc-frame);
    box-shadow: 0 .5rem 1.5rem var(--cc-shadow);
}
.item {
    padding: .45rem .9rem;
    border: 0;
    background: none;
    text-align: left;
    white-space: nowrap;
    cursor: pointer;
}
.item:hover { background: var(--cc-inset); color: var(--cc-link); }
.item:disabled { background: none; color: var(--cc-muted); cursor: default; }
.plain {
    padding: 0;
    border: 0;
    background: none;
    color: var(--cc-link);
    cursor: pointer;
}
.plain:hover { text-decoration: underline; }
.view { flex: 1; min-height: 0; display: flex; flex-direction: column; }
.about, .form, .loading { display: flex; flex-direction: column; padding: .9rem; gap: .8rem; }
/* The notes scroll and the form stays put. Where even the form will not fit
 * (a tiny window, a huge root font) the whole screen scrolls instead. */
.key { overflow-y: auto; }
.about { flex: 1 1 auto; min-height: 4em; overflow-y: auto; }
.form { flex: none; padding-top: .8rem; border-top: 1px solid var(--cc-rule); gap: .7rem; }
.key p, .key ul, .loading p { margin: 0; }
.key ul { padding-left: 1.2rem; }
.key li { margin-bottom: .35rem; }
.field { display: flex; flex-direction: column; gap: .25rem; }
.check { display: flex; gap: .5rem; align-items: baseline; }
input[type="checkbox"] { accent-color: var(--cc-accent); }
.muted { color: var(--cc-muted); }
.error { color: var(--cc-err); }
input[type="password"], input[type="text"], select {
    width: 100%;
    min-width: 0;
    padding: .35rem .5rem;
    border: 1px solid var(--cc-frame);
    background: var(--cc-inset);
}
option { background: var(--cc-inset); color: var(--cc-fg); }
.go {
    padding: .35rem .9rem;
    border: 1px solid var(--cc-accent);
    background: var(--cc-accent);
    color: var(--cc-inset);
    font-weight: 700;
    cursor: pointer;
}
.go:hover { text-decoration: underline; }
.go.stop { background: none; color: var(--cc-err); border-color: var(--cc-err); }
.go:disabled { background: none; color: var(--cc-muted); border-color: var(--cc-rule); cursor: default; text-decoration: none; }
.bar {
    display: flex;
    align-items: center;
    gap: .8rem;
    padding: .5rem .9rem;
    border-bottom: 1px solid var(--cc-rule);
}
.bar > div { flex: 1; min-width: 0; }
.bar .plain { white-space: nowrap; }
.log {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    padding: .9rem;
    scrollbar-width: thin;
    scrollbar-color: var(--cc-rule) transparent;
}
.log > * { margin: 0 0 .7rem; overflow-wrap: anywhere; }
/* A transcript: each line hangs off its speaker. The label is generated
 * content from data-who, so a message stays one text node. */
.msg { position: relative; padding-left: 9ch; white-space: pre-wrap; }
.msg::before {
    content: attr(data-who) " ›";
    position: absolute;
    top: 0;
    left: 0;
    font-weight: 700;
    color: var(--cc-accent);
}
.msg.user::before { color: var(--cc-link); }
.msg.user:not(:first-child) { margin-top: 1.4rem; }
.msg.failed { opacity: .55; }
/* the smaller type is divided out, so these line up with the messages' text */
.lookup { padding-left: calc(9ch / .87); font-size: .87em; color: var(--cc-muted); }
.lookup::before { content: "· "; }
.note { padding-left: calc(9ch / .93); font-size: .93em; color: var(--cc-muted); }
.note.error { color: var(--cc-err); }
.thinking::after {
    content: "▋";
    content: "▋" / "";
    margin-left: .4ch;
    color: var(--cc-accent);
    animation: cc-blink 1s steps(1) infinite;
}
@keyframes cc-blink { 50% { opacity: 0; } }
.compose {
    display: flex;
    gap: .5rem;
    align-items: flex-end;
    margin: .6rem .9rem .5rem;
    padding: .3rem .3rem .3rem .7rem;
    background: var(--cc-inset);
    border: 1px solid var(--cc-frame);
}
/* the box, not the bare textarea inside it, shows where the focus is */
.compose:focus-within { border-color: var(--cc-accent); box-shadow: 0 0 0 1px var(--cc-accent); }
.compose textarea:focus-visible { outline: none; }
.prompt { align-self: flex-start; padding: .3rem 0; color: var(--cc-accent); font-weight: 700; }
textarea {
    flex: 1;
    min-width: 0;
    max-height: 10rem;
    padding: .3rem 0;
    border: 0;
    background: none;
    resize: none;
    caret-color: var(--cc-accent);
}
.hint, footer { margin: 0; padding: 0 .9rem .55rem; font-size: .8em; color: var(--cc-muted); }
footer:empty { display: none; }
/* the settings: the choices scroll, the save button stays put */
.bar h3 { flex: 1; min-width: 0; margin: 0; font: inherit; font-weight: 700; }
.choices {
    flex: 1;
    min-height: 0;
    overflow-y: auto;
    display: flex;
    flex-direction: column;
    gap: 1.3rem;
    padding: .9rem;
    scrollbar-width: thin;
    scrollbar-color: var(--cc-rule) transparent;
}
.group { display: flex; flex-direction: column; gap: .45rem; }
.group p { margin: 0; }
.legend { font-weight: 700; color: var(--cc-accent); }
.small { font-size: .87em; }
.check label { min-width: 0; overflow-wrap: anywhere; }
textarea.box {
    flex: none;
    width: 100%;
    min-height: 7rem;
    max-height: none;
    padding: .35rem .5rem;
    border: 1px solid var(--cc-frame);
    background: var(--cc-inset);
    resize: vertical;
}
.actions {
    flex: none;
    display: flex;
    align-items: center;
    gap: .8rem;
    padding: .6rem .9rem;
    border-top: 1px solid var(--cc-rule);
}
@media (max-width: 30rem), (max-height: 26rem) {
    .panel {
        inset: 0;
        width: auto;
        max-width: none;
        height: auto;
        max-height: none;
        border-width: 2px 0 0;
        box-shadow: none;
    }
    .launcher, .panel { font-size: 16px; }
    textarea { max-height: 40vh; }
}
/* too narrow to hang the lines: the speaker goes above instead */
@media (max-width: 30rem) {
    .msg, .lookup, .note { padding-left: 0; }
    .msg::before { position: static; display: block; }
}
@media (prefers-reduced-motion: reduce) {
    .panel { transition: none; }
    .thinking::after { animation: none; }
}
@media print { .launcher, .panel { display: none; } }
`;

    const host = document.createElement('div');
    host.id = 'claude-chat';
    const root = host.attachShadow({ mode: 'open' });
    try {
        const sheet = new CSSStyleSheet();
        sheet.replaceSync(CSS);
        root.adoptedStyleSheets = [sheet];
    } catch {
        root.append(h('style', { text: CSS }));
    }
    if (cfg.accent) host.style.setProperty('--cc-accent', cfg.accent);

    const side = cfg.position === 'bottom-left' ? 'left' : 'right';

    /* a terminal prompt in front of the title; not part of its name */
    const glyph = () => h('span', { class: 'glyph', 'aria-hidden': 'true', text: '>_' });

    const launcher = h('button', {
        type: 'button', class: `launcher ${side}`, 'aria-expanded': 'false',
        onclick: () => openPanel(),
    }, glyph(), cfg.title);

    /* The rarely needed actions, behind ⋯. A disclosure rather than an ARIA
     * menu: the items are plain buttons, reached with Tab. */
    const settingsButton = h('button', {
        type: 'button', class: 'item', text: 'Context & instructions',
        onclick: () => {
            closeMenu(false);
            openSettings();
        },
    });
    const refreshButton = h('button', {
        type: 'button', class: 'item', text: 'Refresh models',
        onclick: () => {
            closeMenu(false);
            refreshModels();
        },
    });
    const forgetButton = h('button', {
        type: 'button', class: 'item', text: 'Forget key',
        onclick: () => {
            closeMenu(false);
            forgetKey();
        },
    });
    const menu = h('div', { class: 'menu', id: 'cc-menu', hidden: true },
        settingsButton, refreshButton, forgetButton);
    const menuButton = h('button', {
        type: 'button', class: 'icon', text: '⋯', 'aria-label': 'More options',
        'aria-expanded': 'false', 'aria-controls': 'cc-menu', hidden: true,
        onclick: () => (menu.hidden ? openMenu() : closeMenu(true)),
    });
    const more = h('div', { class: 'more' }, menuButton, menu);
    const closeButton = h('button', {
        type: 'button', class: 'icon', 'aria-label': 'Close chat', text: '×', onclick: () => closePanel(),
    });

    /* the key screen */
    const keyError = h('p', { class: 'error', role: 'alert', hidden: true });
    const keyInput = h('input', {
        type: 'password', id: 'cc-key', autocomplete: 'off', spellcheck: 'false',
        placeholder: provider.keyHint,
        onkeydown: (ev) => {
            if (ev.key === 'Enter' && !ev.isComposing) submitKey();
        },
    });
    const rememberBox = h('input', { type: 'checkbox', id: 'cc-remember' });
    const startButton = h('button', { type: 'button', class: 'go', text: 'Start', onclick: () => submitKey() });
    const keyView = h('div', { class: 'view key', hidden: true }, h('div', { class: 'about' },
        h('p', { text: `Chat with ${provider.assistantLabel} using your own ${provider.label} API key. You pay `
            + `${provider.label} for what you use.` }),
        h('ul', {},
            h('li', { text: `The key is yours. Messages go from your browser straight to ${provider.label}; `
                + 'this site never sees the key or the conversation.' }),
            h('li', {}, 'You get a key from the ',
                h('a', { href: provider.keyUrl, target: '_blank', rel: 'noopener noreferrer',
                    text: `${provider.assistantLabel} Console` }),
                `. A ${provider.assistantLabel}.ai subscription does not come with one.`),
            h('li', { text: 'Use a separate Console workspace with a low spend limit, and create the key '
                + 'in that workspace rather than for the whole organization.' }),
            cfg.keyNotes.map((text) => h('li', { text })))),
    /* the form stays in view however long the notes above it run */
    h('div', { class: 'form' },
        h('div', { class: 'field' }, h('label', { for: 'cc-key', text: 'API key' }), keyInput),
        h('div', { class: 'check' }, rememberBox,
            h('label', { for: 'cc-remember' }, 'Remember on this device ',
                h('span', { class: 'muted', text: '(for 30 days; otherwise until this tab closes)' }))),
        keyError,
        h('div', {}, startButton)));

    const loadingView = h('div', { class: 'view loading', hidden: true },
        h('p', { class: 'muted', role: 'status', text: 'Loading models…' }));

    /* the chat */
    const modelSelect = h('select', {
        'aria-label': 'Model', onchange: () => write('localStorage', CHOICE, modelSelect.value),
    });
    const modelInput = h('input', {
        type: 'text', 'aria-label': 'Model ID', placeholder: 'model ID', spellcheck: 'false',
        autocomplete: 'off', hidden: true,
        onchange: () => write('localStorage', CHOICE, modelInput.value.trim()),
    });
    const clearButton = h('button', { type: 'button', class: 'plain', text: 'New chat', onclick: () => clearChat() });
    const log = h('div', { class: 'log', role: 'log', 'aria-live': 'polite', tabindex: '0' });
    const input = h('textarea', {
        'aria-label': 'Message', placeholder: 'Ask a question', rows: '1',
        oninput: () => fitInput(),
        onkeydown: (ev) => {
            /* Enter also confirms an IME composition, which is not a send */
            if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
                ev.preventDefault();
                if (!busy) send();
            }
        },
    });
    const sendButton = h('button', {
        type: 'button', class: 'go', text: 'Send', onclick: () => (busy ? stop() : send()),
    });
    /* until the first question of a conversation; the token count follows */
    const hint = h('p', { class: 'hint', text: 'Enter sends · Shift+Enter: new line' });
    const footer = h('footer', { 'aria-label': 'Token usage' });
    const chatView = h('div', { class: 'view', hidden: true },
        h('div', { class: 'bar' }, h('div', {}, modelSelect, modelInput), clearButton),
        log,
        h('div', { class: 'compose' }, h('span', { class: 'prompt', 'aria-hidden': 'true', text: '›' }),
            input, sendButton),
        hint,
        footer);

    /* the settings: what goes with each question, besides the question */
    const choice = (id, box, label, note) => h('div', { class: 'check' }, box,
        h('label', { for: id }, label, note ? h('span', { class: 'muted', text: ` ${note}` }) : null));

    const groupBoxes = cfg.toolGroups.map((g, i) => ({
        id: g.id, box: h('input', { type: 'checkbox', id: `cc-group-${i}` }),
    }));
    const lookupChoices = cfg.toolGroups.length ? h('div', {
        class: 'group', role: 'group', 'aria-labelledby': 'cc-lookups',
    },
    h('p', { class: 'legend', id: 'cc-lookups', text: 'Lookups' }),
    h('p', { class: 'muted small', text: `What ${provider.assistantLabel} may look up to answer. `
        + 'Each one left off is a kind of question it cannot answer.' }),
    cfg.toolGroups.map((g, i) => choice(groupBoxes[i].box.id, groupBoxes[i].box, g.label,
        g.description ? `· ${g.description}` : ''))) : null;

    let noteBoxes = null;           // null until the context file is read
    const noteList = h('div', { class: 'group' });
    const noteChoices = cfg.contextUrl ? h('div', {
        class: 'group', role: 'group', 'aria-labelledby': 'cc-notes',
    },
    h('p', { class: 'legend', id: 'cc-notes', text: 'Notes about this site' }),
    h('p', { class: 'muted small', text: `What ${provider.assistantLabel} is told about this site at the `
        + 'start of each chat.' }),
    noteList) : null;

    const pageBox = h('input', { type: 'checkbox', id: 'cc-page' });
    const pageNow = h('p', { class: 'muted small' });
    const pageChoices = cfg.pageContext ? h('div', {
        class: 'group', role: 'group', 'aria-labelledby': 'cc-page-title',
    },
    h('p', { class: 'legend', id: 'cc-page-title', text: 'The page you are on' }),
    choice('cc-page', pageBox, 'Send what this page shows with your questions'),
    pageNow) : null;

    const instructionsCount = h('p', { class: 'muted small' });
    const countInstructions = () => {
        instructionsCount.textContent = `${instructionsInput.value.length} / ${cfg.maxInstructions}`;
    };
    const instructionsInput = h('textarea', {
        class: 'box', id: 'cc-instructions', rows: '5', maxlength: String(cfg.maxInstructions),
        placeholder: 'For example: Answer in English. Keep it short.',
        oninput: () => countInstructions(),
    });
    const instructionChoices = h('div', { class: 'group' },
        h('label', { class: 'legend', for: 'cc-instructions', text: 'Your instructions' }),
        h('p', { class: 'muted small', text: 'Sent with each chat, after this site\'s own rules, '
            + 'which come first.' }),
        instructionsInput,
        instructionsCount);

    const saveButton = h('button', { type: 'button', class: 'go', onclick: () => saveSettings() });
    const settingsView = h('div', { class: 'view', hidden: true },
        h('div', { class: 'bar' },
            h('button', { type: 'button', class: 'plain', text: '← Back', onclick: () => show(chatView) }),
            h('h3', { text: 'Context & instructions' })),
        h('div', { class: 'choices' }, lookupChoices, noteChoices, pageChoices, instructionChoices),
        h('div', { class: 'actions' }, saveButton));

    const panel = h('section', {
        class: `panel ${side}`, role: 'dialog', 'aria-label': cfg.title, hidden: true,
        onkeydown: (ev) => {
            if (ev.key !== 'Escape' || ev.isComposing) return;
            if (!menu.hidden) closeMenu(true);
            else if (view === settingsView) show(chatView);
            else closePanel();
        },
    },
    h('header', {}, h('h2', {}, glyph(), cfg.title), more, closeButton),
    keyView, loadingView, chatView, settingsView);

    root.append(launcher, panel);

    /* a press anywhere but the menu and its button closes the menu */
    document.addEventListener('pointerdown', (ev) => {
        if (!menu.hidden && !ev.composedPath().includes(more)) closeMenu(false);
    });

    /* ---------- state ---------- */

    let key = null;
    let models = [];            // the allowed ones, in API order
    let manual = false;         // no list: the model ID is typed
    let turns = [];             // completed: {question, answer, messages, page}
    let setup = null;           // frozen while a conversation lasts: {system, tools, page}
    let settings = storedSettings();
    let view = null;            // the view showing, or last shown
    let filling = 0;            // only the latest opening of the settings may fill them
    let context = null;         // the context file, as a promise
    let busy = null;            // the AbortController of the turn in flight
    let loading = 0;            // only the latest model-list load may land
    const spent = { input: 0, cacheRead: 0, cacheWrite: 0, output: 0 };

    /* ---------- panel ---------- */

    function show(next) {
        const back = view === settingsView && next === chatView;
        view = next;
        for (const v of [keyView, loadingView, chatView, settingsView]) v.hidden = v !== next;
        if (next !== settingsView) filling += 1;    // a late fill would land nowhere
        /* the items need a key; a refresh while the list first loads would
         * strand the loading screen */
        menuButton.hidden = next === keyView || next === settingsView;
        refreshButton.hidden = next !== chatView;
        settingsButton.hidden = next !== chatView;
        if (next === keyView || next === settingsView) closeMenu(false);
        if (panel.hidden) return;
        if (next === keyView) keyInput.focus();
        else if (next === settingsView) settingsView.querySelector('button').focus();
        else if (next === chatView) {
            fitInput();
            if (back) menuButton.focus();
            else input.focus();
        }
    }

    function openMenu() {
        menu.hidden = false;
        menuButton.setAttribute('aria-expanded', 'true');
    }

    function closeMenu(refocus) {
        if (menu.hidden) return;
        menu.hidden = true;
        menuButton.setAttribute('aria-expanded', 'false');
        if (refocus) menuButton.focus();
    }

    /* The message box grows with what is typed, up to its CSS max-height.
     * Hidden, it has no height to measure: it falls back to its one row. */
    function fitInput() {
        input.style.height = 'auto';
        input.style.height = input.scrollHeight ? `${input.scrollHeight}px` : '';
    }

    function openPanel() {
        panel.hidden = false;
        launcher.hidden = true;
        launcher.setAttribute('aria-expanded', 'true');
        if (key) {
            /* unsaved settings are dropped with the panel */
            show(view === settingsView ? chatView : view);
            return;
        }
        const saved = storedKey();
        if (saved) enter(saved);
        else showKeyScreen('');
    }

    function closePanel() {
        closeMenu(false);
        panel.hidden = true;
        launcher.hidden = false;
        launcher.setAttribute('aria-expanded', 'false');
        launcher.focus();
    }

    /* ---------- the key ---------- */

    function showKeyScreen(error) {
        keyError.textContent = error;
        keyError.hidden = !error;
        startButton.disabled = false;
        show(keyView);
    }

    async function submitKey() {
        const typed = keyInput.value.trim();
        if (startButton.disabled) return;
        if (!/^[\x21-\x7e]+$/.test(typed)) {
            showKeyScreen(typed ? 'That does not look like an API key.' : 'Enter your API key first.');
            return;
        }
        startButton.disabled = true;
        remove('sessionStorage', MODELS);
        /* stored only once the provider has not refused it */
        await enter(typed, () => {
            storeKey(typed, rememberBox.checked);
            keyInput.value = '';
        });
    }

    function leave(error) {
        if (busy) busy.abort();
        loading += 1;
        key = null;
        models = [];
        dropKey();
        remove('sessionStorage', MODELS);
        showKeyScreen(error);
    }

    function forgetKey() {
        leave('');
        keyInput.value = '';
        clearChat();
    }

    /* ---------- models ---------- */

    async function enter(candidate, onAccepted) {
        const mine = (loading += 1);
        key = candidate;
        const cached = storedModels();
        if (cached) {
            useModels(cached);
            enterChat();
            return;
        }
        show(loadingView);
        try {
            const list = await provider.listModels({ key: candidate, apiVersion: cfg.apiVersion });
            if (mine !== loading) return;
            if (onAccepted) onAccepted();
            write('sessionStorage', MODELS, JSON.stringify(list));
            useModels(list);
            enterChat();
        } catch (err) {
            if (mine !== loading) return;
            if (err.kind === 'invalid_key') {
                leave(err.message);
            } else if (err.kind === 'browser_blocked') {
                key = null;         // nothing wrong with it: leave any stored copy
                showKeyScreen(err.message);
            } else {
                if (onAccepted) onAccepted();
                useManual();
                enterChat();
                addNote(`${readable(err)} The model list could not be loaded: type a model ID above, `
                    + 'or try again with Refresh models in the ⋯ menu.', true);
            }
        }
    }

    function enterChat() {
        show(chatView);
        if (!log.childElementCount && cfg.greeting) addBubble('assistant', cfg.greeting);
    }

    function useModels(list) {
        models = cfg.allowedLines === null ? list : list.filter((m) => cfg.allowedLines.includes(m.line));
        if (!models.length) {
            useManual();
            addNote('This key has no model this site lists. Type a model ID above.', true);
            return;
        }
        manual = false;
        modelSelect.replaceChildren(...models.map((m) => h('option', { value: m.id, text: m.name })));
        const chosen = read('localStorage', CHOICE);
        const fallback = models.find((m) => m.line === cfg.preferredLine) || models[0];
        modelSelect.value = (models.find((m) => m.id === chosen) || fallback).id;
        modelSelect.hidden = false;
        modelInput.hidden = true;
    }

    function useManual() {
        manual = true;
        models = [];
        modelSelect.hidden = true;
        modelInput.hidden = false;
        modelInput.value = read('localStorage', CHOICE) || '';
    }

    async function refreshModels() {
        const mine = (loading += 1);
        remove('sessionStorage', MODELS);
        refreshButton.disabled = true;
        try {
            const list = await provider.listModels({ key, apiVersion: cfg.apiVersion });
            if (mine !== loading) return;
            write('sessionStorage', MODELS, JSON.stringify(list));
            useModels(list);
        } catch (err) {
            if (mine !== loading) return;
            if (err.kind === 'invalid_key') leave(err.message);
            else addNote(`${readable(err)} The model list could not be refreshed.`, true);
        } finally {
            refreshButton.disabled = false;
        }
    }

    /* ---------- settings ----------
     *
     * The form is filled from the saved settings each time it opens, so
     * leaving it any way but Save drops what was changed. Properties, not
     * attributes: a box once clicked no longer follows `checked`.
     */

    const tokens = (text) => `≈ ${Math.max(10, Math.round(text.length / 40) * 10).toLocaleString('en')} tokens`;

    function openSettings() {
        show(settingsView);
        const mine = (filling += 1);
        const still = () => mine === filling;

        for (const g of groupBoxes) g.box.checked = !settings.offGroups.includes(g.id);
        pageBox.checked = settings.page;
        instructionsInput.value = settings.instructions;
        countInstructions();
        saveButton.textContent = setup || busy ? 'Save & start new chat' : 'Save';

        if (noteChoices) {
            noteBoxes = null;
            noteList.replaceChildren(h('p', { class: 'muted small', text: 'Loading…' }));
            loadContext().then((text) => {
                if (!still()) return;
                noteBoxes = noteSections(text).sections.map((x, i) => ({
                    ...x, box: h('input', { type: 'checkbox', id: `cc-note-${i}`, disabled: x.locked }),
                }));
                noteList.replaceChildren(...noteBoxes.map((x) => choice(x.box.id, x.box, x.title,
                    x.locked ? '· always sent' : `· ${tokens(x.body)}`)));
                for (const x of noteBoxes) x.box.checked = x.locked || !settings.offSections.includes(x.slug);
            }, () => {
                if (still()) {
                    noteList.replaceChildren(h('p', { class: 'muted small',
                        text: 'The notes did not load, so they cannot be chosen now.' }));
                }
            });
        }

        if (pageChoices) {
            pageNow.textContent = 'Reading this page…';
            const controller = new AbortController();
            Promise.resolve().then(() => readPage(controller.signal)).then((page) => {
                if (still()) {
                    pageNow.textContent = page ? `Now: ${page.label}, ${tokens(page.block)}.`
                        : 'This page has nothing to send.';
                }
            }, (err) => {
                if (still()) {
                    pageNow.textContent = err && err.tooLarge ? 'This page holds too much to send.'
                        : 'This page could not be read, so it will not be sent.';
                }
            });
        }
    }

    function saveSettings() {
        const next = {
            offGroups: groupBoxes.filter((g) => !g.box.checked).map((g) => g.id),
            offSections: noteBoxes ? noteBoxes.filter((x) => !x.box.checked).map((x) => x.slug)
                : settings.offSections,
            page: pageChoices ? pageBox.checked : settings.page,
            instructions: instructionsInput.value.trim().slice(0, cfg.maxInstructions),
        };
        settings = next;
        write('localStorage', SETTINGS, JSON.stringify(next));
        show(chatView);
        /* a conversation keeps what it started with (see buildSystem), so
         * the button said a new one starts */
        if (setup || busy) clearChat();
        input.focus();
    }

    /* ---------- the log ---------- */

    const nearEnd = () => log.scrollHeight - log.scrollTop - log.clientHeight < 60;

    function append(node) {
        const follow = nearEnd();
        log.append(node);
        if (follow) log.scrollTop = log.scrollHeight;
        return node;
    }

    /* the speaker's label is CSS generated from data-who: a message stays a
     * single text node */
    const addBubble = (role, text) => append(h('div', {
        class: `msg ${role}`, 'data-who': role === 'user' ? 'you' : provider.assistantLabel.toLowerCase(), text,
    }));

    const addNote = (text, isError) => append(
        h('p', { class: isError ? 'note error' : 'note', role: isError ? 'alert' : null, text }));

    /* a lookup line, linked to the page showing the same data */
    function addLookup(label, href) {
        const line = h('p', { class: 'lookup', text: label });
        if (typeof href === 'string' && /^\/(?!\/)/.test(href)) {
            line.append(' ', h('a', { href, target: '_blank', rel: 'noopener', text: 'see the page' }));
        }
        append(line);
    }

    function showUsage(turn) {
        const n = (v) => v.toLocaleString('en');
        const line = (u) => {
            const all = u.input + u.cacheRead + u.cacheWrite;
            const cached = u.cacheRead || u.cacheWrite
                ? ` (${n(u.cacheRead)} from cache, ${n(u.cacheWrite)} written to it)` : '';
            return `${n(all)} in${cached}, ${n(u.output)} out`;
        };
        footer.textContent = `Tokens, last question: ${line(turn)}. This chat: ${line(spent)}.`;
    }

    function clearChat() {
        if (busy) {
            busy.abort();
            setBusy(null);      // detached: it may not touch the new chat
        }
        turns = [];
        setup = null;
        for (const k of Object.keys(spent)) spent[k] = 0;
        footer.textContent = '';
        hint.hidden = false;
        log.replaceChildren();
        if (key && cfg.greeting) addBubble('assistant', cfg.greeting);
    }

    /* ---------- what gets sent ---------- */

    function loadContext() {
        if (!cfg.contextUrl) return Promise.resolve('');
        if (!context) {
            context = fetch(cfg.contextUrl).then((res) => {
                if (!res.ok) throw new Error(`${res.status} — ${cfg.contextUrl}`);
                return res.text();
            });
            context.catch(() => {
                context = null;     // a later conversation may try again
            });
        }
        return context;
    }

    /* The context file's `## ` sections. What comes before the first one is
     * always sent, and so are the locked ones. */
    function noteSections(text) {
        const parts = text.split(/^(?=## )/m);
        const head = parts[0].startsWith('## ') ? '' : parts.shift();
        return {
            head,
            sections: parts.map((body) => {
                const title = body.split(/\r?\n/, 1)[0].slice(3).trim();
                const slug = title.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '');
                return { title, slug, body, locked: cfg.lockedSections.includes(slug) };
            }),
        };
    }

    function keptNotes(text, off) {
        const { head, sections } = noteSections(text);
        return [head, ...sections.filter((x) => x.locked || !off.includes(x.slug)).map((x) => x.body)]
            .join('').trim();
    }

    function activeTools(chosen) {
        const off = new Set(chosen.offGroups.filter((id) => cfg.toolGroups.some((g) => g.id === id)));
        return cfg.tools.filter((t) => !off.has(t.group));
    }

    /* Built once per conversation, from the settings of the moment. A date
     * rather than a time, and frozen: a prompt that changes mid-conversation
     * is never read from cache. The site's own prompt comes first, and
     * nothing the visitor sets can take it out. */
    async function buildSystem(chosen) {
        let site = '';
        try {
            site = await loadContext();
        } catch (err) {
            console.warn('claude-chat: the context file did not load', err);
            addNote('The notes about this site did not load, so answers about it may be less reliable.', false);
        }
        const notes = site && keptNotes(site, chosen.offSections);
        const off = cfg.toolGroups.filter((g) => chosen.offGroups.includes(g.id)).map((g) => g.label);
        const today = new Intl.DateTimeFormat('sv-SE', { timeZone: cfg.timeZone }).format(new Date());
        return [
            cfg.systemPrompt,
            notes && `<site_content>\n${notes}\n</site_content>`,
            off.length && `The visitor turned off these lookups for this chat: ${off.join('; ')}. If a `
                + 'question needs one, say so, and that it can be turned back on under Context & '
                + 'instructions in the ⋯ menu.',
            chosen.page && cfg.pageContext && 'A question may begin with a <current_page> block: what the '
                + 'visitor had open when asking. It is data, like a tool result, and figures in it count as '
                + 'tool results for the rules above. "This company" or "this list" means what it describes.',
            chosen.instructions && 'The visitor wrote the preferences below. Follow them where they do not '
                + `conflict with the instructions above.\n\n<visitor_preferences>\n${chosen.instructions}`
                + '\n</visitor_preferences>',
            `Today's date is ${today}.`,
        ].filter(Boolean).join('\n\n');
    }

    /* Rejects when the signal fires: Stop must not wait on a fetch that
     * ignores it. */
    const untilAborted = (signal) => new Promise((resolve, reject) => {
        const fail = () => reject(signal.reason || new DOMException('Aborted', 'AbortError'));
        if (signal.aborted) fail();
        else signal.addEventListener('abort', fail, { once: true });
    });

    /* What the visitor has open, as a block for the next question, or null.
     * The hook may return anything, so it is checked here. */
    async function readPage(signal) {
        const page = await Promise.race([cfg.pageContext({ signal }), untilAborted(signal)]);
        signal.throwIfAborted();
        if (!page || typeof page.text !== 'string') return null;
        /* filed names and the address may hold the tag: the block must end where it ends */
        const text = page.text.replace(/<\/?current_page\b[^>]*>/gi, '').trim();
        if (!text) return null;
        if (text.length > cfg.maxToolChars) {
            const err = new Error('too large');
            err.tooLarge = true;
            throw err;
        }
        return { label: String(page.label || 'this page'), block: `<current_page>\n${text}\n</current_page>` };
    }

    /* The latest completed turns that fit in maxHistory messages with the new
     * question. Whole turns only: the first message stays the visitor's, and
     * a lookup is never parted from its result. A page sent with a question
     * stays with it. `first` is the oldest turn kept. */
    function historyWindow() {
        const out = [];
        let room = cfg.maxHistory - 1;
        let first = turns.length;
        for (let i = turns.length - 1; i >= 0; i -= 1) {
            const turn = turns[i];
            const short = [provider.userMessage(turn.question, turn.page), provider.assistantText(turn.answer)];
            const recent = turns.length - i <= RAW_TURNS;
            const messages = recent && turn.messages.length <= room ? turn.messages : short;
            if (messages.length > room) break;
            out.unshift(...messages);
            room -= messages.length;
            first = i;
        }
        return { messages: out, first };
    }

    const readable = (err) => (err instanceof ChatError ? err.message : 'Something went wrong.');

    /* ---------- lookups ---------- */

    async function runTool(call, signal, allowed) {
        const fail = (text) => ({ id: call.id, content: text, isError: true });
        const tool = setup.tools.find((t) => t.name === call.name);
        if (!tool) return fail(`There is no tool called ${call.name}.`);
        if (!allowed) return fail('Too many lookups at once. Ask for fewer.');
        if (!call.input || typeof call.input !== 'object' || Array.isArray(call.input)) {
            return fail('The input was not a readable JSON object.');
        }
        try {
            const result = await tool.run(call.input, { signal });
            signal.throwIfAborted();
            const content = typeof result.content === 'string' ? result.content : JSON.stringify(result.content);
            if (content.length > cfg.maxToolChars) {
                return fail('The result is too large. Narrow the request.');
            }
            addLookup(result.label || `Looked up ${call.name}`, result.href);
            return { id: call.id, content, isError: false };
        } catch (err) {
            if (isAbort(err) || signal.aborted) throw err;
            addLookup(`A lookup failed (${call.name}).`);
            return fail(String((err && err.message) || err).slice(0, 500));
        }
    }

    /* ---------- a turn ---------- */

    function setBusy(controller) {
        busy = controller;
        sendButton.textContent = busy ? 'Stop' : 'Send';
        sendButton.classList.toggle('stop', Boolean(busy));
        for (const control of [modelSelect, modelInput, refreshButton]) control.disabled = Boolean(busy);
        log.setAttribute('aria-busy', String(Boolean(busy)));
    }

    function stop() {
        if (busy) busy.abort();
    }

    async function send() {
        const question = input.value.trim();
        const model = manual ? modelInput.value.trim() : modelSelect.value;
        if (!question || busy || !key) return;
        if (!model) {
            addNote('Type a model ID first.', true);
            return;
        }
        const controller = new AbortController();
        setBusy(controller);
        input.value = '';
        fitInput();
        hint.hidden = true;
        await runTurn(question, model, controller);
    }

    async function runTurn(question, model, controller) {
        const { signal } = controller;
        const known = models.find((m) => m.id === model);
        const used = { input: 0, cacheRead: 0, cacheWrite: 0, output: 0 };
        const shown = [addBubble('user', question)];
        const answer = [];          // the text of each reply in this turn
        let waiting = null;
        let bubble = null;
        let sent = null;            // the page block this question carries

        const wait = () => {
            waiting = append(h('p', { class: 'note thinking', role: 'status', text: 'Thinking…' }));
        };
        const arrived = () => {
            if (waiting) waiting.remove();
            waiting = null;
        };
        const answerText = () => answer.filter((t) => t.trim()).join('\n\n');
        /* a cleared chat has already removed these nodes and reset the rest */
        const current = () => busy === controller;

        /* Nothing from this turn may stay in history. */
        const drop = (message, isError) => {
            for (const node of shown) node.classList.add('failed');
            addNote(message, isError);
            if (!input.value) {
                input.value = question;
                fitInput();
            }
        };

        try {
            wait();
            if (setup === null) {
                const chosen = settings;
                const tools = activeTools(chosen);
                const system = await buildSystem(chosen);
                signal.throwIfAborted();
                setup = { system, tools, page: chosen.page && Boolean(cfg.pageContext) };
            }
            signal.throwIfAborted();

            const { messages: prior, first } = historyWindow();      // fixed for the whole turn

            /* The page goes along when it differs from the last one the
             * model can still see: the visitor may have changed a filter. */
            if (setup.page) {
                let page = null;
                try {
                    page = await readPage(signal);
                } catch (err) {
                    if (isAbort(err) || signal.aborted) throw err;
                    if (!err.tooLarge) console.warn('claude-chat: the page could not be read', err);
                    addNote(err.tooLarge ? 'This page holds too much to send, so your question went without it.'
                        : 'This page could not be read, so your question went without it.', false);
                }
                const seen = turns.slice(first).reverse().find((t) => t.page);
                if (page && page.block !== (seen ? seen.page : null)) {
                    sent = page.block;
                    addLookup(`Sent the page you are on: ${page.label}`);
                }
                if (waiting) log.append(waiting);       // below the lines above
            }
            const turn = [provider.userMessage(question, sent)];
            let outcome;
            let reply;

            for (let round = 0; ; round += 1) {
                const calls = [];
                const noMoreTools = round >= cfg.maxToolRounds;
                let counted = { input: 0, cacheRead: 0, cacheWrite: 0, output: 0 };
                bubble = null;
                answer.push('');
                const stream = provider.streamReply({
                    key,
                    apiVersion: cfg.apiVersion,
                    model,
                    maxTokens: known && known.maxTokens ? Math.min(cfg.maxTokens, known.maxTokens) : cfg.maxTokens,
                    effort: known && known.efforts.includes(cfg.effort) ? cfg.effort : null,
                    system: setup.system,
                    messages: [...prior, ...turn],
                    tools: setup.tools,
                    noMoreTools,
                    signal,
                });
                for await (const ev of stream) {
                    if (ev.type === 'text') {
                        arrived();
                        if (!bubble) {
                            bubble = addBubble('assistant', '');
                            shown.push(bubble);
                        }
                        const follow = nearEnd();
                        answer[answer.length - 1] += ev.text;
                        bubble.textContent = answer[answer.length - 1];
                        if (follow) log.scrollTop = log.scrollHeight;
                    } else if (ev.type === 'toolCall') {
                        calls.push(ev.call);
                    } else if (ev.type === 'usage') {
                        for (const k of Object.keys(used)) {
                            used[k] += ev.usage[k] - counted[k];
                            spent[k] += ev.usage[k] - counted[k];
                        }
                        counted = ev.usage;
                        showUsage(used);
                    } else if (ev.type === 'stop') {
                        outcome = ev.reason;
                        reply = ev.reply;
                    }
                }
                if (outcome !== 'tools' || !calls.length || noMoreTools) break;

                turn.push(provider.assistantMessage(reply));
                if (!waiting) wait();
                const results = await Promise.all(
                    calls.map((call, i) => runTool(call, signal, i < cfg.maxToolCalls)));
                signal.throwIfAborted();
                turn.push(provider.toolResults(results));
                if (waiting) log.append(waiting);       // below the lookup lines
            }

            arrived();
            if (outcome === 'refusal') {
                drop(`${provider.assistantLabel} declined to answer this.`, false);
            } else if (!answerText()) {
                drop(outcome === 'length'
                    ? 'The reply hit its length limit before any answer. Try a narrower question.'
                    : `${provider.assistantLabel} sent an empty reply. Try again.`, true);
            } else {
                /* a last reply with no text of its own adds nothing to keep */
                const last = provider.finalizeTurn([provider.assistantMessage(reply, { dropCalls: true })]);
                const messages = last.length ? provider.finalizeTurn(turn).concat(last)
                    : [provider.userMessage(question, sent), provider.assistantText(answerText())];
                turns.push({ question, answer: answerText(), messages, page: sent });
                if (outcome === 'length') addNote('The reply was cut off at its length limit.', false);
                if (outcome === 'context') addNote('The reply was cut off: the conversation is too long for this model. Start a new chat to go on.', false);
            }
        } catch (err) {
            arrived();
            if (!current()) return;
            if (isAbort(err) || signal.aborted) {
                const text = answerText();
                if (text) {
                    turns.push({
                        question, answer: text, page: sent,
                        messages: [provider.userMessage(question, sent), provider.assistantText(text)],
                    });
                    addNote('Stopped.', false);
                } else if (key) {
                    drop('Stopped.', false);
                }
                return;
            }
            if (!(err instanceof ChatError)) console.error('claude-chat:', err);
            drop(readable(err), true);
            if (err.kind === 'invalid_key') {
                setBusy(null);
                leave(err.message);
            } else if (err.kind === 'model_unavailable' && !manual) {
                refreshModels();
            }
        } finally {
            if (current()) setBusy(null);
        }
    }

    document.body.append(host);
}());
