"""Static HTML for search engines, rendered from the exported JSON.

A crawler that runs no script, or that cannot fetch /data/company/, still
gets real pages:

    company/{lei}/index.html   one page per company: a Swedish title and
                               description, a self canonical, JSON-LD, and the
                               facts, periods and latest counted trades as
                               plain HTML. company.js replaces #detail in a
                               browser. noindex unless indexable().
    company.html               the picker, its list filled with a link to
                               every indexable company. This is the crawl hub.
    index.html                 the leaderboard, its table filled from
                               board.json for the first paint, indexable
                               companies only
    sitemap.xml                the static pages and every indexable company

The input is export_static's --out directory, read back through the same
schemas, so a page can never disagree with the JSON beside it. The templates
are the shipped frontend/*.html files. Each injection replaces exactly one
match of a pattern and raises TemplateDrift otherwise: an edit to the HTML
fails the build rather than shipping pages without their SEO.

**No insider names.** A company page is indexed, so the people in it must
not be. Nothing here reads `pdmr`, `position` (FI's Befattning is free text
and often holds the name, e.g. "VD Bertil Provström") or `instrument_name`.
Nor is every "company" one: FI files some reports under the LEI of an
insider, their holding company or their bank, so "issuers" named after a
person exist in the data, some even with a ticker. indexable() keeps those out
of the index, the sitemap and the static lists. A visitor still gets
everything from the page scripts; robots.txt keeps crawlers out of /data/,
so what a search engine can index is exactly what this module writes.
"""

from __future__ import annotations

import html
import json
import re
import shutil
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from . import schemas

SITE = "https://insyn.malmgren.dev"
SITE_NAME = "Insynshandel"

RECENT_ROWS = 25        # counted transactions on a static company page
TITLE_MAX = 70          # past this, a search result truncates the title

_LEI_RE = re.compile(r"^[A-Za-z0-9]{18,20}$")

# company.js's order and labels
_PERIOD_ORDER = ("7d", "30d", "90d", "365d", "ytd", "all")
_PERIOD_LABEL = {"7d": "7 days", "30d": "30 days", "90d": "90 days", "365d": "365 days",
                 "ytd": "year to date", "all": "all time"}

_NBSP = " "
_MINUS = "−"       # what Intl's sv-SE formats a negative number with


class TemplateDrift(RuntimeError):
    """A pattern the generator injects at no longer matches the template
    exactly once."""


@dataclass
class PagesSummary:
    out_dir: Path
    files: int = 0
    companies: int = 0
    indexable: int = 0
    warnings: list[str] = field(default_factory=list)


def company_url(lei: str) -> str:
    return f"/company/{lei}/"


# ── formatting: insyn.js's fmt, in Python ──────────────────────────────────

def _e(s: object) -> str:
    return html.escape(str(s), quote=True)


def _sv(x: float, decimals: int = 1) -> str:
    """A number the sv-SE way: decimal comma, NBSP between thousands, at most
    `decimals` decimals with trailing zeros dropped. Unsigned."""
    s = f"{abs(x):,.{decimals}f}"
    if decimals:
        s = s.rstrip("0").rstrip(".")
    return s.replace(",", _NBSP).replace(".", ",")


def _signed(v: float, text: str, signed: bool) -> str:
    if v < 0 and text != "0":
        return _MINUS + text
    if signed and v > 0:
        return "+" + text
    return text


def compact(v: float, *, signed: bool = False) -> str:
    """fmt.compact / fmt.signed: tn, mn, then md from 10⁹ up."""
    a = abs(v)
    for size, unit in ((1e9, "md"), (1e6, "mn"), (1e3, "tn")):
        if a >= size:
            return _signed(v, f"{_sv(a / size)}{_NBSP}{unit}", signed)
    return _signed(v, _sv(a, 0), signed)


def full(v: float) -> str:
    return _signed(v, _sv(v, 0), False)


