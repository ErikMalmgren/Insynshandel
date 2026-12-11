"""Phase 6 — reads + static export. Hermetic."""

from __future__ import annotations

import json
import sqlite3
from datetime import date

import pytest

from insynshandel import config, db, export_static, reads
from insynshandel.pipeline import aggregate, ingest, normalize, reference
from insynshandel.sources import fi
from insynshandel.sources.marketcap import MarketCapQuote

_FX = [(ccy, d, r) for ccy in ("GBP", "CAD", "EUR", "USD")
       for d, r in (("2016-01-01", 10.0), ("2026-01-01", 11.0))]


@pytest.fixture
def built(db_conn, sample_export_bytes):
    db_conn.executemany(
        "INSERT INTO fx_rate (currency, rate_date, sek_per_unit) VALUES (?, ?, ?)", _FX
    )
    rows = fi.parse_export(sample_export_bytes)
    leaf = fi.Leaf(date(2016, 7, 1), date(2026, 5, 1), rows, truncated=False)
    ingest.write_leaf(db_conn, ingest._open_batch(db_conn, "t", leaf), leaf)
    normalize.normalize(db_conn)
    reference.build_companies(db_conn)
    aggregate.run(db_conn)
    return db_conn


class OneCapProvider:
    name = "test"

    def __init__(self, lei, cap, ccy="SEK"):
        self.lei, self.cap, self.ccy = lei, cap, ccy

    def symbol_for(self, c):
        return c.lei if c.lei == self.lei else None

    def fetch(self, companies, *, progress=None):
        return (
            [MarketCapQuote(self.lei, self.cap, self.ccy, "2026-09-08", self.name)],
            [],
        )


# ── reads ─────────────────────────────────────────────────────────────────
def test_meta_shape(built):
    m = reads.meta(built)
    assert m.raw_live_rows == m.norm_rows > 0
    assert m.counted_rows <= m.norm_rows
    assert "SEK" in m.currencies
    assert m.unmapped_natures == {}  # sample_export_bytes has no unmapped nature
    assert m.contested_isin_count >= 0


def test_data_quality_lists_every_suspect_value_and_counts_every_reason(built):
    dq = reads.data_quality(built)
    suspect = built.execute(
        "SELECT COUNT(*) FROM transaction_norm "
        "WHERE value_exclude_reason IN ('outlier', 'implausible_unit_price')"
    ).fetchone()[0]
    assert dq.suspect_count == len(dq.suspects) == suspect
    assert {e.suspect for e in dq.suspects} <= {"outlier", "implausible_unit_price"}
    assert sum(dq.by_reason.values()) == reads.meta(built).norm_rows
    assert dq.by_reason["_counted"] == reads.meta(built).counted_rows


def _valued_rows(conn) -> int:
    lo, hi = config.period_bounds("all", config.today())
    return conn.execute(
        "SELECT COUNT(*) FROM transaction_norm WHERE value_exclude_reason IS NULL "
        "AND transaction_date BETWEEN ? AND ?", (lo, hi)
    ).fetchone()[0]


def test_facts_hold_every_valued_row_of_every_nature(built):
    f = reads.facts(built)
    assert f.meta.row_count == _valued_rows(built) == sum(y.count for y in f.years)
    for y in f.years:
        assert {len(getattr(y, k)) for k in "dcpnirv"} == {y.count}
        assert all(str(y.year) == _day(f.meta, d)[:4] for d in y.d)
    natures = {f.meta.natures[n].name for y in f.years for n in y.n}
    assert {"Förvärv", "Avyttring"} < natures      # uncounted natures ship too
    assert [n.name for n in f.meta.natures if n.default] == ["Förvärv", "Avyttring"]
    # the client sorts and filters; the export ships no ordering of its own to
    # rely on beyond date order
    assert all(y.d == sorted(y.d) for y in f.years)


def _day(meta, d: int) -> str:
    from datetime import timedelta
    return (date.fromisoformat(meta.epoch) + timedelta(days=d)).isoformat()


