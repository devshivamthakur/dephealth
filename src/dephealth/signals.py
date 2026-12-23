"""The eight signals. Each is a pure function of enriched data and its policy settings.

Wording rule, applied everywhere: describe the risk the *consumer* carries ("you depend on a
package with one active committer"), never a judgement of a maintainer.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from .models import REGISTRY_LABELS, Finding, GitHubData, Package, RegistryData, Status


@dataclass
class Context:
    package: Package
    registry: RegistryData | None
    github: GitHubData | None
    repo: str | None
    github_available: bool  # False when no token or quota ran out — distinct from "no repo"
    downloads: int | None
    settled: bool
    now: datetime


SignalFn = Callable[[Context, dict[str, Any]], Finding]
_REGISTRY: dict[str, SignalFn] = {}


def signal(name: str) -> Callable[[SignalFn], SignalFn]:
    def register(fn: SignalFn) -> SignalFn:
        _REGISTRY[name] = fn
        return fn

    return register


def evaluate(ctx: Context, settings_for: Callable[[str], dict[str, Any]]) -> list[Finding]:
    findings = []
    for name, fn in _REGISTRY.items():
        cfg = settings_for(name)
        if cfg.get("enabled", True):
            findings.append(fn(ctx, cfg))
    return findings


def _unknown(name: str, why: str) -> Finding:
    return Finding(name, Status.UNKNOWN, why)


def _gh_missing(ctx: Context, name: str) -> Finding:
    if not ctx.repo:
        return _unknown(name, f"no GitHub repository linked from {_reg(ctx)} metadata")
    if not ctx.github_available:
        return _unknown(name, "GitHub data unavailable (no token, or API quota exhausted)")
    return _unknown(name, f"repository {ctx.repo} not reachable")


def _reg(ctx: Context) -> str:
    return REGISTRY_LABELS.get(ctx.package.ecosystem, ctx.package.ecosystem)


def _months(delta: timedelta) -> float:
    return delta.days / 30.44


def _fmt_count(n: int) -> str:
    for div, suffix in ((1_000_000_000, "B"), (1_000_000, "M"), (1_000, "k")):
        if n >= div:
            return f"{n / div:.1f}{suffix}"
    return str(n)


def _settled(name: str) -> Finding:
    return Finding(name, Status.PASS, "marked settled in policy: finished, not dying")


# --- 1. Bus factor ------------------------------------------------------------------------


@signal("bus_factor")
def bus_factor(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "bus_factor"
    gh = ctx.github
    if gh is None:
        return _gh_missing(ctx, name)
    total = sum(gh.author_commits_12m.values())
    if total == 0:
        return Finding(name, Status.WARN, "no human commits in the last 12 months", 0)
    active = sum(1 for n in gh.author_commits_12m.values() if n / total >= cfg["min_share"])
    plural = "committer" if active == 1 else "committers"
    summary = f"{active} active {plural} in the last 12 months"
    if ctx.downloads is not None:
        summary += f" · {_fmt_count(ctx.downloads)} downloads/month"
    if active < cfg["fail_below"] and (ctx.downloads or 0) >= cfg["min_monthly_downloads"]:
        return Finding(name, Status.FAIL, summary, active)
    if active < cfg["warn_below"]:
        return Finding(name, Status.WARN, summary, active)
    return Finding(name, Status.PASS, summary, active)


# --- 2. Release drought -------------------------------------------------------------------


@signal("release_drought")
def release_drought(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "release_drought"
    if ctx.settled:
        return _settled(name)
    if ctx.registry is None:
        return _unknown(name, f"not found on {_reg(ctx)}")
    dates = [r.uploaded for r in ctx.registry.releases if r.uploaded and not r.yanked]
    if not dates:
        return _unknown(name, f"no release dates on {_reg(ctx)}")
    months = _months(ctx.now - max(dates))
    summary = f"last release {months:.0f} months ago"
    if months >= cfg["fail_months"]:
        # "Done" is not "dying": a quiet project with almost no open issues is more likely
        # finished than abandoned, so cap it at warn. Repos with no GitHub data stay at fail.
        open_issues = ctx.github.open_issues_total if ctx.github else None
        if open_issues is not None and open_issues <= cfg["finished_max_open_issues"]:
            summary += f", but only {open_issues} open issues: possibly finished, not abandoned"
            return Finding(name, Status.WARN, summary, round(months, 1))
        return Finding(name, Status.FAIL, summary, round(months, 1))
    if months >= cfg["warn_months"]:
        return Finding(name, Status.WARN, summary, round(months, 1))
    return Finding(name, Status.PASS, summary, round(months, 1))


# --- 3. Cadence decay ---------------------------------------------------------------------


@signal("cadence_decay")
def cadence_decay(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "cadence_decay"
    if ctx.settled:
        return _settled(name)
    if ctx.registry is None:
        return _unknown(name, f"not found on {_reg(ctx)}")
    year, two = ctx.now - timedelta(days=365), ctx.now - timedelta(days=730)
    dates = [r.uploaded for r in ctx.registry.releases if r.uploaded and not r.yanked]
    recent = sum(1 for d in dates if d >= year)
    prior = sum(1 for d in dates if two <= d < year)
    noun = "release" if recent == 1 else "releases"
    summary = f"{recent} {noun} in the last 12 months, {prior} in the 12 before"
    if prior < cfg["min_prior_releases"]:
        return Finding(name, Status.PASS, summary, None)
    drop = 1 - recent / prior
    if drop > cfg["warn_drop"]:
        return Finding(name, Status.WARN, f"{summary} ({drop:.0%} drop)", round(drop, 2))
    return Finding(name, Status.PASS, summary, round(drop, 2))


# --- 4. Activity drop ---------------------------------------------------------------------


@signal("activity_drop")
def activity_drop(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "activity_drop"
    if ctx.settled:
        return _settled(name)
    gh = ctx.github
    if gh is None:
        return _gh_missing(ctx, name)
    recent, prior = gh.commits_last_6m, gh.commits_prev_6m
    summary = f"{recent} commits in the last 6 months, {prior} in the 6 before"
    if prior < cfg["min_prior_commits"]:
        return Finding(name, Status.PASS, summary, None)
    drop = 1 - recent / prior
    if drop > cfg["warn_drop"]:
        return Finding(name, Status.WARN, f"{summary} ({drop:.0%} drop)", round(drop, 2))
    return Finding(name, Status.PASS, summary, round(drop, 2))


# --- 5. Backlog growth --------------------------------------------------------------------


def _open_ratio(opened: int | None, still_open: int | None) -> float | None:
    if opened is None or still_open is None:
        return None
    closed = opened - still_open
    return float("inf") if closed <= 0 and still_open > 0 else still_open / max(closed, 1)


@signal("backlog_growth")
def backlog_growth(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "backlog_growth"
    gh = ctx.github
    if gh is None:
        return _gh_missing(ctx, name)
    now_ratio = _open_ratio(gh.issues_opened_12m, gh.issues_open_from_12m)
    if now_ratio is None:
        return _unknown(name, "issue counts unavailable")
    opened = gh.issues_opened_12m or 0
    still_open = gh.issues_open_from_12m or 0
    summary = f"{still_open} of {opened} issues opened in the last 12 months are still open"
    if opened < cfg["min_issues"]:
        return Finding(name, Status.PASS, summary, None)
    prev_ratio = _open_ratio(gh.issues_opened_prev_12m, gh.issues_open_from_prev_12m)
    rising = prev_ratio is None or now_ratio > prev_ratio
    value = None if now_ratio == float("inf") else round(now_ratio, 2)
    if now_ratio > cfg["warn_ratio"] and rising:
        return Finding(name, Status.WARN, summary + " and the ratio is rising", value)
    return Finding(name, Status.PASS, summary, value)


# --- 6. New release authority (experimental) ----------------------------------------------


@signal("new_release_authority")
def new_release_authority(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "new_release_authority"
    gh = ctx.github
    if gh is None:
        return _gh_missing(ctx, name)
    pubs = sorted(gh.release_publishers, key=lambda p: p[0], reverse=True)
    if len(pubs) < 2:
        return _unknown(name, "fewer than two GitHub releases to compare publishers")
    latest_at, latest_key = pubs[0]
    if ctx.now - latest_at > timedelta(days=365):
        return Finding(name, Status.PASS, "no release in the last 12 months to assess")
    earlier = {k for _, k in pubs[1:]}
    if latest_key in earlier:
        return Finding(name, Status.PASS, "latest release published by an established publisher")
    window = timedelta(days=cfg["window_days"])
    first = gh.author_first_seen.get(latest_key)
    if first is not None and latest_at - first > window:
        return Finding(name, Status.PASS, "latest release published by a long-standing contributor")
    days = (ctx.now - latest_at).days
    level = Status(cfg.get("level", "warn"))
    return Finding(
        name,
        level,
        f"latest release ({days} days ago) was published by an account new to releasing this "
        f"project, with no commit history older than {cfg['window_days']} days",
    )


# --- 7. License change --------------------------------------------------------------------

_FAMILIES = (
    ("agpl", ("agpl", "affero")),
    ("lgpl", ("lgpl", "lesser general public")),
    ("gpl", ("gpl", "general public license")),
    ("apache", ("apache",)),
    ("mpl", ("mpl", "mozilla")),
    ("bsd", ("bsd",)),
    ("psf", ("psf", "python software foundation")),
    ("isc", ("isc",)),
    ("unlicense", ("unlicense",)),
    ("busl", ("busl", "business source")),
    ("sspl", ("sspl", "server side public")),
    ("elastic", ("elastic",)),
    ("proprietary", ("proprietary", "commercial", "all rights reserved")),
    ("cc0", ("cc0",)),
    ("zlib", ("zlib",)),
    ("mit", ("mit", "expat")),
)


def license_families(text: str) -> frozenset[str]:
    """Map license metadata to families, so that PEP 639 rewrites (`MIT License` classifier ->
    `MIT` expression) don't read as a change, while MIT -> BUSL still does."""
    found = set()
    for part in re.split(r"\s+(?:and|or|with)\s+|[/,;()]", text.lower()):
        part = part.strip()
        for family, needles in _FAMILIES:
            if any(re.search(rf"(?<![a-z]){re.escape(n)}(?![a-z])", part) for n in needles):
                found.add(family)
                break
    return frozenset(found)


