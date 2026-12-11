"""Finansinspektionen short-selling register (blankningsregistret): the
"Aggregerade positioner" file.

One row per issuer, keyed on LEI: the sum of every reported net short position
above 0.1 % of the issued shares, and the date of the newest one. An issuer
missing from the file has less than 0.1 % short in total, or nothing reported.

The file is an OpenDocument spreadsheet (.ods). It is read with the stdlib:
``content.xml`` from the zip, cells expanded from
``table:number-columns-repeated``. The percentage is read from the cell's
``office:value`` attribute ("4.26"), never from its Swedish text ("4,26").

Verified 2026-12-11: five preamble rows, then the header
``Namn på emittent(Name of the issuer) | LEI | Position i procent(…) |
Positionsdatum senaste position(…)``.
"""

from __future__ import annotations

import io
import re
import time
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from xml.etree import ElementTree as ET

import requests

from .. import config
from .fi import FormatChangedError

_T = "{urn:oasis:names:tc:opendocument:xmlns:table:1.0}"
_X = "{urn:oasis:names:tc:opendocument:xmlns:text:1.0}"
_O = "{urn:oasis:names:tc:opendocument:xmlns:office:1.0}"

# Header cells must start with these (FI appends the English in brackets).
EXPECTED_HEADER = ("Namn på emittent", "LEI", "Position i procent", "Positionsdatum")
_LEI_RE = re.compile(r"^[A-Z0-9]{18,20}$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
# A sheet's trailing empty row repeats out to ~1M; never expand past this.
_MAX_REPEAT = 64


@dataclass(frozen=True, slots=True)
class ShortRow:
    lei: str
    issuer_name: str
    short_pct: float
    position_date: str | None


def _cells(row: ET.Element) -> list[tuple[str, str | None]]:
    """``(text, office:value)`` per cell, repeats expanded (capped)."""
    out: list[tuple[str, str | None]] = []
    for c in row:
        if c.tag not in (_T + "table-cell", _T + "covered-table-cell"):
            continue
        n = min(int(c.get(_T + "number-columns-repeated", "1")), _MAX_REPEAT)
        text = "\n".join("".join(p.itertext()) for p in c.findall(_X + "p")).strip()
        out.extend([(text, c.get(_O + "value"))] * n)
    return out


def parse_aggregate(data: bytes) -> list[ShortRow]:
    """Parse the aggregate .ods. Raises :class:`FormatChangedError` when the
    header, an LEI, a percentage or a date is not what was verified."""
    try:
        content = zipfile.ZipFile(io.BytesIO(data)).read("content.xml")
    except (zipfile.BadZipFile, KeyError) as exc:
        raise FormatChangedError(f"not an .ods spreadsheet: {exc}") from exc
    root = ET.fromstring(content)
    table = next(root.iter(_T + "table"), None)
    if table is None:
        raise FormatChangedError("no sheet in the .ods")

    rows = list(table.iter(_T + "table-row"))
    header_at = next(
        (i for i, r in enumerate(rows) if [t for t, _ in _cells(r)[1:2]] == ["LEI"]),
        None,
    )
    if header_at is None:
        raise FormatChangedError("no header row with an 'LEI' column")
    header = [t for t, _ in _cells(rows[header_at])[:4]]
    if len(header) < 4 or not all(h.startswith(e) for h, e in zip(header, EXPECTED_HEADER)):
        raise FormatChangedError(f"unexpected header: {header!r}")

    out: list[ShortRow] = []
    for i, r in enumerate(rows[header_at + 1:], start=header_at + 2):
        cells = _cells(r)[:4]
        if len(cells) < 4 or not any(t for t, _ in cells):
            continue                      # padding rows at the end of the sheet
        (name, _), (lei, _), (pct_text, pct_value), (pos_date, _) = cells
        if not _LEI_RE.match(lei):
            raise FormatChangedError(f"row {i}: bad LEI {lei!r}")
        raw = pct_value if pct_value is not None else pct_text.replace(",", ".")
        try:
            pct = float(raw)
        except ValueError as exc:
            raise FormatChangedError(f"row {i}: bad percentage {pct_text!r}") from exc
        if not 0 <= pct <= 100:
            raise FormatChangedError(f"row {i}: percentage out of range {pct}")
        if pos_date and not _DATE_RE.match(pos_date):
            raise FormatChangedError(f"row {i}: bad position date {pos_date!r}")
        out.append(ShortRow(lei, name, pct, pos_date or None))
    return out


# Some of the web servers behind www.fi.se answer this URL with 404 "Resursen
# hittades inte" while the others serve the file. Measured 2026-12-11: 4 of 16
# requests, no affinity cookie, so each new connection is a fresh draw. A 404
# is answered at once, so it gets its own budget of quick tries, each on a new
# connection; HTTP_MAX_RETRIES stays the budget for hangs and 5xx.
NOT_FOUND_TRIES = 6
NOT_FOUND_PAUSE_S = 1.0


def fetch_aggregate(session: requests.Session | None = None, *,
                    sleep: Callable[[float], None] = time.sleep) -> bytes:
    """GET the aggregate file. Retries 5xx and connection errors with backoff,
    and a 404 quickly, up to ``NOT_FOUND_TRIES`` times in all."""
    s = session or requests.Session()
    s.headers["User-Agent"] = config.USER_AGENT
    s.headers["Connection"] = "close"     # a retry must be free to reach another server
    backoff = 3.0
    errors = not_found = 0
    last_exc: Exception | None = None
    while True:
        try:
            resp = s.get(config.FI_SHORT_AGGREGATE_URL, timeout=config.REQUEST_TIMEOUT_S)
        except (requests.ConnectionError, requests.Timeout) as exc:
            last_exc = exc
        else:
            if resp.status_code == 404:
                not_found += 1
                if not_found >= NOT_FOUND_TRIES:
                    raise RuntimeError(
                        f"FI answered 404 on {not_found} tries in a row "
                        "(some of its servers lack the file)")
                sleep(NOT_FOUND_PAUSE_S)
                continue
            if resp.status_code < 500:
                resp.raise_for_status()
                ctype = resp.headers.get("Content-Type", "")
                if "opendocument.spreadsheet" not in ctype:
                    raise FormatChangedError(f"expected an .ods, got {ctype!r}")
                return resp.content
            last_exc = requests.HTTPError(f"{resp.status_code} from FI")
        errors += 1
        if errors > config.HTTP_MAX_RETRIES:
            raise RuntimeError("FI short-selling aggregate fetch failed") from last_exc
        sleep(backoff)
        backoff *= 2