def test_facts_share_one_build_that_tracks_the_index_space(built):
    f = reads.facts(built)
    assert {y.build for y in f.years} == {f.meta.build}
    assert reads.facts(built).meta.build == f.meta.build     # deterministic
    # one new issuer shifts every company index after it: a new build
    built.execute(
        "UPDATE transaction_norm SET lei = '00000000000000000000' WHERE raw_id = "
        "(SELECT raw_id FROM transaction_norm WHERE value_exclude_reason IS NULL LIMIT 1)")
    assert reads.facts(built).meta.build != f.meta.build


def test_facts_number_people_within_each_company_only(built):
    f = reads.facts(built)
    first: dict[int, list[int]] = {}
    for y in f.years:
        for c, p in zip(y.c, y.p):
            first.setdefault(c, [])
            if p not in first[c]:
                first[c].append(p)
    # numbered 0, 1, 2… per company in order of first appearance
    assert all(ps == list(range(len(ps))) for ps in first.values())
    assert sum(1 for ps in first.values() if ps) > 1


def test_facts_reproduce_agg_company_period(built, tmp_path):
    from insynshandel import doctor

    s = export_static.export(built, tmp_path / "dist")
    good, detail = doctor.facts_parity(built, s.out_dir)
    assert good, detail


def test_facts_follow_issuer_alias(built, tmp_path):
    from insynshandel import doctor

    alias, canon = [r[0] for r in built.execute(
        "SELECT lei FROM agg_company_period WHERE period = 'all' ORDER BY tx_count DESC, lei LIMIT 2"
    )]
    built.execute("INSERT INTO issuer_alias VALUES (?, ?, 'test')", (alias, canon))
    aggregate.aggregate_periods(built)
    leis = [c.lei for c in reads.facts(built).meta.companies]
    assert canon in leis and alias not in leis
    s = export_static.export(built, tmp_path / "dist")
    good, detail = doctor.facts_parity(built, s.out_dir)
    assert good, detail


def test_parity_check_catches_a_missing_row(built, tmp_path):
    from insynshandel import doctor

    s = export_static.export(built, tmp_path / "dist")
    defaults = [n["default"] for n in
                json.loads((s.out_dir / "facts-meta.json").read_text())["natures"]]
    year = max(s.out_dir.glob("facts/*.json"))
    doc = json.loads(year.read_text())
    # an uncounted nature's row would change nothing the check looks at
    drop = next(k for k, n in enumerate(doc["n"]) if defaults[n])
    for k in "dcpnirv":
        del doc[k][drop]
    year.write_text(json.dumps(doc))
    good, _ = doctor.facts_parity(built, s.out_dir)
    assert not good


def test_missing_market_cap_serialises_as_null_never_zero(built):
    for c in reads.facts(built).meta.companies:
        assert c.market_cap is None


def test_present_market_cap_reaches_the_facts(built):
    lei = built.execute(
        "SELECT lei FROM agg_company_period WHERE period = 'all' "
        "ORDER BY ABS(net_value_sek) DESC LIMIT 1"
    ).fetchone()[0]
    reference.marketcaps(built, providers=[OneCapProvider(lei, 5.0e9)])
    aggregate.run(built)

    companies = reads.facts(built).meta.companies
    assert next(c for c in companies if c.lei == lei).market_cap == pytest.approx(5.0e9)
    # everyone else still null
    assert all(c.market_cap is None for c in companies if c.lei != lei)


@pytest.mark.parametrize(
    "name,short",
    [
        ("Smart Eye Aktiebolag (publ)", "Smart Eye"),
        ("Svenska Handelsbanken AB (publ)", "Svenska Handelsbanken"),
        ("Cassandra Oil AB ", "Cassandra Oil"),
        ("AB Volvo", "Volvo"),
        ("Aktiebolaget Electrolux", "Electrolux"),
        ("Investment AB Öresund", "Investment AB Öresund"),   # never mid-name
        ("Kitron ASA", "Kitron"),
        ("Nimbus Group AB (publ)", "Nimbus Group"),
        ("Färna Invest", "Färna Invest"),
        ("AB", "AB"),                                          # never to nothing
    ],
)
def test_short_name_drops_the_legal_form(name, short):
    assert reads.short_name(name) == short