@signal("license_change")
def license_change(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "license_change"
    p = ctx.registry
    if p is None:
        return _unknown(name, f"not found on {_reg(ctx)}")
    if not p.license or not p.previous_license:
        return _unknown(name, "license metadata missing for comparison")
    now, before = license_families(p.license), license_families(p.previous_license)
    if now and before:
        changed = now != before
    else:
        changed = bool(now or before) or p.license.lower() != p.previous_license.lower()
    if not changed:
        return Finding(name, Status.PASS, f"license unchanged ({p.license})", p.license)
    summary = f"license changed from {p.previous_license} to {p.license}"
    level = Status(cfg.get("level", "fail")) if now and before else Status.WARN
    return Finding(name, level, summary, p.license)


# --- 8. Archived, yanked or deprecated ----------------------------------------------------


@signal("archived_or_yanked")
def archived_or_yanked(ctx: Context, cfg: dict[str, Any]) -> Finding:
    name = "archived_or_yanked"
    reasons = []
    if ctx.github is not None and ctx.github.archived:
        reasons.append("repository is archived")
    if ctx.registry is not None:
        if ctx.registry.pinned_yanked:
            gone = "unpublished" if ctx.package.ecosystem == "npm" else "yanked"
            reasons.append(f"pinned version {ctx.package.version} is {gone}")
        if ctx.registry.deprecated:
            reasons.append(f"project is marked deprecated or inactive on {_reg(ctx)}")
        elif ctx.registry.pinned_deprecated:
            reasons.append(f"pinned version {ctx.package.version} is deprecated on {_reg(ctx)}")
    if reasons:
        level = Status(cfg.get("level", "fail"))
        # A deprecation notice on one old version is common on npm and usually means
        # "upgrade", not "abandoned": warn unless something stronger is also true.
        only_version_deprecated = (
            len(reasons) == 1
            and ctx.registry
            and (ctx.registry.pinned_deprecated and not ctx.registry.deprecated)
        )
        if only_version_deprecated and level == Status.FAIL:
            level = Status.WARN
        return Finding(name, level, "; ".join(reasons))
    if ctx.registry is None and ctx.github is None:
        return _unknown(name, "no PyPI or GitHub data")
    if ctx.github is None:
        return Finding(name, Status.PASS, "pinned release not yanked (repository not checked)")
    return Finding(name, Status.PASS, "repository active, pinned release not yanked")


def now_utc() -> datetime:
    return datetime.now(UTC)