def pct(ratio: float) -> str:
    """fmt.pct: a signed percentage with two fixed decimals."""
    text = f"{abs(ratio) * 100:.2f}".replace(".", ",") + f"{_NBSP}%"
    return _signed(ratio, text, True) if text != f"0,00{_NBSP}%" else text


def short(p: float) -> str:
    """fmt.short: FI's short interest, in percent. 0 = under 0.1 %."""
    if p == 0:
        return f"<{_NBSP}0,1{_NBSP}%"
    return f"{p:.2f}".replace(".", ",") + f"{_NBSP}%"


def kr(v: float) -> str:
    """Money in Swedish prose: 450 tkr, 12,4 mkr, 1,2 mdkr."""
    a = abs(v)
    if a >= 1e9:
        return f"{_sv(a / 1e9)} mdkr"
    if a >= 1e6:
        return f"{_sv(a / 1e6)} mkr"
    if a >= 1e3:
        return f"{_sv(a / 1e3, 0)} tkr"
    return f"{_sv(a, 0)} kr"


def stamp(iso: str | None) -> str:
    """insyn.js's stamp(): the export's timestamp without its offset."""
    if not iso:
        return "unknown"
    return re.sub(r"[+-]\d{2}:\d{2}$", "", iso.replace("T", " "))


# ── templates ──────────────────────────────────────────────────────────────

def _one(doc: str, pattern: str, repl: str, what: str) -> str:
    """Replace the single match of `pattern`; anything but one match is drift."""
    rx = re.compile(pattern)
    n = len(rx.findall(doc))
    if n != 1:
        raise TemplateDrift(f"{what}: {n} matches of {pattern!r}, expected exactly 1")
    return rx.sub(lambda _m: repl, doc)


def _ld(obj: dict) -> str:
    """A JSON-LD data block. `<`, `>` and `&` are escaped so no value can
    close the script element."""
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    s = s.replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")
    return f'<script type="application/ld+json">{s}</script>'


def _head(doc: str, *, title: str, description: str, url: str, noindex: bool = False,
          ld: dict | None = None) -> str:
    """Title, description and canonical, then robots, Open Graph and JSON-LD
    right after the canonical. The CSP meta stays the head's first element."""
    doc = _one(doc, r"<title>[^<]*</title>", f"<title>{_e(title)}</title>", "title")
    doc = _one(doc, r'<meta name="description" content="[^"]*">',
               f'<meta name="description" content="{_e(description)}">', "description")
    extra = [f'<link rel="canonical" href="{_e(SITE + url)}">']
    if noindex:
        extra.append('<meta name="robots" content="noindex">')
    extra += [
        '<meta property="og:type" content="website">',
        f'<meta property="og:site_name" content="{SITE_NAME}">',
        f'<meta property="og:title" content="{_e(title)}">',
        f'<meta property="og:description" content="{_e(description)}">',
        f'<meta property="og:url" content="{_e(SITE + url)}">',
    ]
    if ld:
        extra.append(_ld(ld))
    return _one(doc, r'<link rel="canonical" href="[^"]*">', "\n".join(extra), "canonical")


def _template_meta(doc: str) -> tuple[str, str]:
    """The title and description a template ships with."""
    t = re.search(r"<title>([^<]*)</title>", doc)
    d = re.search(r'<meta name="description" content="([^"]*)">', doc)
    if not t or not d:
        raise TemplateDrift("template has no <title> or description")
    return html.unescape(t.group(1)), html.unescape(d.group(1))


_STATUS = r'<p class="status" id="status" role="status" data-state="loading">[^<]*</p>'
_STATUS_READY = '<p class="status" id="status" role="status" data-state="ready"></p>'


# ── one company ────────────────────────────────────────────────────────────

