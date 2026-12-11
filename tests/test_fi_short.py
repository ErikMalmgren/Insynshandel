"""FI short-selling register: the aggregate .ods parser and the refdata step.
Hermetic — the spreadsheet is built in the test."""

from __future__ import annotations

import io
import zipfile
from datetime import date

import pytest

from insynshandel import config
from insynshandel.pipeline import reference
from insynshandel.sources import fi_short
from insynshandel.sources.fi import FormatChangedError

_NS = (
    'xmlns:office="urn:oasis:names:tc:opendocument:xmlns:office:1.0" '
    'xmlns:table="urn:oasis:names:tc:opendocument:xmlns:table:1.0" '
    'xmlns:text="urn:oasis:names:tc:opendocument:xmlns:text:1.0"'
)
HEADER = (
    "Namn på emittent(Name of the issuer)", "LEI",
    "Position i procent(Position in per cent)",
    "Positionsdatum senaste position(Position date, latest position)",
)


def _cell(v) -> str:
    if v is None:
        return '<table:table-cell table:number-columns-repeated="3"/>'
    if isinstance(v, float):
        # the Swedish text and the machine value, as FI writes them
        return (f'<table:table-cell office:value-type="float" office:value="{v}">'
                f'<text:p>{str(v).replace(".", ",")}</text:p></table:table-cell>')
    return f'<table:table-cell office:value-type="string"><text:p>{v}</text:p></table:table-cell>'


def ods(rows, header=HEADER) -> bytes:
    preamble = [("",), ("Aggregerade positioner",),
                ("Aggregerade korta nettopositioner i aktier (blankning)", "", "", "fi.se/blankning"),
                ("", "rapportering@fi.se"), ("",)]
    body = "".join(
        "<table:table-row>" + "".join(_cell(v) for v in r) + "</table:table-row>"
        for r in [*preamble, header, *rows]
    )
    # the sheet's trailing padding row repeats out to the end of the sheet
    body += ('<table:table-row table:number-rows-repeated="1048000">'
             '<table:table-cell table:number-columns-repeated="16384"/></table:table-row>')
    xml = (f'<?xml version="1.0" encoding="UTF-8"?><office:document-content {_NS}>'
           f'<office:body><office:spreadsheet><table:table table:name="Blad1">{body}'
           '</table:table></office:spreadsheet></office:body></office:document-content>')
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("mimetype", "application/vnd.oasis.opendocument.spreadsheet")
        z.writestr("content.xml", xml)
    return buf.getvalue()


A = "549300UNCO2FCUWXX470"
B = "636700IK9V7O68VGRA55"
ROWS = [(" Intrum AB", A, 10.07, "2026-12-10", None),
        ("SKF Vertevo AB", B, 4.26, "2026-12-11")]


# ── parser ────────────────────────────────────────────────────────────────
def test_parses_rows_after_the_preamble():
    rows = fi_short.parse_aggregate(ods(ROWS))
    assert rows == [
        fi_short.ShortRow(A, "Intrum AB", 10.07, "2026-12-10"),
        fi_short.ShortRow(B, "SKF Vertevo AB", 4.26, "2026-12-11"),
    ]


def test_percentage_comes_from_the_value_attribute_not_the_swedish_text():
    assert fi_short.parse_aggregate(ods([ROWS[1]]))[0].short_pct == 4.26


@pytest.mark.parametrize("header", [
    ("Emittent", "LEI", "Position i procent", "Positionsdatum"),
    ("Namn på emittent", "LEI", "Procent", "Positionsdatum"),
])
def test_a_changed_header_fails_loud(header):
    with pytest.raises(FormatChangedError):
        fi_short.parse_aggregate(ods(ROWS, header=header))


@pytest.mark.parametrize("row", [
    ("X", "not-an-lei", 1.0, "2026-12-10"),
    ("X", A, 101.0, "2026-12-10"),
    ("X", A, 1.0, "10/12/2026"),
])
def test_a_bad_row_fails_loud(row):
    with pytest.raises(FormatChangedError):
        fi_short.parse_aggregate(ods([row]))


def test_not_a_spreadsheet_fails_loud():
    with pytest.raises(FormatChangedError):
        fi_short.parse_aggregate(b"<html>maintenance</html>")


# ── refdata step ──────────────────────────────────────────────────────────
@pytest.fixture
def today(monkeypatch):
    day = {"d": date(2026, 12, 11)}
    monkeypatch.setattr(config, "today", lambda: day["d"])
    return day


def _snapshot(conn):
    return conn.execute(
        "SELECT lei, fetched_on, short_pct FROM short_interest ORDER BY fetched_on, lei"
    ).fetchall()


def test_writes_one_snapshot_per_day(db_conn, today):
    s = reference.short_interest(db_conn, fetch=lambda: ods(ROWS))
    assert (s.ok, s.issuers) == (True, 2)
    # same day again: replaced, not duplicated — and a dropped issuer goes
    reference.short_interest(db_conn, fetch=lambda: ods([ROWS[1]]))
    assert [tuple(r) for r in _snapshot(db_conn)] == [(B, "2026-12-11", 4.26)]
    # the next day appends; the view reads only the newest
    today["d"] = date(2026, 12, 12)
    reference.short_interest(db_conn, fetch=lambda: ods(ROWS))
    assert len(_snapshot(db_conn)) == 3
    cur = db_conn.execute("SELECT lei, fetched_on FROM short_interest_current").fetchall()
    assert {tuple(r) for r in cur} == {(A, "2026-12-12"), (B, "2026-12-12")}


def test_a_failed_fetch_keeps_the_previous_snapshot(db_conn, today):
    reference.short_interest(db_conn, fetch=lambda: ods(ROWS))
    today["d"] = date(2026, 12, 12)

    def broken():
        raise RuntimeError("FI down")

    s = reference.short_interest(db_conn, fetch=broken)
    assert not s.ok and "FI down" in s.error
    assert db_conn.execute("SELECT MAX(fetched_on) FROM short_fetch").fetchone()[0] == "2026-12-11"
    assert len(_snapshot(db_conn)) == 2


def test_alias_lei_folds_into_the_canonical_company(db_conn, today):
    db_conn.execute("INSERT INTO issuer_alias (alias_lei, canonical_lei) VALUES (?, ?)", (B, A))
    reference.short_interest(db_conn, fetch=lambda: ods(ROWS))
    cur = db_conn.execute("SELECT lei, short_pct FROM short_interest_current").fetchall()
    assert [tuple(r) for r in cur] == [(A, 10.07)]
