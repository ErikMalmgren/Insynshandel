# insyn.malmgren.dev

## What the site is

Insynshandel ("insider trading") shows every insider transaction reported to Finansinspektionen
(FI), the Swedish financial supervisory authority, since 1 July 2016. The reports are filed by
persons discharging managerial responsibilities, and people closely associated with them, under MAR
article 19. The register is public. The site fetches it, converts every amount to SEK, and adds up
what insiders bought and sold per company.

It runs on a subdomain of malmgren.dev, and its code is at
github.com/ErikMalmgren/Insynshandel. It is not an official publication and not investment advice.
The authoritative data is FI's own, at marknadssok.fi.se.

What it shows is trading that insiders reported, as the rules require. That is not the same thing as
insider dealing in the criminal sense, which the data says nothing about.

## Pages

- `/` is the leaderboard: net insider trading per company, 30 days by default. Period tabs, custom
  dates, a company filter, and filters for transaction type, instrument and position. Its Δ price
  column compares today's share price with the average price insiders paid in the chosen range.
- `/transactions.html` lists every filed transaction, newest first, searchable.
- `/company.html` is an index of companies. `/company.html?lei=LEI` is one company: totals per
  period, the names it has been filed under, and all its transactions, with excluded rows greyed
  and the reason given.
- `/excluded.html` ("not counted") counts every excluded row by reason, and lists the rows whose
  value is not believed, each linked to the same search at FI.
- `/about.html` explains the data.

## How fresh it is

On weekdays, roughly 06:00 to 20:00 Swedish time, the site checks FI for new reports several times a
day, and every night it re-reads the last 90 days. It is not real time. Tool results carry
`computed_at`, the moment that file was built. Insiders report after they trade, so the most recent
days may be incomplete.

## What counts

By default two transaction types (`nature`, in Swedish "karaktär") move the totals:

- Förvärv: an acquisition, counted as bought.
- Avyttring: a disposal, counted as sold.

Everything else is left out by default, with a recorded reason. The main ones:

- Teckning: subscription in a rights issue.
- Tilldelning: allotment, mostly free awards from share programmes.
- Interntransaktion and Koncernintern överföring: moves between a person's own or related accounts,
  or within a group.
- Lösen, Utbyte, Konvertering: option exercises, exchanges and conversions, filed as a pair of
  rows, one increase (ökning) and one decrease (minskning).
- Fusion, Fission: merger and demerger mechanics.
- Gåva, Arv, Bodelning, Utdelning: gifts, inheritance, division of marital property, dividends in
  kind.
- Pantsättning, Lån: pledges and securities loans. These have no buy or sell direction.
- Blankning, Utfärdande av instrument: short sales and writing instruments.

The leaderboard's filters can add these back. The company pages and the chat's totals always use
the default.

Why they are left out: a free award or a gift is not a decision to buy at the market price, and
counting both legs of an exercise would count the same event twice.

## Reasons a row is excluded

The first rule a row fails is recorded, in this order:

1. `no_lei`: filed without a company identifier. Common before 2018, rare since.
2. `not_current`: the report was revised or withdrawn. Only the current version counts.
3. `nature_not_counted`: a transaction type other than Förvärv or Avyttring.
4. `volume_unit`: the volume is an amount of money rather than a number of units.
5. `unparseable_number`: the volume or price could not be read.
6. `no_fx_series` or `no_fx_rate`: no exchange rate. A few currencies have no Riksbank series.
7. `implausible_unit_price`: FI shows a total in the price column, so volume times price would be
   absurd. An equity price above 10,000 SEK per unit, or the same amount above 1 md SEK in both
   columns.
8. `outlier`: the transaction is worth more than the whole company.

Rows that fail 7 or 8 are left out whatever their type, because their value cannot be right.
Unguarded, a couple of hundred such rows would be almost all of the money on the site.

## Money

- All totals are SEK, converted at the Riksbank rate for the transaction's own date, not today's.
- Totals go by transaction date, not the date the report was published.
- The site shortens amounts: mn (miljoner) is 10^6 and md (miljarder) is 10^9.

## Companies

Companies are identified by LEI, a 20-character code, not by name or ISIN, because names change and
one company has many ISINs. The displayed name is the one used most in the last twelve months.

FI's LEI values are not perfect. Some rows carry the wrong one, which merges unrelated issuers into
one company here. If a company's numbers look strange, that is one possible cause.

## Market caps

Market caps come from Yahoo, with a few entered by hand. Many issuers have none. They are used to
work out `% mcap` and to catch impossible values, never to drop a company. A company without one is
marked `unverifiable`: its transactions still count, but the check that no trade is worth more than
the company was skipped. The most likely reason is given:

