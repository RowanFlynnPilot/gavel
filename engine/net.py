"""Shared HTTP GET for adapters: retry, then a named "no answer" error.

Municipal sites are occasionally slow. One timed-out request used to read as
"this jurisdiction has no meetings" and blank it from the tracker, calendar
feed and newsletter image (the reference instance lost its CivicClerk
jurisdiction five times in five weeks at a 10s limit). get() retries, and
when the upstream still doesn't answer raises UpstreamUnavailableError so
the caller can tell "no answer" from "answered with nothing".
"""

from __future__ import annotations

import re
import time

import requests

from .errors import UpstreamUnavailableError

ATTEMPTS = 3
TIMEOUT_SECONDS = 30

# site -> time.monotonic() of the last paced request to it.
_LAST_REQUEST: dict[str, float] = {}


def pace(site: str, gap_seconds: float) -> None:
    """Call before a request to a site that asks crawlers to space their
    requests (a robots.txt Crawl-delay): waits until gap_seconds have passed
    since the last paced request to that site. The first request of a run
    never waits; a gap of 0 turns pacing off."""
    if gap_seconds <= 0:
        return
    last = _LAST_REQUEST.get(site)
    if last is not None:
        wait = gap_seconds - (time.monotonic() - last)
        if wait > 0:
            time.sleep(wait)
    _LAST_REQUEST[site] = time.monotonic()


_CHALLENGE = re.compile(
    r"<title>\s*Just a moment|Checking your browser|anubis_challenge|challenge-platform|cf-browser-verification", re.I)


def is_challenge(text) -> bool:
    """True for the page a site shows in place of its content while it checks
    that a browser is asking (Anubis, Cloudflare). It is the site declining
    automated readers, so it is "no answer": the tracker does not solve or
    work around these, and the page must never be parsed as the board's own
    (it has no meetings on it, which read as a changed layout)."""
    return isinstance(text, str) and bool(_CHALLENGE.search(text[:6000]))


def get(url: str, *, timeout: int = TIMEOUT_SECONDS, attempts: int = ATTEMPTS,
        **kwargs) -> requests.Response:
    """GET with retries (2s, then 8s apart). Any HTTP error status counts as
    no answer. Raises UpstreamUnavailableError after the last attempt."""
    last: Exception | None = None
    for i in range(attempts):
        try:
            r = requests.get(url, timeout=timeout, **kwargs)
            if r.status_code >= 400:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            kind = (getattr(r, "headers", None) or {}).get("Content-Type", "")
            if "html" in kind.lower() and is_challenge(r.text):
                raise UpstreamUnavailableError(
                    f"{url}: the site put a browser check (a bot challenge) in front of the page; "
                    f"the tracker does not work around these")
            return r
        except requests.RequestException as e:
            last = e
            if i < attempts - 1:
                time.sleep(2 * (i + 1) ** 2)
    raise UpstreamUnavailableError(
        f"{url}: no answer after {attempts} attempt(s): {last}") from last


def get_json(url: str, **kwargs):
    """get() + JSON decode; a body that isn't JSON is also no answer."""
    r = get(url, **kwargs)
    try:
        return r.json()
    except ValueError as e:
        raise UpstreamUnavailableError(f"{url}: response was not JSON: {e}") from e
