"""pnpm-lock.yaml, lockfile versions 5.x (pnpm 6-7), 6.x (pnpm 8) and 9.x (pnpm 9-10).

The standard library has no YAML parser and dephealth keeps zero runtime dependencies, so this
module reads the narrow subset pnpm writes: indentation-nested block mappings with plain or
quoted keys and scalar values. Flow collections (`{integrity: ...}`, `[x64]`) and block lists
are kept as raw text or skipped. dephealth needs neither.
"""

from __future__ import annotations

import re
from pathlib import Path

from ..models import Package
from .base import LockfileError, Tree, add, mark_unreferenced_direct

_DEP_FIELDS = ("dependencies", "optionalDependencies")
_ROOT_FIELDS = ("dependencies", "devDependencies", "optionalDependencies")


# --- the YAML subset ------------------------------------------------------------------------


def _split_key(line: str) -> tuple[str, str | None]:
    """`key: value` -> (key, value); `key:` -> (key, None). Keys may be '…' or "…" quoted."""
    if line[0] in "'\"":
        end = line.index(line[0], 1)
        key, rest = line[1:end], line[end + 1 :]
    else:
        idx = line.find(": ")
        if idx == -1:
            if not line.endswith(":"):
                raise ValueError(line)
            return line[:-1], None
        key, rest = line[:idx], line[idx:]
    rest = rest.lstrip(":").strip()
    return key, _scalar(rest) if rest else None


def _scalar(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    return value


def load_yaml_subset(text: str) -> dict:
    root: dict = {}
    stack: list[tuple[int, dict]] = [(-1, root)]
    for lineno, raw in enumerate(text.splitlines(), 1):
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped.startswith("- "):
            continue  # blank, comment, or block-list item (os/cpu lists: not needed)
        indent = len(raw) - len(raw.lstrip(" "))
        while stack and indent <= stack[-1][0]:
            stack.pop()
        if not stack:
            raise LockfileError(f"pnpm-lock.yaml: bad indentation at line {lineno}")
        try:
            key, value = _split_key(stripped)
        except (ValueError, IndexError) as e:
            raise LockfileError(f"pnpm-lock.yaml: cannot read line {lineno}: {raw!r}") from e
        parent = stack[-1][1]
        if value is None:
            child: dict = {}
            parent[key] = child
            stack.append((indent, child))
        else:
            parent[key] = value
    return root


# --- package ids ----------------------------------------------------------------------------

_PEER_SUFFIX = re.compile(r"[(_].*$")


def _parse_id(key: str, v5: bool) -> tuple[str, str] | None:
    """Package key -> (name, version).
    v9  `@scope/name@1.2.3(peer@4.0.0)`    v6  `/name@1.2.3(peer@4.0.0)`
    v5  `/@scope/name/1.2.3_peer@4.0.0`"""
    key = key.lstrip("/")
    if v5:
        name, _, version = key.rpartition("/")
        version = _PEER_SUFFIX.sub("", version)
    else:
        key = key.split("(", 1)[0]
        idx = key.rfind("@")
        if idx <= 0:
            return None
        name, version = key[:idx], key[idx + 1 :]
    if not name or not version or ":" in version:
        return None
    return name, version


def _dep_target(name: str, value, v5: bool) -> tuple[str, str] | None:
    """A dependency's resolved version -> (name, version). Skips workspace links and local
    files. Aliases (`alias: real-name@1.0.0` in v6+, `/real-name/1.0.0` in v5) resolve to the
    real package."""
    if isinstance(value, dict):
        value = value.get("version")
    if not isinstance(value, str) or value.startswith(("link:", "file:")):
        return None
    # v5 peer suffixes (`1.0.0_react@18.2.0`) contain "@" too, so only v6+ has bare aliases.
    if value.startswith("/") or (not v5 and "@" in value.split("(", 1)[0][1:]):
        return _parse_id(value, v5 and value.startswith("/"))
    version = _PEER_SUFFIX.sub("", value) if v5 else value.split("(", 1)[0]
    return name, version


# --- parser ---------------------------------------------------------------------------------


def parse_pnpm(text: str, path: Path) -> Tree:
    data = load_yaml_subset(text)
    raw_version = str(data.get("lockfileVersion", "")).strip("'\"")
    try:
        major = int(float(raw_version))
    except ValueError as e:
        raise LockfileError(f"{path.name}: unknown lockfileVersion {raw_version!r}") from e
    v5 = major < 6

    def npm_key(target: tuple[str, str]) -> str:
        return Package(name=target[0], version=target[1], ecosystem="npm").key

    # v9 splits metadata (`packages`) from the dependency graph (`snapshots`).
    graph = data.get("snapshots") or data.get("packages") or {}
    packages: dict[str, Package] = {}
    for key, meta in graph.items():
        ident = _parse_id(key, v5)
        if ident is None:
            continue
        if not isinstance(meta, dict):
            meta = {}  # `name@1.0.0: {}` — a package with no dependencies
        pkg = add(packages, Package(name=ident[0], version=ident[1], ecosystem="npm"))
        for field in _DEP_FIELDS:
            for dep, value in (meta.get(field) or {}).items():
                target = _dep_target(dep, value, v5)
                if target:
                    pkg.dependencies.add(npm_key(target))

    importers = data.get("importers") or {".": data}  # single-project lockfiles: top level
    for importer in importers.values():
        if not isinstance(importer, dict):
            continue
        for field in _ROOT_FIELDS:
            for dep, value in (importer.get(field) or {}).items():
                target = _dep_target(dep, value, v5)
                if target and npm_key(target) in packages:
                    packages[npm_key(target)].direct = True

    tree = Tree(packages=packages, source=str(path))
    if packages and not any(p.direct for p in packages.values()):
        tree.warnings.append(f"{path.name} lists no importers; guessing direct deps")
        mark_unreferenced_direct(packages)
    return tree