def isin_owners(details: dict[str, schemas.CompanyDetail]) -> dict[str, str]:
    """Each primary ISIN's issuer: of the LEIs that list it as their primary
    ISIN, the one with the most filed rows. The others are FI's wrong LEIs —
    an insider's own, their holding company's, their bank's — reporting a
    trade in the real issuer's shares."""
    owners: dict[str, str] = {}
    for lei in sorted(details):
        d = details[lei]
        isin = d.primary_isin
        if isin and (isin not in owners
                     or d.tx_count_total > details[owners[isin]].tx_count_total):
            owners[isin] = lei
    return owners


# A word only an organisation's name carries. A person's name has none, and
# FI has filed real issuers' reports under a person's LEI — and under a
# person's name in the issuer field, which then becomes the display name.
_ORGANISATION = re.compile(
    r"aktiebolag|\b(?:ab|publ|asa|as|a/s|aps|oyj|abp|plc|p\.l\.c|ltd|limited|inc|corp|"
    r"corporation|se|sa|s\.a|nv|n\.v|bv|b\.v|gmbh|ag|spa|s\.p\.a|llc|lp|l\.p|group|holding|"
    r"holdings|company|co|bank|fund)\b", re.IGNORECASE)


def looks_like_an_organisation(name: str) -> bool:
    return _ORGANISATION.search(name) is not None


def indexable(d: schemas.CompanyDetail, owners: dict[str, str]) -> bool:
    """Worth a search result, and surely a listed company rather than a
    person: a counted transaction, a ticker, the issuer of its own primary
    ISIN (isin_owners), and a name with a legal form or the like in it. That
    last costs a few real companies filed under a bare name ("Dicot"); a
    person's name as a page title costs more. The rest are still generated,
    since links lead there, but carry noindex and stay out of every static
    list."""
    return (d.tx_counted_total >= 1 and d.ticker is not None
            and owners.get(d.primary_isin or "") == d.lei
            and looks_like_an_organisation(d.name))


def lastmod(d: schemas.CompanyDetail) -> str | None:
    """When the page's data last changed: its newest filing or its newest
    short position. Never the build time — the site redeploys every 15
    minutes, and a lastmod that always moves is one Google ignores."""
    days = [t.published_date[:10] for t in d.recent_transactions if t.published_date]
    if d.short_position_date:
        days.append(d.short_position_date[:10])
    return max(days) if days else None


def _label(entry: schemas.CompanyIndexEntry) -> str:
    return f"{entry.short_name} ({entry.ticker})" if entry.ticker else entry.short_name


def company_title(entry: schemas.CompanyIndexEntry) -> str:
    label = _label(entry)
    for suffix in (" – insynshandel, insiderköp och blankning", " – insynshandel och blankning"):
        if len(label + suffix) <= TITLE_MAX:
            return label + suffix
    return label + " – insynshandel"


def _traded(p: schemas.CompanyPeriod) -> str:
    parts = []
    if p.buy_value_sek:
        parts.append(f"köpt för {kr(p.buy_value_sek)}")
    if p.sell_value_sek:
        parts.append(f"sålt för {kr(p.sell_value_sek)}")
    return " och ".join(parts)


def _latest_counted(d: schemas.CompanyDetail) -> str | None:
    return next((t.transaction_date for t in d.recent_transactions if t.is_counted), None)


def _activity(name: str, d: schemas.CompanyDetail) -> str:
    """What the insiders did, in Swedish: the last 12 months when anything was
    counted there, otherwise all time. Never "köpt för 0 kr"."""
    per = {p.period: p for p in d.periods}
    shorted = f" Blankning {short(d.short_pct)}." if d.short_pct else ""
    year = per.get("365d")
    if year and (year.buy_value_sek or year.sell_value_sek):
        return f"Insiders i {name} har senaste 12 månaderna {_traded(year)}.{shorted}"
    every = per.get("all")
    if every and (every.buy_value_sek or every.sell_value_sek):
        latest = _latest_counted(d)
        tail = f" Senaste insynsaffär {latest}." if latest else ""
        return (f"Insiders i {name} har sedan {every.period_start[:4]} "
                f"{_traded(every)}.{tail}{shorted}")
    return (f"{_sv(d.tx_count_total, 0)} rapporter om {name} i FI:s insynsregister, "
            f"men inga köp eller försäljningar som räknas.{shorted}")


