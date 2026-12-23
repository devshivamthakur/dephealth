"""Read lockfiles into a resolved package graph.

`discover_all` finds at most one lockfile per ecosystem in a directory (a repo with a Python
backend, a JavaScript frontend and a Rust service gets all three), and `parse_many` merges
them into one tree.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from . import cargo, npm, pnpm, python
from .base import LockfileError, Tree, link

Parser = Callable[[str, Path], Tree]

# Filename -> (ecosystem, parser), in preference order within each ecosystem.
FORMATS: dict[str, tuple[str, Parser]] = {
    "uv.lock": ("pypi", python.parse_uv),
    "poetry.lock": ("pypi", python.parse_poetry),
    "pdm.lock": ("pypi", python.parse_pdm),
    "pylock.toml": ("pypi", python.parse_pylock),
    "Pipfile.lock": ("pypi", python.parse_pipfile),
    "requirements.txt": ("pypi", python.parse_requirements),
    "package-lock.json": ("npm", npm.parse_package_lock),
    "npm-shrinkwrap.json": ("npm", npm.parse_package_lock),
    "yarn.lock": ("npm", npm.parse_yarn),
    "pnpm-lock.yaml": ("npm", pnpm.parse_pnpm),
    "Cargo.lock": ("cargo", cargo.parse_cargo),
}
SUPPORTED = tuple(FORMATS)

__all__ = ["SUPPORTED", "LockfileError", "Tree", "discover", "discover_all", "parse", "parse_many"]


def _parser_for(path: Path) -> Parser:
    name = path.name
    if name in FORMATS:
        return FORMATS[name][1]
    if name.startswith("pylock.") and name.endswith(".toml"):  # PEP 751 named lockfiles
        return python.parse_pylock
    if path.suffix in (".txt", ".in") or name.startswith("requirements"):
        return python.parse_requirements
    raise LockfileError(f"unrecognised lockfile {name}; supported: {', '.join(SUPPORTED)}")


def discover_all(directory: Path) -> list[Path]:
    """The preferred lockfile for each ecosystem present in `directory`."""
    found: dict[str, Path] = {}
    for name, (ecosystem, _) in FORMATS.items():
        candidate = directory / name
        if ecosystem not in found and candidate.is_file():
            found[ecosystem] = candidate
    if not found:
        raise LockfileError(f"no lockfile found in {directory} (looked for {', '.join(SUPPORTED)})")
    return list(found.values())


def discover(directory: Path) -> Path:
    return discover_all(directory)[0]


def parse(path: Path) -> Tree:
    if not path.is_file():
        raise LockfileError(f"{path} does not exist")
    parser = _parser_for(path)
    tree = parser(path.read_text(encoding="utf-8"), path)
    tree.source = str(path)
    link(tree)
    return tree


def parse_many(paths: list[Path]) -> Tree:
    trees = [parse(p) for p in paths]
    if len(trees) == 1:
        return trees[0]
    merged = Tree(packages={}, source=", ".join(t.source for t in trees))
    for tree in trees:
        merged.warnings.extend(tree.warnings)
        for key, pkg in tree.packages.items():
            if key in merged.packages:  # same package locked by two Python lockfiles
                existing = merged.packages[key]
                existing.direct |= pkg.direct
                existing.parents |= pkg.parents
                existing.dependencies |= pkg.dependencies
            else:
                merged.packages[key] = pkg
    return merged
