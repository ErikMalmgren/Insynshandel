-- Short interest from FI's short-selling register (blankningsregistret),
-- "Aggregerade positioner": per issuer, the sum of every net short position
-- above 0.1 %. Snapshotted once per fetch day, never overwritten across days,
-- so a trend can be drawn later. Read only through short_interest_current.

-- One row per successful fetch day. An issuer absent from that day's
-- short_interest rows was below 0.1 % (or had nothing reported) — not unknown.
CREATE TABLE short_fetch (
  fetched_on TEXT PRIMARY KEY,         -- YYYY-MM-DD, Europe/Stockholm
  fetched_at TEXT NOT NULL,
  n_rows     INTEGER NOT NULL
);

CREATE TABLE short_interest (
  lei           TEXT NOT NULL,         -- as FI files it; aliases folded below
  fetched_on    TEXT NOT NULL REFERENCES short_fetch(fetched_on),
  issuer_name   TEXT,
  short_pct     REAL NOT NULL CHECK (short_pct >= 0 AND short_pct <= 100),
  position_date TEXT,                  -- newest position in the sum
  PRIMARY KEY (lei, fetched_on)
);

-- The newest fetch only, alias LEIs folded into their canonical LEI. Two FI
-- rows folding into one company keep the larger figure (they would be the
-- same shares reported twice, not two short books).
CREATE VIEW short_interest_current AS
SELECT COALESCE(a.canonical_lei, s.lei) AS lei,
       s.fetched_on,
       MAX(s.short_pct) AS short_pct,
       MAX(s.position_date) AS position_date
  FROM short_interest s
  LEFT JOIN issuer_alias a ON a.alias_lei = s.lei
 WHERE s.fetched_on = (SELECT MAX(fetched_on) FROM short_fetch)
 GROUP BY COALESCE(a.canonical_lei, s.lei), s.fetched_on;
