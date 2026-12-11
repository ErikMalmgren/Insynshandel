"""Pydantic models — the schema of every static JSON file. No database
access here.

Money fields are plain SEK numbers, never formatted. Missing market cap is
``None`` → serialized ``null``, never ``0`` — hence ``float | None`` with
no default rather than ``float = 0``.
"""

from __future__ import annotations

from pydantic import BaseModel

Verification = str  # 'ok' | 'unverifiable'  (never 'outlier' at company level)
# why a company is unverifiable — see reads._unverifiable_reason
UnverifiableReason = str  # 'no_share_isin' | 'inactive' | 'no_ticker' | 'no_quote'


class Meta(BaseModel):
    coverage_first_day: str | None
    coverage_last_day: str | None
    missing_days: int
    longest_gap_days: int
    last_ingest_at: str | None
    raw_live_rows: int
    norm_rows: int
    counted_rows: int
    currencies: list[str]
    unmapped_natures: dict[str, int]
    verification: dict[str, int]
    market_caps_known: int
    # share ISINs filed under more than one LEI — a measure of FI's wrong LEIs
    contested_isin_count: int
    computed_at: str


class CompanyIndexEntry(BaseModel):
    lei: str
    name: str
    short_name: str        # name without its legal form — reads.short_name
    ticker: str | None


class CompanyIndex(BaseModel):
    count: int
    companies: list[CompanyIndexEntry]
    computed_at: str


class NameVariant(BaseModel):
    name: str
    first_seen: str | None
    last_seen: str | None
    n_rows: int


class CompanyTransaction(BaseModel):
    transaction_date: str
    published_date: str
    issuer_name: str     # the name FI filed the row under — one of name_variants
    pdmr: str            # a company's own transaction list, as FI shows it
    position: str
    nature: str
    sign: int | None
    is_counted: int
    instrument_type: str
    instrument_name: str
    isin: str
    volume: float | None
    price: float | None
    currency: str
    gross_value_sek: float | None
    verification: str
    exclude_reason: str | None


class CompanyPeriod(BaseModel):
    period: str
    period_start: str
    period_end: str
    buy_value_sek: float
    sell_value_sek: float
    net_value_sek: float
    tx_count: int
    buyer_count: int
    seller_count: int


class PeriodWindow(BaseModel):
    """An aggregate window's inclusive transaction-date bounds. Shipped for
    every period, including the ones with nothing counted, so the client can
    filter the transaction list by the same window the periods table uses."""
    period: str
    start: str
    end: str


class CompanyDetail(BaseModel):
    lei: str
    name: str
    ticker: str | None
    primary_isin: str | None
    market_cap: float | None
    market_cap_as_of: str | None
    # FI's short-selling register: the sum of net short positions above 0.1 %
    # of the shares, in percent. 0.0 = not on FI's list (below 0.1 %); None =
    # no fetch within config.SHORT_MAX_AGE_DAYS.
    short_pct: float | None
    short_position_date: str | None   # newest position in that sum
    short_as_of: str | None           # the day it was fetched
    verification: Verification
    unverifiable_reason: UnverifiableReason | None   # None when verified
    name_variants: list[NameVariant]
    periods: list[CompanyPeriod]
    windows: list[PeriodWindow]
    tx_count_total: int
    tx_counted_total: int   # of tx_count_total, how many are counted
    # the newest COMPANY_TX_LIMIT rows plus the rest of the day the cap lands
    # in — an exact prefix of company-tx/{lei}.json
    recent_transactions: list[CompanyTransaction]
    computed_at: str


class CompanyTransactions(BaseModel):
    """company-tx/{lei}.json — the full history, in the same order as
    CompanyDetail.recent_transactions. Fetched only when the page needs it."""
    lei: str
    count: int
    transactions: list[CompanyTransaction]
    computed_at: str


class DataQualityEntry(BaseModel):
    lei: str
    name: str
    transaction_date: str
    published_date: str
    nature: str
    instrument_type: str
    volume: float | None
    price: float | None
    currency: str
    gross_value_sek: float | None
    market_cap: float | None
    exclude_reason: str | None       # the first rule that fired
    suspect: str                     # 'outlier' | 'implausible_unit_price'
    fi_search_url: str


class DataQuality(BaseModel):
    """data-quality.json — the rows whose value is not believed: excluded
    whatever their nature (value_exclude_reason is outlier or
    implausible_unit_price), and every row's exclude_reason, counted."""
    suspect_count: int
    suspects: list[DataQualityEntry]
    by_reason: dict[str, int]        # exclude_reason -> rows; '_counted' = counted
    computed_at: str


# ── the leaderboard's fact export ──────────────────────────────────────────
class FactsCompany(BaseModel):
    lei: str
    name: str
    short_name: str        # name without its legal form — the leaderboard cell
    ticker: str | None
    market_cap: float | None
    # the quoted share's last price, SEK; None when there is none fresher than
    # config.PRICE_MAX_AGE_DAYS — compared with FactsYear.q's average buy price
    price: float | None
    short_pct: float | None    # CompanyDetail.short_pct


