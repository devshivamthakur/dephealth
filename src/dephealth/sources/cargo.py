"""crates.io API.

crates.io's data-access policy asks API clients for at most one request per second and a
User-Agent that identifies them, so requests here go through a shared throttle. One request per
crate returns every version (date, license, yanked), the repository URL and recent downloads,
which makes download counts free. Responses are cached for a day, so only cold scans wait on the
throttle. Set DEPHEALTH_CONTACT (an email or URL) to include contact details in the User-Agent,
as crates.io requests.
"""

from __future__ import annotations

import os
import threading
import time
from datetime import UTC, datetime
from urllib.parse import quote

from .. import __version__
from ..cache import DAY, Cache
from ..http import request_json
from ..models import RegistryData, Release
from .pypi import github_repo

API = "https://crates.io/api/v1/crates"
MIN_INTERVAL = 1.0  # seconds between requests, per crates.io policy
_EPOCH = datetime.min.replace(tzinfo=UTC)
_lock = threading.Lock()
_last = 0.0


def _user_agent() -> str:
    contact = os.environ.get("DEPHEALTH_CONTACT", "").strip()
    return f"dephealth/{__version__}" + (f" ({contact})" if contact else " (dependency health)")


def _throttled_get(url: str):
    global _last
    with _lock:
        wait = MIN_INTERVAL - (time.monotonic() - _last)
        if wait > 0:
            time.sleep(wait)
        try:
            return request_json(url, headers={"User-Agent": _user_agent()}, timeout=30)
        finally:
            _last = time.monotonic()


def _crate(name: str, cache: Cache) -> dict | None:
    key = f"cargo:crate:{name}"
    hit = cache.get(key)
    if hit is not None:
        return hit or None
    raw = _throttled_get(f"{API}/{quote(name)}")
    if raw is None:
        cache.set(key, {}, DAY)
        return None
    crate = raw.get("crate") or {}
    slim = {
        "versions": {
            v["num"]: [v.get("created_at"), v.get("license"), bool(v.get("yanked"))]
            for v in raw.get("versions") or []
            if "num" in v
        },
        "urls": [u for u in (crate.get("repository"), crate.get("homepage")) if u],
        # crates.io reports downloads over the last 90 days.
        "monthly_downloads": (crate.get("recent_downloads") or 0) // 3 or None,
    }
    cache.set(key, slim, DAY)
    return slim


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch(
    name: str, version: str, cache: Cache, baseline_version: str | None = None
) -> RegistryData | None:
    doc = _crate(name, cache)
    if doc is None:
        return None
    versions = doc["versions"]
    releases = sorted(
        (Release(v, _parse_time(m[0]), yanked=m[2]) for v, m in versions.items()),
        key=lambda r: r.uploaded or _EPOCH,
    )
    pinned = versions.get(version)
    previous: str | None = None
    if baseline_version and baseline_version != version and baseline_version in versions:
        previous = baseline_version
    elif pinned is not None:
        names = [r.version for r in releases]
        older = [r for r in releases[: names.index(version)] if not r.yanked]
        previous = older[-1].version if older else None

    return RegistryData(
        releases=releases,
        license=pinned[1] if pinned else None,
        previous_license=versions[previous][1] if previous else None,
        repo=github_repo(doc["urls"]),
        pinned_yanked=bool(pinned and pinned[2]),
        monthly_downloads=doc["monthly_downloads"],
    )


def monthly_downloads(name: str, cache: Cache) -> int | None:
    doc = _crate(name, cache)  # already cached by fetch(): no extra request
    return doc["monthly_downloads"] if doc else None
