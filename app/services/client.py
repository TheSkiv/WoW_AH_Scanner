"""HTTP client for the AHledger public API (read-only).

* HTTPS to api.ahledger.com only; any other host is refused.
* Rate limited (sliding one-minute window) below AHledger's limits.
* Retries timeouts, connection errors, 429 and 503 with exponential backoff,
  honouring Retry-After. 4xx errors are not retried.
* Responses are kept in memory only for their Cache-Control lifetime, as the
  AHledger terms require; the price table is revalidated with its ETag.
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable
from urllib.parse import urlencode, urlparse

import requests

log = logging.getLogger(__name__)

BASE_URL = "https://api.ahledger.com"
ALLOWED_HOST = "api.ahledger.com"
USER_AGENT = "WoW_AH_Scanner/1.0 (personal read-only market research)"

# Keyless: 300/min until 10 Dec 2026, then 30/min. A free key allows 300/min.
# We stay ~15 % below each limit.
KEYLESS_CUTOFF = datetime(2026, 12, 10, tzinfo=timezone.utc)
RATE_NO_KEY = 25
RATE_WITH_KEY = 250
MARKET_TOOL_RATE = 50  # deals/signals/crafting/structure: 60/min


def request_rate(api_key: str, now: datetime | None = None) -> int:
    now = now or datetime.now(timezone.utc)
    if api_key or now < KEYLESS_CUTOFF:
        return RATE_WITH_KEY
    return RATE_NO_KEY


class ApiError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class Cancelled(Exception):
    pass


class RateLimiter:
    def __init__(self, per_minute: int, clock=time.monotonic):
        self.per_minute = per_minute
        self.clock = clock
        self.calls: deque[float] = deque()
        self.lock = threading.Lock()

    def delay_needed(self) -> float:
        with self.lock:
            now = self.clock()
            while self.calls and now - self.calls[0] >= 60:
                self.calls.popleft()
            if len(self.calls) < self.per_minute:
                return 0.0
            return 60 - (now - self.calls[0])

    def record(self) -> None:
        with self.lock:
            self.calls.append(self.clock())


@dataclass
class CachedResponse:
    body: str
    expires: float
    etag: str | None


def max_age(cache_control: str | None) -> int:
    if not cache_control:
        return 0
    m = re.search(r"max-age=(\d+)", cache_control)
    return int(m.group(1)) if m else 0


class AhLedgerClient:
    def __init__(
        self,
        api_key: str = "",
        *,
        session: requests.Session | None = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] = time.monotonic,
        max_attempts: int = 4,
        timeout: tuple[float, float] = (5, 30),
    ):
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        if api_key:
            self.session.headers["Authorization"] = f"Bearer {api_key}"
        self.limiter = RateLimiter(request_rate(api_key), clock)
        self.tool_limiter = RateLimiter(MARKET_TOOL_RATE, clock)
        self.clock = clock
        self.cancel_event = threading.Event()
        self._sleep = sleep
        self.max_attempts = max_attempts
        self.timeout = timeout
        self.cache: dict[str, CachedResponse] = {}
        self.on_activity: Callable[[bool, str], None] | None = None  # (busy, path)
        self.requests_made = 0

    # --- helpers -------------------------------------------------------------
    def cancel(self) -> None:
        self.cancel_event.set()

    def wait(self, seconds: float) -> None:
        if seconds <= 0:
            return
        if self._sleep:
            self._sleep(seconds)
            return
        if self.cancel_event.wait(seconds):
            raise Cancelled()

    def _check_cancel(self) -> None:
        if self.cancel_event.is_set():
            raise Cancelled()

    @staticmethod
    def url(path: str, params: dict | None = None) -> str:
        u = BASE_URL + path + (("?" + urlencode(params)) if params else "")
        parsed = urlparse(u)
        if parsed.scheme != "https" or parsed.hostname != ALLOWED_HOST:
            raise ApiError(f"refusing to contact {parsed.hostname}")
        return u

    # --- core request ----------------------------------------------------------
    def get_text(self, path: str, params: dict | None = None, *, market_tool: bool = False,
                 attempts: int | None = None, timeout: tuple[float, float] | None = None) -> str:
        """GET with caching, rate limiting and retries. `attempts`/`timeout` override
        the defaults for optional per-item details, where a slow item should be
        skipped quickly instead of holding up the scan."""
        max_attempts = attempts or self.max_attempts
        req_timeout = timeout or self.timeout
        u = self.url(path, params)
        cached = self.cache.get(u)
        now = self.clock()
        if cached and cached.expires > now:
            return cached.body

        headers = {}
        if cached and cached.etag:
            headers["If-None-Match"] = cached.etag

        attempt = 0
        while True:
            self._check_cancel()
            attempt += 1
            for lim in ([self.tool_limiter] if market_tool else []) + [self.limiter]:
                self.wait(lim.delay_needed())
            self.limiter.record()
            if market_tool:
                self.tool_limiter.record()
            if self.on_activity:
                self.on_activity(True, path)
            try:
                self.requests_made += 1
                resp = self.session.get(u, headers=headers, timeout=req_timeout)
            except (requests.Timeout, requests.ConnectionError) as e:
                if attempt >= max_attempts:
                    raise ApiError(f"network error: {e.__class__.__name__}") from e
                log.warning("GET %s failed (%s), retry %d", path, e.__class__.__name__, attempt)
                self.wait(min(60, 2 ** attempt))
                continue
            finally:
                if self.on_activity:
                    self.on_activity(False, path)

            if resp.status_code == 304 and cached:
                cached.expires = self.clock() + max_age(resp.headers.get("Cache-Control"))
                return cached.body
            if resp.status_code in (429, 503):
                if attempt >= max_attempts:
                    raise ApiError(f"HTTP {resp.status_code} after {attempt} attempts", resp.status_code)
                retry_after = resp.headers.get("Retry-After")
                delay = float(retry_after) if retry_after and retry_after.isdigit() else 2 ** attempt
                log.warning("GET %s -> %d, waiting %.0fs", path, resp.status_code, delay)
                self.wait(min(delay, 120))
                continue
            if resp.status_code >= 500:
                if attempt >= max_attempts:
                    raise ApiError(f"HTTP {resp.status_code}", resp.status_code)
                self.wait(min(60, 2 ** attempt))
                continue
            if resp.status_code != 200:
                detail = resp.text[:200].replace("\n", " ")
                raise ApiError(f"HTTP {resp.status_code}: {detail}", resp.status_code)

            body = resp.text
            age = max_age(resp.headers.get("Cache-Control"))
            self.cache[u] = CachedResponse(body, self.clock() + age, resp.headers.get("ETag"))
            return body

    def get_json(self, path: str, params: dict | None = None, *, market_tool: bool = False,
                 attempts: int | None = None, timeout: tuple[float, float] | None = None) -> dict:
        text = self.get_text(path, params, market_tool=market_tool, attempts=attempts, timeout=timeout)
        try:
            obj = json.loads(text)
        except ValueError as e:
            raise ApiError("response is not valid JSON") from e
        if not isinstance(obj, dict):
            raise ApiError("unexpected JSON structure")
        return obj

    def purge_expired(self) -> None:
        """Drop cached bodies past their lifetime (ETag entries kept for revalidation)."""
        now = self.clock()
        for k in [k for k, v in self.cache.items() if v.expires <= now and not v.etag]:
            del self.cache[k]

    # --- endpoints ---------------------------------------------------------------
    def pricetable(self, market: str) -> str:
        return self.get_text(f"/v1/pricetable/{market}")

    def deals(self, market: str, **params) -> dict:
        return self.get_json(f"/v1/deals/{market}", params, market_tool=True)

    def signals(self, market: str, **params) -> dict:
        return self.get_json(f"/v1/signals/{market}", params, market_tool=True)

    def crafting(self, market: str, profession: str) -> dict:
        return self.get_json(f"/v1/crafting/{market}", {"profession": profession, "all": 1}, market_tool=True)

    # Per-item details are optional: 2 tries with a 12 s read timeout, then skip.
    DETAIL_ATTEMPTS = 2
    DETAIL_TIMEOUT = (5, 12)

    def prices(self, market: str, item_id: int, range_: str = "7d") -> dict:
        return self.get_json(f"/v1/prices/{market}/{int(item_id)}", {"range": range_},
                             attempts=self.DETAIL_ATTEMPTS, timeout=self.DETAIL_TIMEOUT)

    def item(self, item_id: int) -> dict:
        return self.get_json(f"/v1/items/{int(item_id)}", {"game": "forever"},
                             attempts=self.DETAIL_ATTEMPTS, timeout=self.DETAIL_TIMEOUT)

    def health(self) -> dict:
        return self.get_json("/health")
