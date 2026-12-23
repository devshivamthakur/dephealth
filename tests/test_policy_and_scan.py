import json
from datetime import UTC, datetime
from pathlib import Path

import pytest

from dephealth import cli, lockfiles, policy, report
from dephealth.cache import Cache
from dephealth.models import Release
from dephealth.scan import run
from dephealth.sources import pypi

FIX = Path(__file__).parent / "fixtures"
NOW = datetime(2026, 12, 1, tzinfo=UTC)


def test_policy_defaults_and_overrides():
    pol = policy.from_dict(
        {
            "fail_on": "warn",
            "settled": ["Six"],
            "signals": {"release_drought": {"warn_months": 6}},
            "overrides": {"Foo_Bar": {"bus_factor": {"enabled": False}}},
        }
    )
    assert pol.fail_on == "warn"
    assert "six" in pol.settled
    assert pol.signals["release_drought"]["warn_months"] == 6
    assert pol.signals["release_drought"]["fail_months"] == 24
    assert pol.for_package("foo-bar", "bus_factor")["enabled"] is False


@pytest.mark.parametrize(
    "bad",
    [
        {"typo": 1},
        {"signals": {"nope": {}}},
        {"signals": {"release_drought": {"warn_month": 6}}},
        {"fail_on": "sometimes"},
    ],
)
def test_policy_rejects_typos(bad):
    with pytest.raises(policy.PolicyError):
        policy.from_dict(bad)


def test_example_policy_parses(tmp_path):
    p = tmp_path / "dephealth.toml"
    p.write_text(policy.EXAMPLE)
    assert policy.load(p).fail_on == "fail"


def test_policy_from_pyproject(tmp_path):
    (tmp_path / "pyproject.toml").write_text('[tool.dephealth]\nignore = ["x"]\n')
    assert policy.load(policy.find(tmp_path)).ignore == {"x"}


def test_cache_roundtrip(tmp_path):
    c = Cache(tmp_path / "c.sqlite3")
    c.set("k", {"a": 1}, 60)
    assert c.get("k") == {"a": 1}
    c.set("old", 1, -1)
    assert c.get("old") is None
    assert c.prune() == 1


def test_github_repo_detection():
    assert (
        pypi.github_repo(["https://docs.x.io", "https://github.com/encode/httpx.git"])
        == "encode/httpx"
    )
    assert pypi.github_repo(["https://github.com/sponsors/someone"]) is None


def test_scan_end_to_end_offline(tmp_path, monkeypatch):
    """Full pipeline with PyPI stubbed: one package is stale, the policy turns it into a fail."""

    def fake_fetch(name, version, cache, baseline_version=None):
        old = name == "sniffio"
        when = datetime(2023, 1, 1, tzinfo=UTC) if old else datetime(2026, 11, 1, tzinfo=UTC)
        return pypi.RegistryData(
            releases=[Release(version, when)], license="MIT", previous_license="MIT"
        )

    monkeypatch.setattr(pypi, "fetch", fake_fetch)
    tree = lockfiles.parse(FIX / "uv.lock")
    result = run(
        tree,
        policy.Policy(),
        Cache(enabled=False),
        use_github=False,
        use_osv=False,
        now=NOW,
        progress=None,
    )
    assert result.reports[0].package.name == "sniffio"
    assert result.reports[0].status.value == "fail"
    assert result.exit_code() == 1

    data = json.loads(report.render_json(result))
    assert data["summary"]["fail"] == 1
    assert "GITHUB_TOKEN" not in json.dumps(data["packages"])
    assert "sniffio" in report.render_markdown(result)
    html = report.render_html(result)
    assert html.startswith("<!doctype html>") and "</script>" in html

    settled = policy.from_dict({"settled": ["sniffio"]})
    assert (
        run(
            tree,
            settled,
            Cache(enabled=False),
            use_github=False,
            use_osv=False,
            now=NOW,
            progress=None,
        ).exit_code()
        == 0
    )


def test_cli_tree(capsys):
    assert cli.main(["tree", str(FIX / "uv.lock")]) == 0
    out = capsys.readouterr().out
    assert "httpx==0.27.0" in out and "  anyio==4.4.0" in out


def test_cli_bad_lockfile(tmp_path, capsys):
    assert cli.main(["scan", str(tmp_path / "nope.lock")]) == 2
