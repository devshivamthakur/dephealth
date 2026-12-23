"""pnpm-lock.yaml (v5, v6, v9), Cargo.lock, and the crates.io source."""

import shutil
from pathlib import Path

import pytest

from dephealth import lockfiles
from dephealth.cache import Cache
from dephealth.lockfiles.pnpm import load_yaml_subset
from dephealth.models import Package
from dephealth.sources import cargo as cargo_source

FIX = Path(__file__).parent / "fixtures"


def labels(tree) -> set[str]:
    return {p.label for p in tree.packages.values()}


def direct(tree) -> set[str]:
    return {p.label for p in tree.packages.values() if p.direct}


def pkg(tree, label: str) -> Package:
    return next(p for p in tree.packages.values() if p.label == label)


# --- YAML subset --------------------------------------------------------------------------


def test_yaml_subset_reads_pnpm_shapes():
    data = load_yaml_subset(
        "lockfileVersion: '9.0'\n"
        "importers:\n"
        "  .:\n"
        "    dependencies:\n"
        "      '@types/node':\n"
        "        specifier: ^20\n"
        "        version: 20.14.2\n"
        "packages:\n"
        "  a@1.0.0:\n"
        "    resolution: {integrity: sha512-x}\n"
        "    os: [darwin]\n"
        "    cpu:\n"
        "      - x64\n"
        "  'b@2.0.0(c@3.0.0)': {}\n"
    )
    assert data["lockfileVersion"] == "9.0"
    assert data["importers"]["."]["dependencies"]["@types/node"]["version"] == "20.14.2"
    assert data["packages"]["a@1.0.0"]["resolution"] == "{integrity: sha512-x}"
    assert data["packages"]["b@2.0.0(c@3.0.0)"] == "{}"


# --- pnpm ---------------------------------------------------------------------------------


def test_pnpm_v9_importers_snapshots_peers_and_aliases():
    tree = lockfiles.parse(FIX / "pnpm-v9" / "pnpm-lock.yaml")
    assert labels(tree) == {
        "@types/node@20.14.2",
        "ansi-regex@5.0.1",
        "debug@2.6.9",
        "express@4.19.2",
        "fsevents@2.3.3",
        "ms@2.0.0",
        "react-dom@18.3.1",
        "react@18.3.1",
        "strip-ansi@6.0.1",
    }
    # Root deps, dev deps, the npm: alias and the workspace member's deps are direct;
    # the workspace link (`link:../shared`) is not a package.
    assert direct(tree) == {
        "express@4.19.2",
        "react-dom@18.3.1",
        "strip-ansi@6.0.1",
        "@types/node@20.14.2",
        "react@18.3.1",
    }
    assert pkg(tree, "fsevents@2.3.3").parent_names == {"express"}  # optionalDependencies
    assert pkg(tree, "react@18.3.1").parent_names == {"react-dom"}  # peer suffix stripped
    assert pkg(tree, "ansi-regex@5.0.1").parent_names == {"strip-ansi"}
    assert all(p.ecosystem == "npm" for p in tree.packages.values())


def test_pnpm_v6_single_project_top_level_deps():
    tree = lockfiles.parse(FIX / "pnpm-v6" / "pnpm-lock.yaml")
    assert labels(tree) == {"debug@2.6.9", "express@4.19.2", "ms@2.0.0", "typescript@5.4.5"}
    assert direct(tree) == {"express@4.19.2", "typescript@5.4.5"}
    assert pkg(tree, "ms@2.0.0").parent_names == {"debug"}


def test_pnpm_v5_slash_ids_and_underscore_peer_suffixes():
    tree = lockfiles.parse(FIX / "pnpm-v5" / "pnpm-lock.yaml")
    assert labels(tree) == {
        "@babel/core@7.22.0",
        "@babel/types@7.22.4",
        "react-dom@18.2.0",
        "react@18.2.0",
        "scheduler@0.23.0",
    }
    assert direct(tree) == {"react-dom@18.2.0", "@babel/core@7.22.0", "react@18.2.0"}
    assert pkg(tree, "scheduler@0.23.0").parent_names == {"react-dom"}
    assert pkg(tree, "@babel/types@7.22.4").parent_names == {"@babel/core"}


def test_pnpm_rejects_unknown_version(tmp_path):
    (tmp_path / "pnpm-lock.yaml").write_text("lockfileVersion: banana\n")
    with pytest.raises(lockfiles.LockfileError):
        lockfiles.parse(tmp_path / "pnpm-lock.yaml")


