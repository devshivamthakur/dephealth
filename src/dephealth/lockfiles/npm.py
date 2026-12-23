"""JavaScript lockfiles: package-lock.json / npm-shrinkwrap.json (lockfile v1, v2, v3) and
yarn.lock (Yarn 1 and Yarn 2+ "berry").

npm can install several versions of one package at different depths, so npm packages are keyed
by name *and* version, and dependency edges are resolved the way Node resolves `require()`:
look in the requiring package's own node_modules, then each ancestor's, up to the root.
"""

from __future__ import annotations

from pathlib import Path

from ..models import Package
from .base import LockfileError, Tree, add, load_json, mark_unreferenced_direct, read_optional

_NM = "node_modules/"
_DEP_FIELDS = ("dependencies", "optionalDependencies", "peerDependencies")
_ROOT_FIELDS = (*_DEP_FIELDS, "devDependencies")


def _npm(name: str, version: str) -> Package:
    return Package(name=name, version=version, ecosystem="npm")


# --- package-lock.json ---------------------------------------------------------------------


def parse_package_lock(text: str, path: Path) -> Tree:
    data = load_json(text, path.name)
    if "packages" in data:  # lockfileVersion 2 and 3
        entries = data["packages"]
    elif "dependencies" in data:  # lockfileVersion 1 (npm 6 and earlier)
        entries = _flatten_v1(data["dependencies"])
        root_manifest = read_optional(path.parent / "package.json", load_json, "package.json")
        entries[""] = root_manifest or {}
    else:
        raise LockfileError(f"{path.name} has neither 'packages' nor 'dependencies'")

    installed: dict[str, Package] = {}  # install path -> package
    roots: dict[str, dict] = {}  # project root and workspace members
    for loc, entry in entries.items():
        if _NM not in loc:
            roots[loc] = entry
            continue
        if entry.get("link") or "version" not in entry:
            continue  # symlink to a workspace member, or an unresolved optional dep
        if str(entry.get("resolved", "")).startswith("file:"):
            continue
        name = entry.get("name") or loc[loc.rfind(_NM) + len(_NM) :]
        installed[loc] = _npm(name, str(entry["version"]))

    packages: dict[str, Package] = {}
    for loc, pkg in installed.items():
        stored = add(packages, pkg)
        for dep in _dep_names(entries[loc], _DEP_FIELDS):
            target = _resolve(installed, loc, dep)
            if target:
                stored.dependencies.add(installed[target].key)

    for loc, entry in roots.items():
        for dep in _dep_names(entry, _ROOT_FIELDS):
            target = _resolve(installed, loc, dep)
            if target:
                packages[installed[target].key].direct = True

    tree = Tree(packages=packages, source=str(path))
    if packages and not any(p.direct for p in packages.values()):
        tree.warnings.append(f"no root manifest found for {path.name}; guessing direct deps")
        mark_unreferenced_direct(packages)
    return tree


def _dep_names(entry: dict, fields: tuple[str, ...]) -> set[str]:
    names: set[str] = set()
    for f in fields:
        names.update(entry.get(f) or {})
    names.update(entry.get("requires") or {})  # lockfile v1
    return names


def _resolve(installed: dict[str, Package], from_loc: str, name: str) -> str | None:
    """Node's lookup: <from>/node_modules/<name>, then each ancestor, then the root."""
    base = from_loc
    while True:
        candidate = f"{base}/{_NM}{name}" if base else f"{_NM}{name}"
        if candidate in installed:
            return candidate
        if not base:
            return None
        idx = base.rfind(_NM)
        base = base[:idx].rstrip("/") if idx > 0 else ""


def _flatten_v1(deps: dict, prefix: str = "") -> dict[str, dict]:
    """Lockfile v1 nests installs; rewrite it into v2's flat path -> entry shape."""
    out: dict[str, dict] = {}
    for name, entry in deps.items():
        loc = f"{prefix}{_NM}{name}"
        if "version" in entry and not str(entry["version"]).startswith("file:"):
            out[loc] = {"version": entry["version"], "requires": entry.get("requires") or {}}
        out.update(_flatten_v1(entry.get("dependencies") or {}, f"{loc}/"))
    return out


