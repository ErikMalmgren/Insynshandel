/* transactions.js — transactions.html.
 *
 * The register-wide transaction list. tx-index.json names the month files,
 * the natures and the preset windows; tx/{YYYY-MM}.json holds every filed row
 * of one transaction month, newest first, each an array in the index's
 * `fields` order. Only the months a range touches are fetched, each once
 * (getJSON caches), so searching, filtering and sorting a range already
 * loaded issue no request.
 *
 * Person names render here and in company.js — see the header of insyn.js.
 */

import { url, getJSON, fmt, el, clear, setStatus, dashCell, moneyCell } from './insyn.js?v=6';

const PRESETS = [
    ['7d',   '7 days'],
    ['30d',  '30 days'],
    ['90d',  '90 days'],
    ['365d', '365 days'],
    ['all',  'all time'],
];
const DEFAULT_PRESET = '30d';
const PAGE = 200;               // rows rendered per "show more"
const COUNTED_NATURES = '+';    // the type select's value for the default natures
const COLUMNS = 12;

const state = {
    preset: DEFAULT_PRESET,     // null = a hand-picked range
    from: '',
    to: '',
    query: '',
    nature: '',                 // '' = every type
    counted: false,
    min: '',
    sort: 'tx',                 // 'tx' | 'pub'
    shown: PAGE,
};

const statusNode = document.getElementById('status');
const tabsNode = document.getElementById('tabs');
const fromInput = document.getElementById('from');
const toInput = document.getElementById('to');
const searchInput = document.getElementById('search');
const natureSelect = document.getElementById('nature');
const minInput = document.getElementById('min');
const countedBox = document.getElementById('counted');
const sortSelect = document.getElementById('sort');
const captionNode = document.getElementById('feed-caption');
const tbody = document.getElementById('feed-body');
const moreButton = document.getElementById('more');

let index = null;
let windows = new Map();
let F = {};                     // field name -> position in a row
let companies = new Map();      // lei -> companies.json entry
let countedNatures = new Set();
let rows = null;                // the loaded months' rows, newest first

/* A range changed while an earlier fetch is still in flight must win — the
 * slow response arriving second must not repaint the list. */
let generation = 0;

/* ---------- the query ---------- */

function pickPreset(p) {
    const w = windows.get(p);
    state.preset = p;
    state.from = w.start;
    state.to = w.end;
}

/* "All time" is every month file, bounds or not: a row FI dated before the
 * register began, or in the future, is a filing too. */
const bounded = () => state.preset !== 'all';

/* The whole view lives in the URL, so it can be linked to and survives
 * "back" from a company page. Only what differs from the default is written. */
function readURL() {
    const q = new URLSearchParams(window.location.search);
    const valid = (iso) => /^\d{4}-\d{2}-\d{2}$/.test(iso || '');
    const all = windows.get('all');
    if (valid(q.get('from')) || valid(q.get('to'))) {
        state.preset = null;
        state.from = valid(q.get('from')) ? q.get('from') : all.start;
        state.to = valid(q.get('to')) ? q.get('to') : all.end;
    } else {
        const p = q.get('p');
        pickPreset(PRESETS.some(([k]) => k === p) && windows.has(p) ? p : DEFAULT_PRESET);
    }
    state.query = q.get('q') || '';
    const n = q.get('n') || '';
    state.nature = n === COUNTED_NATURES || index.natures.some((x) => x.name === n) ? n : '';
    state.counted = q.get('c') === '1';
    state.min = /^\d+(\.\d+)?$/.test(q.get('min') || '') ? q.get('min') : '';
    state.sort = q.get('s') === 'pub' ? 'pub' : 'tx';
}

function writeURL() {
    const q = new URLSearchParams();
    if (state.preset === null) {
        q.set('from', state.from);
        q.set('to', state.to);
    } else if (state.preset !== DEFAULT_PRESET) {
        q.set('p', state.preset);
    }
    if (state.query) q.set('q', state.query);
    if (state.nature) q.set('n', state.nature);
    if (state.counted) q.set('c', '1');
    if (state.min) q.set('min', state.min);
    if (state.sort !== 'tx') q.set('s', state.sort);
    const search = q.toString();
    window.history.replaceState(null, '', search ? `?${search}` : window.location.pathname);
}

/* ---------- loading ---------- */

function monthsInRange() {
    if (!bounded()) return index.months;
    const lo = state.from.slice(0, 7);
    const hi = state.to.slice(0, 7);
    return index.months.filter((m) => m.month >= lo && m.month <= hi);
}

