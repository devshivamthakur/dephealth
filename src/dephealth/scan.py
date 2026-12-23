"""Orchestration: lockfile -> enrichment -> signals -> verdict.

Ordering is chosen to spend the least network:
  1. The package registry (PyPI or npm) for every package, in parallel: cheap, generous
     limits, and needed to find each package's repository.
  2. GitHub for every distinct repo, serially in GraphQL batches (the scarce budget).
  3. OSV in a single batch request, overlapped with step 2.
  4. Download counts only for packages whose bus-factor result could actually change on them.
"""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime

from . import signals as sig
from .cache import Cache
from .http import HTTPError
from .lockfiles import Tree
from .models import REGISTRY_LABELS, GitHubData, PackageReport, RegistryData, Status, normalize
from .policy import Policy
from .sources import github, osv, registry


@dataclass
class ScanResult:
    reports: list[PackageReport]
    policy: Policy
    lockfile: str
    warnings: list[str] = field(default_factory=list)
    stats: dict = field(default_factory=dict)

    def counts(self) -> dict[str, int]:
        out = {s.value: 0 for s in Status}
        for r in self.reports:
            if not r.ignored:
                out[r.status.value] += 1
        return out

    def exit_code(self) -> int:
        if self.policy.fail_on == "never":
            return 0
        threshold = Status.WARN if self.policy.fail_on == "warn" else Status.FAIL
        worst = max(
            (r.status for r in self.reports if not r.ignored),
            key=lambda s: s.rank,
            default=Status.PASS,
        )
        return 1 if worst.rank >= threshold.rank and worst != Status.UNKNOWN else 0


Progress = Callable[[str], None]


def _stderr_progress(msg: str) -> None:
    if sys.stderr.isatty():
        sys.stderr.write(f"\r\033[K{msg}")
        sys.stderr.flush()


def run(
    tree: Tree,
    policy: Policy,
    cache: Cache,
    *,
    baseline: Tree | None = None,
    workers: int = 16,
    use_github: bool = True,
    use_osv: bool = True,
    now: datetime | None = None,
    progress: Progress | None = _stderr_progress,
) -> ScanResult:
    started = time.monotonic()
    now = now or sig.now_utc()
    say = progress or (lambda _m: None)
    warnings = list(tree.warnings)

    packages = [p for p in tree.packages.values() if not (policy.direct_only and not p.direct)]
    active = [p for p in packages if not policy.is_ignored(p)]
    base_versions = (
        {(p.ecosystem, normalize(p.name)): p.version for p in baseline.packages.values()}
        if baseline
        else {}
    )

    # 1. Registries
    reg_data: dict[str, RegistryData | None] = {}
    errors: list[str] = []
    done = 0

    def fetch_registry(pkg):
        base = base_versions.get((pkg.ecosystem, normalize(pkg.name)))
        try:
            return pkg.key, registry.fetch(pkg, cache, base)
        except HTTPError as e:
            label = REGISTRY_LABELS[pkg.ecosystem]
            errors.append(f"{label} lookup failed for {pkg.name}: {e}")
            return pkg.key, None

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for key, data in pool.map(fetch_registry, active):
            reg_data[key] = data
            done += 1
            say(f"Registry metadata {done}/{len(active)}")

    repos = {k: d.repo for k, d in reg_data.items() if d and d.repo}

    # 2 + 3. GitHub (serial batches) with OSV overlapped on a side thread.
    gh_client = github.GitHubClient(cache, now=now)
    vulns: dict[tuple[str, str], int] = {}
    with ThreadPoolExecutor(max_workers=1) as side:
        osv_future = (
            side.submit(osv.known_vulns, [(p.ecosystem, p.name, p.version) for p in active], cache)
            if use_osv
            else None
        )
        gh_data: dict[str, GitHubData | None] = {}
        if use_github:
            distinct = sorted(set(repos.values()))
            gh_data = gh_client.fetch_many(
                distinct, lambda n: say(f"GitHub repositories {n}/{len(distinct)}")
            )
            if not gh_client.token:
                warnings.append(
                    "GITHUB_TOKEN not set: bus factor, activity, backlog and release-authority "
                    "signals are unknown. Any token with public read access works."
                )
        if osv_future is not None:
            try:
                vulns = osv_future.result()
            except Exception as e:  # informational only; never fail the scan over it
                errors.append(f"OSV lookup failed: {e}")
    errors.extend(gh_client.errors)

    # 4. Downloads, only where they decide a bus-factor fail.
    bf = policy.signals["bus_factor"]
    need_downloads = []
    for pkg in active:
        gh = gh_data.get(repos.get(pkg.key, ""))
        if gh is None or not bf.get("enabled", True):
            continue
        total = sum(gh.author_commits_12m.values())
        n = sum(1 for c in gh.author_commits_12m.values() if total and c / total >= bf["min_share"])
        if total and n < bf["fail_below"]:
            need_downloads.append(pkg)
    downloads: dict[str, int | None] = {}
    if need_downloads:
        with ThreadPoolExecutor(max_workers=4) as pool:
            for pkg, n in zip(
                need_downloads,
                pool.map(lambda p: registry.monthly_downloads(p, cache), need_downloads),
                strict=True,
            ):
                downloads[pkg.key] = n

    # Evaluate.
    reports: list[PackageReport] = []
    for pkg in packages:
        if policy.is_ignored(pkg):
            reports.append(PackageReport(pkg, [], ignored=True))
            continue
        repo = repos.get(pkg.key)
        ctx = sig.Context(
            package=pkg,
            registry=reg_data.get(pkg.key),
            github=gh_data.get(repo) if repo else None,
            repo=repo,
            github_available=bool(gh_client.token) and use_github and repo in gh_data,
            downloads=downloads.get(pkg.key),
            settled=policy.is_settled(pkg),
            now=now,
        )
        findings = sig.evaluate(ctx, lambda s, p=pkg: policy.for_package(p.name, s))
        reports.append(
            PackageReport(
                pkg, findings, repo=repo, vulns=vulns.get((pkg.ecosystem, pkg.name, pkg.version))
            )
        )

    say("")
    reports.sort(key=lambda r: (-r.status.rank, not r.package.direct, r.package.key))
    return ScanResult(
        reports=reports,
        policy=policy,
        lockfile=tree.source,
        warnings=warnings + errors,
        stats={
            "packages": len(packages),
            "repositories": len(set(repos.values())),
            "duration_s": round(time.monotonic() - started, 2),
            "cache_hits": cache.hits,
            "cache_misses": cache.misses,
            "github_quota_remaining": gh_client.remaining,
            "scanned_at": now.isoformat(timespec="seconds"),
        },
    )