def company_description(entry: schemas.CompanyIndexEntry, d: schemas.CompanyDetail) -> str:
    return f"{_activity(entry.short_name, d)} Alla insynsaffärer från FI:s insynsregister, i SEK."


def _lede(entry: schemas.CompanyIndexEntry, d: schemas.CompanyDetail) -> str:
    return (f"Insynshandel i {d.name}: köp och försäljningar som styrelse, ledning och "
            f"deras närstående har rapporterat till Finansinspektionen. "
            f"{_activity(entry.short_name, d)}")


def _ld_company(entry: schemas.CompanyIndexEntry, d: schemas.CompanyDetail,
                title: str, description: str) -> dict:
    url = SITE + company_url(d.lei)
    org: dict = {"@type": "Corporation", "name": d.name, "leiCode": d.lei}
    if d.ticker:
        org["tickerSymbol"] = d.ticker
    page: dict = {"@type": "WebPage", "@id": url, "url": url, "name": title,
                  "description": description,
                  "isPartOf": {"@type": "WebSite", "name": SITE_NAME, "url": SITE + "/"},
                  "about": org}
    modified = lastmod(d)
    if modified:
        page["dateModified"] = modified
    crumbs = {"@type": "BreadcrumbList", "itemListElement": [
        {"@type": "ListItem", "position": 1, "name": SITE_NAME, "item": SITE + "/"},
        {"@type": "ListItem", "position": 2, "name": "Bolag", "item": SITE + "/company.html"},
        {"@type": "ListItem", "position": 3, "name": d.name},
    ]}
    return {"@context": "https://schema.org", "@graph": [page, crumbs]}


def _dash() -> str:
    return '<span class="muted">—</span>'


def _money_td(v: float | None, *, signed: bool = False, cls: str = "") -> str:
    if v is None:
        return f'<td class="{" ".join(filter(None, ["num", "dash", cls]))}" title="not available">—</td>'
    classes = " ".join(filter(None, ["num", cls, "neg" if signed and v < 0 else ""]))
    return f'<td class="{classes}" title="{full(v)} SEK">{compact(v, signed=signed)}</td>'


def _facts(d: schemas.CompanyDetail) -> str:
    rows = [("Name", _e(d.name)),
            ("Ticker", _e(d.ticker) if d.ticker else _dash()),
            ("LEI", f"<code>{_e(d.lei)}</code>"),
            ("Primary ISIN", f"<code>{_e(d.primary_isin)}</code>" if d.primary_isin else _dash())]
    if d.market_cap is None:
        rows.append(("Market cap", '<span class="muted">— not available</span>'))
    else:
        as_of = f' <span class="muted">as of {_e(d.market_cap_as_of)}</span>' if d.market_cap_as_of else ""
        rows.append(("Market cap", (f'<span title="{full(d.market_cap)} SEK">'
                                    f"{compact(d.market_cap)} SEK</span>{as_of}")))
    if d.short_pct is None:
        rows.append(("Short interest", '<span class="muted">— not available</span>'))
    elif d.short_pct == 0:
        rows.append(("Short interest", (f'<span class="muted">{short(0)} — not on FI\'s short list '
                                        f"as of {_e(d.short_as_of)}</span>")))
    else:
        latest = (f' <span class="muted">· latest position {_e(d.short_position_date)}</span>'
                  if d.short_position_date else "")
        rows.append(("Short interest", f"{short(d.short_pct)}{latest}"))
    body = "\n".join(f"<dt>{t}</dt><dd>{v}</dd>" for t, v in rows)
    return f'<dl class="kv">\n{body}\n</dl>'


