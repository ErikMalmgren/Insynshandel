# Insynshandel

Every insider transaction reported to Sweden's financial regulator
(Finansinspektionen's *insynsregistret*, under MAR article 19) since July 2016,
converted to SEK and aggregated per company. A Python pipeline turns the
regulator's CSV export into one SQLite file, exports it as static JSON, and a
small static frontend on GitHub Pages renders it.

**Live:** [insyn.malmgren.dev](https://insyn.malmgren.dev) ·
**Methodology:** [about page](https://insyn.malmgren.dev/about.html)

Not investment advice, and not an official publication. The authoritative data
is Finansinspektionen's.

## How it works

```
FI marknadssok ──► ingest ──► raw_transaction   (append-only, source-faithful)
                                   │
                              normalize ──► transaction_norm
                                   │
   Riksbank SWEA ──► refdata fx    │
   OpenFIGI      ──► refdata figi  │
   Yahoo/CSV     ──► refdata marketcaps
   FI blankning  ──► refdata shorts
                                   │
                              aggregate ──► agg_company_period
                                   │
                           export-static ──► dist/*.json ──► frontend/ (Pages)
                                   │
                           export-pages  ──► pages/*.html (static HTML for search engines)
```

| Stage | What it does |
| --- | --- |
| `ingest` | Fetches the FI export by publication-date window into `raw_transaction`. Rows FI stops returning are marked superseded, never deleted. |
| `normalize` | Rebuilds `transaction_norm` from the live raw rows: parses dates, numbers and booleans. |
| `refdata` | FX rates from the Riksbank, ISIN → ticker from OpenFIGI (Nasdaq Stockholm, First North, Spotlight or NGM listing), ISIN → Yahoo symbol from Yahoo's search, market caps from Yahoo — one batch request through yahooquery, yfinance per symbol for whatever it missed, then a manual CSV. Short interest from FI's short-selling register (one snapshot a day). |
| `aggregate` | Classifies every row (counted, or excluded with a reason), then sums buys and sells per company for the `7d`, `30d`, `90d`, `365d`, `ytd` and `all` windows. |
| `export-static` | Writes the JSON the frontend reads. The leaderboard gets every row with a sound SEK value, of every nature, and aggregates it in the browser. |
| `export-pages` | Renders static HTML from that JSON so search engines can read the site: a page per company at `/company/{LEI}/` with a Swedish title and description, the company index's links, the leaderboard's first paint, and `sitemap.xml`. No insider names: only companies with a counted trade, a ticker and their own primary ISIN are indexed, and `robots.txt` keeps crawlers out of `/data/`. |

`insyn build` runs normalize → refdata → aggregate in that order.

## The data problems, and what the pipeline does about them

This is most of the work. The register is public but awkward.

- **The export silently truncates.** Any query returns at most 1000 rows,
  newest first, with no error and no indication that older rows were dropped.
  The ingest fetches in 14-day windows and **bisects** any window that hits the
  cap until every slice fits. A window that still caps at a single day is
  flagged, never silently accepted.
- **It is UTF-16LE without a BOM, with RFC 4180 quoting** and fields that
  contain embedded semicolons and newlines. It is parsed with a real CSV reader,
  and every row is asserted to have 23 fields.
- **Reports get revised and withdrawn.** FI keeps returning `Reviderad` and
  `Makulerad` rows, so only the `Aktuell` version of each report is counted.
- **`Karaktär` (transaction nature) has dozens of values.** Only `Förvärv`
  (+1) and `Avyttring` (−1) move the totals. Everything else (subscriptions,
  allotments, pledges, gifts, lending, …) is excluded **for a recorded reason**
  via [`data/seed/nature_map.csv`](data/seed/nature_map.csv). An unmapped value
  fails the build rather than falling through.
- **Totals sometimes land in the price column.** FI occasionally writes a total
  amount into `Pris`, so volume × price squares it (one 2018 row reads as 6.7
  quadrillion SEK). An equity unit price above 10,000 SEK, or the same amount
  above 1 md SEK written into both columns, is excluded as
  `implausible_unit_price`.
- **Every amount is converted to SEK** at the Riksbank rate for the
  transaction's own date, forward-filled across weekends and holidays. A few
  currencies have no Riksbank series at all. Rows in those are excluded as
  `no_fx_series` rather than guessed at.
- **Companies are keyed on LEI, not name or ISIN.** Names change, and one
  company has many ISINs (share classes, rights, historical listings). The
  displayed name is the one used most often in the last 12 months.
- **Market caps are a sanity check, not a filter.** A transaction worth more
  than its issuer's whole market cap is excluded as `outlier`. A company with
  no known market cap is marked *unverifiable* and still counted.

Exclusions are evaluated in a fixed order, and the first one that matches is
recorded:

```
no_lei → not_current → nature_not_counted → volume_unit → unparseable_number
       → no_fx_series / no_fx_rate → implausible_unit_price → outlier → counted
```

### Known limitations

- FI's LEI column is not clean. Many rows before 2018 carry no LEI and are
  excluded as `no_lei`. Some LEIs are attached to many unrelated issuers, which
  merges them into one company here.
- Market caps are missing for close to half the issuers, whose totals are
  *unverifiable*. Their company page says why that is most likely.

## The chat widget

Every page but the 404 has a chat where visitors ask Claude about the data with
**their own** Anthropic API key. Requests go from the browser straight to
`api.anthropic.com`; there is no backend, and nothing is paid for or logged
here. The key stays in `sessionStorage`, or in `localStorage` for 30 days if the
visitor asks.

- `frontend/js/claude-chat.js` is the widget, generic and dependency-free. All
  of the vendor's API sits in one provider object. No model IDs: the list comes
  from the API.
- `frontend/js/chat-config.js` holds this site's settings and system prompt.
- `frontend/js/chat-tools.js` holds the lookups Claude may make. They read the
  JSON the site publishes, in the visitor's browser. Totals are added up there,
  not by the model. The exception, `get_current_view`, offered on the
  leaderboard only, reads the table `leaderboard.js` has already added up,
  through `window.InsynLeaderboard.view()`; its fields are an interface.
- `frontend/chat-context.md` is the site description and data dictionary sent
  with each conversation. Update it when the rules or the JSON change.

Under **Context & instructions** in the chat's ⋯ menu, visitors choose what
goes with their questions. They can turn off groups of lookups (`toolGroups` in
`chat-tools.js`), or `##` sections of `chat-context.md`; the sections named in
`lockedSections` in `chat-config.js` always go. They can also stop the page
they have open from being sent, and add instructions of their own. The site's
system prompt always comes first. Settings stay in the visitor's browser, and a
conversation keeps the settings it started with: saving in the middle of one
starts a new one. The page summary comes from `pageContext` in `chat-tools.js`,
which reads the address at the moment of asking. It goes along with a question
only when it differs from the last one sent, so a changed filter is picked up.
Renaming a locked heading means updating `lockedSections` as well;
`browser_tests/test_settings.py` fails if you forget.

Each page carries a Content-Security-Policy `<meta>` tag that allows scripts
from this origin and connections to this origin and the API only, so an inline
script or a third-party one will not run.

## Running it locally

Requires Python 3.14 and [`uv`](https://docs.astral.sh/uv/).

```bash
uv sync
```

**Fast path: download the current database.** The ingest workflow publishes
the database as the rolling `db-latest` release asset, compressed with zstd:

```bash
gh release download db-latest --pattern insynshandel.db.zst --dir data --clobber
zstd -d -f --rm data/insynshandel.db.zst -o data/insynshandel.db
```

**Slow path: build it from scratch.**

```bash
uv run insyn db migrate
uv run insyn ingest backfill      # full history from 2016-07-01, ~30–45 min
uv run insyn build                # normalize → refdata → aggregate
```

The backfill is rate-limited out of politeness to FI (3 s between requests,
600 requests per run). If it reports that the request budget was hit, run it
again to continue. Unauthenticated OpenFIGI and Yahoo symbol lookups also take a
while on the first `build`. Pass `--no-figi` / `--no-marketcaps` to skip them.

To bring a local copy up to date, download `db-latest` again. To fetch the
new data yourself instead:

```bash
uv run insyn ingest gaps          # any days never fetched
uv run insyn ingest recent        # re-scan the last 7 days for revisions
uv run insyn build
```

### Previewing the site

The frontend reads its JSON from `/data`. Assemble the site the same way the
workflow does:

```bash
uv run insyn export-static --out dist
uv run insyn export-pages --data dist --frontend frontend --out pages
mkdir -p site/data
cp -r frontend/. site/
cp -r dist/. site/data/
cp -r pages/. site/
python -m http.server -d site 8000
```

Then open <http://localhost:8000>.

> **Never point `--out` at `frontend/` or any directory you care about.**
> `export-static` and `export-pages` delete their output directory before writing.

The export contains:

```
meta.json                        coverage span, missing days, row counts, last ingest,
                                 ISINs filed under >1 LEI
data-quality.json                rows per exclude reason, every row whose value is not
                                 believed (outlier, implausible_unit_price)
facts-meta.json                  the leaderboard's companies (with market cap and share
                                 price), natures, instruments, role groups, preset windows
facts/{year}.json                every row with a sound SEK value, any nature,
                                 columnar — the leaderboard aggregates these. People
                                 are numbers within one company, to count distinct
                                 buyers and sellers; positions are role groups, from
                                 data/seed/position_group.csv
board.json                       the leaderboard's landing view (30 days), precomputed
companies.json                   lei, name, short name, ticker
company/{lei}.json               per-company totals + recent transactions
company-tx/{lei}.json            per-company full transaction history (loaded on demand)
tx-index.json                    the transaction list's months, natures, preset windows
tx/{YYYY-MM}.json                every filed row of a transaction month, names included
```

## CLI

All commands run as `uv run insyn …`.

| Command | Purpose |
| --- | --- |
| `db migrate` | Create or upgrade the SQLite schema. |
| `ingest backfill [--from YYYY-MM-DD] [--to YYYY-MM-DD]` | One-off full-history fetch. |
| `ingest recent [--days N]` | Incremental fetch of the last N publication days (default 7). |
| `ingest gaps [--dry-run] [--max-days N]` | Find and re-fetch days that were never fetched. |
| `normalize` | Rebuild `transaction_norm` from raw rows. |
| `refdata {fx,figi,marketcaps}… [--backfill] [--limit N] [--quiet]` | Fetch reference data. FX is fetched only for currencies with a row newer than the stored rates (usually no call at all); `--backfill` force-refetches every currency from 2016-07-01; `--limit` caps OpenFIGI lookups. |
| `aggregate` | Classify rows and rebuild the per-company aggregates. |
| `build [--fx-backfill] [--figi-limit N] [--no-figi] [--no-marketcaps] [--quiet]` | `normalize` → `refdata` → `aggregate`. |
| `export-static [--out DIR]` | Write the static JSON (default `dist/`). |
| `export-pages [--data DIR] [--frontend DIR] [--out DIR]` | Render the static HTML for search engines from the JSON (defaults `dist/`, `frontend/`, `pages/`). Exits non-zero when a company file is missing; a template that no longer matches raises. |
| `doctor [--network]` | Acceptance checks. Exits non-zero on failure. `--network` also re-fetches a few frozen FI windows and checks the exact row counts. |

## Configuration

All optional.

| Variable | Default | Purpose |
| --- | --- | --- |
| `INSYN_DATA_DIR` | `data/` | Where the database lives. |
| `INSYN_DB_PATH` | `$INSYN_DATA_DIR/insynshandel.db` | Database file. Keep it on local disk: SQLite WAL mode is unsafe on NFS/SMB. |
| `INSYN_REQUEST_SPACING_S` | `3.0` | Delay between FI requests. |
| `INSYN_REQUEST_TIMEOUT_S` | `60` | FI request timeout. |
| `INSYN_MAX_REQUESTS_PER_RUN` | `600` | FI request budget per run. |
| `INSYN_USER_AGENT` | `Insynshandel/0.1 (…)` | User agent sent to FI. |
| `INSYN_RIKSBANK_SPACING_S` | `25` | Delay between Riksbank requests. |
| `INSYN_MARKETCAP_PROVIDERS` | `yahooquery,yahoo,manual` | Market-cap providers, tried in order; each prices only what the earlier ones missed. |
| `OPENFIGI_API_KEY` | – | Raises the OpenFIGI rate limit (2.4 s → 0.3 s spacing, 10 → 100 ISINs per request). |

Hand-maintained reference data (ticker overrides, the `Karaktär` map, manual
market caps, issuer aliases) lives in [`data/seed/`](data/seed/README.md).

## Deployment

There is no server. Everything runs in GitHub Actions and is served from
GitHub Pages.

- [`ci.yml`](.github/workflows/ci.yml) runs on every push and PR, with no
  network access: `ruff`, `pytest`, and `doctor` against a freshly migrated
  empty database.
- [`ingest.yml`](.github/workflows/ingest.yml) runs every 15 minutes
  06:00–20:00 CET on weekdays (`ingest recent --days 7`) and nightly
  (`ingest gaps` plus a 90-day re-scan). Each run restores the database from
  the `db-latest` release, then runs `build`, `export-static`, `doctor` and
  `export-pages`. It
  then re-uploads the database and deploys the site to Pages. A failing
  `doctor` stops the deploy. Every run also reads FI's short-selling register
  (`refdata shorts`). A daytime run stops after these fetches when they found
  no new or revised rows and no company's short figure changed. Nightly runs,
  manual runs and pushes to `main` that touch `frontend/`, `src/` or
  `data/seed/` always publish.

To set it up on a fork, set **Settings → Pages → Source** to *GitHub Actions*
and configure the custom domain there. Add `OPENFIGI_API_KEY` as a repository
secret if you have one. Seed the database by backfilling locally and
uploading the result:

```bash
zstd -3 -T0 -f data/insynshandel.db -o data/insynshandel.db.zst
gh release create db-latest data/insynshandel.db.zst \
  --title "Latest database snapshot" --notes "Rolling. Updated by the ingest workflow."
```

The workflow restores from that release on every run. It can start from an
empty database, but it does not run a backfill, and `doctor` fails a database
that spans the full history with missing days in between.

## Repository layout

```
src/insynshandel/
  cli.py              `insyn` entry point
  config.py           paths, constants, env vars
  db.py               connection, migrations, seed loading
  migrations/         SQL schema (raw → norm → reference → agg)
  sources/            FI, Riksbank, OpenFIGI and market-cap clients
  pipeline/           ingest, normalize, fx, reference, aggregate
  reads.py            read layer used by the export
  schemas.py          Pydantic models for the exported JSON
  export_static.py    writes dist/
  export_pages.py     writes pages/: static HTML and sitemap.xml for crawlers
  doctor.py           acceptance checks
frontend/             static HTML/CSS/JS site
data/seed/            committed reference CSVs
tests/                pytest suite (offline, uses fixtures)
browser_tests/        Playwright tests of the chat widget (local only, API mocked)
```

## Development

```bash
uv run ruff check .
uv run pytest
uv run --group browser pytest browser_tests   # the chat widget; CI does not run these
```

The browser tests use a Chromium already on the machine (Playwright's cache,
`/usr/bin/chromium`, or `$CHROMIUM`); otherwise run
`uv run --group browser playwright install chromium` first.

## Attribution

Transaction data from [Finansinspektionen](https://www.fi.se/)
([marknadssok.fi.se](https://marknadssok.fi.se/)). FX rates from
[Sveriges Riksbank](https://www.riksbank.se/). Instrument identifiers from
[OpenFIGI](https://www.openfigi.com/).
