"""PyPI JSON API and pypistats.

We cache slim extracts, never the raw JSON: a big project's PyPI document can run to megabytes,
and we need a few hundred bytes of it.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from urllib.parse import quote

from ..cache import DAY, Cache
from ..http import HTTPError, request_json
from ..models import RegistryData, Release

PYPI = "https://pypi.org/pypi"
PYPISTATS = "https://pypistats.org/api/packages"

_GITHUB = re.compile(r"github\.com[/:]([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)", re.I)
_REPO_KEYS = ("source", "source code", "repository", "code", "github", "homepage", "home")
_EPOCH = datetime.min.replace(tzinfo=UTC)
_NOT_REPOS = {"sponsors", "orgs", "features", "marketplace", "topics"}


def _project(name: str, cache: Cache) -> dict | None:
    key = f"pypi:project:{name}"
    hit = cache.get(key)
    if hit is not None:
        return hit or None
    raw = request_json(f"{PYPI}/{quote(name)}/json")
    if raw is None:
        cache.set(key, {}, DAY)
        return None
    info = raw.get("info") or {}
    releases = []
    for version, files in (raw.get("releases") or {}).items():
        if not files:
            continue
        uploaded = min((f.get("upload_time_iso_8601") or "") for f in files) or None
        releases.append([version, uploaded, all(f.get("yanked") for f in files)])
    slim = {
        "releases": releases,
        "urls": _candidate_urls(info),
        "classifiers": info.get("classifiers") or [],
    }
    cache.set(key, slim, DAY)
    return slim


def _version_license(name: str, version: str, cache: Cache) -> str | None:
    """Release metadata is immutable once uploaded, so this is cached for a long time."""
    key = f"pypi:license:{name}=={version}"
    hit = cache.get(key)
    if hit is not None:
        return hit.get("license")
    raw = request_json(f"{PYPI}/{quote(name)}/{quote(version)}/json")
    lic = normalize_license(raw.get("info") or {}) if raw else None
    cache.set(key, {"license": lic}, 30 * DAY)
    return lic


def normalize_license(info: dict) -> str | None:
    expr = (info.get("license_expression") or "").strip()
    if expr:
        return expr
    classifiers = sorted(
        c.split("::")[-1].strip()
        for c in info.get("classifiers") or []
        if c.startswith("License ::") and c.count("::") >= 2
    )
    if classifiers:
        return " AND ".join(classifiers)
    text = (info.get("license") or "").strip()
    # Some projects paste the whole license text in; that is not comparable, so ignore it.
    if text and len(text) <= 64 and "\n" not in text and text.upper() not in ("UNKNOWN", "NONE"):
        return text
    return None


def _candidate_urls(info: dict) -> list[str]:
    urls: list[tuple[int, str]] = []
    for label, url in (info.get("project_urls") or {}).items():
        label = label.lower()
        rank = _REPO_KEYS.index(label) if label in _REPO_KEYS else len(_REPO_KEYS)
        urls.append((rank, url or ""))
    for extra in (info.get("home_page"), info.get("download_url")):
        if extra:
            urls.append((len(_REPO_KEYS) + 1, extra))
    return [u for _, u in sorted(urls)]


def github_repo(urls: list[str]) -> str | None:
    for url in urls:
        m = _GITHUB.search(url)
        if not m:
            continue
        owner, repo = m.group(1), m.group(2)
        repo = re.sub(r"\.git$", "", repo)
        if owner.lower() in _NOT_REPOS or not repo or repo.startswith("."):
            continue
        return f"{owner}/{repo}"
    return None


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def fetch(
    name: str, version: str, cache: Cache, baseline_version: str | None = None
) -> RegistryData | None:
    project = _project(name, cache)
    if project is None:
        return None
    releases = sorted(
        (Release(v, _parse_time(t), y) for v, t, y in project["releases"]),
        key=lambda r: r.uploaded or _EPOCH,
    )
    pinned = next((r for r in releases if r.version == version), None)

    previous: str | None = None
    if baseline_version and baseline_version != version:
        previous = baseline_version
    elif pinned is not None:
        idx = releases.index(pinned)
        older = [r for r in releases[:idx] if not r.yanked]
        previous = older[-1].version if older else None

    data = RegistryData(
        releases=releases,
        repo=github_repo(project["urls"]),
        pinned_yanked=bool(pinned and pinned.yanked),
        deprecated=any(c.startswith("Development Status :: 7") for c in project["classifiers"]),
    )
    try:
        data.license = _version_license(name, version, cache)
        if previous:
            data.previous_license = _version_license(name, previous, cache)
    except HTTPError:
        pass  # license is best-effort; the signal reports unknown
    return data


def monthly_downloads(name: str, cache: Cache) -> int | None:
    key = f"pypistats:{name}"
    hit = cache.get(key)
    if hit is not None:
        return hit.get("last_month")
    try:
        raw = request_json(f"{PYPISTATS}/{quote(name.lower())}/recent", retries=1)
    except HTTPError:
        return None  # pypistats is rate limited and flaky; don't cache failures
    value = ((raw or {}).get("data") or {}).get("last_month")
    cache.set(key, {"last_month": value}, 7 * DAY)
    return value
