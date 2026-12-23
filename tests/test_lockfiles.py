from pathlib import Path

import pytest

from dephealth import lockfiles

FIX = Path(__file__).parent / "fixtures"


def test_uv_lock_resolves_direct_and_transitive():
    tree = lockfiles.parse(FIX / "uv.lock")
    assert "myapp" not in tree.packages  # the project itself is not a dependency
    assert tree.packages["httpx"].direct
    assert tree.packages["pytest"].direct  # dev dependency of the root
    assert not tree.packages["anyio"].direct
    assert tree.packages["anyio"].parents == {"httpx"}
    assert tree.packages["idna"].parents == {"anyio", "httpx"}
    assert tree.packages["httpx"].version == "0.27.0"


def test_poetry_lock_reads_direct_from_pyproject():
    tree = lockfiles.parse(FIX / "poetry.lock")
    assert {k for k, p in tree.packages.items() if p.direct} == {"requests"}
    assert tree.packages["urllib3"].parents == {"requests"}
    assert not tree.warnings


def test_poetry_lock_without_pyproject_falls_back(tmp_path):
    (tmp_path / "poetry.lock").write_text((FIX / "poetry.lock").read_text())
    tree = lockfiles.parse(tmp_path / "poetry.lock")
    assert {k for k, p in tree.packages.items() if p.direct} == {"requests"}
    assert tree.warnings


def test_requirements_with_via_annotations():
    tree = lockfiles.parse(FIX / "requirements.txt")
    assert len(tree) == 7
    assert tree.packages["httpx"].direct
    assert tree.packages["httpx"].version == "0.27.0"  # extras stripped
    assert tree.packages["sniffio"].version == "1.3.1"  # marker stripped
    assert tree.packages["certifi"].parents == {"httpcore", "httpx"}
    assert not tree.packages["h11"].direct


def test_requirements_without_annotations(tmp_path):
    req = tmp_path / "requirements.txt"
    req.write_text("Django==5.0.6\nsix==1.16.0  # comment\nflask>=2\n-r other.txt\n")
    tree = lockfiles.parse(req)
    assert set(tree.packages) == {"django", "six"}
    assert all(p.direct for p in tree.packages.values())
    assert any("unpinned" in w for w in tree.warnings)


def test_discover_prefers_uv(tmp_path):
    (tmp_path / "requirements.txt").write_text("")
    (tmp_path / "uv.lock").write_text("")
    assert lockfiles.discover(tmp_path).name == "uv.lock"


def test_missing_lockfile(tmp_path):
    with pytest.raises(lockfiles.LockfileError):
        lockfiles.discover(tmp_path)
