/* chat-tools.js — the lookups the chat may make, over the site's own JSON.
 *
 * Adds `tools`, `toolGroups` and `pageContext` to window.ClaudeChatConfig;
 * claude-chat.js offers the tools to the model and runs the ones it calls,
 * lets the visitor turn the groups off, and sends what pageContext says the
 * visitor has open. Every tool but one reads a file the site already
 * publishes, through insyn.js, so a file is fetched once per page. None of
 * them takes a URL or a path. The one, get_current_view, reads the table the
 * leaderboard has added up, through window.InsynLeaderboard.view() in
 * leaderboard.js: renaming a field there breaks it.
 *
 * Totals are added up here, over every matching row, before the list is cut
 * to size: the model is never asked to do arithmetic, and a truncated list
 * cannot make a sum wrong.
 */
(function () {
    'use strict';

    const config = window.ClaudeChatConfig = window.ClaudeChatConfig || {};

    /* The same URL the page scripts import, so it is the same module and the
     * same cache. Bump it with theirs. */
    const site = () => import('/js/insyn.js?v=8');

    const MAX_ROWS = 60;
    const MAX_CHARS = 18000;        // under claude-chat.js's maxToolChars
    const MAX_DAYS = 92;            // of the register-wide search
    const DEFAULT_DAYS = 30;

    /* ---------- input ---------- */

    function lei(value) {
        const text = String(value || '').trim().toUpperCase();
        if (!/^[A-Z0-9]{20}$/.test(text)) {
            throw new Error('lei must be a 20-character LEI. Get it from find_company.');
        }
        return text;
    }

    function isoDate(value, name) {
        const text = String(value).trim();
        const at = /^\d{4}-\d{2}-\d{2}$/.test(text) ? Date.parse(`${text}T00:00:00Z`) : NaN;
        /* the round trip catches 2026-02-30 */
        if (Number.isNaN(at) || new Date(at).toISOString().slice(0, 10) !== text) {
            throw new Error(`${name} must be a date written YYYY-MM-DD.`);
        }
        return text;
    }

    const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Europe/Stockholm' }).format(new Date());

    const addDays = (iso, days) => new Date(Date.parse(`${iso}T00:00:00Z`) + days * 864e5)
        .toISOString().slice(0, 10);

    const daysBetween = (from, to) => Math.round((Date.parse(to) - Date.parse(from)) / 864e5);

    function range(input) {
        const to = input.to ? isoDate(input.to, 'to') : today();
        const from = input.from ? isoDate(input.from, 'from') : addDays(to, -DEFAULT_DAYS);
        if (from > to) throw new Error('from must not be after to.');
        return { from, to };
    }

    function oneOf(value, allowed, fallback, name) {
        if (value === undefined || value === null || value === '') return fallback;
        if (!allowed.includes(value)) throw new Error(`${name} must be one of: ${allowed.join(', ')}.`);
        return value;
    }

    function limit(value, fallback, max) {
        const n = Number(value);
        return Number.isFinite(n) && n >= 1 ? Math.min(Math.floor(n), max) : fallback;
    }

    /* ---------- output ---------- */

    const round = (n) => (typeof n === 'number' ? Math.round(n) : null);

    /* FI's text columns carry non-breaking spaces and the odd essay */
    const tidy = (s) => String(s || '').replace(/\s+/g, ' ').trim().slice(0, 120);

    /* Rows as arrays under one list of column names, cut until they fit. */
    function table(columns, rows, matching, rest, max = MAX_ROWS) {
        let shown = rows.slice(0, max);
        const build = () => ({
            ...rest,
            matching_rows: matching,
            shown_rows: shown.length,
            truncated: shown.length < matching,
            columns,
            rows: shown,
        });
        while (shown.length > 1 && JSON.stringify(build()).length > MAX_CHARS) {
            shown = shown.slice(0, Math.floor(shown.length * 0.8));
        }
        return build();
    }

    /* Bought, sold and who, over the counted rows — the rule the site's own
     * totals follow. */
    function totals(rows) {
        const buyers = new Set();
        const sellers = new Set();
        let buy = 0;
        let sell = 0;
        let count = 0;
        for (const r of rows) {
            if (!r.counted || typeof r.value !== 'number') continue;
            count += 1;
            if (r.sign > 0) {
                buy += r.value;
                buyers.add(r.pdmr);
            } else if (r.sign < 0) {
                sell += r.value;
                sellers.add(r.pdmr);
            }
        }
        return {
            buy_value_sek: round(buy),
            sell_value_sek: round(sell),
            net_value_sek: round(buy - sell),
            counted_transactions: count,
            distinct_buyers: buyers.size,
            distinct_sellers: sellers.size,
        };
    }

    const bought = (r) => (r.sign > 0 ? 'buy' : r.sign < 0 ? 'sell' : 'neither');

    const rowsText = (n) => `${n} ${n === 1 ? 'row' : 'rows'}`;

    async function companyFile(load, code) {
        try {
            return await load();
        } catch (err) {
            if (/^404\b/.test(String(err && err.message))) throw new Error(`No company on this site has LEI ${code}.`);
            throw new Error('The data file could not be loaded.');
        }
    }

    /* ---------- the tools ---------- */

    const LEI = { type: 'string', description: 'The company\'s LEI, from find_company.' };
    const FROM = { type: 'string', description: 'First transaction date, YYYY-MM-DD. Default: 30 days before `to`.' };
    const TO = { type: 'string', description: 'Last transaction date, YYYY-MM-DD, inclusive. Default: today.' };
    const COUNTED = {
        type: 'boolean',
        description: 'true (default): only the rows the site counts, acquisitions (Förvärv) and disposals '
            + '(Avyttring) with a believable value. false: also rows left out of the totals, each with its reason.',
    };

    const object = (properties, required = []) => ({
        type: 'object', properties, required, additionalProperties: false,
    });

    const findCompany = {
        name: 'find_company',
        group: 'company',
        description: 'Find companies by name or ticker and get their LEI, which the other company tools need. '
            + 'Searches the current display name and ticker only, not former names. Returns up to 10 matches, best first.',
        input_schema: object({
            query: { type: 'string', description: 'Part of a company name, or a ticker, e.g. "volvo" or "ERIC-B".' },
        }, ['query']),
        async run(input) {
            const query = tidy(input.query);
            if (!query) throw new Error('query must not be empty.');
            const { url, getJSON, tickerMatches } = await site();
            const { companies } = await getJSON(url.companies());
            const lower = (s) => String(s || '').toLocaleLowerCase('sv');
            const needle = lower(query);
            const words = needle.split(/\s+/);
            const score = (c) => {
                const name = lower(c.name);
                const short = lower(c.short_name);
                if (lower(c.ticker) === needle || short === needle || name === needle) return 5;
                if (short.startsWith(needle) || name.startsWith(needle)) return 4;
                if (name.includes(needle)) return 3;
                if (tickerMatches(c.ticker, query)) return 2;
                return words.every((w) => name.includes(w)) ? 1 : 0;
            };
            const hits = companies.map((c) => [score(c), c]).filter(([s]) => s > 0)
                .sort((a, b) => b[0] - a[0] || a[1].short_name.length - b[1].short_name.length);
            return {
                label: `Searched companies for “${query}”: ${hits.length} found`,
                href: '/company.html',
                content: table(['lei', 'name', 'ticker'], hits.map(([, c]) => [c.lei, c.name, c.ticker]),
                    hits.length, {}, 10),
            };
        },
    };

    const companyTotals = {
        name: 'get_company_totals',
        group: 'company',
        description: 'One company\'s insider totals for the preset periods (7d, 30d, 90d, 365d, ytd, all), with market '
            + 'cap and today\'s short interest. A period that is missing had no counted transactions. For other '
            + 'dates, or the transactions themselves, use get_company_transactions.',
        input_schema: object({ lei: LEI }, ['lei']),
        async run(input) {
            const code = lei(input.lei);
            const { url, getJSON } = await site();
            const c = await companyFile(() => getJSON(url.company(code)), code);
            return {
                label: `Looked up totals for ${c.name}`,
                href: `/company/${code}/`,
                content: {
                    lei: code,
                    name: c.name,
                    ticker: c.ticker,
                    market_cap_sek: round(c.market_cap),
                    market_cap_as_of: c.market_cap_as_of,
                    short_interest_pct: c.short_pct ?? null,
                    short_interest_position_date: c.short_position_date ?? null,
                    short_interest_as_of: c.short_as_of ?? null,
                    verification: c.verification,
                    unverifiable_reason: c.unverifiable_reason,
                    transactions_filed: c.tx_count_total,
                    transactions_counted: c.tx_counted_total,
                    columns: ['period', 'from', 'to', 'buy_value_sek', 'sell_value_sek', 'net_value_sek',
                        'counted_transactions', 'distinct_buyers', 'distinct_sellers'],
                    rows: c.periods.map((p) => [p.period, p.period_start, p.period_end, round(p.buy_value_sek),
                        round(p.sell_value_sek), round(p.net_value_sek), p.tx_count, p.buyer_count, p.seller_count]),
                    computed_at: c.computed_at,
                },
            };
        },
    };

    const companyTransactions = {
        name: 'get_company_transactions',
        group: 'company',
        description: 'One company\'s insider transactions over any dates since 2016-07-01, newest first, with totals '
            + 'over all of them.',
        input_schema: object({ lei: LEI, from: FROM, to: TO, counted_only: COUNTED }, ['lei']),
        async run(input) {
            const code = lei(input.lei);
            const { from, to } = range(input);
            const { url, getJSON } = await site();
            const [file, index] = await Promise.all([
                companyFile(() => getJSON(url.companyTx(code)), code),
                getJSON(url.companies()),
            ]);
            const company = index.companies.find((c) => c.lei === code);
            const name = company ? company.name : code;
            const inRange = file.transactions
                .filter((r) => r.transaction_date >= from && r.transaction_date <= to)
                .map((r) => ({ ...r, counted: Boolean(r.is_counted), value: r.gross_value_sek }));
            const listed = input.counted_only === false ? inRange : inRange.filter((r) => r.counted);
            const rows = listed.map((r) => [
                r.transaction_date, tidy(r.pdmr), tidy(r.position), r.nature, bought(r), tidy(r.instrument_type),
                tidy(r.instrument_name), r.volume, r.price, r.currency, round(r.value),
                ...(input.counted_only === false ? [r.counted ? null : r.exclude_reason] : []),
            ]);
            return {
                label: `Looked up ${name} transactions, ${from} to ${to}: ${rowsText(rows.length)}`,
                href: `/company/${code}/`,
                content: table(
                    ['transaction_date', 'person', 'position', 'nature', 'direction', 'instrument_type',
                        'instrument', 'volume', 'price', 'currency', 'value_sek',
                        ...(input.counted_only === false ? ['left_out_because'] : [])],
                    rows, rows.length,
                    {
                        lei: code, name, from, to,
                        totals: totals(inRange),
                        rows_left_out_of_totals: inRange.filter((r) => !r.counted).length,
                        computed_at: file.computed_at,
                    }),
            };
        },
    };

    const SORT_BY = ['net', 'bought', 'sold', 'pct_of_market_cap', 'buyers', 'sellers', 'price_change',
        'short_interest'];

    const leaderboard = {
        name: 'get_leaderboard',
        group: 'leaderboard',
        description: 'The site\'s leaderboard for the last 30 days: companies ranked by insider trading, counted rows '
            + 'only, with the leaderboard\'s Δ price: today\'s share price against the average price insiders paid. '
            + 'For any other dates use search_transactions with group_by "company", which has no price change.',
        input_schema: object({
            sort: {
                type: 'string', enum: SORT_BY,
                description: 'What to rank by. Default: net. Ranking by value favours large companies; '
                    + 'pct_of_market_cap does not, but leaves out companies with no known market cap. '
                    + 'price_change leaves out companies with no current share price or no purchases of the '
                    + 'quoted share class. short_interest ranks by today\'s short interest and leaves out '
                    + 'companies with no recent figure.',
            },
            direction: {
                type: 'string', enum: ['desc', 'asc'],
                description: 'desc (default) puts the largest first; net asc puts the largest net sellers first.',
            },
            limit: { type: 'integer', description: 'How many companies, up to 25. Default: 10.' },
        }),
        async run(input) {
            const sort = oneOf(input.sort, SORT_BY, 'net', 'sort');
            const down = oneOf(input.direction, ['desc', 'asc'], 'desc', 'direction') === 'desc';
            const { url, getJSON } = await site();
            const board = await getJSON(url.board());
            const entries = board.entries.map((e) => {
                const net = e.buy - e.sell;
                /* leaderboard.js's Δ price, on the shares of the class the
                 * price is quoted for. The board is 30 days, so the page's
                 * one-year cutoff (splits are not adjusted) never applies. */
                const avgBuy = e.buy_q > 0 ? e.buy_qv / e.buy_q : null;
                const avgSell = e.sell_q > 0 ? e.sell_qv / e.sell_q : null;
                const change = (avg) => (e.price && avg ? (100 * e.price) / avg - 100 : null);
                return {
                    e, net, bought: e.buy, sold: e.sell, buyers: e.buyers, sellers: e.sellers,
                    pct_of_market_cap: e.market_cap ? (100 * net) / e.market_cap : null,
                    avgBuy, avgSell, price_change: change(avgBuy), sellChange: change(avgSell),
                    short_interest: e.short_pct ?? null,
                };
            }).filter((x) => x[sort] !== null)
                .sort((a, b) => (down ? b[sort] - a[sort] : a[sort] - b[sort]));
            const fixed = (n, digits) => (n === null ? null : Number(n.toFixed(digits)));
            const rows = entries.map((x) => [x.e.lei, x.e.name, x.e.ticker, round(x.bought), round(x.sold),
                round(x.net), fixed(x.pct_of_market_cap, 3), x.e.tx, x.buyers, x.sellers,
                fixed(x.e.price || null, 2), fixed(x.avgBuy, 2), fixed(x.price_change, 1),
                fixed(x.avgSell, 2), fixed(x.sellChange, 1), x.short_interest]);
            return {
                label: `Looked up the leaderboard, ${board.start} to ${board.end}, by ${sort.replace(/_/g, ' ')}`,
                href: '/',
                content: table(
                    ['lei', 'name', 'ticker', 'buy_value_sek', 'sell_value_sek', 'net_value_sek',
                        'net_pct_of_market_cap', 'counted_transactions', 'distinct_buyers', 'distinct_sellers',
                        'share_price_sek', 'avg_buy_price_sek', 'price_change_pct', 'avg_sell_price_sek',
                        'price_change_since_sells_pct', 'short_interest_pct'],
                    rows, rows.length,
                    { from: board.start, to: board.end, sort, computed_at: board.computed_at },
                    limit(input.limit, 10, 25)),
            };
        },
    };

    const searchTransactions = {
        name: 'search_transactions',
        group: 'search',
        description: `Transactions across all companies, over at most ${MAX_DAYS} days, newest first, or ranked per company `
            + 'with group_by. Totals cover every match. For one company use get_company_transactions, which has no '
            + 'limit on the dates.',
        input_schema: object({
            from: FROM,
            to: TO,
            group_by: {
                type: 'string', enum: ['none', 'company'],
                description: 'none (default): a list of transactions. company: one row per company, ranked.',
            },
            sort: {
                type: 'string', enum: ['net_desc', 'net_asc', 'bought', 'sold', 'value', 'date'],
                description: 'With group_by company: net_desc (default), net_asc, bought or sold. Otherwise: date '
                    + '(default) or value, largest first.',
            },
            nature: { type: 'string', description: 'Only this transaction type, as the register writes it, e.g. "Teckning". '
                + 'Types other than Förvärv and Avyttring are never counted, so asking for one includes uncounted rows.' },
            min_value_sek: { type: 'number', description: 'Only transactions worth at least this much, in SEK.' },
            counted_only: COUNTED,
            limit: { type: 'integer', description: `How many rows, up to ${MAX_ROWS}. Default: 25.` },
        }),
        async run(input) {
            const { from, to } = range(input);
            if (daysBetween(from, to) > MAX_DAYS) {
                throw new Error(`The dates may span at most ${MAX_DAYS} days. Narrow them, or ask about one company.`);
            }
            const grouped = oneOf(input.group_by, ['none', 'company'], 'none', 'group_by') === 'company';
            const sort = oneOf(input.sort, grouped ? ['net_desc', 'net_asc', 'bought', 'sold'] : ['date', 'value'],
                grouped ? 'net_desc' : 'date', 'sort');
            const most = limit(input.limit, 25, MAX_ROWS);
            const least = Number.isFinite(input.min_value_sek) ? input.min_value_sek : null;

            const { url, getJSON } = await site();
            const index = await getJSON(url.txIndex());
            if (input.nature && !index.natures.some((n) => n.name === input.nature)) {
                throw new Error(`Unknown nature. Use one of: ${index.natures.map((n) => n.name).join(', ')}.`);
            }
            const all = input.counted_only === false
                || index.natures.some((n) => n.name === input.nature && !n.default);
            const months = index.months.map((m) => m.month)
                .filter((m) => m >= from.slice(0, 7) && m <= to.slice(0, 7));
            const files = await Promise.all(months.map((m) => getJSON(url.txMonth(m))));
            const at = Object.fromEntries(index.fields.map((f, i) => [f, i]));
            const matching = files.flatMap((f) => f.rows).map((r) => ({
                date: r[at.transaction_date], lei: r[at.lei], issuer: r[at.issuer_name], pdmr: r[at.pdmr],
                position: r[at.position], nature: r[at.nature], instrument: r[at.instrument_type],
                value: r[at.value_sek], sign: r[at.sign], counted: Boolean(r[at.counted]), reason: r[at.reason],
            })).filter((r) => r.date >= from && r.date <= to
                && (all || r.counted)
                && (!input.nature || r.nature === input.nature)
                && (least === null || (typeof r.value === 'number' && r.value >= least)));

            const names = new Map((await getJSON(url.companies())).companies.map((c) => [c.lei, c.name]));
            const nameOf = (r) => names.get(r.lei) || tidy(r.issuer);
            const rest = {
                from, to, sort, totals: totals(matching),
                ...(all ? {
                    value_of_all_matches_sek: round(matching.reduce((sum, r) => sum + (r.value || 0), 0)),
                } : {}),
                computed_at: index.computed_at,
            };

            if (grouped) {
                const groups = new Map();
                for (const r of matching) {
                    if (!r.lei) continue;       // filed without one: no company to put it on
                    if (!groups.has(r.lei)) groups.set(r.lei, []);
                    groups.get(r.lei).push(r);
                }
                const order = {
                    net_desc: (a, b) => b.t.net_value_sek - a.t.net_value_sek,
                    net_asc: (a, b) => a.t.net_value_sek - b.t.net_value_sek,
                    bought: (a, b) => b.t.buy_value_sek - a.t.buy_value_sek,
                    sold: (a, b) => b.t.sell_value_sek - a.t.sell_value_sek,
                }[sort];
                const rows = [...groups].map(([code, rs]) => ({ code, name: nameOf(rs[0]), n: rs.length, t: totals(rs) }))
                    .sort(order)
                    .map(({ code, name, n, t }) => [code, name, t.buy_value_sek, t.sell_value_sek, t.net_value_sek,
                        t.counted_transactions, n, t.distinct_buyers, t.distinct_sellers]);
                return {
                    label: `Ranked companies by transactions, ${from} to ${to}: ${rows.length} companies`,
                    href: `/?from=${from}&to=${to}`,
                    content: table(
                        ['lei', 'name', 'buy_value_sek', 'sell_value_sek', 'net_value_sek', 'counted_transactions',
                            'matching_transactions', 'distinct_buyers', 'distinct_sellers'],
                        rows, rows.length, rest, most),
                };
            }

            const ordered = matching.slice().sort(sort === 'value'
                ? (a, b) => (b.value || 0) - (a.value || 0)
                : (a, b) => (a.date < b.date ? 1 : a.date > b.date ? -1 : 0));
            const rows = ordered.map((r) => [r.date, r.lei, nameOf(r), tidy(r.pdmr), tidy(r.position), r.nature,
                bought(r), tidy(r.instrument), r.value,
                ...(all ? [r.counted ? null : r.reason] : [])]);
            return {
                label: `Searched transactions, ${from} to ${to}: ${rowsText(rows.length)}`,
                href: `/transactions.html?from=${from}&to=${to}`,
                content: table(
                    ['transaction_date', 'lei', 'company', 'person', 'position', 'nature', 'direction',
                        'instrument_type', 'value_sek',
                        ...(all ? ['left_out_because'] : [])],
                    rows, rows.length, rest, most),
            };
        },
    };

    /* ---------- the leaderboard the visitor has open ----------
     *
     * Read from the page rather than the files: leaderboard.js has already
     * added up the visitor's own query — any dates, transaction types,
     * instruments and roles — so these are the table's numbers to the digit,
     * Δ price included. Offered on the leaderboard only. */

    /* this lookup's sort names, as get_leaderboard's, to the page's column keys */
    const VIEW_SORT = {
        net: 'net', bought: 'buy', sold: 'sell', pct_of_market_cap: 'pct', buyers: 'buyers',
        price_change: 'delta', latest: 'latest', transactions: 'tx', market_cap: 'mcap', name: 'name',
        short_interest: 'short',
    };
    const VIEW_WAIT_MS = 8000;      // a query still adding up its year files

    async function readView(board, options, signal) {
        for (let waited = 0; ; waited += 250) {
            const view = board.view(options);
            if (view.status !== 'loading') return view;
            if (waited >= VIEW_WAIT_MS) throw new Error('The leaderboard is still loading the visitor\'s query.');
            await new Promise((resolve) => { setTimeout(resolve, 250); });
            if (signal) signal.throwIfAborted();
        }
    }

    const currentView = {
        name: 'get_current_view',
        group: 'leaderboard',
        description: 'The leaderboard exactly as the visitor has it open: their dates, transaction types, instrument '
            + 'types, roles and name filter, in their sort order, with the table\'s own figures, Δ price included. '
            + 'Use it for questions about what is on screen. It is the only lookup with Δ price for dates other than '
            + 'the last 30 days, and the only one that follows the instrument and role filters.',
        input_schema: object({
            sort: {
                type: 'string', enum: Object.keys(VIEW_SORT),
                description: 'Rank another way than the visitor does. Default: their order. Companies without '
                    + 'the figure, such as no market cap or no price change, go last either way.',
            },
            direction: {
                type: 'string', enum: ['desc', 'asc'],
                description: 'desc puts the largest first. Default: the visitor\'s, or with sort, desc (asc for name).',
            },
            name: {
                type: 'string',
                description: 'Only companies whose name or ticker contains this, in place of the visitor\'s own '
                    + 'name filter. An empty string lists every company.',
            },
            limit: { type: 'integer', description: `How many companies from the top, up to ${MAX_ROWS}. Default: 25.` },
        }),
        async run(input, { signal } = {}) {
            const board = window.InsynLeaderboard;
            if (!board) throw new Error('The leaderboard has not loaded on this page.');
            const sort = oneOf(input.sort, Object.keys(VIEW_SORT), null, 'sort');
            const direction = oneOf(input.direction, ['desc', 'asc'], null, 'direction');
            const options = {};
            if (sort) {
                options.key = VIEW_SORT[sort];
                options.dir = direction || (sort === 'name' ? 'asc' : 'desc');
            } else if (direction) {
                options.dir = direction;
            }
            if (typeof input.name === 'string') options.filter = tidy(input.name);

            const view = await readView(board, options, signal);
            if (view.status === 'error') {
                throw new Error(`The leaderboard could not show this view: ${tidy(view.message)}`);
            }
            const fixed = (n, digits) => (typeof n === 'number' ? Number(n.toFixed(digits)) : null);
            const pct = (n) => (typeof n === 'number' ? 100 * n : null);
            const rows = view.rows.map((e) => [e.lei, e.name, e.ticker, round(e.buy), round(e.sell), round(e.net),
                fixed(pct(e.pct), 3), e.tx, e.buyers, e.sellers, e.latest, round(e.mcap),
                fixed(e.price || null, 2), fixed(e.avgBuy, 2), fixed(pct(e.delta), 1), fixed(e.avgSell, 2),
                fixed(e.price && e.avgSell && !view.deltaHidden ? (100 * e.price) / e.avgSell - 100 : null, 1),
                e.short ?? null]);
            const sum = (k) => round(view.rows.reduce((total, e) => total + (e[k] || 0), 0));
            const listOf = (names, fallback) => (names === null ? fallback : names.join(', ') || 'none');
            return {
                label: `Read the leaderboard you have open, ${view.from} to ${view.to}: `
                    + `${view.rows.length} ${view.rows.length === 1 ? 'company' : 'companies'}`,
                href: `/${window.location.search}`,
                content: table(
                    ['lei', 'name', 'ticker', 'buy_value_sek', 'sell_value_sek', 'net_value_sek',
                        'net_pct_of_market_cap', 'transactions', 'distinct_buyers', 'distinct_sellers',
                        'latest_transaction_date', 'market_cap_sek', 'share_price_sek', 'avg_buy_price_sek',
                        'price_change_pct', 'avg_sell_price_sek', 'price_change_since_sells_pct',
                        'short_interest_pct'],
                    rows, rows.length,
                    {
                        from: view.from,
                        to: view.to,
                        period: view.preset === null ? 'custom dates' : PRESETS[view.preset] || view.preset,
                        transaction_types: listOf(view.natures, 'Förvärv and Avyttring (the default)'),
                        instrument_types: listOf(view.instruments, 'all'),
                        roles: listOf(view.roles, 'all'),
                        name_filter: tidy(view.filter) || null,     // from the address
                        sort: Object.keys(VIEW_SORT).find((k) => VIEW_SORT[k] === view.key),
                        direction: view.dir,
                        companies_in_view: view.companies,
                        transactions_in_view: view.transactions,
                        totals: { buy_value_sek: sum('buy'), sell_value_sek: sum('sell'), net_value_sek: sum('net') },
                        ...(view.deltaHidden ? {
                            price_change_note: 'Not given for ranges over a year: neither price is adjusted for splits.',
                        } : {}),
                    },
                    limit(input.limit, 25, MAX_ROWS)),
            };
        },
    };

    const onLeaderboard = ['/', '/index.html'].includes(window.location.pathname);

    config.tools = [findCompany, companyTotals, companyTransactions, leaderboard,
        ...(onLeaderboard ? [currentView] : []), searchTransactions];

    /* The company tools go together: the other two need find_company's LEI. */
    config.toolGroups = [
        { id: 'company', label: 'Company lookups', description: 'find a company, its totals and its transactions' },
        {
            id: 'leaderboard', label: 'Leaderboard',
            description: onLeaderboard ? 'the last 30 days, and the view you have open' : 'the last 30 days',
        },
        { id: 'search', label: 'Search across all companies', description: `up to ${MAX_DAYS} days at a time` },
    ];

    /* ---------- the page the visitor has open ----------
     *
     * Read from the address at the moment of asking, so a filter changed
     * since the last question is seen. Everything in it came from the
     * address bar, which a shared link sets, so only known values are named
     * and free text is cut short.
     */

    const PRESETS = {
        '7d': 'the last 7 days', '30d': 'the last 30 days', '90d': 'the last 90 days',
        '365d': 'the last 365 days', all: 'all time',
    };
    const SORTS = {
        name: 'company', net: 'net value', pct: 'net as % of market cap', buyers: 'insiders',
        delta: 'price change', latest: 'latest transaction', buy: 'bought', sell: 'sold',
        tx: 'transaction count', mcap: 'market cap',
    };
    const SUSPECTS = { implausible_unit_price: 'implausible price', outlier: 'outlier' };
    const isDay = (s) => /^\d{4}-\d{2}-\d{2}$/.test(s || '');

    /* the pages' own rule: dates win over a preset; an unknown preset is the default */
    function period(q) {
        if (isDay(q.get('from')) || isDay(q.get('to'))) {
            return `${isDay(q.get('from')) ? q.get('from') : 'the first date'} to `
                + `${isDay(q.get('to')) ? q.get('to') : 'the latest date'}`;
        }
        const p = Object.hasOwn(PRESETS, q.get('p')) ? q.get('p') : '30d';
        return `${PRESETS[p]}${p === '30d' ? ' (the default)' : ''}`;
    }

    /* A repeated parameter, as the page reads it: names it does not know
     * are dropped, and present with none left means none was picked. */
    function picked(q, key, known) {
        if (!q.has(key)) return null;
        const names = known.filter((n) => q.getAll(key).includes(n));
        return names.length ? names.join(', ') : 'none';
    }

    /* the lists the page checks its address against; it has fetched them already */
    async function siteLists(q, keys, file) {
        if (!keys.some((k) => q.has(k))) return null;
        const { url, getJSON } = await site();
        return getJSON(url[file]());
    }

    const quoted = (s) => `"${tidy(s).replace(/"/g, "'")}"`;

    async function leaderboardPage(q) {
        const meta = await siteLists(q, ['n', 'i', 'r'], 'factsMeta');
        const types = meta && picked(q, 'n', meta.natures.map((n) => n.name));
        const instruments = meta && picked(q, 'i', meta.instruments.map((i) => (i && i.name) || '(blank)'));
        const roles = meta && picked(q, 'r', meta.position_groups);
        const sort = Object.hasOwn(SORTS, q.get('s')) ? SORTS[q.get('s')] : SORTS.net;
        const ascending = q.get('d') === 'asc';
        const lines = [
            'The visitor has the leaderboard open: companies ranked by insider trading.',
            `- period: ${period(q)}`,
            `- transaction types: ${types || 'Förvärv and Avyttring (the default)'}`,
            `- instrument types: ${instruments || 'all'}`,
            `- roles: ${roles || 'all'}`,
            `- sorted by: ${sort}, ${ascending ? 'smallest' : 'largest'} first`,
        ];
        if (q.get('q')) lines.push(`- name filter: ${quoted(q.get('q'))}`);
        lines.push('The table itself is not in this summary: get_current_view returns its rows as shown, '
            + 'Δ price included.');
        if (instruments || roles) {
            lines.push('The other lookups cannot filter by instrument type or role, so only get_current_view '
                + 'matches this view.');
        }
        const p = period(q);
        return { label: `the leaderboard, ${p.replace(' (the default)', '')}`, text: lines.join('\n') };
    }

    async function transactionsPage(q) {
        const n = q.get('n') || '';
        const index = n && n !== '+' ? await siteLists(q, ['n'], 'txIndex') : null;
        const known = index && index.natures.some((x) => x.name === n);
        const types = n === '+' ? 'Förvärv and Avyttring, the counted types' : known ? n : 'all';
        const min = /^\d+(\.\d+)?$/.test(q.get('min') || '') ? q.get('min') : '';
        const lines = [
            'The visitor has the list of every filed transaction open.',
            `- period: ${period(q)}`,
            `- transaction types: ${types}`,
            `- rows: ${q.get('c') === '1' ? 'counted rows only' : 'counted and not counted'}`,
            `- sorted by: ${q.get('s') === 'pub' ? 'date published' : 'transaction date'}, newest first`,
        ];
        if (min) lines.push(`- worth at least: ${min} SEK`);
        if (q.get('q')) lines.push(`- search text: ${quoted(q.get('q'))}`);
        return { label: `the transaction list, ${period(q).replace(' (the default)', '')}`, text: lines.join('\n') };
    }

    function excludedPage(q) {
        const r = Object.hasOwn(SUSPECTS, q.get('r')) ? SUSPECTS[q.get('r')] : 'all';
        const lines = [
            'The visitor has the "not counted" page open: excluded rows counted by reason, and the rows '
                + 'whose value is not believed.',
            `- rows whose value is not believed, showing: ${r}`,
        ];
        if (q.get('q')) lines.push(`- filter: ${quoted(q.get('q'))}`);
        return { label: 'the page of rows not counted', text: lines.join('\n') };
    }

    async function companyPage(code) {
        if (!code) {
            return { label: 'the company index', text: 'The visitor has the company index open: a searchable list of every company.' };
        }
        const totals = await companyTotals.run({ lei: code });
        return {
            label: `the company page for ${totals.content.name}`,
            text: 'The visitor has this company\'s page open. Its totals, as get_company_totals returns them; '
                + 'the page also lists its transactions.\n' + JSON.stringify(totals.content),
        };
    }

    config.pageContext = async () => {
        const q = new URLSearchParams(window.location.search);
        /* a company's own page, /company/{lei}/ — see insyn.js leiFromPath */
        const page = /^\/company\/([A-Za-z0-9]{18,20})\/(?:index\.html)?$/.exec(window.location.pathname);
        if (page) return companyPage(lei(page[1]));
        switch (window.location.pathname) {
        case '/':
        case '/index.html':
            return leaderboardPage(q);
        case '/transactions.html':
            return transactionsPage(q);
        case '/excluded.html':
            return excludedPage(q);
        case '/company.html':
            return companyPage(q.get('lei') ? lei(q.get('lei')) : null);
        default:
            return null;
        }
    };
}());