# --- Cargo --------------------------------------------------------------------------------


def test_cargo_workspace_multiple_versions_and_sources():
    tree = lockfiles.parse(FIX / "cargo" / "Cargo.lock")
    assert labels(tree) == {
        "anyhow@1.0.86",
        "rand@0.7.3",
        "rand@0.8.5",
        "rand_core@0.6.4",
        "libc@0.2.155",
        "serde@1.0.203",  # sparse+https://index.crates.io/ is crates.io too
    }
    # Both workspace crates (no `source`) count as roots; "name version" picks one rand.
    assert direct(tree) == {"anyhow@1.0.86", "rand@0.8.5", "rand@0.7.3", "serde@1.0.203"}
    assert pkg(tree, "libc@0.2.155").parent_names == {"rand"}
    assert len(pkg(tree, "libc@0.2.155").parents) == 2  # both rand versions
    assert pkg(tree, "rand_core@0.6.4").parents == {"cargo:rand@0.8.5"}
    assert any("private-thing" in w for w in tree.warnings)  # git dependency skipped
    assert all(p.ecosystem == "cargo" for p in tree.packages.values())


def test_discover_all_finds_three_ecosystems(tmp_path):
    shutil.copy(FIX / "uv.lock", tmp_path / "uv.lock")
    shutil.copy(FIX / "pnpm-v6" / "pnpm-lock.yaml", tmp_path / "pnpm-lock.yaml")
    shutil.copy(FIX / "cargo" / "Cargo.lock", tmp_path / "Cargo.lock")
    found = [p.name for p in lockfiles.discover_all(tmp_path)]
    assert found == ["uv.lock", "pnpm-lock.yaml", "Cargo.lock"]
    tree = lockfiles.parse_many([tmp_path / n for n in found])
    assert tree.ecosystems() == {"pypi", "npm", "cargo"}


# --- crates.io source ---------------------------------------------------------------------

CRATE = {
    "crate": {
        "name": "rand",
        "repository": "https://github.com/rust-random/rand",
        "homepage": "https://rust-random.github.io/book",
        "recent_downloads": 30_000_000,
    },
    "versions": [
        {"num": "0.8.5", "created_at": "2022-02-14T00:00:00Z", "license": "MIT OR Apache-2.0"},
        {
            "num": "0.8.4",
            "created_at": "2021-06-15T00:00:00Z",
            "license": "MIT OR Apache-2.0",
            "yanked": True,
        },
        {"num": "0.8.3", "created_at": "2021-01-25T00:00:00Z", "license": "MIT/Apache-2.0"},
    ],
}


@pytest.fixture
def fake_crates(monkeypatch):
    calls = []

    def fake(url, headers=None, **kw):
        calls.append((url, headers))
        return CRATE

    monkeypatch.setattr(cargo_source, "request_json", fake)
    monkeypatch.setattr(cargo_source, "MIN_INTERVAL", 0)
    return calls


def test_crates_io_fetch(fake_crates):
    cache = Cache(enabled=False)
    data = cargo_source.fetch("rand", "0.8.5", cache)
    assert data.repo == "rust-random/rand"
    assert data.license == "MIT OR Apache-2.0"
    assert data.previous_license == "MIT/Apache-2.0"  # skips the yanked 0.8.4
    assert data.monthly_downloads == 10_000_000
    assert not data.pinned_yanked
    assert cargo_source.fetch("rand", "0.8.4", cache).pinned_yanked
    url, headers = fake_crates[0]
    assert url == "https://crates.io/api/v1/crates/rand"
    assert headers["User-Agent"].startswith("dephealth/")


def test_crates_io_contact_in_user_agent(fake_crates, monkeypatch):
    monkeypatch.setenv("DEPHEALTH_CONTACT", "ops@example.com")
    cargo_source.fetch("rand", "0.8.5", Cache(enabled=False))
    assert "(ops@example.com)" in fake_crates[0][1]["User-Agent"]


def test_crates_io_downloads_reuse_cached_crate(fake_crates, tmp_path):
    cache = Cache(tmp_path / "c.sqlite3")
    cargo_source.fetch("rand", "0.8.5", cache)
    assert cargo_source.monthly_downloads("rand", cache) == 10_000_000
    assert len(fake_crates) == 1  # no second request


def test_license_families_treat_slash_as_or():
    from dephealth.signals import license_families

    assert license_families("MIT/Apache-2.0") == license_families("MIT OR Apache-2.0")
