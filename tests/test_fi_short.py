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


# ── fetch ─────────────────────────────────────────────────────────────────
class _Resp:
    def __init__(self, status, content=b"", ctype="application/vnd.oasis.opendocument.spreadsheet"):
        self.status_code, self.content = status, content
        self.headers = {"Content-Type": ctype}

    def raise_for_status(self):
        if self.status_code >= 400:
            raise fi_short.requests.HTTPError(f"{self.status_code}")


class _Session:
    """Answers with the given statuses in turn; records each request's headers."""

    def __init__(self, *statuses):
        self.statuses, self.headers, self.sent = list(statuses), {}, []

    def get(self, url, timeout):
        self.sent.append(dict(self.headers))
        status = self.statuses.pop(0)
        if status == "timeout":
            raise fi_short.requests.Timeout("slow")
        return _Resp(status, b"ODS" if status == 200 else b"<html>Resursen hittades inte</html>",
                     "application/vnd.oasis.opendocument.spreadsheet" if status == 200
                     else "text/html; charset=utf-8")


def test_a_404_is_retried_quickly_on_a_new_connection(monkeypatch):
    monkeypatch.setattr(config, "HTTP_MAX_RETRIES", 1)       # a tick's budget
    pauses = []
    s = _Session(404, 404, 404, 200)
    assert fi_short.fetch_aggregate(s, sleep=pauses.append) == b"ODS"
    assert pauses == [fi_short.NOT_FOUND_PAUSE_S] * 3        # not the 3 s backoff
    assert all(h["Connection"] == "close" for h in s.sent)


def test_404_on_every_try_gives_up(monkeypatch):
    s = _Session(*[404] * fi_short.NOT_FOUND_TRIES)
    with pytest.raises(RuntimeError, match="404 on 6 tries"):
        fi_short.fetch_aggregate(s, sleep=lambda _: None)
    assert not s.statuses


def test_a_404_does_not_use_up_the_network_budget(monkeypatch):
    monkeypatch.setattr(config, "HTTP_MAX_RETRIES", 1)
    s = _Session(404, "timeout", 404, 200)
    assert fi_short.fetch_aggregate(s, sleep=lambda _: None) == b"ODS"
    with pytest.raises(RuntimeError, match="fetch failed"):
        fi_short.fetch_aggregate(_Session(503, "timeout"), sleep=lambda _: None)


def test_another_client_error_is_not_retried():
    s = _Session(403, 200)
    with pytest.raises(fi_short.requests.HTTPError):
        fi_short.fetch_aggregate(s, sleep=lambda _: None)
    assert s.statuses == [200]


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


def _changed(conn, rows) -> bool:
    s = reference.short_interest(conn, fetch=lambda: ods(rows))
    assert s.ok
    return s.changed


def test_changed_compares_with_the_newest_snapshot(db_conn, today):
    assert _changed(db_conn, ROWS)                     # nothing stored yet
    assert not _changed(db_conn, ROWS)                 # same list, same day
    today["d"] = date(2026, 12, 12)
    assert not _changed(db_conn, ROWS)                 # same list, a later day
    # FI's issuer name is not shipped, so a renamed issuer alone is no change
    assert not _changed(db_conn, [("Intrum", *ROWS[0][1:]), ROWS[1]])


@pytest.mark.parametrize("rows", [
    [(" Intrum AB", A, 10.12, "2026-12-11", None), ROWS[1]],      # new figure
    [(" Intrum AB", A, 10.07, "2026-12-11", None), ROWS[1]],      # new position date
    [ROWS[1]],                                                    # fell below 0.1 %
    [*ROWS, ("Ny AB", "5493001KJTIIGC8Y1R12", 0.5, "2026-12-11")],  # newly listed
], ids=["pct", "position_date", "dropped", "added"])
def test_a_shipped_difference_is_a_change(db_conn, today, rows):
    reference.short_interest(db_conn, fetch=lambda: ods(ROWS))
    today["d"] = date(2026, 12, 12)
    assert _changed(db_conn, rows)


def test_a_failed_fetch_is_no_change(db_conn, today):
    reference.short_interest(db_conn, fetch=lambda: ods(ROWS))

    def broken():
        raise RuntimeError("FI down")

    s = reference.short_interest(db_conn, fetch=broken)
    assert (s.ok, s.changed) == (False, False)


def test_alias_lei_folds_into_the_canonical_company(db_conn, today):
    db_conn.execute("INSERT INTO issuer_alias (alias_lei, canonical_lei) VALUES (?, ?)", (B, A))
    reference.short_interest(db_conn, fetch=lambda: ods(ROWS))
    cur = db_conn.execute("SELECT lei, short_pct FROM short_interest_current").fetchall()
    assert [tuple(r) for r in cur] == [(A, 10.07)]


def test_refdata_shorts_tells_the_workflow_whether_anything_changed(
        tmp_path, monkeypatch, today):
    from insynshandel import cli, db

    monkeypatch.setattr(config, "DB_PATH", tmp_path / "cli.db")
    conn = db.connect()
    db.migrate(conn)
    conn.close()
    out = tmp_path / "gh_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))

    monkeypatch.setattr(fi_short, "fetch_aggregate", lambda: ods(ROWS))
    assert cli.main(["refdata", "shorts"]) == 0
    assert cli.main(["refdata", "shorts"]) == 0

    def broken():
        raise RuntimeError("FI down")

    monkeypatch.setattr(fi_short, "fetch_aggregate", broken)
    assert cli.main(["refdata", "shorts"]) == 1        # ingest.yml continues past it
    assert out.read_text().splitlines() == [
        "shorts_changed=true", "shorts_changed=false", "shorts_changed=false"]
