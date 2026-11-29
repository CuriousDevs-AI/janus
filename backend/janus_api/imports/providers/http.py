"""Calling another CRM's API politely: one client, fixed hosts only, a per-account request budget,
and plain-words errors.

Hosts are never taken from a user as-is: Zoho's come from a fixed list of data centres,
HubSpot's are fixed, and a LeadSquared host must be an api*.leadsquared.com name (SSRF guard).
"""

import asyncio
import time
from collections import defaultdict, deque
from typing import Any

import httpx

# Tests set a MockTransport here; production uses the real network.
TRANSPORT: httpx.AsyncBaseTransport | None = None
TIMEOUT = httpx.Timeout(60.0, connect=10.0)


class ProviderError(Exception):
    """The provider refused or failed. `attention`: the account needs the admin (bad keys, sign-in
    revoked); otherwise it is worth trying again later."""

    def __init__(self, message: str, *, attention: bool = False, retry_in: float = 0) -> None:
        super().__init__(message)
        self.attention = attention
        self.retry_in = retry_in


class RateLimited(ProviderError):
    def __init__(self, message: str, retry_in: float) -> None:
        super().__init__(message, retry_in=retry_in)


def client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=TIMEOUT, transport=TRANSPORT, follow_redirects=False)


class Budget:
    """At most `limit` requests per `window` seconds per account, in this process: a request that
    would go over waits (up to `max_wait`), else the step ends and is tried again later."""

    def __init__(self, limit: int, window: float, max_wait: float = 5.0) -> None:
        self.limit, self.window, self.max_wait = limit, window, max_wait
        self.sent: dict[str, deque[float]] = defaultdict(deque)

    async def take(self, account: str) -> None:
        sent = self.sent[account]
        while True:
            moment = time.monotonic()
            while sent and moment - sent[0] >= self.window:
                sent.popleft()
            if len(sent) < self.limit:
                sent.append(moment)
                return
            wait = self.window - (moment - sent[0])
            if wait > self.max_wait:
                raise RateLimited("Waiting for the provider's request limit.", wait)
            await asyncio.sleep(wait)


async def send(
    http: httpx.AsyncClient,
    budget: Budget,
    account: str,
    method: str,
    url: str,
    **kwargs: Any,
) -> httpx.Response:
    await budget.take(account)
    try:
        response = await http.request(method, url, **kwargs)
    except httpx.TimeoutException as error:
        raise ProviderError("The provider did not answer in time.", retry_in=60) from error
    except httpx.HTTPError as error:
        raise ProviderError("Janus could not reach the provider.", retry_in=60) from error
    if response.status_code == 429:
        retry = response.headers.get("Retry-After") or ""
        interval = response.headers.get("X-HubSpot-RateLimit-Interval-Milliseconds") or ""
        seconds = (
            float(retry)
            if retry.isdigit()
            else (float(interval) / 1000 if interval.isdigit() else 10.0)
        )
        raise RateLimited("The provider asked Janus to slow down.", max(seconds, 1.0))
    if response.status_code >= 500:
        raise ProviderError(
            f"The provider had a problem (HTTP {response.status_code}); Janus will try again.",
            retry_in=120,
        )
    return response