def _periods(d: schemas.CompanyDetail) -> str:
    present = [p for k in _PERIOD_ORDER for p in d.periods if p.period == k]
    if not present:
        return ('<section><h2 class="section-head">periods</h2>\n<p class="prose muted">No counted '
                "transactions in any window.</p></section>")
    head = ('<tr><th scope="col">period</th><th scope="col">window</th>'
            '<th scope="col" class="num">net</th><th scope="col" class="num">bought</th>'
            '<th scope="col" class="num">sold</th><th scope="col" class="num">tx</th>'
            '<th scope="col" class="num">buyers</th><th scope="col" class="num">sellers</th></tr>')
    body = "\n".join(
        f'<tr><th scope="row">{_PERIOD_LABEL.get(p.period, _e(p.period))}</th>'
        f'<td class="muted">{_e(p.period_start)} → {_e(p.period_end)}</td>'
        f"{_money_td(p.net_value_sek, signed=True)}{_money_td(p.buy_value_sek)}"
        f"{_money_td(p.sell_value_sek)}"
        f'<td class="num">{_sv(p.tx_count, 0)}</td><td class="num">{_sv(p.buyer_count, 0)}</td>'
        f'<td class="num">{_sv(p.seller_count, 0)}</td></tr>'
        for p in present)
    return (f'<section><h2 class="section-head">periods</h2>\n<div class="scroller"><table>'
            f"<thead>{head}</thead>\n<tbody>\n{body}\n</tbody></table></div></section>")


def _transactions(d: schemas.CompanyDetail) -> str:
    """The latest counted trades. Deliberately no person and no position — see
    the module docstring."""
    counted = [t for t in d.recent_transactions if t.is_counted][:RECENT_ROWS]
    summary = (f'<p class="prose muted">{_sv(d.tx_count_total, 0)} filed rows, '
               f"{_sv(d.tx_counted_total, 0)} counted.</p>")
    if not counted:
        return f'<section><h2 class="section-head">transactions</h2>\n{summary}</section>'
    head = ('<tr><th scope="col">date</th><th scope="col">nature</th>'
            '<th scope="col" class="num">value SEK</th><th scope="col" class="num">volume</th>'
            '<th scope="col" class="num">price</th><th scope="col" class="opt">ccy</th>'
            '<th scope="col" class="opt">instrument</th></tr>')
    rows = []
    for t in counted:
        value = None if t.gross_value_sek is None else t.gross_value_sek * (t.sign or 1)
        volume = '<td class="num dash">—</td>' if t.volume is None else f'<td class="num">{full(t.volume)}</td>'
        price = ('<td class="num dash">—</td>' if t.price is None
                 else f'<td class="num">{_sv(t.price, 4)}</td>')
        rows.append(f'<tr><td class="tx-date">{_e(t.transaction_date)}</td><td>{_e(t.nature)}</td>'
                    f"{_money_td(value, signed=True)}{volume}{price}"
                    f'<td class="opt muted">{_e(t.currency)}</td>'
                    f'<td class="opt">{_e(t.instrument_type)}</td></tr>')
    return (f'<section><h2 class="section-head">latest counted transactions</h2>\n{summary}\n'
            f'<div class="scroller"><table><thead>{head}</thead>\n<tbody>\n'
            + "\n".join(rows) + "\n</tbody></table></div></section>")


def company_page(template: str, entry: schemas.CompanyIndexEntry, d: schemas.CompanyDetail,
                 *, index: bool = True) -> str:
    title = company_title(entry)
    description = company_description(entry, d)
    doc = _head(template, title=title, description=description, url=company_url(d.lei),
                noindex=not index, ld=_ld_company(entry, d, title, description))
    doc = _one(doc, r'<h1 class="page-title" id="heading">[^<]*</h1>',
               f'<h1 class="page-title" id="heading">{_e(d.name)}</h1>\n\n'
               f'<p class="lede prose" lang="sv">{_e(_lede(entry, d))}</p>', "h1")
    doc = _one(doc, _STATUS, _STATUS_READY, "status")
    detail = "\n".join([_facts(d), _periods(d), _transactions(d),
                        f'<p class="prose muted">Computed {_e(stamp(d.computed_at))}.</p>'])
    return _one(doc, r'<div id="detail"></div>',
                f'<div id="detail" data-prerendered>\n{detail}\n</div>', "detail")


