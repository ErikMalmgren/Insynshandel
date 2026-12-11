"""export-pages — static HTML for search engines, from the exported JSON.
Hermetic: the sample export is built, exported, then rendered."""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from datetime import date
from pathlib import Path

import pytest

from insynshandel import cli, export_pages, export_static, schemas
from insynshandel.export_pages import SITE, TemplateDrift
from insynshandel.pipeline import aggregate, ingest, normalize, reference
from insynshandel.sources import fi

FRONTEND = Path(__file__).resolve().parent.parent / "frontend"
_FX = [(ccy, d, r) for ccy in ("GBP", "CAD", "EUR", "USD")
       for d, r in (("2016-01-01", 10.0), ("2026-01-01", 11.0))]
_SM = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


@pytest.fixture
def dist(db_conn, sample_export_bytes, tmp_path) -> Path:
    """The sample export, built as test_export's `built` does, then exported."""
    db_conn.executemany(
        "INSERT INTO fx_rate (currency, rate_date, sek_per_unit) VALUES (?, ?, ?)", _FX
    )
    rows = fi.parse_export(sample_export_bytes)
    leaf = fi.Leaf(date(2016, 7, 1), date(2026, 5, 1), rows, truncated=False)
    ingest.write_leaf(db_conn, ingest._open_batch(db_conn, "t", leaf), leaf)
    normalize.normalize(db_conn)
    reference.build_companies(db_conn)
    aggregate.run(db_conn)
    out = tmp_path / "dist"
    export_static.export(db_conn, out)
    _give_tickers(out)
    return out


def _give_tickers(dist: Path) -> None:
    """The sample resolves no tickers (no OpenFIGI here), and a company
    without one is never indexed — so every company gets one."""
    index = _json(dist / "companies.json")
    for k, c in enumerate(index["companies"]):
        c["ticker"] = f"T{k}"
        path = dist / "company" / f"{c['lei']}.json"
        if path.exists():
            _put(path, {**_json(path), "ticker": c["ticker"]})
    _put(dist / "companies.json", index)


def _render(dist: Path, tmp_path: Path, frontend: Path = FRONTEND) -> Path:
    out = tmp_path / "pages"
    s = export_pages.export(dist, frontend, out)
    assert not s.warnings, s.warnings
    return out


def _json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _put(path: Path, body: dict) -> None:
    path.write_text(json.dumps(body, ensure_ascii=False), encoding="utf-8")


def _details(dist: Path) -> dict[str, dict]:
    return {p.stem: _json(p) for p in (dist / "company").glob("*.json")}


def _indexable(dist: Path) -> set[str]:
    details = _details(dist)
    owners = export_pages.isin_owners(
        {k: schemas.CompanyDetail.model_validate(v) for k, v in details.items()})
    return {k for k, d in details.items()
            if d["tx_counted_total"] >= 1 and d["ticker"] and owners.get(d["primary_isin"]) == k
            and export_pages.looks_like_an_organisation(d["name"])}


def _sitemap(pages: Path) -> dict[str, str | None]:
    root = ET.fromstring((pages / "sitemap.xml").read_text(encoding="utf-8"))
    out = {}
    for u in root.iter(f"{_SM}url"):
        mod = u.find(f"{_SM}lastmod")
        out[u.find(f"{_SM}loc").text] = mod.text if mod is not None else None
    return out


# ── pages ─────────────────────────────────────────────────────────────────