def _spread_over_days(conn, lei, dates):
    """Re-date `lei`'s rows, newest first, onto `dates` (newest first too), so
    the order is unchanged. The fixture files the busiest company's rows all
    on one day, which leaves the cap nothing to cut."""
    ids = [r[0] for r in conn.execute(
        "SELECT raw_id FROM transaction_norm WHERE lei = ? "
        "ORDER BY transaction_date DESC, published_at DESC, raw_id DESC", (lei,))]
    assert len(ids) == len(dates)
    conn.executemany("UPDATE transaction_norm SET transaction_date = ? WHERE raw_id = ?",
                     [(d, i) for i, d in zip(ids, dates)])


_FIVE_DAYS = ["2026-04-17", "2026-04-16", "2026-04-16", "2026-04-16", "2026-04-15"]


def test_company_detail_caps_transactions_but_reports_total(built, monkeypatch):
    monkeypatch.setattr(config, "COMPANY_TX_LIMIT", 1)
    lei = _busiest_lei(built)
    _spread_over_days(built, lei, _FIVE_DAYS)
    d = reads.company_detail(built, lei)
    assert d is not None
    assert len(d.recent_transactions) == 1
    assert d.tx_count_total == 5


def test_company_detail_cap_finishes_the_day_it_lands_in(built, monkeypatch):
    # the page groups a person's rows per day — a cap through the middle of a
    # day would show half a group
    monkeypatch.setattr(config, "COMPANY_TX_LIMIT", 2)
    lei = _busiest_lei(built)
    _spread_over_days(built, lei, _FIVE_DAYS)
    recent = reads.company_detail(built, lei).recent_transactions
    full = reads.company_transactions(built, lei).transactions
    assert [t.transaction_date for t in recent] == _FIVE_DAYS[:4]
    assert full[:4] == recent
    assert full[4].transaction_date < recent[-1].transaction_date


def test_company_detail_follows_issuer_alias(built):
    # the two busiest LEIs: fold `alias` into `canon`
    alias, canon = [r[0] for r in built.execute(
        "SELECT n.lei FROM transaction_norm n JOIN company c ON c.lei = n.lei "
        "GROUP BY n.lei ORDER BY COUNT(*) DESC, n.lei LIMIT 2"
    )]
    n = dict(built.execute(
        "SELECT lei, COUNT(*) FROM transaction_norm WHERE lei IN (?, ?) GROUP BY lei",
        (alias, canon),
    ).fetchall())
    built.execute("INSERT INTO issuer_alias VALUES (?, ?, 'test')", (alias, canon))

    merged = reads.company_detail(built, canon)
    assert merged.tx_count_total == n[alias] + n[canon]
    assert len(merged.recent_transactions) == min(n[alias] + n[canon],
                                                  config.COMPANY_TX_LIMIT)
    # the alias keeps its company row but owns no transactions any more
    folded = reads.company_detail(built, alias)
    assert folded.tx_count_total == 0
    assert folded.recent_transactions == []

    # the full history follows the same merge
    assert reads.company_transactions(built, canon).count == n[alias] + n[canon]
    assert reads.company_transactions(built, alias).transactions == []


def _busiest_lei(conn):
    return conn.execute(
        "SELECT n.lei FROM transaction_norm n JOIN company c ON c.lei = n.lei "
        "GROUP BY n.lei ORDER BY COUNT(*) DESC, n.lei LIMIT 1"
    ).fetchone()[0]


def test_company_transactions_is_the_full_history_with_recent_as_prefix(built, monkeypatch):
    monkeypatch.setattr(config, "COMPANY_TX_LIMIT", 2)
    lei = _busiest_lei(built)
    _spread_over_days(built, lei, ["2026-04-17", "2026-04-16", "2026-04-15",
                                   "2026-04-14", "2026-04-13"])
    d = reads.company_detail(built, lei)
    full = reads.company_transactions(built, lei)
    assert full.count == len(full.transactions) == d.tx_count_total
    assert d.tx_counted_total == sum(t.is_counted for t in full.transactions)
    assert d.tx_count_total > len(d.recent_transactions) == 2
    # the page shows the capped list, then swaps in the full one and groups by
    # array order — so the capped list must be exactly its first rows
    assert full.transactions[:2] == d.recent_transactions


