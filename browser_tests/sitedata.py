"""The JSON the site would serve under /data, cut down to what the pages and
the chat's lookups read. Two Volvos, because picking between them is the point
of find_company."""

from __future__ import annotations

VOLVO = "549300HGV012CNC8JD22"
VOLVO_CAR = "5299000EAMGGBEYP7J33"
BIG = "BIGCOMPANY0000000001"
NOW = "2026-12-01T08:20:11+01:00"

# Every insider here. No request may ever contain one of these.
NAMES = ["Ålice Testsson", "Bertil Provström", "Cecilia Fixtür"]


def _tx(date, pdmr, position, nature, sign, volume, price, *, counted=True, reason=None, value=None):
    return {
        "transaction_date": date, "published_date": date, "issuer_name": "AB Volvo", "pdmr": pdmr,
        "position": position, "nature": nature, "sign": sign, "is_counted": int(counted),
        "instrument_type": "Aktie", "instrument_name": "Volvo, AB ser. B", "isin": "SE0000115446",
        "volume": volume, "price": price, "currency": "SEK",
        "gross_value_sek": volume * price if value is None else value,
        "verification": "ok", "exclude_reason": reason,
    }


VOLVO_TX = [
    _tx("2026-11-17", NAMES[0], "Styrelseledamot", "Förvärv", 1, 1000.0, 300.0),
    _tx("2026-11-16", NAMES[1], "Verkställande\xa0direktör\xa0(VD)", "Avyttring", -1, 100.0, 310.0),
    _tx("2026-11-15", NAMES[0], "Styrelseledamot", "Förvärv", 1, 500.0, 290.0),
    _tx("2026-11-14", NAMES[2], "Styrelseledamot", "Tilldelning", 0, 50.0, 0.0,
        counted=False, reason="nature_not_counted"),
    # the free-text years: the name is in the position too
    _tx("2017-03-01", NAMES[1], "VD Bertil Provström", "Förvärv", 1, 10.0, 100.0),
]

# 200 rows of 1 000 SEK: far more than a result may list
BIG_TX = [_tx(f"2026-11-{28 - i // 10:02d}", NAMES[i % 3], "Styrelseledamot", "Förvärv", 1, 10.0, 100.0)
          for i in range(200)]


def _company(lei, name, ticker, tx):
    return {
        "lei": lei, "name": name, "ticker": ticker, "primary_isin": "SE0000115446",
        "market_cap": 668598992896.0, "market_cap_as_of": "2026-12-01", "verification": "ok",
        "unverifiable_reason": None, "name_variants": [],
        "periods": [{"period": "30d", "period_start": "2026-11-01", "period_end": "2026-12-01",
                     "buy_value_sek": 445000.4, "sell_value_sek": 31000.0, "net_value_sek": 414000.4,
                     "tx_count": 3, "buyer_count": 1, "seller_count": 1}],
        "windows": [], "tx_count_total": len(tx), "tx_counted_total": len(tx),
        "recent_transactions": tx[:5], "computed_at": NOW,
    }


_FIELDS = ["transaction_date", "published_at", "lei", "issuer_name", "pdmr", "position", "nature",
           "instrument_type", "volume", "price", "currency", "value_sek", "sign", "counted", "reason"]


def _feed(t, lei):
    return [t["transaction_date"], t["published_date"] + " 08:00:00", lei, t["issuer_name"], t["pdmr"],
            t["position"], t["nature"], t["instrument_type"], t["volume"], t["price"], t["currency"],
            round(t["gross_value_sek"]), t["sign"], t["is_counted"], t["exclude_reason"]]


_NOVEMBER = ([_feed(t, VOLVO) for t in VOLVO_TX if t["transaction_date"] >= "2026-11"]
             + [_feed(t, BIG) for t in BIG_TX])

_NATURES = [
    {"name": "Förvärv", "direction": 1, "category": "market", "default": True},
    {"name": "Avyttring", "direction": -1, "category": "market", "default": True},
    {"name": "Tilldelning", "direction": 1, "category": "compensation", "default": False},
]

_WINDOWS = [{"period": p, "start": s, "end": "2026-12-01"} for p, s in (
    ("7d", "2026-11-24"), ("30d", "2026-11-01"), ("90d", "2026-09-02"), ("365d", "2025-12-01"),
    ("ytd", "2026-01-01"), ("all", "2016-07-01"))]


def _entry(lei, name, ticker, cap, buy, sell):
    return {"lei": lei, "name": name, "short_name": name, "ticker": ticker, "market_cap": cap,
            "price": 100.0, "buy": buy, "sell": sell, "buy_q": 1, "buy_qv": buy, "sell_q": 0,
            "sell_qv": sell, "tx": 3, "buyers": 2, "sellers": 1, "latest": 3790}


FILES = {
    "meta.json": {
        "coverage_first_day": "2016-07-01", "coverage_last_day": "2026-12-01", "missing_days": 0,
        "longest_gap_days": 0, "last_ingest_at": NOW, "raw_live_rows": 10, "norm_rows": 10,
        "counted_rows": 8, "currencies": ["SEK"], "unmapped_natures": {},
        "verification": {"ok": 10}, "market_caps_known": 2, "contested_isin_count": 0,
        "computed_at": NOW},
    "data-quality.json": {"suspect_count": 0, "suspects": [], "by_reason": {"_counted": 8},
                          "computed_at": NOW},
    "companies.json": {"count": 3, "computed_at": NOW, "companies": [
        {"lei": VOLVO, "name": "AB Volvo", "short_name": "Volvo", "ticker": "VOLV-B"},
        {"lei": VOLVO_CAR, "name": "Volvo Car AB", "short_name": "Volvo Car", "ticker": "VOLCAR-B"},
        {"lei": BIG, "name": "Big Company AB", "short_name": "Big Company", "ticker": None}]},
    f"company/{VOLVO}.json": _company(VOLVO, "AB Volvo", "VOLV-B", VOLVO_TX),
    f"company-tx/{VOLVO}.json": {"lei": VOLVO, "count": len(VOLVO_TX), "transactions": VOLVO_TX,
                                 "computed_at": NOW},
    f"company-tx/{BIG}.json": {"lei": BIG, "count": len(BIG_TX), "transactions": BIG_TX, "computed_at": NOW},
    "board.json": {
        "build": "b1", "epoch": "2016-07-01", "period": "30d", "start": "2026-11-01", "end": "2026-12-01",
        "rows": 9, "computed_at": NOW, "entries": [
            _entry(VOLVO, "AB Volvo", "VOLV-B", 1e9, 5000000, 1000000),
            _entry(VOLVO_CAR, "Volvo Car AB", "VOLCAR-B", None, 100, 9000000),
            _entry(BIG, "Big Company AB", None, 1e6, 200000, 0)]},
    "facts-meta.json": {
        "build": "b1", "epoch": "2016-07-01", "windows": _WINDOWS, "years": [2026], "companies": [],
        "natures": _NATURES, "instruments": ["Aktie"], "position_groups": ["VD"], "row_count": 0,
        "computed_at": NOW},
    "tx-index.json": {"fields": _FIELDS, "months": [{"month": "2026-11", "count": len(_NOVEMBER)}],
                      "windows": _WINDOWS, "natures": _NATURES, "row_count": len(_NOVEMBER),
                      "computed_at": NOW},
    "tx/2026-11.json": {"month": "2026-11", "count": len(_NOVEMBER), "rows": _NOVEMBER, "computed_at": NOW},
}
