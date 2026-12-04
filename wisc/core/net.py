"""Shared pooled HTTP client, download concurrency gate, and retry/backoff primitives."""

from __future__ import annotations

from contextlib import contextmanager
from email.utils import parsedate_to_datetime
import math
import threading
import time
from typing import Callable, Iterator

import requests
from requests.adapters import HTTPAdapter

MAX_CONCURRENT_DOWNLOADS = 4
DOWNLOAD_GATE = threading.BoundedSemaphore(MAX_CONCURRENT_DOWNLOADS)

DEFAULT_ATTEMPTS = 3
BACKOFF_BASE = 1.0
RETRY_AFTER_CAP = 30.0
_RETRYABLE_STATUS = frozenset({408, 425, 429, 500, 502, 503, 504})

_ORIGINAL_REQUESTS_GET = requests.get
_SESSION: requests.Session | None = None
_SESSION_LOCK = threading.Lock()


def get_session() -> requests.Session:
    """Return the process-wide pooled requests.Session."""
    global _SESSION
    if _SESSION is None:
        with _SESSION_LOCK:
            if _SESSION is None:
                session = requests.Session()
                adapter = HTTPAdapter(
                    pool_connections=MAX_CONCURRENT_DOWNLOADS * 2,
                    pool_maxsize=32,
                    max_retries=0,
                )
                session.mount("https://", adapter)
                session.mount("http://", adapter)
                _SESSION = session
    return _SESSION


def retry_after_seconds(value: str | None, *, now: float | None = None) -> float:
    """Parse an HTTP Retry-After header (seconds or HTTP-date); invalid values return 0.0."""
    if not value:
        return 0.0
    try:
        delay = float(value)
    except (TypeError, ValueError):
        try:
            current = time.time() if now is None else now
            delay = parsedate_to_datetime(value).timestamp() - current
        except (TypeError, ValueError, OverflowError, AttributeError):
            return 0.0
    return max(0.0, min(delay, RETRY_AFTER_CAP)) if math.isfinite(delay) else 0.0


def _wait_retry(
    attempt: int,
    retry_after: str | None = None,
    cancel_event: threading.Event | None = None,
    on_cancel: Callable[[], Exception] | None = None,
) -> None:
    if attempt >= DEFAULT_ATTEMPTS - 1:
        return
    delay = max(BACKOFF_BASE * (2 ** attempt), retry_after_seconds(retry_after))
    deadline = time.monotonic() + min(delay, RETRY_AFTER_CAP)
    while time.monotonic() < deadline:
        if cancel_event is not None and cancel_event.is_set():
            raise (on_cancel() if on_cancel else InterruptedError("Download cancelled."))
        time.sleep(min(0.1, max(0.0, deadline - time.monotonic())))


@contextmanager
def download_slot(cancel_event: threading.Event | None = None) -> Iterator[None]:
    """Acquire a bounded download slot without blocking indefinitely on cancellation."""
    while not DOWNLOAD_GATE.acquire(timeout=0.1):
        if cancel_event is not None and cancel_event.is_set():
            raise InterruptedError("Download cancelled.")
    try:
        yield
    finally:
        DOWNLOAD_GATE.release()


def get_with_retry(
    url: str,
    *,
    requester: Callable[..., requests.Response] | None = None,
    attempts: int = DEFAULT_ATTEMPTS,
    cancel_event: threading.Event | None = None,
    on_cancel: Callable[[], Exception] | None = None,
    gated: bool = False,
    **kwargs,
) -> requests.Response:
    """Perform a GET request using the pooled session (unless requester is mocked) with retries."""
    use_requester = requester is not None and requester is not _ORIGINAL_REQUESTS_GET
    getter = requester if use_requester else get_session().get

    def _run_attempt() -> requests.Response:
        last_error: Exception | None = None
        for attempt in range(max(1, attempts)):
            if cancel_event is not None and cancel_event.is_set():
                raise (on_cancel() if on_cancel else InterruptedError("Download cancelled."))
            try:
                response = getter(url, **kwargs)
            except requests.RequestException as error:
                last_error = error
                if attempt >= attempts - 1:
                    raise
                _wait_retry(attempt, cancel_event=cancel_event, on_cancel=on_cancel)
                continue

            status = getattr(response, "status_code", 200)
            if status in _RETRYABLE_STATUS and attempt < attempts - 1:
                headers = getattr(response, "headers", None) or {}
                retry_hdr = headers.get("Retry-After")
                try:
                    response.close()
                except Exception:
                    pass
                _wait_retry(attempt, retry_hdr, cancel_event=cancel_event, on_cancel=on_cancel)
                continue
            return response
        if last_error is not None:
            raise last_error
        raise requests.RequestException(f"Request failed for {url}")

    if gated:
        with download_slot(cancel_event=cancel_event):
            return _run_attempt()
    return _run_attempt()