- `no_share_isin`: it never had listed shares here, such as a bond issuer.
- `inactive`: no filings for a long time, probably delisted, bought out or bankrupt.
- `no_ticker`: no ticker was found for it.
- `no_quote`: it has a ticker, but the price source had no figure.

## Short interest

Short interest comes from Finansinspektionen's short-selling register (blankningsregistret): the sum
of every net short position above 0.1 % of a company's shares, as reported to FI. Holders report it
themselves and FI publishes it without review. It is today's figure, not the figure at the time of
any transaction, and there is no history yet. A company not on FI's list shows 0: less than 0.1 %
is shorted, or nothing was reported. Empty means the site has no figure from the last week.

## Reading the numbers with care

- Ranking by net value ranks the largest companies first, because they are larger. Net value as a
  share of market cap is often more telling.
- Several insiders buying at once says more than one large purchase. The distinct buyer and seller
  counts show this.
- One large holder that is itself an insider, such as an investment company with a board seat, can
  make up almost all of a company's figure.
- Insiders sell for many reasons unrelated to the company: tax, a house, spreading risk.

## Data dictionary

What the lookups return. Rows come as arrays, in the order given by `columns`.

Every list has:

- `matching_rows` and `shown_rows`; `truncated` is true when not all rows are shown.
- `totals`, where present, covers all matching counted rows, including those not shown.

Fields:

- `lei`: the company. Pass it to the company lookups, and use it in `/company.html?lei=LEI`.
- `from`, `to`: first and last transaction date covered, both inclusive.
- `buy_value_sek`, `sell_value_sek`: total bought and sold, counted rows only.
- `net_value_sek`: bought minus sold. Negative means insiders were net sellers.
- `counted_transactions`: how many rows are in the totals.
- `transactions`: in `get_current_view`, how many rows match the visitor's filters. With transaction
  types other than the default selected, those rows and their values are in the totals too, although
  the site does not normally count them.
- `latest_transaction_date`: the newest matching transaction.
- `market_cap_sek`: the current market cap in SEK. Empty when unknown.
- `short_interest_pct`: today's short interest, in percent of the shares (4.26 means 4.26%), from
  FI's short-selling register. 0 means not on FI's list, under 0.1%. Empty when the site has no
  recent figure. `short_interest_position_date` is the newest position in that sum, and
  `short_interest_as_of` the day the site read it.
- `distinct_buyers`, `distinct_sellers`: how many different people or related entities bought or
  sold. One person can be in both.
- `net_pct_of_market_cap`: net value as a percentage of market cap.
- `share_price_sek`: the company's latest share price, in SEK, for the share class it is quoted in.
  Empty when there is no quote from the last 7 days.
- `avg_buy_price_sek`, `avg_sell_price_sek`: the average price insiders paid or got per share of that
  same class: value divided by shares, over the matching rows in that class only. Options, warrants and
  other share classes are left out, and so are free allotments at 0 SEK.
- `price_change_pct`: the leaderboard's Δ price column. How far today's share price is above (or,
  negative, below) the average buy price, in percent: 12.5 means 12.5% higher now. Empty when
  there is no share price, no purchase in the quoted class, or a range over a year: it is not
  adjusted for splits.
- `price_change_since_sells_pct`: the same against the average sell price.
- `transaction_date`: the day of the trade.
- `person`: the reporting person's name as filed.
- `position`: the person's role as filed, usually in Swedish. VD is CEO, Styrelseledamot is board
  member, Styrelseordförande is chair, Ekonomichef/finanschef/finansdirektör is CFO, and "Annan
  ledande befattningshavare" is another senior executive. Empty when not given.
- `nature`: the transaction type, above.
- `direction`: buy, sell or neither: which way the row moves the holding.
- `instrument_type`: Aktie is share, Teckningsoption is subscription warrant, Köpoption is call option,
  Teckningsrätt is subscription right, BTA and BTU are interim shares and units, Obligation is
  bond, Konvertibel is convertible.
- `instrument`: the instrument's name as filed.
- `volume`, `price`, `currency`: as filed. `price` is per unit in `currency`.
- `value_sek`: volume times price in SEK. Empty when it could not be valued or is not believed.
- `left_out_because`: the exclusion reason. Empty means the row is counted.
- `period`: 7d, 30d, 90d, 365d, ytd (since 1 January) or all. A missing period had no counted
  transactions.

## What the chat can and cannot do

It can find a company, get one company's totals or transactions for any dates, read the 30-day
leaderboard, and search or rank all transactions over at most 92 days. On the leaderboard page it can
also read the table the visitor has open, with all their filters, Δ price included for any dates.
Elsewhere, Δ price comes only from the 30-day leaderboard. It has no share price history, no news,
no company accounts and no search by person. For anything else, point to the right
page above or to FI.
