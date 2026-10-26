"""doctor's gates that scale with the register. Hermetic."""

from __future__ import annotations

from datetime import date

from insynshandel import doctor
from insynshandel.pipeline import aggregate, ingest, normalize, reference
from insynshandel.sources import fi

CAP_DATE = "2026-09-08"


def _row(lei, tx_date, vol, price, instrument="Aktie", n=0):
    f = {k: "" for k in fi.FIELD_NAMES}
    f.update(publiceringsdatum=f"{tx_date} 10:00:00", transaktionsdatum=f"{tx_date} 00:00:00",
             lei_kod=lei, emittent=f"{lei} AB", karaktar="Förvärv", instrumenttyp=instrument,
             isin=f"SE{lei}", volym=str(vol), volymsenhet="Antal", pris=str(price),
             valuta="SEK", status="Aktuell", person_i_ledande_stallning=f"P{n}")
    return fi.ParsedRow(fi.row_hash([f[k] for k in fi.FIELD_NAMES]), 0, f)


def _build(conn, rows, caps):
    leaf = fi.Leaf(date(2016, 7, 1), date(2026, 9, 8), rows, truncated=False)
    ingest.write_leaf(conn, ingest._open_batch(conn, "t", leaf), leaf)
    normalize.normalize(conn)
    reference.build_companies(conn)
    for lei, cap in caps.items():
        conn.execute(
            "INSERT INTO market_cap (lei, as_of, market_cap, currency, market_cap_sek, "
            "source) VALUES (?, ?, ?, 'SEK', ?, 'test')", (lei, CAP_DATE, cap, cap))
    aggregate.run(conn)


def test_live_row_band_scales_with_the_days_covered():
    good, detail = doctor._live_row_band(169_191, "2026-10-24")
    assert good, detail
    # the old fixed ceiling (200k) is no ceiling three years on
    assert doctor._live_row_band(215_000, "2029-10-24")[0]
    assert not doctor._live_row_band(100_000, "2026-10-24")[0]   # rows lost
    assert not doctor._live_row_band(260_000, "2026-10-24")[0]   # rows duplicated


def test_outlier_split_gates_only_recent_share_trades(db_conn):
    rows = [_row("OK", "2026-05-04", 1000, 50, n=k) for k in range(30)]
    rows += [
        _row("OK", "2026-05-05", 100_000_000, 5_000),                  # recent share: gated
        _row("OK", "2018-05-04", 100_000_000, 5_000),                  # old share: info
        _row("OK", "2026-05-06", 9_000_000, 100_000, "Obligation"),    # debt: info
    ]
    _build(db_conn, rows, {"OK": 3.0e11})
    s = doctor._outlier_split(db_conn)
    assert (s.compared, s.failed, s.old_shares, s.non_share) == (31, 1, 1, 1)
    good, detail = doctor._outlier_check(s)
    assert good, detail


def test_outlier_check_fails_on_a_broken_join(db_conn):
    """Every cap a thousandth of the truth — a unit bug — fails most trades."""
    rows = [_row("OK", "2026-05-04", 10_000, 50 + k, n=k) for k in range(40)]
    _build(db_conn, rows, {"OK": 3.0e11 / 1e9})
    good, detail = doctor._outlier_check(doctor._outlier_split(db_conn))
    assert not good
    assert "OK AB 40" in detail


def test_outlier_check_tolerates_the_floor():
    s = doctor.OutlierSplit(compared=100, failed=doctor.OUTLIER_FLOOR)
    assert doctor._outlier_check(s)[0]
    s = doctor.OutlierSplit(compared=100_000, failed=400)    # 0.4 %
    assert doctor._outlier_check(s)[0]
    s = doctor.OutlierSplit(compared=100_000, failed=600)    # 0.6 %
    assert not doctor._outlier_check(s)[0]
