"""Command line: `dephealth scan`, `dephealth tree`, `dephealth init`, `dephealth cache`."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, http, lockfiles, policy, report
from .cache import Cache
from .scan import run

EXIT_OK, EXIT_POLICY, EXIT_ERROR = 0, 1, 2


def _lockfiles(args: list[str] | None) -> list[Path]:
    """Explicit files as given; directories expand to one lockfile per ecosystem found."""
    paths: list[Path] = []
    for arg in args or ["."]:
        path = Path(arg)
        paths.extend(lockfiles.discover_all(path) if path.is_dir() else [path])
    return paths


def cmd_scan(args: argparse.Namespace) -> int:
    locks = _lockfiles(args.lockfile)
    tree = lockfiles.parse_many(locks)
    baseline = lockfiles.parse_many([Path(b) for b in args.baseline]) if args.baseline else None
    pol_path = Path(args.policy) if args.policy else policy.find(locks[0].parent)
    pol = policy.load(pol_path)
    if args.fail_on:
        pol.fail_on = args.fail_on
    if args.direct_only:
        pol.direct_only = True
    http.OFFLINE = args.offline
    cache = Cache(Path(args.cache) if args.cache else None, enabled=not args.no_cache)

    result = run(
        tree,
        pol,
        cache,
        baseline=baseline,
        workers=args.workers,
        use_github=not args.no_github,
        use_osv=not args.no_osv,
    )

    renderers = {
        "text": lambda: report.render_text(result, verbose=args.verbose),
        "json": lambda: report.render_json(result),
        "markdown": lambda: report.render_markdown(result),
        "html": lambda: report.render_html(result),
    }
    print(renderers[args.format]())
    for out in args.output or []:
        dest = Path(out)
        fmt = {".html": "html", ".json": "json", ".md": "markdown"}.get(dest.suffix)
        if fmt is None:
            raise SystemExit(f"--output {out}: use a .html, .json or .md file name")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(renderers[fmt](), encoding="utf-8")
        print(f"wrote {dest}", file=sys.stderr)
    return result.exit_code()


def cmd_tree(args: argparse.Namespace) -> int:
    tree = lockfiles.parse_many(_lockfiles(args.lockfile))
    direct = sorted(
        (p for p in tree.packages.values() if p.direct), key=lambda p: (p.ecosystem, p.key)
    )
    seen: set[str] = set()

    def walk(key: str, depth: int) -> None:
        pkg = tree.packages[key]
        mark = " (*)" if key in seen and pkg.dependencies else ""
        print(f"{'  ' * depth}{pkg.label}{mark}")
        if key in seen:
            return
        seen.add(key)
        for dep in sorted(pkg.dependencies):
            walk(dep, depth + 1)

    for pkg in direct:
        walk(pkg.key, 0)
    transitive = len(tree) - len(direct)
    print(f"\n{len(tree)} packages: {len(direct)} direct, {transitive} transitive", file=sys.stderr)
    for w in tree.warnings:
        print(f"note: {w}", file=sys.stderr)
    return EXIT_OK


def cmd_init(args: argparse.Namespace) -> int:
    dest = Path(args.path)
    if dest.exists() and not args.force:
        print(f"{dest} already exists (use --force to overwrite)", file=sys.stderr)
        return EXIT_ERROR
    dest.write_text(policy.EXAMPLE, encoding="utf-8")
    print(f"wrote {dest}")
    return EXIT_OK


def cmd_cache(args: argparse.Namespace) -> int:
    cache = Cache(Path(args.cache) if args.cache else None)
    if args.action == "clear":
        cache.clear()
        print(f"cleared {cache.path}")
    elif args.action == "prune":
        print(f"pruned {cache.prune()} expired entries from {cache.path}")
    else:
        print(cache.path)
    return EXIT_OK


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="dephealth",
        description="Maintenance and takeover risk for your resolved Python dependency tree.",
    )
    p.add_argument("--version", action="version", version=f"dephealth {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    s = sub.add_parser("scan", help="scan a lockfile and apply the policy (exit 1 on failure)")
    s.add_argument(
        "lockfile",
        nargs="*",
        help="lockfiles or directories (default: every supported lockfile in the current dir)",
    )
    s.add_argument("-f", "--format", choices=["text", "json", "markdown", "html"], default="text")
    s.add_argument("-o", "--output", action="append", help="also write a .html/.json/.md file")
    s.add_argument("-p", "--policy", help="policy file (default: dephealth.toml or pyproject)")
    s.add_argument("--fail-on", choices=["fail", "warn", "never"], help="override policy fail_on")
    s.add_argument("--direct-only", action="store_true", help="only evaluate direct deps")
    s.add_argument(
        "--baseline",
        action="append",
        help="previous lockfile; license changes compare against it (repeatable)",
    )
    s.add_argument("-v", "--verbose", action="store_true", help="show every signal")
    s.add_argument("--workers", type=int, default=16, help="parallel registry lookups (default 16)")
    s.add_argument("--offline", action="store_true", help="use only cached data")
    s.add_argument("--no-cache", action="store_true", help="bypass the on-disk cache")
    s.add_argument("--no-github", action="store_true", help="skip GitHub enrichment")
    s.add_argument("--no-osv", action="store_true", help="skip the OSV advisory count")
    s.add_argument("--cache", help="cache file path (default ~/.cache/dephealth)")
    s.set_defaults(fn=cmd_scan)

    t = sub.add_parser("tree", help="print the resolved dependency tree")
    t.add_argument("lockfile", nargs="*")
    t.set_defaults(fn=cmd_tree)

    i = sub.add_parser("init", help="write a starter dephealth.toml")
    i.add_argument("path", nargs="?", default="dephealth.toml")
    i.add_argument("--force", action="store_true")
    i.set_defaults(fn=cmd_init)

    c = sub.add_parser("cache", help="inspect or clear the cache")
    c.add_argument("action", choices=["path", "prune", "clear"], nargs="?", default="path")
    c.add_argument("--cache")
    c.set_defaults(fn=cmd_cache)
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.fn(args)
    except (lockfiles.LockfileError, policy.PolicyError) as e:
        print(f"dephealth: {e}", file=sys.stderr)
        return EXIT_ERROR
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