def test_a_page_per_company_with_its_own_canonical_title_and_h1(dist, tmp_path):
    pages = _render(dist, tmp_path)
    index = _json(dist / "companies.json")["companies"]
    assert index
    for c in index:
        html = (pages / "company" / c["lei"] / "index.html").read_text(encoding="utf-8")
        d = _details(dist)[c["lei"]]
        assert html.count('<link rel="canonical"') == 1
        assert f'<link rel="canonical" href="{SITE}/company/{c["lei"]}/">' in html
        title = re.search(r"<title>([^<]*)</title>", html).group(1)
        assert title.startswith(export_pages._e(c["short_name"]))
        assert len(title) <= export_pages.TITLE_MAX or title.endswith(" – insynshandel")
        assert f'<h1 class="page-title" id="heading">{export_pages._e(d["name"])}</h1>' in html
        assert "<div id=\"detail\" data-prerendered>" in html
        assert 'data-state="loading"' not in html
        # the CSP meta stays first after the charset
        head = html.split("<head>", 1)[1]
        assert re.match(r'\s*<meta charset="UTF-8">\s*<!--[^>]*-->\s*<meta http-equiv="Content-Security-Policy"',
                        head)


def test_no_insider_name_reaches_any_generated_file(dist, tmp_path):
    """The privacy guard. Names live in pdmr — and in position, which in the
    free-text years often holds the name too, and in instrument_name — so one
    filing is made to carry a name in all three."""
    names = {t["pdmr"] for p in (dist / "company-tx").glob("*.json")
             for t in _json(p)["transactions"] if t["pdmr"]}
    assert names
    planted = "Ålice Plantedsson"
    lei, d = next((k, v) for k, v in _details(dist).items()
                  if any(t["is_counted"] for t in v["recent_transactions"]))
    t = next(t for t in d["recent_transactions"] if t["is_counted"])
    t.update(pdmr=planted, position=f"VD {planted}", instrument_name=f"{planted} warrant")
    _put(dist / "company" / f"{lei}.json", d)

    pages = _render(dist, tmp_path)
    blobs = [p.read_text(encoding="utf-8") for p in pages.rglob("*") if p.is_file()]
    assert planted in (dist / "company" / f"{lei}.json").read_text(encoding="utf-8")
    for name in names | {planted}:
        assert not any(name in b for b in blobs), name


def test_indexed_only_with_a_counted_trade_a_ticker_its_own_isin_and_an_organisation_name(
        dist, tmp_path):
    """Four ways out of the index: nothing counted; no ticker; filing under
    another issuer's primary ISIN with fewer rows than that issuer — FI's
    wrong LEIs, an insider's own among them; and a person's name."""
    details = _details(dist)
    counted = sorted((k for k, d in details.items() if d["tx_counted_total"] >= 1 and d["primary_isin"]
                      and export_pages.looks_like_an_organisation(d["name"])),
                     key=lambda k: -details[k]["tx_count_total"])
    assert len(counted) >= 5
    owner, stray, no_ticker, nothing, person = counted[:5]
    edits = {stray: {"primary_isin": details[owner]["primary_isin"]},   # fewer rows than owner
             no_ticker: {"ticker": None},
             nothing: {"tx_counted_total": 0},
             person: {"name": "Bertil Provström"}}
    for k, change in edits.items():
        details[k].update(change)
        _put(dist / "company" / f"{k}.json", details[k])

    pages = _render(dist, tmp_path)
    sm = _sitemap(pages)
    expected = _indexable(dist)
    assert owner in expected and not expected & set(edits)
    for k in details:
        html = (pages / "company" / k / "index.html").read_text(encoding="utf-8")
        assert ('<meta name="robots" content="noindex">' in html) is (k not in expected), k
        assert (f"{SITE}/company/{k}/" in sm) is (k in expected), k
    hub = (pages / "company.html").read_text(encoding="utf-8")
    for k in edits:
        assert f"/company/{k}/" not in hub


def test_sitemap_holds_the_static_pages_and_the_indexable_companies_with_data_dates(dist, tmp_path):
    pages = _render(dist, tmp_path)
    sm = _sitemap(pages)
    meta = _json(dist / "meta.json")
    assert sm[f"{SITE}/"] == meta["coverage_last_day"]
    assert {f"{SITE}/transactions.html", f"{SITE}/company.html", f"{SITE}/about.html"} <= sm.keys()
    companies = {k: v for k, v in sm.items() if "/company/" in k}
    indexable = _indexable(dist)
    assert indexable
    assert companies.keys() == {f"{SITE}/company/{k}/" for k in indexable}
    for k in indexable:
        d = _details(dist)[k]
        days = [t["published_date"][:10] for t in d["recent_transactions"]]
        days += [d["short_position_date"]] if d["short_position_date"] else []
        assert companies[f"{SITE}/company/{k}/"] == max(days)


