"""Python lockfiles: uv.lock, poetry.lock, pdm.lock, pylock.toml (PEP 751), Pipfile.lock and
pinned requirements.txt.

Every format here already contains the full transitive set, so "resolution" means reading the
edges the resolver wrote down, not re-solving constraints. Where a format records no edges
(Pipfile.lock, and pylock.toml files written without them), direct dependencies come from the
neighbouring manifest and the rest are reported as transitive with no known parent.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..models import Package, normalize
from .base import (
    LockfileError,
    Tree,
    add,
    load_json,
    load_toml,
    mark_unreferenced_direct,
    read_optional,
)

_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_PINNED = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)\s*(\[[^\]]*\])?\s*===?\s*([^\s;\\#]+)")


def req_name(requirement: str) -> str:
    m = _REQ_NAME.match(requirement)
    return m.group(1) if m else ""


def _mark_direct(tree: Tree, direct: set[str] | None, manifest: str) -> None:
    if direct is None:
        tree.warnings.append(
            f"{manifest} not found next to {tree.source}; treating unreferenced packages as direct"
        )
        mark_unreferenced_direct(tree.packages)
        return
    for name in direct:
        if name in tree.packages:
            tree.packages[name].direct = True


def pyproject_direct(pyproject: Path) -> set[str] | None:
    """Direct dependency names from pyproject.toml: PEP 621, PEP 735 dependency groups,
    Poetry and PDM tables."""
    data = read_optional(pyproject, load_toml, "pyproject.toml")
    if data is None:
        return None
    names: set[str] = set()
    reqs: list[str] = []

    project = data.get("project", {})
    reqs += project.get("dependencies", [])
    for extra in project.get("optional-dependencies", {}).values():
        reqs += extra
    for group in data.get("dependency-groups", {}).values():
        reqs += [r for r in group if isinstance(r, str)]  # skip {include-group = ...}

    tool = data.get("tool", {})
    poetry = tool.get("poetry", {})
    names.update(poetry.get("dependencies", {}))
    names.update(poetry.get("dev-dependencies", {}))
    for group in poetry.get("group", {}).values():
        names.update(group.get("dependencies", {}))
    for group in tool.get("pdm", {}).get("dev-dependencies", {}).values():
        reqs += [r for r in group if not r.startswith("-e")]

    names.update(req_name(r) for r in reqs)
    names.discard("python")
    return {normalize(n) for n in names if n}


# --- uv.lock -------------------------------------------------------------------------------

_LOCAL_SOURCES = ("editable", "virtual", "directory", "path")


def parse_uv(text: str, path: Path) -> Tree:
    data = load_toml(text, "uv.lock")
    packages: dict[str, Package] = {}
    roots: list[dict] = []
    for entry in data.get("package", []):
        source = entry.get("source", {})
        if any(k in source for k in _LOCAL_SOURCES):
            roots.append(entry)  # the project itself, or a workspace member
            continue
        pkg = Package(name=entry["name"], version=str(entry.get("version", "")))
        pkg.dependencies = _uv_deps(entry)
        add(packages, pkg)

    root_names = {normalize(r["name"]) for r in roots}
    for root in roots:
        for dep in _uv_deps(root):
            if dep in packages and dep not in root_names:
                packages[dep].direct = True
    if not roots:  # unusual, but fall back to "nothing depends on it"
        mark_unreferenced_direct(packages)
    return Tree(packages=packages, source=str(path))


def _uv_deps(entry: dict) -> set[str]:
    deps = {normalize(d["name"]) for d in entry.get("dependencies", [])}
    for group in ("optional-dependencies", "dev-dependencies"):
        for items in entry.get(group, {}).values():
            deps.update(normalize(d["name"]) for d in items)
    return deps


# --- poetry.lock ---------------------------------------------------------------------------


def parse_poetry(text: str, path: Path) -> Tree:
    data = load_toml(text, "poetry.lock")
    packages: dict[str, Package] = {}
    for entry in data.get("package", []):
        if entry.get("source", {}).get("type") in ("directory", "file"):
            continue
        pkg = Package(name=entry["name"], version=str(entry["version"]))
        pkg.dependencies = {normalize(n) for n in entry.get("dependencies", {})}
        add(packages, pkg)
    tree = Tree(packages=packages, source=str(path))
    _mark_direct(tree, pyproject_direct(path.parent / "pyproject.toml"), "pyproject.toml")
    return tree


# --- pdm.lock ------------------------------------------------------------------------------


def parse_pdm(text: str, path: Path) -> Tree:
    data = load_toml(text, "pdm.lock")
    packages: dict[str, Package] = {}
    for entry in data.get("package", []):
        if "path" in entry or entry.get("editable") or "version" not in entry:
            continue  # local or editable checkouts are the project, not dependencies
        pkg = Package(name=entry["name"], version=str(entry["version"]))
        # PDM lists `pkg[extra]` as a separate entry with the same name; add() merges them.
        pkg.dependencies = {normalize(req_name(d)) for d in entry.get("dependencies", [])}
        add(packages, pkg)
    tree = Tree(packages=packages, source=str(path))
    _mark_direct(tree, pyproject_direct(path.parent / "pyproject.toml"), "pyproject.toml")
    return tree


# --- pylock.toml (PEP 751) -----------------------------------------------------------------


def parse_pylock(text: str, path: Path) -> Tree:
    data = load_toml(text, path.name)
    if "lock-version" not in data:
        raise LockfileError(f"{path.name} has no lock-version; is it a PEP 751 lockfile?")
    packages: dict[str, Package] = {}
    has_edges = False
    for entry in data.get("packages", []):
        if "directory" in entry or "version" not in entry:
            continue  # local source trees, or VCS/archive entries without a version
        pkg = Package(name=entry["name"], version=str(entry["version"]))
        deps = entry.get("dependencies", [])
        has_edges = has_edges or bool(deps)
        pkg.dependencies = {normalize(d["name"]) for d in deps if "name" in d}
        add(packages, pkg)
    tree = Tree(packages=packages, source=str(path))
    direct = pyproject_direct(path.parent / "pyproject.toml")
    if direct is None and not has_edges:
        for pkg in packages.values():
            pkg.direct = True
        tree.warnings.append(
            f"{path.name} records no dependency edges and no pyproject.toml was found; "
            "every package is treated as direct"
        )
    else:
        _mark_direct(tree, direct, "pyproject.toml")
    return tree


# --- Pipfile.lock --------------------------------------------------------------------------


def parse_pipfile(text: str, path: Path) -> Tree:
    data = load_json(text, "Pipfile.lock")
    packages: dict[str, Package] = {}
    for section in ("default", "develop"):
        for name, meta in (data.get(section) or {}).items():
            version = str((meta or {}).get("version", ""))
            if not version.startswith("=="):
                continue  # git, path or editable entries carry no registry version
            add(packages, Package(name=name, version=version.lstrip("=")))
    tree = Tree(packages=packages, source=str(path))

    manifest = read_optional(path.parent / "Pipfile", load_toml, "Pipfile")
    if manifest is None:
        for pkg in packages.values():
            pkg.direct = True
        tree.warnings.append(
            "Pipfile not found; every package in Pipfile.lock is treated as direct"
        )
    else:
        names = set(manifest.get("packages", {})) | set(manifest.get("dev-packages", {}))
        _mark_direct(tree, {normalize(n) for n in names}, "Pipfile")
        if any(not p.direct for p in packages.values()):
            tree.warnings.append(
                "Pipfile.lock records no dependency edges: transitive packages are listed "
                "without the package that pulled them in"
            )
    return tree


# --- requirements.txt ----------------------------------------------------------------------


def parse_requirements(text: str, path: Path) -> Tree:
    packages: dict[str, Package] = {}
    warnings: list[str] = []
    via: dict[str, set[str]] = {}
    via_direct: set[str] = set()
    current: str | None = None
    in_via_block = False
    saw_via = False

    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#"):
            comment = line.lstrip("#").strip()
            if current is None:
                continue
            if comment.startswith("via"):
                saw_via = True
                rest = comment[3:].strip()
                in_via_block = not rest
                if rest:
                    _add_via(rest, current, via, via_direct)
            elif in_via_block and comment:
                _add_via(comment, current, via, via_direct)
            continue
        in_via_block = False
        if line.startswith(("-", "--")) or line.startswith("\\"):
            continue  # options (-r, -c, --hash continuation, --index-url)
        m = _PINNED.match(line)
        if not m:
            if req_name(line) and "://" not in line:
                warnings.append(f"skipping unpinned requirement: {line.split(';')[0].strip()}")
            current = None
            continue
        pkg = Package(name=m.group(1), version=m.group(3))
        packages[pkg.key] = pkg
        current = pkg.key

    for child, parents in via.items():
        for parent in parents:
            if parent in packages:
                packages[parent].dependencies.add(child)
    if saw_via:
        for key in via_direct:
            if key in packages:
                packages[key].direct = True
        for key, pkg in packages.items():
            if key not in via:  # annotated file, but no via line: treat as direct
                pkg.direct = True
    else:
        for pkg in packages.values():
            pkg.direct = True
        if packages:
            warnings.append(
                "requirements file has no '# via' annotations; every package is treated as direct. "
                "Generate it with `pip-compile` or `uv pip compile` for full tree attribution."
            )
    return Tree(packages=packages, source=str(path), warnings=warnings)


def _add_via(text: str, child: str, via: dict[str, set[str]], via_direct: set[str]) -> None:
    for part in text.split(","):
        part = part.strip()
        if not part:
            continue
        if (
            part.startswith("-r")
            or part.startswith("-c")
            or part.endswith((".in", ".txt", ".toml"))
        ):
            via_direct.add(child)
        else:
            name = req_name(part)
            if name:
                via.setdefault(child, set()).add(normalize(name))