class FactsNature(BaseModel):
    name: str              # Karaktär, verbatim
    direction: int         # +1 bought / -1 sold / 0 neither (counts in tx only)
    category: str
    default: bool          # selected by default — exactly the natures counted
                           # in agg_company_period


class FactsInstrument(BaseModel):
    name: str              # '' = FI left the instrument type blank
    rows: int


class FactsMeta(BaseModel):
    """facts-meta.json — the dimensions every facts/{year}.json indexes into,
    and the preset windows. The client aggregates; nothing here is a total."""
    build: str             # the index space — see FactsYear.build
    epoch: str             # day 0 of FactsYear.d
    windows: list[PeriodWindow]
    years: list[int]
    companies: list[FactsCompany]
    natures: list[FactsNature]
    instruments: list[FactsInstrument]
    position_groups: list[str]
    row_count: int
    computed_at: str


class FactsYear(BaseModel):
    """facts/{year}.json — every row with a trustworthy SEK value
    (value_exclude_reason IS NULL), whatever its nature, as parallel arrays in
    transaction-date order: row k is (d[k], c[k], p[k], n[k], i[k], r[k], v[k],
    q[k])."""
    # A hash of the lists c / n / i / r index into. A year file and a
    # facts-meta.json from different deploys can disagree on every index — one
    # new issuer shifts every company after it — so the client refuses to
    # combine two files whose builds differ, and keys its fetch on it.
    build: str
    year: int
    count: int
    d: list[int]           # transaction date, days since FactsMeta.epoch
    c: list[int]           # FactsMeta.companies index — the canonical LEI
    p: list[int]           # person, numbered within the company only; -1 = none
    n: list[int]           # FactsMeta.natures index
    i: list[int]           # FactsMeta.instruments index
    r: list[int]           # role-group bitmask, bit k = position_groups[k]
    v: list[int]           # gross value, whole SEK (always >= 0)
    # shares, rounded — only on a row of the company's primary ISIN, the share
    # class its price is quoted for; 0 on every other row. sum(v) / sum(q)
    # over the q > 0 rows is the average price paid in SEK.
    q: list[int]
    computed_at: str


class BoardEntry(BaseModel):
    lei: str
    name: str
    short_name: str
    ticker: str | None
    market_cap: float | None
    price: float | None    # FactsCompany.price
    short_pct: float | None  # FactsCompany.short_pct
    buy: int               # whole SEK, summed from the rounded fact rows
    sell: int
    # over the bought / sold rows with q > 0: shares and their value, whole SEK
    buy_q: int
    buy_qv: int
    sell_q: int
    sell_qv: int
    tx: int
    buyers: int
    sellers: int
    latest: int            # newest transaction date, days since Board.epoch


class Board(BaseModel):
    """board.json — the leaderboard's landing view (the default selection over
    config.BOARD_PERIOD), aggregated from the fact rows exactly as the browser
    would, so the first paint needs neither facts-meta.json nor a year file.
    `build` is the facts build it came from; the client uses it only while
    that matches facts-meta.json."""
    build: str
    epoch: str
    period: str
    start: str
    end: str
    rows: int              # fact rows that matched
    entries: list[BoardEntry]
    computed_at: str


# ── the register-wide transaction list ─────────────────────────────────────
# One row of tx/{month}.json, as an array in this order. The names ship in
# tx-index.json, so the client never hardcodes the positions.
TX_FIELDS = (
    "transaction_date",    # YYYY-MM-DD
    "published_at",        # YYYY-MM-DD HH:MM:SS, Europe/Stockholm
    "lei",                 # canonical (issuer_alias folded) — companies.json
    "issuer_name",         # the name FI filed the row under; the only one when
                           # the row has no LEI
    "pdmr",
    "position",
    "nature",
    "instrument_type",
    "volume",
    "price",
    "currency",
    "value_sek",           # whole SEK, unsigned; null unless the value is believed
    "sign",                # +1 / -1 / 0 from nature_map
    "counted",             # 1 = in the totals
    "reason",              # exclude_reason; null when counted
)


class TxMonthEntry(BaseModel):
    month: str             # YYYY-MM
    count: int


class TxIndex(BaseModel):
    """tx-index.json — which tx/{month}.json files exist, and what their rows
    hold. Every transaction_norm row is in exactly one month file."""
    fields: list[str]
    months: list[TxMonthEntry]
    windows: list[PeriodWindow]      # the leaderboard's presets, same bounds
    natures: list[FactsNature]       # nature_map, in seed order
    row_count: int
    computed_at: str


class TxMonth(BaseModel):
    """tx/{month}.json — every filed row with its transaction date in the
    month, newest first (reads._TX_ORDER), each an array in TX_FIELDS order."""
    month: str
    count: int
    rows: list[list]
    computed_at: str