# --- yarn.lock -----------------------------------------------------------------------------


def _split_spec(spec: str) -> tuple[str, str]:
    """`@scope/name@^1.0.0` -> (`@scope/name`, `^1.0.0`); `name@npm:^1` -> (`name`, `npm:^1`)."""
    idx = spec.index("@", 1) if spec.startswith("@") else spec.index("@")
    return spec[:idx], spec[idx + 1 :]


def _unquote(s: str) -> str:
    s = s.strip()
    return s[1:-1] if len(s) >= 2 and s[0] == s[-1] == '"' else s


def _yarn_blocks(text: str, berry: bool) -> list[tuple[list[str], dict]]:
    """A tiny indentation parser covering both Yarn formats:
    v1:    key "value"      berry:  key: value
    Returns [(specifiers, {field: value | {sub: value}})]."""
    blocks: list[tuple[list[str], dict]] = []
    current: dict | None = None
    sub: dict | None = None
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        line = raw.strip()
        if indent == 0:
            # Yarn 2+ quotes the whole list ("a@npm:^1, a@npm:^1.2"), Yarn 1 each item.
            specs = [s.strip().strip('"') for s in line.rstrip(":").split(", ")]
            current, sub = {}, None
            blocks.append((specs, current))
            continue
        if current is None:
            continue
        if line.endswith(":") and (berry or " " not in line):
            key = _unquote(line[:-1])
            if indent == 2:
                sub = current.setdefault(key, {})
            continue
        if berry:
            key, _, value = line.partition(": ")
        else:
            key, _, value = line.partition(" ")
        key, value = _unquote(key), _unquote(value)
        if indent == 2:
            current[key], sub = value, None
        elif sub is not None:
            sub[key] = value
    return blocks


def parse_yarn(text: str, path: Path) -> Tree:
    berry = "__metadata:" in text
    by_spec: dict[str, Package] = {}
    root_deps: set[str] = set()  # specifiers the project itself asks for
    entries = []
    for specs, fields in _yarn_blocks(text, berry):
        if specs == ["__metadata"]:
            continue
        resolution = fields.get("resolution", "")
        if berry and "@workspace:" in (resolution or specs[0]):
            # A workspace (the project, or a monorepo member): its deps are direct.
            for field in ("dependencies", "devDependencies", "optionalDependencies"):
                for name, rng in (fields.get(field) or {}).items():
                    root_deps.add(f"{name}@{rng}")
            continue
        if "version" not in fields:
            continue
        name, _ = _split_spec(specs[0])
        pkg = _npm(name, fields["version"])
        entries.append((pkg, fields))
        for spec in specs:
            by_spec[spec] = pkg

    def lookup(name: str, rng: str) -> Package | None:
        return by_spec.get(f"{name}@{rng}") or by_spec.get(f"{name}@npm:{rng}")

    packages: dict[str, Package] = {}
    for pkg, fields in entries:
        stored = add(packages, pkg)
        for field in ("dependencies", "optionalDependencies"):
            for name, rng in (fields.get(field) or {}).items():
                target = lookup(name, rng)
                if target:
                    stored.dependencies.add(target.key)

    tree = Tree(packages=packages, source=str(path))
    if not berry:
        manifest = read_optional(path.parent / "package.json", load_json, "package.json")
        for field in ("dependencies", "devDependencies", "optionalDependencies"):
            for name, rng in ((manifest or {}).get(field) or {}).items():
                root_deps.add(f"{name}@{rng}")
    for spec in root_deps:
        name, rng = _split_spec(spec)
        target = lookup(name, rng)
        if target and target.key in packages:
            packages[target.key].direct = True
    if packages and not root_deps:
        tree.warnings.append("package.json not found next to yarn.lock; guessing direct deps")
        mark_unreferenced_direct(packages)
    return tree
