-- The share price, from the same quote as the market cap — what the
-- leaderboard compares insiders' average buy price with. Read only through
-- market_cap_current, like the cap: price_sek <= 0 or unconvertible is NULL.
ALTER TABLE market_cap ADD COLUMN price REAL;            -- in price_currency
ALTER TABLE market_cap ADD COLUMN price_currency TEXT;   -- the provider's, GBp kept
ALTER TABLE market_cap ADD COLUMN price_sek REAL;

DROP VIEW market_cap_current;
CREATE VIEW market_cap_current AS
SELECT m.lei, m.as_of, m.currency, m.source,
       CASE WHEN m.market_cap_sek > 0 THEN m.market_cap_sek END AS market_cap_sek,
       CASE WHEN m.price_sek > 0 THEN m.price_sek END AS price_sek
  FROM market_cap m
 WHERE m.as_of = (SELECT MAX(x.as_of) FROM market_cap x WHERE x.lei = m.lei);
