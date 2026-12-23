from datetime import UTC, datetime, timedelta

import pytest

from dephealth import signals as sig
from dephealth.models import GitHubData, Package, RegistryData, Release, Status
from dephealth.policy import DEFAULTS

NOW = datetime(2026, 12, 1, tzinfo=UTC)


def ago(days: int) -> datetime:
    return NOW - timedelta(days=days)


def gh(**kw) -> GitHubData:
    base = dict(
        archived=False,
        commits_last_6m=40,
        commits_prev_6m=40,
        author_commits_12m={"a": 50, "b": 30},
    )
    base.update(kw)
    return GitHubData(**base)


def pypi(**kw) -> RegistryData:
    base = dict(releases=[Release("1.0", ago(30))], license="MIT", previous_license="MIT")
    base.update(kw)
    return RegistryData(**base)


def ctx(**kw) -> sig.Context:
    base = dict(
        package=Package("pkg", "1.0"),
        registry=pypi(),
        github=gh(),
        repo="o/pkg",
        github_available=True,
        downloads=None,
        settled=False,
        now=NOW,
    )
    base.update(kw)
    return sig.Context(**base)


def run(name, c, **cfg):
    return sig._REGISTRY[name](c, {**DEFAULTS[name], **cfg})


class TestBusFactor:
    def test_single_committer_on_popular_package_fails(self):
        f = run(
            "bus_factor", ctx(github=gh(author_commits_12m={"a": 99, "b": 1}), downloads=4_000_000)
        )
        assert f.status == Status.FAIL
        assert f.value == 1
        assert "4.0M downloads/month" in f.summary

    def test_single_committer_on_niche_package_warns(self):
        f = run("bus_factor", ctx(github=gh(author_commits_12m={"a": 10}), downloads=500))
        assert f.status == Status.WARN

    def test_healthy(self):
        assert run("bus_factor", ctx()).status == Status.PASS

    def test_unknown_without_github(self):
        f = run("bus_factor", ctx(github=None, github_available=False))
        assert f.status == Status.UNKNOWN
        assert "token" in f.summary


class TestReleaseDrought:
    @pytest.mark.parametrize(
        "days,status", [(30, Status.PASS), (400, Status.WARN), (800, Status.FAIL)]
    )
    def test_thresholds(self, days, status):
        assert (
            run("release_drought", ctx(registry=pypi(releases=[Release("1", ago(days))]))).status
            == status
        )

    def test_yanked_releases_do_not_count(self):
        rel = [Release("1", ago(800)), Release("2", ago(10), yanked=True)]
        assert run("release_drought", ctx(registry=pypi(releases=rel))).status == Status.FAIL

    def test_quiet_repo_with_no_backlog_caps_at_warn(self):
        c = ctx(registry=pypi(releases=[Release("1", ago(800))]), github=gh(open_issues_total=2))
        f = run("release_drought", c)
        assert f.status == Status.WARN
        assert "possibly finished" in f.summary

    def test_settled_packages_pass(self):
        f = run(
            "release_drought", ctx(registry=pypi(releases=[Release("1", ago(2000))]), settled=True)
        )
        assert f.status == Status.PASS


def test_cadence_decay():
    rel = [Release(str(i), ago(400 + i * 20)) for i in range(10)] + [Release("x", ago(10))]
    f = run("cadence_decay", ctx(registry=pypi(releases=rel)))
    assert f.status == Status.WARN
    assert "90% drop" in f.summary


def test_activity_drop():
    assert (
        run("activity_drop", ctx(github=gh(commits_last_6m=2, commits_prev_6m=50))).status
        == Status.WARN
    )
    assert (
        run("activity_drop", ctx(github=gh(commits_last_6m=0, commits_prev_6m=3))).status
        == Status.PASS
    )  # too little prior activity to judge


def test_backlog_growth():
    g = gh(
        issues_opened_12m=60,
        issues_open_from_12m=50,
        issues_opened_prev_12m=60,
        issues_open_from_prev_12m=20,
    )
    assert run("backlog_growth", ctx(github=g)).status == Status.WARN
    g = gh(
        issues_opened_12m=60,
        issues_open_from_12m=10,
        issues_opened_prev_12m=60,
        issues_open_from_prev_12m=5,
    )
    assert run("backlog_growth", ctx(github=g)).status == Status.PASS


class TestNewReleaseAuthority:
    def test_newcomer_publishing_is_flagged(self):
        g = gh(
            release_publishers=[(ago(10), "k9f2"), (ago(100), "old"), (ago(200), "old")],
            author_first_seen={"k9f2": ago(40), "old": ago(360)},
        )
        f = run("new_release_authority", ctx(github=g))
        assert f.status == Status.WARN
        assert "k9f2" not in f.summary  # never leaks the identity key

    def test_long_standing_contributor_passes(self):
        g = gh(
            release_publishers=[(ago(10), "b"), (ago(100), "a")], author_first_seen={"b": ago(300)}
        )
        assert run("new_release_authority", ctx(github=g)).status == Status.PASS

    def test_same_publisher_passes(self):
        g = gh(release_publishers=[(ago(10), "a"), (ago(100), "a")])
        assert run("new_release_authority", ctx(github=g)).status == Status.PASS

    def test_not_enough_releases(self):
        assert run("new_release_authority", ctx()).status == Status.UNKNOWN


class TestLicense:
    def test_metadata_rewrite_is_not_a_change(self):
        p = pypi(license="MIT", previous_license="MIT License")
        assert run("license_change", ctx(registry=p)).status == Status.PASS

    def test_relicense_fails(self):
        p = pypi(license="BUSL-1.1", previous_license="Apache-2.0")
        assert run("license_change", ctx(registry=p)).status == Status.FAIL

    def test_lgpl_is_not_gpl(self):
        assert sig.license_families("GNU Lesser General Public License v3 (LGPLv3)") == {"lgpl"}
        assert sig.license_families("MIT OR Apache-2.0") == {"mit", "apache"}
        assert sig.license_families("Permissive") == frozenset()


def test_archived_or_yanked():
    assert run("archived_or_yanked", ctx(github=gh(archived=True))).status == Status.FAIL
    assert run("archived_or_yanked", ctx(registry=pypi(pinned_yanked=True))).status == Status.FAIL
    assert run("archived_or_yanked", ctx()).status == Status.PASS


def test_all_eight_signals_registered():
    assert set(sig._REGISTRY) == set(DEFAULTS)
