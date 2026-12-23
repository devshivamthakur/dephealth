"""Route a package to its ecosystem's registry. Adding an ecosystem means adding a module with
`fetch(name, version, cache, baseline_version)` and `monthly_downloads(name, cache)`."""

from __future__ import annotations

from ..cache import Cache
from ..models import Package, RegistryData
from . import cargo, npm, pypi

_MODULES = {"pypi": pypi, "npm": npm, "cargo": cargo}

# OSV ecosystem identifiers: https://ossf.github.io/osv-schema/#affectedpackage-field
OSV_ECOSYSTEMS = {"pypi": "PyPI", "npm": "npm", "cargo": "crates.io"}


def fetch(pkg: Package, cache: Cache, baseline_version: str | None = None) -> RegistryData | None:
    return _MODULES[pkg.ecosystem].fetch(pkg.name, pkg.version, cache, baseline_version)


def monthly_downloads(pkg: Package, cache: Cache) -> int | None:
    return _MODULES[pkg.ecosystem].monthly_downloads(pkg.name, cache)
