"""YahooQueryProvider — Yahoo's batch quote endpoint, through `yahooquery`.

`Ticker(symbols).quotes` prices up to 1,500 symbols per request, where
:class:`YahooProvider` asks per symbol, two or three requests each. Measured
2026-10-13 over the register's ~900 symbols: ~1 s against ~85 s. Same symbols
and the same numbers — both read Yahoo's quote data.

It runs first and `YahooProvider` prices whatever it missed, so a yahooquery
that breaks (it is unofficial, and Yahoo changes its auth often) costs speed,
not coverage. `fetch()` never raises: yahooquery reports a failed request as a
string or an ``{"error": ...}`` dict rather than an exception, and both mean
"no quotes".
"""

from __future__ import annotations

import logging

from ... import config
from .base import Company, FetchFailure, FetchProgress, MarketCapQuote
from .yahoo import YahooProvider

log = logging.getLogger(__name__)


class YahooQueryProvider:
    name = "yahooquery"

    def __init__(self) -> None:
        # Yahoo's symbols, Yahoo's overrides: a `ticker_override` row for
        # provider 'yahoo' applies here too.
        self._symbols = YahooProvider()

    def symbol_for(self, company: Company) -> str | None:
        return self._symbols.symbol_for(company)

    def _quotes(self, symbols: list[str]) -> dict[str, dict]:
        """Yahoo's answer keyed by upper-cased symbol; {} when the request failed."""
        try:
            from yahooquery import Ticker

            answer = Ticker(symbols, validate=False, progress=False,
                            timeout=config.REQUEST_TIMEOUT_S).quotes
        except Exception as exc:  # noqa: BLE001 — never raise out of fetch()
            answer = f"{type(exc).__name__}: {exc}"
        if not isinstance(answer, dict) or isinstance(answer.get("error"), str):
            log.warning("yahooquery: no quotes — %s", str(answer)[:200])
            return {}
        return {str(k).upper(): v for k, v in answer.items() if isinstance(v, dict)}

    def fetch(
        self, companies: list[Company], *, progress: FetchProgress | None = None
    ) -> tuple[list[MarketCapQuote], list[FetchFailure]]:
        failures: list[FetchFailure] = []
        # several companies can share a symbol (an LEI FI split in two)
        by_symbol: dict[str, list[Company]] = {}
        for c in companies:
            symbol = self.symbol_for(c)
            if symbol:
                by_symbol.setdefault(symbol, []).append(c)
            else:
                failures.append(FetchFailure(c.lei, None, "no symbol"))
        if not by_symbol:
            return [], failures

        answer = self._quotes(list(by_symbol))
        today = config.today().isoformat()
        quotes: list[MarketCapQuote] = []
        for symbol, group in by_symbol.items():
            q = answer.get(symbol.upper()) or {}
            cap = q.get("marketCap")
            for c in group:
                if cap:
                    price = q.get("regularMarketPrice")
                    quotes.append(MarketCapQuote(
                        lei=c.lei, market_cap=float(cap),
                        currency=str(q.get("currency") or "SEK"),
                        as_of=today, source=self.name,
                        price=float(price) if price else None,
                    ))
                else:
                    failures.append(FetchFailure(c.lei, symbol, "no marketCap in batch answer"))
        if progress:
            addressable = sum(len(g) for g in by_symbol.values())
            progress(addressable, addressable)
        return quotes, failures