async function load() {
    const mine = ++generation;
    if (state.from > state.to) {
        rows = null;
        clear(tbody);
        captionNode.textContent = '';
        moreButton.hidden = true;
        setStatus(statusNode, 'error', 'The from date is after the to date.');
        return;
    }
    const months = monthsInRange();
    const total = months.reduce((n, m) => n + m.count, 0);
    setStatus(statusNode, 'loading', `Loading ${fmt.int(total)} transactions from `
        + `${fmt.int(months.length)} ${months.length === 1 ? 'month' : 'months'}…`);
    try {
        const files = await Promise.all(months.map((m) => getJSON(url.txMonth(m.month))));
        if (mine !== generation) return;   // a newer range won
        /* index.months and each file are newest first, so the concatenation
         * is in transaction-date order already */
        rows = files.flatMap((f) => f.rows);
        setStatus(statusNode, 'ready', '');
        render();
    } catch (err) {
        if (mine !== generation) return;
        rows = null;
        clear(tbody);
        captionNode.textContent = '';
        moreButton.hidden = true;
        setStatus(statusNode, 'error', `Could not load the transactions: ${err.message}`);
    }
}

/* ---------- filtering ---------- */

/* Everything a reader might look a filing up by, lowercased once per row.
 * The ticker goes in twice — as shown (TELE2-B) and bare (tele2b) — since
 * people type it either way. */
const haystacks = new WeakMap();
function haystack(r) {
    let h = haystacks.get(r);
    if (h === undefined) {
        const co = companies.get(r[F.lei]);
        const ticker = co && co.ticker ? co.ticker : '';
        h = [co && co.name, r[F.issuer_name], ticker, ticker.replace(/[\s-]/g, ''),
            r[F.pdmr], r[F.position], r[F.nature], r[F.instrument_type]]
            .filter(Boolean).join('\n').toLocaleLowerCase('sv');
        haystacks.set(r, h);
    }
    return h;
}

/* Dates are ISO text, so plain string comparison orders them; both bounds
 * are inclusive, the way the leaderboard's are. */
function matcher() {
    const terms = state.query.toLocaleLowerCase('sv').split(/\s+/).filter(Boolean);
    const min = state.min === '' ? null : Number(state.min);
    const limitDates = bounded();
    return (r) => {
        const d = r[F.transaction_date];
        if (limitDates && (d < state.from || d > state.to)) return false;
        if (state.nature === COUNTED_NATURES) {
            if (!countedNatures.has(r[F.nature])) return false;
        } else if (state.nature && r[F.nature] !== state.nature) {
            return false;
        }
        if (state.counted && r[F.counted] !== 1) return false;
        if (min !== null && (r[F.value_sek] === null || r[F.value_sek] < min)) return false;
        return terms.every((term) => haystack(r).includes(term));
    };
}

const byPublished = (a, b) => b[F.published_at].localeCompare(a[F.published_at])
    || b[F.transaction_date].localeCompare(a[F.transaction_date]);

/* ---------- the table ---------- */

function txRow(r) {
    const lei = r[F.lei];
    const co = companies.get(lei);
    const name = co ? co.short_name : r[F.issuer_name];
    const counted = r[F.counted] === 1;
    const value = r[F.value_sek];
    const sign = r[F.sign];
    const tr = el('tr', {}, [
        /* Verbatim — FI's dates are Europe/Stockholm local text and must not
         * be parsed and re-rendered through Date(). */
        el('td', { text: r[F.transaction_date] }),
        el('td', { class: 'feed-co' },
            lei
                ? el('a', {
                    href: `company.html?lei=${encodeURIComponent(lei)}`,
                    text: name,
                    title: r[F.issuer_name] === name ? null : `filed as ${r[F.issuer_name]}`,
                })
                : el('span', { text: name, title: 'filed without an LEI' }),
            co && co.ticker ? el('span', { class: 'ticker', text: co.ticker }) : null),
        el('td', { text: r[F.pdmr] }),
        el('td', { text: r[F.nature] }),
        /* A sale reads as negative here the way it does in the totals; a
         * value the pipeline does not believe is not shown at all. */
        value === null ? dashCell()
            : moneyCell(sign === -1 ? -value : value, { signed: sign === 1 || sign === -1 }),
        r[F.volume] === null ? dashCell('opt')
            : el('td', { class: 'num opt', text: fmt.full(r[F.volume]) }),
        r[F.price] === null ? dashCell('opt')
            : el('td', { class: 'num opt', text: fmt.price(r[F.price]) }),
        el('td', { class: 'opt muted', text: r[F.currency] }),
        el('td', { class: 'opt', text: r[F.instrument_type] || '—' }),
        el('td', { class: 'opt muted', text: r[F.position] }),
        el('td', { class: 'opt muted', text: r[F.published_at].slice(0, 16) }),
        el('td', {
            class: counted ? 'opt' : 'opt muted',
            text: counted ? 'yes' : (r[F.reason] || 'no'),
        }),
    ]);
    tr.dataset.counted = counted ? '1' : '0';
    return tr;
}