def test_every_transaction_carries_the_name_it_was_filed_under(built):
    lei = _busiest_lei(built)
    d = reads.company_detail(built, lei)
    rows = reads.company_transactions(built, lei).transactions
    assert all(t.issuer_name for t in rows)
    # what the name-variant filter relies on: each variant's rows are exactly
    # the rows carrying that issuer_name
    per_name: dict[str, int] = {}
    for t in rows:
        per_name[t.issuer_name] = per_name.get(t.issuer_name, 0) + 1
    assert per_name == {v.name: v.n_rows for v in d.name_variants}


def test_company_detail_ships_every_period_window(built):
    lei = _busiest_lei(built)
    windows = reads.company_detail(built, lei).windows
    assert [w.period for w in windows] == list(config.AGG_PERIODS)
    assert all(w.start <= w.end for w in windows)
    # where the aggregate wrote a window, the bounds are the periods table's own
    stored = {
        r["period"]: (r["period_start"], r["period_end"])
        for r in built.execute(
            "SELECT DISTINCT period, period_start, period_end FROM agg_company_period")
    }
    for w in windows:
        if w.period in stored:
            assert (w.start, w.end) == stored[w.period]
        else:
            assert (w.start, w.end) == config.period_bounds(w.period, config.today())


def test_company_detail_unknown_lei_is_none(built):
    assert reads.company_detail(built, "NOSUCHLEI0000000000") is None


def test_company_index_fields(built):
    ci = reads.company_index(built)
    assert set(ci.companies[0].model_dump()) == {"lei", "name", "short_name", "ticker"}


# ── tx-index.json + tx/{month}.json ───────────────────────────────────────
def test_transaction_months_hold_every_row_once_in_its_own_month(built):
    index, months = reads.transaction_months(built)
    norm = built.execute("SELECT COUNT(*) FROM transaction_norm").fetchone()[0]
    assert index.row_count == sum(m.count for m in months) == norm
    assert [e.month for e in index.months] == [m.month for m in months]
    assert [m.month for m in months] == sorted((m.month for m in months), reverse=True)
    date_at = index.fields.index("transaction_date")
    for m in months:
        assert m.count == len(m.rows)
        assert all(len(r) == len(index.fields) for r in m.rows)
        assert all(r[date_at].startswith(m.month) for r in m.rows)
        # newest first, the company list's order
        dates = [r[date_at] for r in m.rows]
        assert dates == sorted(dates, reverse=True)


def test_transaction_rows_carry_a_value_only_when_it_is_believed(built):
    index, months = reads.transaction_months(built)
    f = {name: k for k, name in enumerate(index.fields)}
    rows = [r for m in months for r in m.rows]
    believed = built.execute(
        "SELECT COUNT(*) FROM transaction_norm WHERE value_exclude_reason IS NULL "
        "AND gross_value_sek IS NOT NULL").fetchone()[0]
    assert sum(r[f["value_sek"]] is not None for r in rows) == believed
    assert all(r[f["reason"]] is None for r in rows if r[f["counted"]] == 1)


def test_transaction_rows_follow_issuer_alias(built):
    a, b = built.execute(
        "SELECT DISTINCT lei FROM transaction_norm WHERE lei <> '' ORDER BY lei LIMIT 2"
    ).fetchall()
    built.execute("INSERT INTO issuer_alias (alias_lei, canonical_lei) VALUES (?, ?)",
                  (b["lei"], a["lei"]))
    index, months = reads.transaction_months(built)
    lei_at = index.fields.index("lei")
    leis = {r[lei_at] for m in months for r in m.rows}
    assert a["lei"] in leis and b["lei"] not in leis


def _exported_tickers(conn, lei):
    return {
        next(c for c in reads.facts(conn).meta.companies if c.lei == lei).ticker,
        next(c for c in reads.company_index(conn).companies if c.lei == lei).ticker,
        reads.company_detail(conn, lei).ticker,
    }