def test_the_company_index_links_every_indexed_page_and_no_other(dist, tmp_path):
    pages = _render(dist, tmp_path)
    html = (pages / "company.html").read_text(encoding="utf-8")
    indexed = _indexable(dist)
    for c in _json(dist / "companies.json")["companies"]:
        link = f'<a href="/company/{c["lei"]}/">{export_pages._e(c["name"])}</a>'
        assert (link in html) is (c["lei"] in indexed), c["lei"]
    assert '<div id="picker">' in html and f'<link rel="canonical" href="{SITE}/company.html">' in html
    assert "noindex" not in html


def test_the_leaderboard_ships_its_landing_rows(dist, tmp_path):
    pages = _render(dist, tmp_path)
    html = (pages / "index.html").read_text(encoding="utf-8")
    board = _json(dist / "board.json")
    rows = re.search(r'<tbody id="board-body" data-prerendered>(.*?)</tbody>', html, re.DOTALL).group(1)
    shown = [e for e in board["entries"] if e["lei"] in _indexable(dist)]
    assert rows.count("<tr>") == len(shown)
    for e in board["entries"]:
        assert (f'href="/company/{e["lei"]}/"' in rows) is (e in shown)
    assert '<tr id="board-head"><th' in html


def test_names_are_escaped_in_the_html_and_the_json_ld(dist, tmp_path):
    evil = 'Evil </script><b>&"Co AB'
    index = _json(dist / "companies.json")
    first = next(c for c in index["companies"] if c["lei"] in _indexable(dist))
    lei = first["lei"]
    first.update(name=evil, short_name=evil)
    _put(dist / "companies.json", index)
    d = _json(dist / "company" / f"{lei}.json")
    d["name"] = evil
    _put(dist / "company" / f"{lei}.json", d)

    pages = _render(dist, tmp_path)
    for path in (pages / "company" / lei / "index.html", pages / "company.html"):
        html = path.read_text(encoding="utf-8")
        assert evil not in html and "<b>" not in html
    html = (pages / "company" / lei / "index.html").read_text(encoding="utf-8")
    ld = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL).group(1)
    assert json.loads(ld)["@graph"][0]["about"]["name"] == evil


@pytest.mark.parametrize("snippet", ['<div id="detail"></div>', '<tr id="board-head"></tr>'])
@pytest.mark.parametrize("change", ["missing", "twice"])
def test_template_drift_fails_the_build(dist, tmp_path, snippet, change):
    front = tmp_path / "frontend"
    front.mkdir()
    for name in ("company.html", "index.html"):
        text = (FRONTEND / name).read_text(encoding="utf-8")
        if snippet in text:
            text = text.replace(snippet, "" if change == "missing" else snippet * 2)
        (front / name).write_text(text, encoding="utf-8")
    with pytest.raises(TemplateDrift):
        export_pages.export(dist, front, tmp_path / "pages")


# ── words and numbers ─────────────────────────────────────────────────────

def _period(period, buy, sell, start="2016-07-01"):
    return schemas.CompanyPeriod(period=period, period_start=start, period_end="2026-12-01",
                                 buy_value_sek=buy, sell_value_sek=sell, net_value_sek=buy - sell,
                                 tx_count=1, buyer_count=1, seller_count=0)


