"""Shared HTTP session helpers (connection reuse, same request semantics)."""

from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

import requests
from curl_cffi import requests as curl_requests

from .base import DEFAULT_HEADERS

# Exceptions raised by browser_session() (curl_cffi's mirror requests' API but
# are not subclasses of requests' own).
BrowserRequestException = curl_requests.exceptions.RequestException
BrowserHTTPError = curl_requests.exceptions.HTTPError
BrowserSession = curl_requests.Session


@contextmanager
def http_session(
    extra_headers: dict[str, str] | None = None,
) -> Iterator[requests.Session]:
    """Yield a requests.Session with default headers; closes on exit."""
    session = requests.Session()
    session.headers.update(DEFAULT_HEADERS)
    if extra_headers:
        session.headers.update(extra_headers)
    try:
        yield session
    finally:
        session.close()


def new_browser_session(
    extra_headers: dict[str, str] | None = None,
) -> BrowserSession:
    """A session with Chrome's TLS/HTTP2 fingerprint and User-Agent.

    For hosts whose bot protection rejects Python's TLS fingerprint outright
    (Workday's Cloudflare front answers `requests`/`httpx` with HTTP 429 no
    matter the headers, while the same request from libcurl gets 200).
    """
    headers = {"Accept": DEFAULT_HEADERS["Accept"], **(extra_headers or {})}
    return curl_requests.Session(impersonate="chrome", headers=headers)


@contextmanager
def browser_session(
    extra_headers: dict[str, str] | None = None,
) -> Iterator[BrowserSession]:
    """Context-managed new_browser_session(); closes on exit."""
    session = new_browser_session(extra_headers)
    try:
        yield session
    finally:
        session.close()
