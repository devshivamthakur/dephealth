"""Shared types and helpers for lockfile parsers."""

from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from ..models import Package


class LockfileError(Exception):
    pass


@dataclass
class Tree:
    packages: dict[str, Package]  # keyed by Package.key
    source: str
    warnings: list[str] = field(default_factory=list)

    def __len__(self) -> int:
        return len(self.packages)

    def ecosystems(self) -> set[str]:
        return {p.ecosystem for p in self.packages.values()}


def link(tree: Tree) -> None:
    """Fill `parents` from `dependencies`, and drop edges to packages not in the tree."""
    for pkg in tree.packages.values():
        pkg.dependencies = {d for d in pkg.dependencies if d in tree.packages and d != pkg.key}
    for pkg in tree.packages.values():
        for dep in pkg.dependencies:
            tree.packages[dep].parents.add(pkg.key)


def mark_unreferenced_direct(packages: dict[str, Package]) -> None:
    """Fallback when the manifest is missing: anything nothing else depends on is direct."""
    referenced = {d for p in packages.values() for d in p.dependencies}
    for key, pkg in packages.items():
        if key not in referenced:
            pkg.direct = True


def add(packages: dict[str, Package], pkg: Package) -> Package:
    """Insert, merging with an existing entry for the same key (extras, duplicate paths)."""
    existing = packages.get(pkg.key)
    if existing is None:
        packages[pkg.key] = pkg
        return pkg
    existing.dependencies |= pkg.dependencies
    existing.direct = existing.direct or pkg.direct
    return existing


def load_toml(text: str, what: str) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as e:
        raise LockfileError(f"{what} is not valid TOML: {e}") from e


def load_json(text: str, what: str) -> dict:
    try:
        data = json.loads(text)
    except json.JSONDecodeError as e:
        raise LockfileError(f"{what} is not valid JSON: {e}") from e
    if not isinstance(data, dict):
        raise LockfileError(f"{what} is not a JSON object")
    return data


def read_optional(path: Path, loader, what: str) -> dict | None:
    """Read a neighbouring manifest (pyproject.toml, package.json, Pipfile) if present."""
    if not path.is_file():
        return None
    return loader(path.read_text(encoding="utf-8"), what)