@pytest.mark.parametrize(
    "raw,figi_name,yahoo,expected",
    [
        ("TELE2B", "TELE2 AB-B SHS", None, "TELE2-B"),     # the class from the name
        ("BEIJB", "BEIJER REF AB", "BEIJ-B.ST", "BEIJ-B"),  # the class from Yahoo
        ("BEIJB", "BEIJER REF AB", "OTHR-A.ST", "BEIJB"),   # not the same ticker
        ("BEIJB", "BEIJER REF AB", None, "BEIJB"),          # no class anywhere
    ],
)
def test_ticker_is_exported_with_the_class_dash_separated(built, raw, figi_name, yahoo,
                                                          expected):
    lei, isin = built.execute(
        "SELECT a.lei, c.primary_isin FROM agg_company_period a "
        "JOIN company c ON c.lei = a.lei "
        "WHERE a.period = 'all' AND c.primary_isin IS NOT NULL LIMIT 1"
    ).fetchone()
    built.execute("UPDATE company SET raw_ticker = ?, figi_name = ? WHERE lei = ?",
                  (raw, figi_name, lei))
    if yahoo:
        built.execute("INSERT INTO yahoo_symbol (isin, symbol, looked_up_at) "
                      "VALUES (?, ?, date('now'))", (isin, yahoo))
    assert _exported_tickers(built, lei) == {expected}
    # the stored value stays OpenFIGI's verbatim
    assert built.execute("SELECT raw_ticker FROM company WHERE lei = ?",
                         (lei,)).fetchone()[0] == raw


# ── export_static ─────────────────────────────────────────────────────────
def test_export_connection_is_read_only(built, tmp_path):
    """`insyn export-static` reads through `db.connect(read_only=True)`: reads
    work, and any write is refused by SQLite rather than silently applied."""
    ro = db.connect(tmp_path / "t.db", read_only=True)
    try:
        assert reads.meta(ro).norm_rows > 0
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("CREATE TABLE hack (x)")
        with pytest.raises(sqlite3.OperationalError):
            ro.execute("UPDATE transaction_norm SET nature = 'x'")
    finally:
        ro.close()


def test_export_writes_the_documented_file_set(built, tmp_path):
    s = export_static.export(built, tmp_path / "dist")
    names = {p.relative_to(s.out_dir).as_posix() for p in s.out_dir.rglob("*.json")}
    assert {"meta.json", "companies.json", "data-quality.json", "facts-meta.json"} <= names
    years = json.loads((s.out_dir / "facts-meta.json").read_text())["years"]
    assert years and {f"facts/{y}.json" for y in years} == {
        n for n in names if n.startswith("facts/")}
    assert any(n.startswith("company/") for n in names)
    assert {n.replace("company/", "company-tx/", 1)
            for n in names if n.startswith("company/")} <= names
    months = json.loads((s.out_dir / "tx-index.json").read_text())["months"]
    assert months and {f"tx/{m['month']}.json" for m in months} == {
        n for n in names if n.startswith("tx/")}
    assert not s.warnings


def test_every_exported_file_is_nonempty_valid_json(built, tmp_path):
    s = export_static.export(built, tmp_path / "dist")
    for f in s.out_dir.rglob("*.json"):
        doc = json.loads(f.read_text())
        assert doc


def test_export_is_deterministic(built, tmp_path):
    a = export_static.export(built, tmp_path / "a")
    b = export_static.export(built, tmp_path / "b")
    for fa in a.out_dir.rglob("*.json"):
        fb = b.out_dir / fa.relative_to(a.out_dir)
        # computed_at differs; everything else must be byte-identical
        da = json.loads(fa.read_text())
        db_ = json.loads(fb.read_text())
        for d in (da, db_):
            d.pop("computed_at", None)
        assert da == db_


def test_export_total_size_is_small(built, tmp_path):
    s = export_static.export(built, tmp_path / "dist")
    assert s.bytes < 5_000_000  # "a few MB, not tens"


def test_export_flags_a_market_cap_zero_leak(built, tmp_path, monkeypatch):
    # force the guard's failure mode: a company in facts-meta with market_cap == 0
    real = reads.facts

    def poisoned(conn, windows=None):
        f = real(conn, windows)
        f.meta.companies[0].market_cap = 0.0
        return f

    monkeypatch.setattr(reads, "facts", poisoned)
    s = export_static.export(built, tmp_path / "dist")
    assert s.warnings


