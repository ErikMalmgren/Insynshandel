"""Paths, constants and environment for the Insynshandel pipeline.

Nothing here reads the database or the network; it is import-safe everywhere.
"""

from __future__ import annotations

import os
import zoneinfo
from datetime import date, datetime, timedelta
from pathlib import Path

# ── Layout ───────────────────────────────────────────────────────────────────
PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent.parent
MIGRATIONS_DIR = PACKAGE_DIR / "migrations"
SEED_DIR = REPO_ROOT / "data" / "seed"

# The DB must live on local disk — SQLite WAL corrupts on NFS/SMB.
DATA_DIR = Path(os.environ.get("INSYN_DATA_DIR", REPO_ROOT / "data"))
DB_PATH = Path(os.environ.get("INSYN_DB_PATH", DATA_DIR / "insynshandel.db"))

# ── FI export source ─────────────────────────────────────────────────────────
FI_SEARCH_URL = "https://marknadssok.fi.se/Publiceringsklient/sv-SE/Search/Search"
FI_ENCODING = "utf-16-le"          # no BOM — never "utf-16"
FI_DELIMITER = ";"
FI_FIELD_COUNT = 23                # 22 real columns + trailing empty
FI_ROW_CAP = 1000                  # hard, per query
FI_EARLIEST = "2016-07-01"         # MAR entry into force; earlier queries return 0

# FI's short-selling register (blankningsregistret): one .ods row per issuer,
# keyed on LEI, the sum of every net short position above 0.1 %.
FI_SHORT_AGGREGATE_URL = "https://www.fi.se/BlankningsRegister/GetBlankningsregisterAggregat"

# ── Time ────────────────────────────────────────────────────────────────────
# All FI timestamps are Europe/Stockholm local, no offset. "Today", for choosing
# which publication-date windows to fetch, means today *there*.
FI_TZ = zoneinfo.ZoneInfo("Europe/Stockholm")


def today() -> date:
    return datetime.now(FI_TZ).date()


def now_local_iso() -> str:
    """Wall-clock timestamp for *_fetched_at / *_at bookkeeping columns."""
    return datetime.now(FI_TZ).isoformat(timespec="seconds")


# ── Politeness ────────────────────────────────────────────
REQUEST_SPACING_S = float(os.environ.get("INSYN_REQUEST_SPACING_S", "3.0"))
# `or`, not a .get default: ingest.yml sets these to "" to mean "the default".
REQUEST_TIMEOUT_S = float(os.environ.get("INSYN_REQUEST_TIMEOUT_S") or "60")
MAX_REQUESTS_PER_RUN = int(os.environ.get("INSYN_MAX_REQUESTS_PER_RUN", "600"))
# exponential backoff on 5xx / connection reset
HTTP_MAX_RETRIES = int(os.environ.get("INSYN_HTTP_MAX_RETRIES") or "4")
USER_AGENT = os.environ.get(
    "INSYN_USER_AGENT",
    "Insynshandel/0.1 (+https://github.com/ErikMalmgren/Insynshandel; erik@malmgren.dev)",
)

# ── Windowing ───────────────────────────────────────────────────────────────
SEED_WINDOW_DAYS = 14             # 7-day seeds never cap but cost ~2x requests
BISECT_FLOOR_DAYS = 1            # a single day still capped => data loss, flagged

# ── Incremental cadence ─────────────────────────────────────────────────────
RECENT_DAYS_DEFAULT = 7
RESCAN_DAYS = 90

# ── Reference data ──────────────────────────────────────────────────────────
# Tried in order, first hit wins. Swapping providers is editing this list.
# yahooquery prices nearly everything in one batch request; yahoo (yfinance,
# per symbol) only sees what it missed, and takes over in full if it breaks.
MARKETCAP_PROVIDERS = [
    p.strip()
    for p in os.environ.get("INSYN_MARKETCAP_PROVIDERS", "yahooquery,yahoo,manual").split(",")
    if p.strip()
]
# Every currency in the register that the Riksbank SWEA API publishes a series
# for. Must stay in sync with `sources.riksbank.SERIES`.
FX_CURRENCIES = ("USD", "EUR", "GBP", "CAD", "CHF", "NOK", "DKK", "RUB")
# Currencies that appear in the register and have **no** SWEA series at all —
# verified against https://api.riksbank.se/swea/v1/Series (117 series) on
# 2026-09-09. Rows in these convert to nothing and are excluded as
# `no_fx_series`: a documented impossibility, not a fetch gap.
#
# A currency missing from BOTH tuples yields `no_fx_rate`, which fails `doctor`.
# That asymmetry is the point — a new currency must surface loudly rather than
# be forgiven by a catch-all. Add it to FX_CURRENCIES if a series exists, or
# here (with the date you checked) if one does not.
FX_NO_SERIES = ("BND", "BSD", "BWP", "SCR", "SVC")
# Series the Riksbank stopped publishing: a row dated after the last rate is
# `no_fx_series` too, never valued at a forward-filled rate years stale (which
# would also fail doctor's 7-day check with advice that cannot fix it). RUB's
# last SWEA rate is 2022-03-25. Rows on or before the date keep their rate.
FX_SERIES_END = {"RUB": "2022-03-25"}
MARKETCAP_DEGRADED_FLOOR = 0.5                 # share of addressable companies priced, below which the chain is 'degraded'