function describeRange() {
    if (!bounded()) return 'all time';
    return `${state.from} to ${state.to}`;
}

function render() {
    if (!rows) return;
    let hits = rows.filter(matcher());
    if (state.sort === 'pub') hits = hits.sort(byPublished);
    const shown = hits.slice(0, state.shown);

    clear(tbody);
    const frag = document.createDocumentFragment();
    for (const r of shown) frag.append(txRow(r));
    tbody.append(frag);
    if (!hits.length) {
        tbody.append(el('tr', {}, el('td', {
            colspan: COLUMNS, class: 'muted', text: 'No transaction matches.',
        })));
    }

    const counted = hits.reduce((n, r) => n + (r[F.counted] === 1 ? 1 : 0), 0);
    captionNode.textContent = `${fmt.int(hits.length)} transactions · ${fmt.int(counted)} counted`
        + `${shown.length < hits.length ? ` · showing the first ${fmt.int(shown.length)}` : ''}`
        + ` · ${describeRange()}`;
    const rest = hits.length - shown.length;
    moreButton.hidden = rest <= 0;
    moreButton.textContent = `show ${fmt.int(Math.min(PAGE, rest))} more`;
}

/* ---------- controls ---------- */

function syncControls() {
    for (const b of tabsNode.children) {
        b.setAttribute('aria-pressed', String(b.dataset.period === state.preset));
    }
    fromInput.value = state.from;
    toInput.value = state.to;
    searchInput.value = state.query;
    natureSelect.value = state.nature;
    minInput.value = state.min;
    countedBox.checked = state.counted;
    sortSelect.value = state.sort;
}

/* A change to the range refetches; any other only re-filters what is loaded. */
function onRangeChange() {
    state.shown = PAGE;
    syncControls();
    writeURL();
    load();
}

function onFilterChange() {
    state.shown = PAGE;
    writeURL();
    render();
}

function buildControls() {
    for (const [period, label] of PRESETS) {
        if (!windows.has(period)) continue;
        const b = el('button', { type: 'button', 'data-period': period, text: label });
        b.addEventListener('click', () => {
            pickPreset(period);
            onRangeChange();
        });
        tabsNode.append(b);
    }

    const all = windows.get('all');
    for (const input of [fromInput, toInput]) {
        input.max = all.end;
        /* An emptied input means "from the start" / "up to today". A range
         * that happens to equal a preset lights that tab up. */
        input.addEventListener('change', () => {
            state.from = fromInput.value || all.start;
            state.to = toInput.value || all.end;
            state.preset = PRESETS.map(([k]) => k).find((k) => k !== 'all' && windows.has(k)
                && windows.get(k).start === state.from && windows.get(k).end === state.to) || null;
            onRangeChange();
        });
    }

    const defaults = index.natures.filter((n) => n.default).map((n) => n.name);
    natureSelect.append(
        el('option', { value: '', text: 'every type' }),
        el('option', { value: COUNTED_NATURES, text: `${defaults.join(' + ')} (counted)` }),
        ...index.natures.map((n) => el('option', { value: n.name, text: n.name })));

    searchInput.addEventListener('input', () => {
        state.query = searchInput.value.trim();
        onFilterChange();
    });
    natureSelect.addEventListener('change', () => {
        state.nature = natureSelect.value;
        onFilterChange();
    });
    minInput.addEventListener('input', () => {
        state.min = minInput.value !== '' && Number(minInput.value) >= 0 ? minInput.value : '';
        onFilterChange();
    });
    countedBox.addEventListener('change', () => {
        state.counted = countedBox.checked;
        onFilterChange();
    });
    sortSelect.addEventListener('change', () => {
        state.sort = sortSelect.value;
        onFilterChange();
    });
    moreButton.addEventListener('click', () => {
        state.shown += PAGE;
        render();
    });
}

async function init() {
    try {
        const [ix, co] = await Promise.all([getJSON(url.txIndex()), getJSON(url.companies())]);
        index = ix;
        companies = new Map(co.companies.map((c) => [c.lei, c]));
    } catch (err) {
        setStatus(statusNode, 'error', `Could not load the transactions: ${err.message}`);
        return;
    }
    F = Object.fromEntries(index.fields.map((name, k) => [name, k]));
    windows = new Map(index.windows.map((w) => [w.period, w]));
    countedNatures = new Set(index.natures.filter((n) => n.default).map((n) => n.name));
    buildControls();
    readURL();
    syncControls();
    load();
}

init();