def test_unverifiable_reason_says_why_there_is_no_market_cap(built, monkeypatch):
    monkeypatch.setattr(config, "today", lambda: date(2026, 10, 13))
    lei = _busiest_lei(built)
    reason = lambda: reads.company_detail(built, lei).unverifiable_reason

    built.execute("UPDATE transaction_norm SET published_date = '2026-10-01' WHERE lei = ?",
                  (lei,))
    built.execute("UPDATE company SET raw_ticker = NULL WHERE lei = ?", (lei,))
    assert reason() == "no_ticker"

    built.execute("UPDATE company SET raw_ticker = 'ERICB' WHERE lei = ?", (lei,))
    assert reason() == "no_quote"

    # nothing filed for two years outranks the ticker: a delisted share keeps one
    built.execute("UPDATE transaction_norm SET published_date = '2024-10-01' WHERE lei = ?",
                  (lei,))
    assert reason() == "inactive"

    # no share ISIN outranks everything: there was never a listing to price
    built.execute("UPDATE transaction_norm SET instrument_type = 'Obligation' WHERE lei = ?",
                  (lei,))
    assert reason() == "no_share_isin"

    reference.marketcaps(built, providers=[OneCapProvider(lei, 5.0e9)])
    d = reads.company_detail(built, lei)
    assert (d.verification, d.unverifiable_reason) == ("ok", None)


def _board_on(built, monkeypatch, tmp_path):
    """Export with `today` just after the fixture's newest row, so the board's
    window holds counted rows (the real today leaves it empty)."""
    newest = built.execute(
        "SELECT MAX(transaction_date) FROM transaction_norm WHERE is_counted = 1"
    ).fetchone()[0]
    monkeypatch.setattr(config, "today", lambda: date.fromisoformat(newest))
    aggregate.aggregate_periods(built)
    return export_static.export(built, tmp_path / "dist")


def test_board_is_the_default_window_of_the_facts(built, monkeypatch, tmp_path):
    from insynshandel import doctor

    s = _board_on(built, monkeypatch, tmp_path)
    board = json.loads((s.out_dir / "board.json").read_text())
    assert board["period"] == config.BOARD_PERIOD and board["entries"]
    good, detail = doctor.board_parity(built, s.out_dir)
    assert good, detail


def test_board_parity_catches_a_drifted_board(built, monkeypatch, tmp_path):
    from insynshandel import doctor

    s = _board_on(built, monkeypatch, tmp_path)
    path = s.out_dir / "board.json"
    board = json.loads(path.read_text())
    board["entries"][0]["tx"] += 1
    path.write_text(json.dumps(board))
    good, _ = doctor.board_parity(built, s.out_dir)
    assert not good


# ── the price change since insiders bought ────────────────────────────────
def test_facts_ship_shares_only_on_the_primary_isin_share_rows(built):
    f = reads.facts(built)
    lo, hi = config.period_bounds("all", config.today())
    primary = built.execute(
        """
        SELECT COUNT(*) FROM transaction_norm n
          LEFT JOIN issuer_alias a ON a.alias_lei = n.lei
          JOIN company c ON c.lei = COALESCE(a.canonical_lei, n.lei)
         WHERE n.value_exclude_reason IS NULL AND n.isin <> ''
           AND n.isin = c.primary_isin AND n.volume > 0.5
           AND COALESCE(n.instrument_type, '') IN ('Aktie', 'Depåbevis', 'Kapitalandelsbevis', '')
           AND n.price > 0
           AND n.transaction_date BETWEEN ? AND ?
        """, (lo, hi)).fetchone()[0]
    assert primary > 0
    assert all(len(y.q) == y.count for y in f.years)
    assert sum(q > 0 for y in f.years for q in y.q) == primary
    # FI files options under the underlying's ISIN: never average their premiums
    names = [ins.name for ins in f.meta.instruments]
    assert all(names[i] in config.SHARE_INSTRUMENT_TYPES
               for y in f.years for i, q in zip(y.i, y.q, strict=True) if q > 0)


def test_board_share_sums_reproduce_transaction_norm(built, monkeypatch, tmp_path):
    from insynshandel import doctor

    s = _board_on(built, monkeypatch, tmp_path)
    good, detail = doctor.board_shares_parity(built, s.out_dir)
    assert good, detail
    path = s.out_dir / "board.json"
    board = json.loads(path.read_text())
    hit = next(e for e in board["entries"] if e["buy_q"])
    hit["buy_q"] += 10
    path.write_text(json.dumps(board))
    assert not doctor.board_shares_parity(built, s.out_dir)[0]


