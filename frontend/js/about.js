/* about.js — about.html.
 *
 * Coverage and freshness from meta.json; the rows not counted have a page of
 * their own (excluded.js). The counting rules themselves are static prose in
 * the page: they are decisions, not data, and they should be readable even if
 * a fetch fails.
 *
 * No person field is read here — see the header of insyn.js.
 */

import { url, getJSON, fmt, el, clear, setStatus, stamp } from './insyn.js?v=6';

const statusNode = document.getElementById('status');
const coverageNode = document.getElementById('coverage');
const alarmNode = document.getElementById('alarm');
const contestedNode = document.getElementById('contested');

function facts(m) {
    const dl = el('dl', { class: 'kv' });
    const row = (term, ...value) => dl.append(el('dt', { text: term }), el('dd', {}, ...value));

    row('Coverage', `${m.coverage_first_day || '?'} → ${m.coverage_last_day || '?'}`);
    /* A gap means FI's export was never fetched for those days, so the site is
     * quietly missing transactions. Zero is the healthy state and the number
     * is shown either way rather than only when it is bad. */
    row('Missing days', m.missing_days === 0
        ? el('span', { text: '0 — every publication day has been fetched' })
        : el('span', { class: 'neg', text: `${fmt.int(m.missing_days)} — some days were never fetched` }));
    row('Longest gap', `${fmt.int(m.longest_gap_days)} days`);
    row('Last ingest', stamp(m.last_ingest_at));
    row('Rows filed', `${fmt.int(m.raw_live_rows)} live rows from FI`);
    row('Rows counted', `${fmt.int(m.counted_rows)} of ${fmt.int(m.norm_rows)} `
        + `(${fmt.pct(m.counted_rows / m.norm_rows).replace('+', '')})`);
    row('Market caps', `${fmt.int(m.market_caps_known)} issuers have one`);
    row('Currencies', m.currencies.join(' '));
    row('Verification', el('a', {
        href: 'excluded.html',
        text: `${fmt.int(m.verification.ok || 0)} ok · `
            + `${fmt.int(m.verification.unverifiable || 0)} unverifiable · `
            + `${fmt.int(m.verification.outlier || 0)} outlier`,
    }));
    row('Computed', stamp(m.computed_at));
    return dl;
}

/* Invariant 7: an unmapped Karaktär value fails the build, so an empty object
 * is the only normal state. If one ever reaches the browser it means the site
 * is serving data the pipeline could not classify — render it loudly rather
 * than as one more field in a list nobody reads. */
function alarm(m) {
    const natures = Object.entries(m.unmapped_natures || {});
    if (!natures.length) return;
    alarmNode.hidden = false;
    alarmNode.append(
        el('h3', { text: 'Unclassified transaction types' }),
        el('p', { text: 'The pipeline met Karaktär values it has no rule for. Rows with these '
            + 'values are not counted, and the totals on this site are wrong until '
            + 'data/seed/nature_map.csv gains a row for each:' }),
        el('ul', {}, natures.map(([nature, n]) =>
            el('li', { text: `${nature} — ${fmt.int(n)} rows` }))));
}

/* FI ships wrong LEIs as well as missing ones, and the site aggregates on
 * LEI — so a contested ISIN is a company that may be split across, or merged
 * into, the wrong row on the leaderboard. */
function contested(m) {
    contestedNode.textContent = `${fmt.int(m.contested_isin_count)} share ISINs are filed `
        + 'under more than one LEI — a measure of how much of this there is.';
    contestedNode.hidden = false;
}

async function load() {
    setStatus(statusNode, 'loading', 'Loading coverage…');
    try {
        const m = await getJSON(url.meta());
        setStatus(statusNode, 'ready', '');
        clear(coverageNode);
        coverageNode.append(facts(m));
        alarm(m);
        contested(m);
    } catch (err) {
        setStatus(statusNode, 'error', `Could not load the dataset summary: ${err.message}`);
    }
}

load();