# ── the company index ──────────────────────────────────────────────────────

def hub_page(template: str, entries: list[schemas.CompanyIndexEntry]) -> str:
    title, description = _template_meta(template)
    doc = _head(template, title=title, description=description, url="/company.html")
    doc = _one(doc, r'<h1 class="page-title" id="heading">[^<]*</h1>',
               '<h1 class="page-title" id="heading">companies</h1>', "h1")
    doc = _one(doc, _STATUS, _STATUS_READY, "status")
    doc = _one(doc, r'<div id="picker" hidden>', '<div id="picker">', "picker")
    doc = _one(doc, r'<p class="muted" id="company-count" role="status"></p>',
               f'<p class="muted" id="company-count" role="status">{_sv(len(entries), 0)} companies</p>',
               "company count")
    items = "\n".join(
        f'<li><a href="{company_url(c.lei)}">{_e(c.name)}</a>'
        + (f'<span class="muted"> {_e(c.ticker)}</span>' if c.ticker else "")
        + f'<span class="muted"> {_e(c.lei)}</span></li>'
        for c in entries)
    return _one(doc, r'<ul class="index-list" id="company-list"></ul>',
                f'<ul class="index-list" id="company-list" data-prerendered>\n{items}\n</ul>',
                "company list")


# ── the leaderboard's first paint ──────────────────────────────────────────

# leaderboard.js's COLUMNS, less Δ price, which needs more than board.json's
# sums to explain. The script rebuilds the head and the rows on load.
_BOARD_HEAD = [("company", "col-name"), ("net", "num"), ("% mcap", "num"), ("insiders", "num"),
               ("short", "num opt"), ("latest", "num opt"), ("bought", "num opt"),
               ("sold", "num opt"), ("tx", "num opt"), ("mcap", "num opt")]


def _board_row(e: schemas.BoardEntry, epoch: date) -> str:
    net = e.buy - e.sell
    name_title = f' title="{_e(e.name)}"' if e.name != e.short_name else ""
    ticker = f'<span class="ticker">{_e(e.ticker)}</span>' if e.ticker else ""
    if e.market_cap:
        ratio = net / e.market_cap
        pct_td = f'<td class="num{" neg" if ratio < 0 else ""}">{pct(ratio)}</td>'
    else:
        pct_td = '<td class="num dash" title="not available">—</td>'
    if e.short_pct is None:
        short_td = '<td class="num dash opt" title="not available">—</td>'
    else:
        short_td = f'<td class="num opt{" muted" if e.short_pct == 0 else ""}">{short(e.short_pct)}</td>'
    latest = (epoch + timedelta(days=e.latest)).isoformat()
    return (f'<tr><td class="col-name"><a href="{company_url(e.lei)}"{name_title}>'
            f"{_e(e.short_name)}</a>{ticker}</td>"
            f"{_money_td(net, signed=True)}{pct_td}"
            f'<td class="num">{_sv(e.buyers, 0)}/{_sv(e.sellers, 0)}</td>'
            f"{short_td}"
            f'<td class="num opt">{latest}</td>'
            f'{_money_td(e.buy, cls="opt")}{_money_td(e.sell, cls="opt")}'
            f'<td class="num opt">{_sv(e.tx, 0)}</td>'
            f'{_money_td(e.market_cap, cls="opt")}</tr>')


