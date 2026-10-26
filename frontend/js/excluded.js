/* excluded.js — excluded.html.
 *
 * Everything from data-quality.json: every row's exclude_reason, counted, and
 * the rows whose value is not believed (value_exclude_reason is outlier or
 * implausible_unit_price), one by one.
 *
 * No person field is read here — the file carries none.
 */

import { url, getJSON, fmt, el, clear, setStatus, dashCell, moneyCell, mcapCell }
    from './insyn.js?v=6';

/* The ordered filter, first rule first — aggregate.EXCLUDE_REASONS — with
 * what each one means for a reader. */
const REASONS = [
    ['_counted', 'counted', 'in the totals'],
    ['no_lei', 'no LEI', 'the filing names no LEI, so it cannot be put on a company — common before 2018'],
    ['not_current', 'not current', 'amended or withdrawn; only the current version of a report counts'],
    ['nature_not_counted', 'other type', 'a transaction type outside the default — pledges, allotments, gifts… The leaderboard filters can add these back'],
    ['volume_unit', 'volume unit', 'the volume is an amount of money, not a number of units'],
    ['unparseable_number', 'unreadable number', 'the volume or the price could not be read'],
    ['no_fx_series', 'no FX series', 'a currency the Riksbank publishes no rate for'],
    ['no_fx_rate', 'no FX rate', 'a rate that should exist is missing — a fault in the pipeline, not in the data'],
    ['implausible_unit_price', 'implausible price', 'FI wrote a total into the price column'],
    ['outlier', 'outlier', 'worth more than the whole company at its current market cap'],
];
const LABEL = Object.fromEntries(REASONS.map(([k, label]) => [k, label]));
const SUSPECTS = [
    ['', 'all'],
    ['implausible_unit_price', 'implausible price'],
    ['outlier', 'outlier'],
];

const statusNode = document.getElementById('status');
const reasonsNode = document.getElementById('reasons');
const tabsNode = document.getElementById('suspect-tabs');
const filterInput = document.getElementById('filter');
const captionNode = document.getElementById('suspects-caption');
const tbody = document.getElementById('suspects-body');

const state = { suspect: '', filter: '' };
let dq = null;

/* A handful of rows in 170 000 is not 0,00 %. */
const share = (x) => (x > 0 && x < 0.0001 ? '< 0,01 %' : fmt.pct(x).replace('+', ''));

function reasons(byReason) {
    const total = Object.values(byReason).reduce((a, b) => a + b, 0);
    const rows = REASONS.filter(([k]) => byReason[k]).map(([k, label, meaning]) => el('tr', {}, [
        el('td', { text: label, title: k }),
        el('td', { class: 'num', text: fmt.int(byReason[k]) }),
        el('td', { class: 'num opt muted', text: share(byReason[k] / total) }),
        el('td', { class: 'muted', text: meaning }),
    ]));
    reasonsNode.append(el('div', { class: 'scroller' }, el('table', {},
        el('thead', {}, el('tr', {}, [
            el('th', { scope: 'col', text: 'reason' }),
            el('th', { scope: 'col', class: 'num', text: 'rows' }),
            el('th', { scope: 'col', class: 'num opt', text: 'share' }),
            el('th', { scope: 'col', text: 'meaning' }),
        ])),
        el('tbody', {}, rows))));
}

function suspectRow(o) {
    /* The first rule decides exclude_reason; a withdrawn report can be a
     * suspect value too, and then both are worth saying. */
    const also = o.exclude_reason && o.exclude_reason !== o.suspect
        ? ` · ${LABEL[o.exclude_reason] || o.exclude_reason}` : '';
    return el('tr', {}, [
        el('td', { class: 'col-name' },
            el('a', { href: `company.html?lei=${encodeURIComponent(o.lei)}`, text: o.name })),
        el('td', { text: o.transaction_date }),
        el('td', { text: o.nature }),
        el('td', { class: 'opt', text: o.instrument_type || '—' }),
        o.volume === null ? dashCell('opt') : el('td', { class: 'num opt', text: fmt.full(o.volume) }),
        o.price === null ? dashCell('opt') : el('td', { class: 'num opt', text: fmt.price(o.price) }),
        el('td', { class: 'opt muted', text: o.currency }),
        moneyCell(o.gross_value_sek),
        mcapCell(o.market_cap, o.lei, { className: 'opt' }),
        el('td', { class: 'muted', text: `${LABEL[o.suspect] || o.suspect}${also}` }),
        el('td', { class: 'opt' }, el('a', {
            href: o.fi_search_url, rel: 'noopener', text: 'FI',
            title: 'the same search at Finansinspektionen',
        })),
    ]);
}

function render() {
    const needle = state.filter.toLocaleLowerCase('sv');
    const rows = dq.suspects.filter((o) => (!state.suspect || o.suspect === state.suspect)
        && (!needle || o.name.toLocaleLowerCase('sv').includes(needle)));
    clear(tbody);
    tbody.append(...rows.map(suspectRow));
    if (!rows.length) {
        tbody.append(el('tr', {}, el('td', { colspan: 11, class: 'muted', text: 'No row matches.' })));
    }
    captionNode.textContent = rows.length === dq.suspect_count
        ? `${fmt.int(rows.length)} rows, largest value first`
        : `${fmt.int(rows.length)} of ${fmt.int(dq.suspect_count)} rows, largest value first`;
    for (const b of tabsNode.children) {
        b.setAttribute('aria-pressed', String(b.dataset.suspect === state.suspect));
    }
}

function writeURL() {
    const q = new URLSearchParams();
    if (state.suspect) q.set('r', state.suspect);
    if (state.filter) q.set('q', state.filter);
    const search = q.toString();
    window.history.replaceState(null, '', search ? `?${search}` : window.location.pathname);
}

function controls() {
    const q = new URLSearchParams(window.location.search);
    if (SUSPECTS.some(([k]) => k === q.get('r'))) state.suspect = q.get('r');
    state.filter = q.get('q') || '';
    filterInput.value = state.filter;
    for (const [k, label] of SUSPECTS) {
        const b = el('button', { type: 'button', 'data-suspect': k, text: label });
        b.addEventListener('click', () => {
            state.suspect = k;
            writeURL();
            render();
        });
        tabsNode.append(b);
    }
    filterInput.addEventListener('input', () => {
        state.filter = filterInput.value.trim();
        writeURL();
        render();
    });
}

async function load() {
    try {
        dq = await getJSON(url.dataQuality());
    } catch (err) {
        setStatus(statusNode, 'error', `Could not load the excluded rows: ${err.message}`);
        return;
    }
    setStatus(statusNode, 'ready', '');
    reasons(dq.by_reason);
    controls();
    render();
}

load();
