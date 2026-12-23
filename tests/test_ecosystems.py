"""Additional lockfile formats (Python and JavaScript), the npm registry source, and scanning a
repository that has both a Python and a JavaScript lockfile."""

import shutil
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dephealth import cli, lockfiles, policy, report
from dephealth.cache import Cache
from dephealth.models import RegistryData, Release
from dephealth.scan import run
from dephealth.sources import npm as npm_source
from dephealth.sources import pypi

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def direct(tree) -> set[str]:
    return {p.name for p in tree.packages.values() if p.direct}


def by_name(tree, name: str, version: str | None = None):
    hits = [p for p in tree.packages.values() if p.name == name and version in (None, p.version)]
    assert len(hits) == 1, f"{name}: {hits}"
    return hits[0]


# --- Python -------------------------------------------------------------------------------


def test_pdm_lock_merges_extras_and_reads_dev_groups():
    tree = lockfiles.parse(FIX / "pdm" / "pdm.lock")
    assert len(tree) == 7  # httpx[http2] merged into httpx
    assert direct(tree) == {"httpx", "pytest"}
    assert tree.packages["httpx"].dependencies >= {"anyio", "h2", "certifi"}
    assert tree.packages["sniffio"].parents == {"anyio", "httpx"}


def test_pylock_skips_local_project_and_uses_dependency_groups_safely():
    tree = lockfiles.parse(FIX / "pylock" / "pylock.toml")
    assert set(tree.packages) == {"requests", "certifi", "urllib3"}
    assert direct(tree) == {"requests"}
    assert tree.packages["urllib3"].parents == {"requests"}


def test_pylock_named_variant_is_recognised(tmp_path):
    target = tmp_path / "pylock.prod.toml"
    shutil.copy(FIX / "pylock" / "pylock.toml", target)
    tree = lockfiles.parse(target)
    assert "requests" in tree.packages
    assert any("no dependency edges" in w for w in tree.warnings) is False


def test_pipfile_lock_direct_from_pipfile_and_skips_editables():
    tree = lockfiles.parse(FIX / "pipenv" / "Pipfile.lock")
    assert set(tree.packages) == {"requests", "certifi", "urllib3", "pytest"}
    assert direct(tree) == {"requests", "pytest"}
    assert any("no dependency edges" in w for w in tree.warnings)


# --- npm ----------------------------------------------------------------------------------


def test_package_lock_v3_resolves_nested_installs_like_node():
    tree = lockfiles.parse(FIX / "npm" / "package-lock.json")
    names = sorted(p.label for p in tree.packages.values())
    assert names == [
        "@scope/util@1.2.0",
        "debug@2.6.9",
        "express@4.19.2",
        "left-pad@1.3.0",
        "ms@2.0.0",
        "ms@2.1.3",
        "typescript@5.4.5",
    ]  # workspace link and file: dependency are excluded
    assert all(p.ecosystem == "npm" for p in tree.packages.values())
    # Root deps, dev deps and workspace-member deps are all direct.
    assert direct(tree) == {"express", "@scope/util", "typescript", "left-pad"}
    # debug's own nested ms@2.0.0 wins over the hoisted ms@2.1.3.
    debug = by_name(tree, "debug")
    assert debug.dependencies == {"npm:ms@2.0.0"}
    assert by_name(tree, "ms", "2.1.3").parent_names == {"express", "@scope/util"}


def test_package_lock_v1_with_package_json():
    tree = lockfiles.parse(FIX / "npm-v1" / "package-lock.json")
    assert direct(tree) == {"chalk"}
    assert by_name(tree, "has-flag").parent_names == {"supports-color"}
    assert by_name(tree, "color-convert").parent_names == {"ansi-styles"}


def test_yarn_v1_multi_specifier_headers():
    tree = lockfiles.parse(FIX / "yarn-v1" / "yarn.lock")
    assert {p.label for p in tree.packages.values()} == {
        "@babel/code-frame@7.12.13",
        "@babel/highlight@7.13.10",
        "chalk@2.4.2",
        "lodash@4.17.21",
    }
    assert direct(tree) == {"lodash", "@babel/code-frame"}
    # The range "^2.0.0 || ^4.0.0" contains spaces and must still resolve.
    assert by_name(tree, "chalk").parent_names == {"@babel/highlight"}


def test_yarn_berry_workspace_and_quoted_header_lists():
    tree = lockfiles.parse(FIX / "yarn-berry" / "yarn.lock")
    assert {p.label for p in tree.packages.values()} == {
        "@babel/code-frame@7.24.7",
        "@babel/highlight@7.24.7",
        "fsevents@2.3.3",
        "picocolors@1.0.1",
    }
    assert direct(tree) == {"@babel/code-frame", "fsevents"}
    assert by_name(tree, "picocolors").parent_names == {"@babel/code-frame", "@babel/highlight"}


def test_yarn_without_package_json_guesses(tmp_path):
    shutil.copy(FIX / "yarn-v1" / "yarn.lock", tmp_path / "yarn.lock")
    tree = lockfiles.parse(tmp_path / "yarn.lock")
    assert direct(tree) == {"@babel/code-frame", "lodash"}  # nothing depends on them
    assert tree.warnings


# --- discovery and mixed repositories -----------------------------------------------------


def test_discover_all_picks_one_lockfile_per_ecosystem(tmp_path):
    for name in ("uv.lock", "requirements.txt", "package-lock.json", "yarn.lock"):
        (tmp_path / name).write_text("")
    assert [p.name for p in lockfiles.discover_all(tmp_path)] == ["uv.lock", "package-lock.json"]