def board_page(template: str, board: schemas.Board, shown: set[str]) -> str:
    """The landing rows of the companies in `shown`; the caption still counts
    them all, as the script's own render will."""
    epoch = date.fromisoformat(board.epoch)
    ranked = sorted((e for e in board.entries if e.lei in shown),
                    key=lambda e: (-(e.buy - e.sell), e.short_name, e.lei))
    head = "".join(f'<th scope="col" class="{cls}">{_e(label)}</th>' for label, cls in _BOARD_HEAD)
    body = "\n".join(_board_row(e, epoch) for e in ranked)
    caption = (f"{_sv(len(board.entries), 0)} companies · {_sv(board.rows, 0)} transactions · "
               f"{board.start} to {board.end}")
    doc = _one(template, _STATUS, _STATUS_READY, "status")
    doc = _one(doc, r'<caption id="board-caption"></caption>',
               f'<caption id="board-caption">{_e(caption)}</caption>', "caption")
    doc = _one(doc, r'<tr id="board-head"></tr>', f'<tr id="board-head">{head}</tr>', "board head")
    return _one(doc, r'<tbody id="board-body"></tbody>',
                f'<tbody id="board-body" data-prerendered>\n{body}\n</tbody>', "board body")


# ── sitemap ────────────────────────────────────────────────────────────────

def sitemap(urls: list[tuple[str, str | None]]) -> str:
    lines = ['<?xml version="1.0" encoding="UTF-8"?>',
             '<urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">']
    for path, modified in urls:
        mod = f"<lastmod>{_e(modified)}</lastmod>" if modified else ""
        lines.append(f"<url><loc>{_e(SITE + path)}</loc>{mod}</url>")
    lines.append("</urlset>")
    return "\n".join(lines) + "\n"


# ── the export ─────────────────────────────────────────────────────────────

def export(data_dir: Path | str, frontend_dir: Path | str, out_dir: Path | str) -> PagesSummary:
    data, front, out = Path(data_dir), Path(frontend_dir), Path(out_dir)
    if out.exists():
        shutil.rmtree(out)
    out.mkdir(parents=True)
    s = PagesSummary(out_dir=out)

    def write(rel: str, text: str) -> None:
        path = out / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        s.files += 1

    def load(rel: str, model):
        return model.model_validate_json((data / rel).read_text(encoding="utf-8"))

    index = load("companies.json", schemas.CompanyIndex)
    meta = load("meta.json", schemas.Meta)
    company_tpl = (front / "company.html").read_text(encoding="utf-8")

    entries: dict[str, schemas.CompanyIndexEntry] = {}
    details: dict[str, schemas.CompanyDetail] = {}
    for entry in index.companies:
        if not _LEI_RE.match(entry.lei):
            continue            # export_static skipped it too, and said so
        path = data / "company" / f"{entry.lei}.json"
        if not path.exists():
            s.warnings.append(f"{entry.lei}: in companies.json but no company/{entry.lei}.json")
            continue
        entries[entry.lei] = entry
        details[entry.lei] = schemas.CompanyDetail.model_validate_json(
            path.read_text(encoding="utf-8"))

    owners = isin_owners(details)
    indexed: list[schemas.CompanyIndexEntry] = []
    urls: list[tuple[str, str | None]] = []
    for lei, entry in entries.items():
        d = details[lei]
        index_it = indexable(d, owners)
        write(f"company/{lei}/index.html", company_page(company_tpl, entry, d, index=index_it))
        s.companies += 1
        if index_it:
            indexed.append(entry)
            urls.append((company_url(lei), lastmod(d)))
            s.indexable += 1

    write("company.html", hub_page(company_tpl, indexed))
    board = load("board.json", schemas.Board)
    write("index.html", board_page((front / "index.html").read_text(encoding="utf-8"), board,
                                   {e.lei for e in indexed}))

    last_day = meta.coverage_last_day
    static = [("/", last_day), ("/transactions.html", last_day),
              ("/company.html", None), ("/about.html", None)]
    write("sitemap.xml", sitemap(static + urls))
    return s
