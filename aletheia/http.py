"""Reading from other services: one place that bounds how long a request may
take, how much it may return, and how it is tried again.

A connector or sign-in reads from a service it does not run. A service that
is briefly down, or asks callers to slow down, is tried again a few times
with growing waits, as long as it says to wait where it does; a service that
sends more than the reader expects is cut off rather than read into memory."""

from __future__ import annotations

import email.utils
import random
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from datetime import UTC, datetime

# Statuses that say the service may answer if asked again.
TRANSIENT = frozenset({408, 425, 429, 500, 502, 503, 504})
MiB = 1024 * 1024
# The longest any one wait may be, whatever the service asks for.
MAX_WAIT = 60.0
CHUNK = 64 * 1024


class FetchError(OSError):
    """A request that did not give a usable answer. An OSError, so callers
    that handled a failed urlopen handle this the same way."""


class TooLarge(FetchError):
    pass


def _retry_after(error: urllib.error.HTTPError) -> float | None:
    value = error.headers.get("Retry-After") if error.headers else None
    if not value:
        return None
    value = value.strip()
    if value.isdigit():
        return float(value)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if when.tzinfo is None:
        when = when.replace(tzinfo=UTC)
    return max(0.0, (when - datetime.now(UTC)).total_seconds())


def read_capped(response, max_bytes: int, url: str) -> bytes:
    """The body, read in pieces, refused once it passes `max_bytes`."""
    length = response.headers.get("Content-Length") if response.headers else None
    if length and length.isdigit() and int(length) > max_bytes:
        raise TooLarge(f"{url} sent {int(length)} bytes, more than the {max_bytes} allowed")
    parts, total = [], 0
    while chunk := response.read(CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise TooLarge(f"{url} sent more than the {max_bytes} bytes allowed")
        parts.append(chunk)
    return b"".join(parts)


def request(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    data: bytes | None = None,
    timeout: float = 30,
    max_bytes: int = 16 * MiB,
    retries: int = 3,
    backoff: float = 1.0,
    sleep: Callable[[float], None] = time.sleep,
    opener: Callable = urllib.request.urlopen,
) -> bytes:
    """The body of a request to `url` (a POST when `data` is given). A
    transient failure is tried again up to `retries` times, waiting `backoff`
    seconds and doubling, with jitter, or as long as the service's Retry-After
    asks, never more than MAX_WAIT at a time. A request that is not safe to
    repeat should pass retries=0."""
    attempt = 0
    while True:
        req = urllib.request.Request(url, data=data, headers=headers or {})
        try:
            with opener(req, timeout=timeout) as response:
                return read_capped(response, max_bytes, url)
        except TooLarge:
            raise
        except urllib.error.HTTPError as e:
            if e.code not in TRANSIENT or attempt >= retries:
                raise FetchError(f"{url} answered {e.code}") from None
            wait = _retry_after(e)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt >= retries:
                reason = getattr(e, "reason", e)
                raise FetchError(f"could not reach {url}: {reason}") from None
            wait = None
        if wait is None:
            wait = backoff * 2**attempt * (0.5 + random.random() / 2)
        sleep(min(wait, MAX_WAIT))
        attempt += 1
