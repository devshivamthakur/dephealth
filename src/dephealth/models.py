"""Core data types shared across parsing, enrichment, signals and reporting."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import StrEnum


def normalize(name: str) -> str:
    """PEP 503 name normalisation, so `Foo_Bar` and `foo-bar` are the same package."""
    return re.sub(r"[-_.]+", "-", name).lower()


def _display_name(key: str) -> str:
    eco, sep, rest = key.partition(":")
    if sep and eco in ECOSYSTEMS:
        return rest.rsplit("@", 1)[0]
    return key


class Status(StrEnum):
    PASS = "pass"
    WARN = "warn"
    FAIL = "fail"
    UNKNOWN = "unknown"

    @property
    def rank(self) -> int:
        return {"pass": 0, "unknown": 1, "warn": 2, "fail": 3}[self.value]


ECOSYSTEMS = ("pypi", "npm", "cargo")
REGISTRY_LABELS = {"pypi": "PyPI", "npm": "npm", "cargo": "crates.io"}


@dataclass
class Package:
    name: str
    version: str
    direct: bool = False
    ecosystem: str = "pypi"
    # Keys of the packages that pull this one in. Empty for direct deps.
    parents: set[str] = field(default_factory=set)
    dependencies: set[str] = field(default_factory=set)

    @property
    def key(self) -> str:
        """Unique within a tree. npm and Cargo install several versions of one package side by
        side, so their keys carry the ecosystem, name and version. Python resolves one version
        per name, keyed by the PEP 503 normalised name."""
        if self.ecosystem == "pypi":
            return normalize(self.name)
        return f"{self.ecosystem}:{self.name}@{self.version}"

    @property
    def parent_names(self) -> set[str]:
        """Parents as display names, without ecosystem prefix or version."""
        return {_display_name(p) for p in self.parents}

    @property
    def label(self) -> str:
        sep = "==" if self.ecosystem == "pypi" else "@"
        return f"{self.name}{sep}{self.version}"


@dataclass
class Release:
    version: str
    uploaded: datetime | None
    yanked: bool = False


@dataclass
class RegistryData:
    releases: list[Release]
    license: str | None = None  # license of the pinned version
    previous_license: str | None = None  # license of the release before the pinned one
    repo: str | None = None  # "owner/name" on GitHub, if discoverable
    pinned_yanked: bool = False  # yanked (PyPI) or unpublished (npm)
    pinned_deprecated: bool = False  # npm: the pinned version carries a deprecation notice
    deprecated: bool = False  # whole project declared inactive / deprecated
    monthly_downloads: int | None = None


@dataclass
class GitHubData:
    archived: bool
    commits_last_6m: int
    commits_prev_6m: int
    # Commit counts per anonymised author key over the last 12 months (sampled, see README).
    author_commits_12m: dict[str, int]
    issues_opened_12m: int | None = None
    issues_open_from_12m: int | None = None  # of those opened in last 12m, still open
    issues_opened_prev_12m: int | None = None
    issues_open_from_prev_12m: int | None = None
    open_issues_total: int | None = None
    # Most recent first: (published_at, publisher_key). Keys are hashed in github.py.
    release_publishers: list[tuple[datetime, str]] = field(default_factory=list)
    # First commit date seen per author key, within the fetched window.
    author_first_seen: dict[str, datetime] = field(default_factory=dict)


@dataclass
class Finding:
    signal: str
    status: Status
    summary: str  # consumer-framed evidence, e.g. "1 active committer in 12 months"
    value: float | int | str | None = None

    def to_dict(self) -> dict:
        d = asdict(self)
        d["status"] = self.status.value
        return d


@dataclass
class PackageReport:
    package: Package
    findings: list[Finding]
    repo: str | None = None
    vulns: int | None = None  # known OSV advisories for the pinned version (informational)
    ignored: bool = False

    @property
    def status(self) -> Status:
        if self.ignored or not self.findings:
            return Status.PASS
        return max((f.status for f in self.findings), key=lambda s: s.rank)

    def to_dict(self) -> dict:
        return {
            "name": self.package.name,
            "version": self.package.version,
            "ecosystem": self.package.ecosystem,
            "direct": self.package.direct,
            "via": sorted(self.package.parent_names),
            "repo": self.repo,
            "status": self.status.value,
            "ignored": self.ignored,
            "known_vulnerabilities": self.vulns,
            "findings": [f.to_dict() for f in self.findings],
        }
