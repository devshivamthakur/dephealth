"""Minimal JSON-over-HTTP helper on top of urllib, with retries and a shared budget flag."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from typing import Any

from . import __version__

# Set by --offline: every request fails fast and callers fall back to cache or "unknown".
OFFLINE = False

USER_AGENT = f"dephealth/{__version__} (+https://github.com/devshivamthakur/dephealth)"


class HTTPError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(f"HTTP {status}: {message}")
        self.status = status


class RateLimited(HTTPError):
    pass


def request_json(
    url: str,
    *,
    method: str = "GET",
    body: Any = None,
    headers: dict[str, str] | None = None,
    timeout: float = 20,
    retries: int = 2,
) -> Any:
    if OFFLINE:
        raise HTTPError(0, "offline mode")
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    hdrs.update(headers or {})

    for attempt in range(retries + 1):
        req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8") or "null")
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            remaining = e.headers.get("X-RateLimit-Remaining") if e.headers else None
            if e.code == 429 or (e.code == 403 and remaining == "0"):
                raise RateLimited(e.code, "rate limit exhausted") from e
            if e.code >= 500 and attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise HTTPError(e.code, e.reason or "") from e
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt < retries:
                time.sleep(1.5 * (attempt + 1))
                continue
            raise HTTPError(0, str(getattr(e, "reason", e))) from e
    raise AssertionError("unreachable")