def test_stale_price_is_not_shipped(built, monkeypatch):
    lei = built.execute("SELECT lei FROM company LIMIT 1").fetchone()["lei"]
    built.execute(
        "INSERT INTO market_cap (lei, as_of, market_cap, currency, market_cap_sek, source, "
        "price, price_currency, price_sek) VALUES (?, '2026-09-08', 1e9, 'SEK', 1e9, 't', "
        "100, 'SEK', 100)", (lei,))

    def price():
        return next(c.price for c in reads.facts(built).meta.companies if c.lei == lei)

    monkeypatch.setattr(config, "today", lambda: date(2026, 9, 10))
    assert price() == 100
    monkeypatch.setattr(config, "today", lambda: date(2026, 10, 10))
    assert price() is None


# ── short interest (FI's blankningsregister) ──────────────────────────────
def _shorts(conn, day, rows):
    """A short_interest snapshot for `day`: [(lei, pct)]."""
    conn.execute("INSERT INTO short_fetch (fetched_on, fetched_at, n_rows) VALUES (?, ?, ?)",
                 (day, day + "T12:00:00", len(rows)))
    conn.executemany(
        "INSERT INTO short_interest (lei, fetched_on, issuer_name, short_pct, position_date) "
        "VALUES (?, ?, 'x', ?, ?)", [(lei, day, pct, day) for lei, pct in rows])


def test_short_interest_reaches_facts_board_and_company_detail(built, monkeypatch, tmp_path):
    from insynshandel import doctor

    s = _board_on(built, monkeypatch, tmp_path)   # pins today; exports once
    today = config.today().isoformat()
    lei = json.loads((s.out_dir / "board.json").read_text())["entries"][0]["lei"]
    _shorts(built, today, [(lei, 3.5)])
    s = export_static.export(built, tmp_path / "dist2")

    companies = json.loads((s.out_dir / "facts-meta.json").read_text())["companies"]
    by_lei = {c["lei"]: c["short_pct"] for c in companies}
    assert by_lei[lei] == 3.5
    # fetched today, not on FI's list: below 0.1 %, shipped as 0 — not unknown
    assert all(v == 0.0 for k, v in by_lei.items() if k != lei)
    board = json.loads((s.out_dir / "board.json").read_text())
    assert next(e for e in board["entries"] if e["lei"] == lei)["short_pct"] == 3.5
    d = reads.company_detail(built, lei)
    assert (d.short_pct, d.short_position_date, d.short_as_of) == (3.5, today, today)
    assert doctor.short_parity(built, s.out_dir)[0]


def test_stale_short_interest_is_not_shipped(built, monkeypatch):
    lei = built.execute("SELECT lei FROM company LIMIT 1").fetchone()["lei"]
    _shorts(built, "2026-09-08", [(lei, 2.0)])

    def short():
        return next(c.short_pct for c in reads.facts(built).meta.companies if c.lei == lei)

    monkeypatch.setattr(config, "today", lambda: date(2026, 9, 10))
    assert short() == 2.0
    monkeypatch.setattr(config, "today", lambda: date(2026, 10, 10))
    assert short() is None
    assert reads.company_detail(built, lei).short_pct is None


def test_never_fetched_short_interest_is_null(built):
    assert all(c.short_pct is None for c in reads.facts(built).meta.companies)


def test_short_parity_catches_a_drifted_figure(built, monkeypatch, tmp_path):
    from insynshandel import doctor

    s = _board_on(built, monkeypatch, tmp_path)
    lei = built.execute("SELECT lei FROM company LIMIT 1").fetchone()["lei"]
    _shorts(built, config.today().isoformat(), [(lei, 1.5)])
    s = export_static.export(built, tmp_path / "dist2")
    assert doctor.short_parity(built, s.out_dir)[0]
    path = s.out_dir / "facts-meta.json"
    fm = json.loads(path.read_text())
    next(c for c in fm["companies"] if c["lei"] == lei)["short_pct"] = 9.9
    path.write_text(json.dumps(fm))
    assert not doctor.short_parity(built, s.out_dir)[0]
