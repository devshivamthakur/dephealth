"""npm registry and npm download counts.

The npm "packument" (full package document) is the only registry response that carries
per-version publish times, and for big packages it runs to several megabytes. We download it
once, keep a few hundred bytes of it, and cache that slim extract for a day.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import quote

from ..cache import DAY, Cache
from ..http import HTTPError, request_json
from ..models import RegistryData, Release
from .pypi import github_repo

REGISTRY = "https://registry.npmjs.org"
DOWNLOADS = "https://api.npmjs.org/downloads/point/last-month"
_EPOCH = datetime.min.replace(tzinfo=UTC)
_SHORTHAND = re.compile(r"^(?:github:)?([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)$")


def _quote_name(name: str) -> str:
    # Scoped packages keep the "@" but escape the slash: @scope%2fname
    return quote(name, safe="@")


def license_text(value) -> str | None:
    """npm `license` is a SPDX string, or (legacy) {"type": ...}, or a list of those."""
    if isinstance(value, str):
        return value.strip() or None
    if isinstance(value, dict):
        return license_text(value.get("type"))
    if isinstance(value, list):
        parts = [p for p in (license_text(v) for v in value) if p]
        return " OR ".join(parts) or None
    return None


def repo_url(value) -> str | None:
    """npm `repository` is a URL, a {"url": ...} object, or a shorthand like `user/repo`."""
    url = value.get("url") if isinstance(value, dict) else value
    if not isinstance(url, str) or not url:
        return None
    m = _SHORTHAND.match(url.strip())
    if m:
        return f"https://github.com/{m.group(1)}/{m.group(2)}"
    return url


def _packument(name: str, cache: Cache) -> dict | None:
    key = f"npm:project:{name}"
    hit = cache.get(key)
    if hit is not None:
        return hit or None
    raw = request_json(f"{REGISTRY}/{_quote_name(name)}", timeout=60)
    if raw is None:
        cache.set(key, {}, DAY)
        return None
    versions = raw.get("versions") or {}
    times = raw.get("time") or {}
    latest = (raw.get("dist-tags") or {}).get("latest")
    latest_meta = versions.get(latest) or {}
    slim = {
        # version -> [published_at, license, deprecated?]. Versions present in `time` but
        # missing from `versions` were unpublished.
        "versions": {
            v: [
                times.get(v),
                license_text(meta.get("license")),
                bool(meta.get("deprecated")),
            ]
            for v, meta in versions.items()
        },
        "unpublished": [v for v in times if v not in versions and v not in ("created", "modified")],
        "repo": repo_url(raw.get("repository") or latest_meta.get("repository")),
        "homepage": raw.get("homepage") or latest_meta.get("homepage"),
        "latest_deprecated": bool(latest_meta.get("deprecated")),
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
    doc = _packument(name, cache)
    if doc is None:
        return None
    versions = doc["versions"]
    releases = [Release(v, _parse_time(meta[0])) for v, meta in versions.items()]
    releases.sort(key=lambda r: r.uploaded or _EPOCH)

    pinned = versions.get(version)
    previous: str | None = None
    if baseline_version and baseline_version != version and baseline_version in versions:
        previous = baseline_version
    elif pinned is not None:
        older = [
            r.version
            for r in releases
            if r.uploaded and pinned[0] and r.uploaded < _parse_time(pinned[0])
        ]
        previous = older[-1] if older else None

    return RegistryData(
        releases=releases,
        license=pinned[1] if pinned else None,
        previous_license=versions[previous][1] if previous else None,
        repo=github_repo([u for u in (doc["repo"], doc["homepage"]) if u]),
        pinned_yanked=pinned is None and version in doc["unpublished"],
        pinned_deprecated=bool(pinned and pinned[2]),
        deprecated=doc["latest_deprecated"],
    )


def monthly_downloads(name: str, cache: Cache) -> int | None:
    key = f"npm:downloads:{name}"
    hit = cache.get(key)
    if hit is not None:
        return hit.get("n")
    try:
        raw = request_json(f"{DOWNLOADS}/{_quote_name(name)}", retries=1)
    except HTTPError:
        return None
    value = (raw or {}).get("downloads")
    cache.set(key, {"n": value}, 7 * DAY)
    return value
