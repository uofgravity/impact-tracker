"""A polite HTTP GET shared by the lookup scripts and fetchers.

Discovering outputs means hundreds of requests in one run, so requests are
spaced out per host and retried when a service asks us to slow down or has a
transient failure.
"""
import time
from urllib.parse import urlparse

import requests

USER_AGENT = "impact-tracker"

# Minimum seconds between requests to a host. INSPIRE-HEP allows 15 requests
# per 5 seconds; arXiv asks for one every 3 seconds.
MIN_INTERVAL = {"inspirehep.net": 0.4, "export.arxiv.org": 3.0}
DEFAULT_INTERVAL = 0.1

RETRY_STATUSES = {429, 500, 502, 503, 504}
ATTEMPTS = 4

_last_request = {}


def _wait_turn(host):
    interval = MIN_INTERVAL.get(host, DEFAULT_INTERVAL)
    delay = _last_request.get(host, 0) + interval - time.monotonic()
    if delay > 0:
        time.sleep(delay)
    _last_request[host] = time.monotonic()


def _retry_delay(response, attempt):
    retry_after = response.headers.get("Retry-After", "") if response is not None else ""
    if retry_after.isdigit():
        return min(int(retry_after), 60)
    return 2 ** (attempt + 1)


def get(url, params=None, headers=None, timeout=60):
    """Like requests.get. Returns the last response (which may still be an
    error status - call raise_for_status), or raises RequestException."""
    host = urlparse(url).netloc
    headers = {"User-Agent": USER_AGENT, **(headers or {})}
    for attempt in range(ATTEMPTS):
        _wait_turn(host)
        final = attempt == ATTEMPTS - 1
        try:
            response = requests.get(url, params=params, headers=headers, timeout=timeout)
        except (requests.ConnectionError, requests.Timeout):
            if final:
                raise
            response = None
        if response is not None and (response.status_code not in RETRY_STATUSES or final):
            return response
        time.sleep(_retry_delay(response, attempt))
