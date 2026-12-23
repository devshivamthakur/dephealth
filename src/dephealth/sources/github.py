"""GitHub GraphQL enrichment, batched.

One GraphQL request covers BATCH repositories through aliases, so a 300-package tree costs
roughly 40 requests instead of the ~2,000 the REST API would need. Requests are serial on
purpose: GitHub's secondary rate limits punish concurrency far harder than they reward it.

Identities never leave this module in the clear. Commit authors and release publishers are
reduced to salted hashes before anything is cached or returned, so neither the cache nor any
report can name an individual maintainer.
"""

from __future__ import annotations

import hashlib
import os
from collections import Counter
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from ..cache import DAY, Cache
from ..http import HTTPError, RateLimited, request_json
from ..models import GitHubData

GRAPHQL = "https://api.github.com/graphql"
BATCH = 8
_SALT = b"dephealth-v1"
_BOTS = ("[bot]", "dependabot", "renovate", "pre-commit-ci", "github-actions", "web-flow")


def token() -> str | None:
    return os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or None


def anonymize(identity: str) -> str:
    return hashlib.sha256(_SALT + identity.lower().encode()).hexdigest()[:12]


def _is_bot(identity: str) -> bool:
    ident = identity.lower()
    return any(b in ident for b in _BOTS)


def _iso(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _repo_fragment(alias: str, owner: str, name: str, now: datetime) -> str:
    s6, s12 = _iso(now - timedelta(days=182)), _iso(now - timedelta(days=365))
    d12 = (now - timedelta(days=365)).date().isoformat()
    d24 = (now - timedelta(days=730)).date().isoformat()
    full = f"{owner}/{name}"
    q = lambda extra: f'"repo:{full} is:issue {extra}"'  # noqa: E731
    return f"""
  {alias}: repository(owner: "{owner}", name: "{name}") {{
    nameWithOwner isArchived
    issues(states: OPEN) {{ totalCount }}
    defaultBranchRef {{ target {{ ... on Commit {{
      recent: history(since: "{s6}") {{ totalCount }}
      prev: history(since: "{s12}", until: "{s6}") {{ totalCount }}
      year: history(since: "{s12}", first: 100) {{
        nodes {{ committedDate author {{ email user {{ login }} }} }}
      }}
    }} }} }}
    releases(first: 10, orderBy: {{field: CREATED_AT, direction: DESC}}) {{
      nodes {{ publishedAt author {{ login }} }}
    }}
  }}
  {alias}_o12: search(query: {q(f"created:>={d12}")}, type: ISSUE) {{ issueCount }}
  {alias}_s12: search(query: {q(f"is:open created:>={d12}")}, type: ISSUE) {{ issueCount }}
  {alias}_o24: search(query: {q(f"created:{d24}..{d12}")}, type: ISSUE) {{ issueCount }}
  {alias}_s24: search(query: {q(f"is:open created:{d24}..{d12}")}, type: ISSUE) {{ issueCount }}"""


def _slim(repo: dict, searches: dict[str, int | None]) -> dict:
    """Reduce a GraphQL repository node to what signals need, with identities hashed."""
    target = (repo.get("defaultBranchRef") or {}).get("target") or {}
    authors: Counter[str] = Counter()
    first_seen: dict[str, str] = {}
    for node in (target.get("year") or {}).get("nodes") or []:
        author = node.get("author") or {}
        ident = ((author.get("user") or {}).get("login")) or author.get("email") or ""
        if not ident or _is_bot(ident):
            continue
        key = anonymize(ident)
        authors[key] += 1
        when = node.get("committedDate") or ""
        if when and (key not in first_seen or when < first_seen[key]):
            first_seen[key] = when
    publishers = []
    for rel in (repo.get("releases") or {}).get("nodes") or []:
        login = (rel.get("author") or {}).get("login")
        if rel.get("publishedAt") and login and not _is_bot(login):
            publishers.append([rel["publishedAt"], anonymize(login)])
    return {
        "archived": bool(repo.get("isArchived")),
        "open_issues": (repo.get("issues") or {}).get("totalCount"),
        "recent": (target.get("recent") or {}).get("totalCount", 0),
        "prev": (target.get("prev") or {}).get("totalCount", 0),
        "authors": dict(authors),
        "first_seen": first_seen,
        "publishers": publishers,
        **searches,
    }


def _to_model(d: dict) -> GitHubData:
    parse = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))  # noqa: E731
    return GitHubData(
        archived=d["archived"],
        commits_last_6m=d["recent"],
        commits_prev_6m=d["prev"],
        author_commits_12m=d["authors"],
        issues_opened_12m=d.get("o12"),
        issues_open_from_12m=d.get("s12"),
        issues_opened_prev_12m=d.get("o24"),
        issues_open_from_prev_12m=d.get("s24"),
        open_issues_total=d.get("open_issues"),
        release_publishers=[(parse(t), k) for t, k in d["publishers"]],
        author_first_seen={k: parse(v) for k, v in d["first_seen"].items()},
    )


