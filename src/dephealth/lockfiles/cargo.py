"""Cargo.lock (Rust), lockfile versions 1-4.

Packages without a `source` are the workspace's own crates; their dependencies are direct.
Cargo can lock several versions of one crate, so a dependency is written as `name` when only one
version is locked, or as `name version` (optionally `name version (source)`) when it is ambiguous.
"""

from __future__ import annotations

from pathlib import Path

from ..models import Package
from .base import Tree, add, load_toml, mark_unreferenced_direct

_CRATES_IO = ("crates.io-index", "index.crates.io")


def _crate(name: str, version: str) -> Package:
    return Package(name=name, version=version, ecosystem="cargo")


def parse_cargo(text: str, path: Path) -> Tree:
    data = load_toml(text, "Cargo.lock")
    entries = data.get("package", [])
    versions: dict[str, list[str]] = {}  # name -> locked versions (registry crates only)
    for e in entries:
        if _is_crates_io(e.get("source")):
            versions.setdefault(e["name"], []).append(str(e["version"]))

    def resolve(dep: str) -> str | None:
        parts = dep.split(" ")
        name = parts[0]
        locked = versions.get(name, [])
        if len(parts) >= 2 and parts[1] in locked:
            return _crate(name, parts[1]).key
        if len(locked) == 1:
            return _crate(name, locked[0]).key
        return None  # a workspace crate, a git dependency, or another registry

    packages: dict[str, Package] = {}
    roots: list[dict] = []
    skipped: set[str] = set()
    for e in entries:
        source = e.get("source")
        if source is None:
            roots.append(e)
            continue
        if not _is_crates_io(source):
            skipped.add(e["name"])
            continue
        pkg = add(packages, _crate(e["name"], str(e["version"])))
        pkg.dependencies |= {k for k in map(resolve, e.get("dependencies", [])) if k}

    for root in roots:
        for dep in root.get("dependencies", []):
            key = resolve(dep)
            if key:
                packages[key].direct = True

    tree = Tree(packages=packages, source=str(path))
    if skipped:
        tree.warnings.append(
            f"skipped {len(skipped)} crates from git or non-crates.io sources: "
            + ", ".join(sorted(skipped)[:5])
            + ("…" if len(skipped) > 5 else "")
        )
    if packages and not roots:
        mark_unreferenced_direct(packages)
    return tree


def _is_crates_io(source: str | None) -> bool:
    return bool(source) and any(marker in source for marker in _CRATES_IO)
