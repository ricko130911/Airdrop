"""Client for Polymarket's public, no-auth APIs.

Data API v2 (https://data-api.polymarket.com/v2): leaderboard, activity, positions, value.
Gamma API (https://gamma-api.polymarket.com): profile search and market resolution.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Iterator

DATA_API = "https://data-api.polymarket.com/v2"
GAMMA_API = "https://gamma-api.polymarket.com"
RETRYABLE = {429, 500, 502, 503, 504}

log = logging.getLogger("pmtracker")


class ApiError(Exception):
    pass


class PolymarketAPI:
    def __init__(self, data_api: str = DATA_API, gamma_api: str = GAMMA_API,
                 timeout: float = 30, retries: int = 4, min_interval: float = 0.2):
        self.data_api, self.gamma_api = data_api, gamma_api
        self.timeout, self.retries, self.min_interval = timeout, retries, min_interval
        self._last_call = 0.0

    # -- transport -----------------------------------------------------------------
    def _get(self, base: str, path: str, params: dict | None = None):
        url = base + path
        if params:
            url += "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
        for attempt in range(self.retries + 1):
            wait = self.min_interval - (time.monotonic() - self._last_call)
            if wait > 0:
                time.sleep(wait)  # stay polite: at most ~5 requests/second
            self._last_call = time.monotonic()
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "pmtracker/0.1", "Accept": "application/json"})
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    return json.load(resp)
            except urllib.error.HTTPError as exc:
                if exc.code in RETRYABLE and attempt < self.retries:
                    log.warning("HTTP %s on %s, retry in %ss", exc.code, path, 2 ** attempt)
                    time.sleep(2 ** attempt)
                    continue
                raise ApiError(f"HTTP {exc.code} for {url}: {exc.read()[:300]!r}") from exc
            except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as exc:
                if attempt < self.retries:
                    log.warning("%s on %s, retry in %ss", exc, path, 2 ** attempt)
                    time.sleep(2 ** attempt)
                    continue
                raise ApiError(f"{url}: {exc}") from exc
        raise ApiError(f"{url}: retries exhausted")  # pragma: no cover

    def _paged(self, path: str, params: dict, page_size: int, max_items: int | None = None) -> Iterator[dict]:
        cursor, n = None, 0
        while True:
            body = self._get(self.data_api, path, dict(params, limit=page_size, cursor=cursor))
            for item in body.get("data") or []:
                yield item
                n += 1
                if max_items is not None and n >= max_items:
                    return
            page = body.get("pagination") or {}
            cursor = page.get("next_cursor")
            if not page.get("has_more") or not cursor:
                return

    # -- Data API ------------------------------------------------------------------
    def leaderboard(self, period: str = "DAY", order_by: str = "PNL", category: str = "OVERALL",
                    limit: int = 50) -> list[dict]:
        """period: DAY|WEEK|MONTH|ALL, order_by: PNL|VOLUME, category: OVERALL|CRYPTO|SPORTS|..."""
        params = {"timePeriod": period, "orderBy": order_by, "category": category}
        return list(self._paged("/leaderboard", params, min(limit, 500), limit))

    def user_stats(self, wallet: str, period: str = "ALL") -> dict | None:
        """PnL, volume, rank_pnl, rank_volume of one wallet for a period."""
        body = self._get(self.data_api, "/leaderboard",
                         {"timePeriod": period, "orderBy": "PNL", "user": wallet, "limit": 1})
        data = body.get("data")
        return data if isinstance(data, dict) else None

    def portfolio_value(self, wallet: str) -> float | None:
        data = self._get(self.data_api, "/value", {"user": wallet}).get("data") or {}
        return data.get("value")

    def iter_activity(self, wallet: str, page_size: int = 500) -> Iterator[dict]:
        """All activity (TRADE, REDEEM, MERGE, SPLIT, ...) newest first."""
        return self._paged("/activity", {"user": wallet}, page_size)

    def market_trades(self, condition_id: str, max_items: int = 50_000) -> list[dict]:
        """Every trade in one market (all users), newest first."""
        return list(self._paged("/trades", {"condition": condition_id}, 1000, max_items))

    def positions(self, wallet: str, max_items: int = 1000) -> list[dict]:
        return list(self._paged("/positions", {"user": wallet}, 500, max_items))

    # -- Gamma API -----------------------------------------------------------------
    def search_profiles(self, query: str, limit: int = 10) -> list[dict]:
        body = self._get(self.gamma_api, "/public-search",
                         {"q": query, "search_profiles": "true", "limit_per_type": limit})
        return body.get("profiles") or []

    def event_by_slug(self, slug: str) -> dict | None:
        """The event itself (holds eventMetadata, e.g. the official priceToBeat once published)."""
        body = self._get(self.gamma_api, "/events", {"slug": slug})
        events = body if isinstance(body, list) else [body]
        return events[0] if events and isinstance(events[0], dict) else None

    def market_by_slug(self, slug: str) -> dict | None:
        body = self._get(self.gamma_api, "/events", {"slug": slug})
        events = body if isinstance(body, list) else [body]
        for event in events:
            markets = event.get("markets") or []
            for market in markets:
                if market.get("slug") == slug:
                    return market
            if len(markets) == 1:
                return markets[0]
        return None