class GitHubClient:
    def __init__(self, cache: Cache, tok: str | None = None, now: datetime | None = None):
        self.cache = cache
        self.token = tok or token()
        self.now = now or datetime.now(UTC)
        self.remaining: int | None = None
        self.exhausted = False
        self.errors: list[str] = []

    def fetch_many(
        self, repos: list[str], progress: Callable[[int], None] | None = None
    ) -> dict[str, GitHubData | None]:
        """Returns repo -> data. Missing repos map to None; repos we could not fetch are absent."""
        out: dict[str, GitHubData | None] = {}
        todo: list[str] = []
        for repo in dict.fromkeys(repos):
            hit = self.cache.get(f"gh:{repo.lower()}")
            if hit is None:
                todo.append(repo)
            else:
                out[repo] = _to_model(hit) if hit else None
        if progress:
            progress(len(out))
        if not self.token:
            return out

        for i in range(0, len(todo), BATCH):
            if self.exhausted:
                break
            chunk = todo[i : i + BATCH]
            try:
                out.update(self._fetch_batch(chunk))
            except RateLimited:
                self.exhausted = True
                self.errors.append("GitHub rate limit exhausted; remaining repos reported unknown")
            except HTTPError as e:
                self.errors.append(f"GitHub request failed ({e}); {len(chunk)} repos unknown")
            if progress:
                progress(len(out))
        return out

    def _fetch_batch(self, chunk: list[str]) -> dict[str, GitHubData | None]:
        aliases = {f"r{i}": repo for i, repo in enumerate(chunk)}
        parts = [_repo_fragment(a, *repo.split("/", 1), self.now) for a, repo in aliases.items()]
        query = "query {\n  rateLimit { remaining cost }" + "".join(parts) + "\n}"
        raw = request_json(
            GRAPHQL,
            method="POST",
            body={"query": query},
            headers={"Authorization": f"Bearer {self.token}"},
            timeout=60,
        )
        data = (raw or {}).get("data") or {}
        for err in (raw or {}).get("errors") or []:
            if err.get("type") == "RATE_LIMITED":
                raise RateLimited(403, "GraphQL rate limited")
        rate = data.get("rateLimit") or {}
        self.remaining = rate.get("remaining", self.remaining)
        if self.remaining is not None and self.remaining < 50:
            self.exhausted = True
            self.errors.append("GitHub GraphQL budget nearly exhausted; stopping early")

        out: dict[str, GitHubData | None] = {}
        for alias, repo in aliases.items():
            node = data.get(alias)
            if node is None:  # repo deleted, private, or renamed beyond redirect
                self.cache.set(f"gh:{repo.lower()}", {}, DAY)
                out[repo] = None
                continue
            searches = {
                k: (data.get(f"{alias}_{k}") or {}).get("issueCount")
                for k in ("o12", "s12", "o24", "s24")
            }
            slim = _slim(node, searches)
            self.cache.set(f"gh:{repo.lower()}", slim, DAY)
            out[repo] = _to_model(slim)
        return out