def test_parse_many_merges_ecosystems_without_key_collisions(tmp_path):
    shutil.copy(FIX / "uv.lock", tmp_path / "uv.lock")
    shutil.copy(FIX / "npm" / "package-lock.json", tmp_path / "package-lock.json")
    tree = lockfiles.parse_many(lockfiles.discover_all(tmp_path))
    assert tree.ecosystems() == {"pypi", "npm"}
    assert "httpx" in tree.packages and "npm:express@4.19.2" in tree.packages
    assert "uv.lock" in tree.source and "package-lock.json" in tree.source


def test_cli_tree_prints_npm_labels(capsys):
    assert cli.main(["tree", str(FIX / "npm" / "package-lock.json")]) == 0
    out = capsys.readouterr().out
    assert "express@4.19.2" in out and "    ms@2.0.0" in out


# --- npm registry source ------------------------------------------------------------------


PACKUMENT = {
    "name": "left-pad",
    "dist-tags": {"latest": "1.3.0"},
    "repository": {"type": "git", "url": "git+https://github.com/left-pad/left-pad.git"},
    "time": {
        "created": "2014-03-01T00:00:00.000Z",
        "modified": "2024-01-01T00:00:00.000Z",
        "1.0.0": "2014-03-01T00:00:00.000Z",
        "1.1.0": "2016-03-23T00:00:00.000Z",
        "1.2.0": "2017-11-01T00:00:00.000Z",
        "1.3.0": "2018-04-09T00:00:00.000Z",
    },
    "versions": {
        "1.0.0": {"license": {"type": "WTFPL"}},
        "1.1.0": {"license": "WTFPL"},
        "1.3.0": {"license": "WTFPL", "deprecated": "use String.prototype.padStart()"},
    },
}


def test_npm_source_slims_packument(monkeypatch):
    calls = []

    def fake_request(url, **kw):
        calls.append(url)
        return PACKUMENT

    monkeypatch.setattr(npm_source, "request_json", fake_request)
    cache = Cache(enabled=False)
    data = npm_source.fetch("left-pad", "1.3.0", cache)
    assert data.repo == "left-pad/left-pad"
    assert data.license == "WTFPL" and data.previous_license == "WTFPL"
    assert data.deprecated and data.pinned_deprecated
    assert [r.version for r in data.releases] == ["1.0.0", "1.1.0", "1.3.0"]

    gone = npm_source.fetch("left-pad", "1.2.0", cache)  # in `time`, not in `versions`
    assert gone.pinned_yanked
    assert calls[0] == "https://registry.npmjs.org/left-pad"


def test_npm_scoped_names_are_escaped(monkeypatch):
    seen = []
    monkeypatch.setattr(npm_source, "request_json", lambda url, **kw: seen.append(url))
    npm_source.fetch("@scope/util", "1.0.0", Cache(enabled=False))
    assert seen == ["https://registry.npmjs.org/@scope%2Futil"]


@pytest.mark.parametrize(
    "value,expected",
    [
        ("github:user/repo", "https://github.com/user/repo"),
        ("user/repo", "https://github.com/user/repo"),
        ({"url": "git+ssh://git@github.com/a/b.git"}, "git+ssh://git@github.com/a/b.git"),
        ([{"type": "MIT"}, {"type": "Apache-2.0"}], None),
    ],
)
def test_npm_repo_shorthands(value, expected):
    assert npm_source.repo_url(value) == expected


def test_npm_license_shapes():
    assert npm_source.license_text([{"type": "MIT"}, {"type": "Apache-2.0"}]) == "MIT OR Apache-2.0"
    assert npm_source.license_text({"type": "ISC"}) == "ISC"
    assert npm_source.license_text(None) is None


# --- end to end ---------------------------------------------------------------------------


def test_mixed_repo_scan_reports_both_ecosystems(tmp_path, monkeypatch):
    shutil.copy(FIX / "uv.lock", tmp_path / "uv.lock")
    shutil.copy(FIX / "npm" / "package-lock.json", tmp_path / "package-lock.json")

    recent = datetime(2026, 11, 1, tzinfo=UTC)
    stale = datetime(2022, 1, 1, tzinfo=UTC)

    def fake(name, version, cache, baseline_version=None):
        deprecated = name == "left-pad"
        return RegistryData(
            releases=[Release(version, stale if name in ("sniffio", "debug") else recent)],
            license="MIT",
            previous_license="MIT",
            pinned_deprecated=deprecated,
        )

    monkeypatch.setattr(pypi, "fetch", fake)
    monkeypatch.setattr(npm_source, "fetch", fake)
    tree = lockfiles.parse_many(lockfiles.discover_all(tmp_path))
    result = run(
        tree,
        policy.Policy(),
        Cache(enabled=False),
        use_github=False,
        use_osv=False,
        now=NOW,
        progress=None,
    )
    statuses = {(r.package.ecosystem, r.package.name): r.status.value for r in result.reports}
    assert statuses[("pypi", "sniffio")] == "fail"
    assert statuses[("npm", "debug")] == "fail"
    assert statuses[("npm", "left-pad")] == "warn"  # version deprecation caps at warn

    md = report.render_markdown(result)
    assert "`debug` *(npm, transitive)*" in md
    assert "uv.lock, package-lock.json" in md
    left_pad = next(r for r in result.reports if r.package.name == "left-pad")
    summary = next(f.summary for f in left_pad.findings if f.signal == "archived_or_yanked")
    assert summary == "pinned version 1.3.0 is deprecated on npm"