def _detail(periods, short_pct=None, counted=1):
    tx = schemas.CompanyTransaction(
        transaction_date="2019-05-02", published_date="2019-05-03", issuer_name="X AB", pdmr="P",
        position="VD", nature="Förvärv", sign=1, is_counted=1, instrument_type="Aktie",
        instrument_name="X", isin="SE0", volume=1.0, price=1.0, currency="SEK",
        gross_value_sek=1.0, verification="ok", exclude_reason=None)
    return schemas.CompanyDetail(
        lei="A" * 20, name="X AB", ticker=None, primary_isin=None, market_cap=None,
        market_cap_as_of=None, short_pct=short_pct, short_position_date=None, short_as_of=None,
        verification="unverifiable", unverifiable_reason=None, name_variants=[], periods=periods,
        windows=[], tx_count_total=3, tx_counted_total=counted, recent_transactions=[tx],
        computed_at="2026-12-01T08:00:00+01:00")


_X = schemas.CompanyIndexEntry(lei="A" * 20, name="X AB", short_name="X", ticker=None)


def test_the_description_uses_the_last_year_when_anything_was_counted_there():
    d = _detail([_period("365d", 12_400_000, 0), _period("all", 20e6, 1e6)], short_pct=2.5)
    assert export_pages.company_description(_X, d) == (
        "Insiders i X har senaste 12 månaderna köpt för 12,4 mkr. Blankning 2,50 %. "
        "Alla insynsaffärer från FI:s insynsregister, i SEK.")


def test_the_description_falls_back_to_all_time_and_never_says_zero():
    d = _detail([_period("365d", 0, 0), _period("all", 450_000, 3_100_000, start="2017-02-01")])
    text = export_pages.company_description(_X, d)
    assert text.startswith("Insiders i X har sedan 2017 köpt för 450 tkr och sålt för 3,1 mkr. "
                           "Senaste insynsaffär 2019-05-02.")
    assert "0 kr" not in text


def test_the_description_of_a_company_with_nothing_counted():
    text = export_pages.company_description(_X, _detail([], counted=0))
    assert text.startswith("3 rapporter om X i FI:s insynsregister, men inga köp")


def test_a_long_name_drops_the_title_suffix():
    long = schemas.CompanyIndexEntry(lei="A" * 20, name="n", short_name="N" * 50, ticker="NN-B")
    assert export_pages.company_title(long) == f"{'N' * 50} (NN-B) – insynshandel"
    assert export_pages.company_title(_X) == "X – insynshandel, insiderköp och blankning"


@pytest.mark.parametrize("value, signed, text", [
    (800_107_853, False, "800,1 mn"),
    (800_107_853, True, "+800,1 mn"),
    (-1234, True, "−1,2 tn"),
    (12_173_188_642, False, "12,2 md"),
    (999, False, "999"),
    (0, True, "0"),
])
def test_compact_matches_the_page_scripts(value, signed, text):
    assert export_pages.compact(value, signed=signed) == text


def test_short_interest_and_prose_money():
    assert export_pages.short(0) == "< 0,1 %"
    assert export_pages.short(4.26) == "4,26 %"
    assert export_pages.kr(1_234_000_000) == "1,2 mdkr"
    assert export_pages.kr(999) == "999 kr"


# ── the command ───────────────────────────────────────────────────────────

def test_cli_renders_and_fails_on_a_missing_company_file(dist, tmp_path, capsys):
    out = tmp_path / "pages"
    assert cli.main(["export-pages", "--data", str(dist), "--frontend", str(FRONTEND),
                     "--out", str(out)]) == 0
    assert (out / "sitemap.xml").exists()
    next((dist / "company").glob("*.json")).unlink()
    assert cli.main(["export-pages", "--data", str(dist), "--frontend", str(FRONTEND),
                     "--out", str(out)]) == 1
    assert "!!" in capsys.readouterr().out


@pytest.mark.parametrize("name, organisation", [
    ("Telefonaktiebolaget LM Ericsson", True),
    ("Svenska Cellulosa Aktiebolaget SCA", True),
    ("Volvo Car AB (publ)", True),
    ("Catena Media P.L.C", True),
    ("Lundin Mining Corporation", True),
    ("Equinor ASA", True),
    ("Bertil Provström", False),
    ("Ålice Testsson", False),
])
def test_a_person_s_name_is_no_organisation(name, organisation):
    assert export_pages.looks_like_an_organisation(name) is organisation
