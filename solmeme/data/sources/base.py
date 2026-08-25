"""Shared HTTP plumbing for data sources.

Two design choices worth stating, because both exist to keep the research
honest rather than to be clever:

Transport is injectable. Every client takes a callable that performs the
request, so tests run against recorded fixtures with no network at all. A data
layer that can only be exercised live is a data layer that is never tested,
and silent schema drift then shows up as a strategy result.

Rate limits are enforced client-side, not discovered server-side. Getting
throttled midway through a backfill leaves a dataset with a hole in it whose
shape correlates with how fast the market was moving -- which is exactly the
kind of bias that survives every later validation gate.
"""

from __future__ import annotations

import json
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode

Transport = Callable[[str, dict[str, str] | None, dict | None], "HttpResponse"]


@dataclass(frozen=True)
class HttpResponse:
    status: int
    body: str

    def json(self) -> Any:
        return json.loads(self.body)

    @property
    def ok(self) -> bool:
        return 200 <= self.status < 300


class RateLimitError(RuntimeError):
    """Server-side throttle that survived the client-side limiter."""


class DataSourceError(RuntimeError):
    """Non-retryable failure from an upstream API."""


@dataclass
class RateLimiter:
    """Sliding-window limiter. `max_calls` per `window_seconds`."""

    max_calls: int
    window_seconds: float
    _calls: deque[float] = field(default_factory=deque, repr=False)
    _sleep: Callable[[float], None] = field(default=time.sleep, repr=False)
    _clock: Callable[[], float] = field(default=time.monotonic, repr=False)

    def acquire(self) -> None:
        now = self._clock()
        while self._calls and now - self._calls[0] >= self.window_seconds:
            self._calls.popleft()
        if len(self._calls) >= self.max_calls:
            wait = self.window_seconds - (now - self._calls[0])
            if wait > 0:
                self._sleep(wait)
            now = self._clock()
            while self._calls and now - self._calls[0] >= self.window_seconds:
                self._calls.popleft()
        self._calls.append(self._clock())


def requests_transport(timeout: float = 20.0) -> Transport:
    """Default transport backed by `requests`. Imported lazily so that offline
    use of this package -- tests, replay, analysis -- needs no HTTP stack."""

    def _send(url: str, headers: dict[str, str] | None, body: dict | None) -> HttpResponse:
        import requests  # noqa: PLC0415 -- lazy so offline use needs no HTTP stack

        if body is None:
            response = requests.get(url, headers=headers, timeout=timeout)
        else:
            response = requests.post(url, headers=headers, json=body, timeout=timeout)
        return HttpResponse(status=response.status_code, body=response.text)

    return _send


class BaseClient:
    """Common request loop: rate limit, retry on transient failures, parse."""

    #: Overridden per source.
    base_url: str = ""
    default_rate_limit: tuple[int, float] = (60, 60.0)

    def __init__(
        self,
        transport: Transport | None = None,
        rate_limiter: RateLimiter | None = None,
        headers: dict[str, str] | None = None,
        *,
        max_retries: int = 4,
        backoff_base: float = 1.5,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._transport = transport or requests_transport()
        calls, window = self.default_rate_limit
        self._limiter = rate_limiter or RateLimiter(calls, window)
        self._headers = headers or {}
        self._max_retries = max_retries
        self._backoff_base = backoff_base
        self._sleep = sleep

    def _url(self, path: str, params: dict[str, Any] | None = None) -> str:
        url = f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"
        if params:
            clean = {k: v for k, v in params.items() if v is not None}
            if clean:
                url = f"{url}?{urlencode(clean)}"
        return url

    def request(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        body: dict | None = None,
    ) -> Any:
        """Perform a request, retrying only what is worth retrying.

        429 and 5xx are transient and get exponential backoff. 4xx other than
        429 means the request itself is wrong, so retrying it just burns the
        rate-limit budget that the rest of the backfill needs.
        """
        url = self._url(path, params)
        last_status = None

        for attempt in range(self._max_retries):
            self._limiter.acquire()
            response = self._transport(url, self._headers or None, body)
            last_status = response.status

            if response.ok:
                try:
                    return response.json()
                except json.JSONDecodeError as exc:
                    raise DataSourceError(
                        f"{url} returned status {response.status} with unparseable body"
                    ) from exc

            if response.status == 429 or response.status >= 500:
                if attempt < self._max_retries - 1:
                    self._sleep(self._backoff_base ** (attempt + 1))
                    continue
                if response.status == 429:
                    raise RateLimitError(f"{url} throttled after {self._max_retries} attempts")

            raise DataSourceError(
                f"{url} failed with status {response.status}: {response.body[:200]}"
            )

        raise DataSourceError(f"{url} failed after {self._max_retries} attempts "
                              f"(last status {last_status})")