# ── Implausible-price guard ─────────────────────────────────────────────────
# FI sometimes writes a TOTAL amount into the `Pris` column, so volume*price
# squares it. Peab 2018-03-23 reads 27,993,250 x 240,741,950 SEK = 6.7
# quadrillion. Unlike the outlier rule this needs no market cap, so it protects
# the companies that have none (close to half).
#
# Instrument types whose `Pris` is genuinely a PER-UNIT price. Debt is absent on
# purpose: a bond legitimately prices at nominal (1,000,000/unit),
# Kapitalandelsbevis and Företagscertifikat at 10k+. Derived from the 25-value
# instrument_type vocabulary of the 2016-2026 corpus on 2026-09-09 — a type not
# listed here is never flagged by the unit-price arm, so add new ones as FI
# introduces them.
EQUITY_INSTRUMENT_TYPES = (
    "Aktie", "", "BTA (betald tecknad aktie)", "BTU (betald tecknad unit)",
    "Teckningsrätt", "Teckningsrätt/Uniträtt", "Interimsaktie", "Depåbevis",
    "Inlösenaktie", "Inlösenrätt",
)
# Instrument types that are the company's shares themselves — what a listing
# (and so a ticker and a market cap) is looked up from.
SHARE_INSTRUMENT_TYPES = ("Aktie", "Depåbevis", "Kapitalandelsbevis", "")
# No Swedish share has traded near this. The highest legitimate unit price in
# the corpus is Mangold at ~5,750 SEK; the lowest bad one is ~12,568. The gap is
# wide, so the exact value is not delicate.
MAX_EQUITY_UNIT_PRICE_SEK = 10_000.0
# `volume == price` means FI put the same amount in both columns. That is a
# structural tell, but 100 shares at 100 SEK satisfies it honestly — the
# magnitude floor is what makes the test safe. 24 small rows legitimately match
# and stay counted; exactly one row in the corpus exceeds the floor.
AMOUNT_IN_BOTH_COLUMNS_FLOOR_SEK = 1_000_000_000.0

# ── Aggregate windows — anchored to config.today(), not MAX(tx_date) ─────────
AGG_PERIODS = ("7d", "30d", "90d", "365d", "ytd", "all")


def period_bounds(period: str, today: date) -> tuple[str, str]:
    """Inclusive (start, end) transaction dates of an aggregate window."""
    end = today.isoformat()
    if period == "all":
        return FI_EARLIEST, end
    if period == "ytd":
        return date(today.year, 1, 1).isoformat(), end
    days = {"7d": 7, "30d": 30, "90d": 90, "365d": 365}[period]
    return (today - timedelta(days=days)).isoformat(), end


# ── Role groups ─────────────────────────────────────────────────────────────
# What data/seed/position_group.csv maps Befattning onto, in display order. A
# row's groups ship as a bitmask, bit i = POSITION_GROUPS[i]; facts-meta.json
# carries this list, so the client never hardcodes it. "Övrigt" is also where a
# row no pattern matched lands.
POSITION_GROUPS = ("VD", "Vice VD", "CFO", "Ordförande", "Styrelse",
                   "Övrig ledning", "Övrigt")

# ── Static export ───────────────────────────────────────────────────────────
# The leaderboard's landing window, precomputed into board.json. Must equal
# DEFAULT_PRESET in frontend/js/leaderboard.js — the client ignores a board
# for any other window.
BOARD_PERIOD = "30d"
# An unverifiable company with nothing filed for this long is described as
# probably no longer listed (acquired, merged, delisted) on its page.
INACTIVE_AFTER_DAYS = 730
# A share price older than this is not shipped: the leaderboard's price change
# would be against a stale quote (a company whose fetch has been failing keeps
# its last market_cap row).
PRICE_MAX_AGE_DAYS = 7
# Short interest from a fetch older than this is not shipped: absence from an
# old list says nothing about today.
SHORT_MAX_AGE_DAYS = 7
COMPANY_TX_LIMIT = 50                             # recent transactions per company detail,
                                                  # extended to finish the cut-off day
