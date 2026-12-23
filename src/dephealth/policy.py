"""Policy-as-code: thresholds and per-package overrides, read from dephealth.toml or
`[tool.dephealth]` in pyproject.toml. Unknown keys are rejected so typos never pass silently."""

from __future__ import annotations

import copy
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .models import Package, normalize

DEFAULTS: dict[str, dict[str, Any]] = {
    "bus_factor": {
        "enabled": True,
        "min_share": 0.05,  # a contributor counts with >= 5% of sampled commits
        "fail_below": 2,  # fail when fewer than this many count...
        "min_monthly_downloads": 1_000_000,  # ...and the package is this widely used
        "warn_below": 2,  # otherwise warn
    },
    "release_drought": {
        "enabled": True,
        "warn_months": 12,
        "fail_months": 24,
        "finished_max_open_issues": 5,  # at or below this, a drought caps at warn
    },
    "cadence_decay": {"enabled": True, "warn_drop": 0.70, "min_prior_releases": 3},
    "activity_drop": {"enabled": True, "warn_drop": 0.80, "min_prior_commits": 10},
    "backlog_growth": {"enabled": True, "warn_ratio": 2.0, "min_issues": 10},
    "new_release_authority": {"enabled": True, "window_days": 90, "level": "warn"},
    "license_change": {"enabled": True, "level": "fail"},
    "archived_or_yanked": {"enabled": True, "level": "fail"},
}

SIGNAL_NAMES = tuple(DEFAULTS)
_TOP_KEYS = {"fail_on", "ignore", "settled", "direct_only", "signals", "overrides"}


class PolicyError(Exception):
    pass


@dataclass
class Policy:
    signals: dict[str, dict[str, Any]] = field(default_factory=lambda: copy.deepcopy(DEFAULTS))
    fail_on: str = "fail"
    ignore: set[str] = field(default_factory=set)
    settled: set[str] = field(default_factory=set)
    direct_only: bool = False
    # package -> signal -> settings, e.g. {"six": {"release_drought": {"enabled": False}}}
    overrides: dict[str, dict[str, dict[str, Any]]] = field(default_factory=dict)
    source: str | None = None

    def is_ignored(self, pkg: Package) -> bool:
        return normalize(pkg.name) in self.ignore

    def is_settled(self, pkg: Package) -> bool:
        return normalize(pkg.name) in self.settled

    def for_package(self, package: str, signal: str) -> dict[str, Any]:
        cfg = self.signals[signal]
        override = self.overrides.get(normalize(package), {}).get(signal)
        return {**cfg, **override} if override else cfg


def find(directory: Path) -> Path | None:
    for candidate in (directory / "dephealth.toml", directory / ".dephealth.toml"):
        if candidate.is_file():
            return candidate
    pyproject = directory / "pyproject.toml"
    if pyproject.is_file():
        with pyproject.open("rb") as fh:
            if "dephealth" in tomllib.load(fh).get("tool", {}):
                return pyproject
    return None


def load(path: Path | None) -> Policy:
    if path is None:
        return Policy()
    try:
        with path.open("rb") as fh:
            data = tomllib.load(fh)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise PolicyError(f"cannot read policy {path}: {e}") from e
    if path.name == "pyproject.toml":
        data = data.get("tool", {}).get("dephealth", {})
    policy = from_dict(data)
    policy.source = str(path)
    return policy


def from_dict(data: dict[str, Any]) -> Policy:
    unknown = set(data) - _TOP_KEYS
    if unknown:
        raise PolicyError(f"unknown policy keys: {', '.join(sorted(unknown))}")
    policy = Policy()
    fail_on = data.get("fail_on", "fail")
    if fail_on not in ("fail", "warn", "never"):
        raise PolicyError("fail_on must be 'fail', 'warn' or 'never'")
    policy.fail_on = fail_on
    policy.ignore = {normalize(n) for n in data.get("ignore", [])}
    policy.settled = {normalize(n) for n in data.get("settled", [])}
    policy.direct_only = bool(data.get("direct_only", False))

    for name, settings in data.get("signals", {}).items():
        policy.signals[name] = _merge_signal(name, settings)
    for pkg, signals in data.get("overrides", {}).items():
        for name, settings in signals.items():
            _merge_signal(name, settings)  # validate only
        policy.overrides[normalize(pkg)] = signals
    return policy


def _merge_signal(name: str, settings: dict[str, Any]) -> dict[str, Any]:
    if name not in DEFAULTS:
        raise PolicyError(f"unknown signal '{name}'; known: {', '.join(SIGNAL_NAMES)}")
    bad = set(settings) - set(DEFAULTS[name])
    if bad:
        raise PolicyError(f"unknown settings for {name}: {', '.join(sorted(bad))}")
    level = settings.get("level")
    if level is not None and level not in ("warn", "fail"):
        raise PolicyError(f"{name}.level must be 'warn' or 'fail'")
    return {**DEFAULTS[name], **settings}


EXAMPLE = """\
# dephealth policy — what fails the build. Every key is optional.
# How each signal is computed: https://github.com/devshivamthakur/dephealth#methodology

fail_on = "fail"        # "fail", "warn" (stricter) or "never" (report only)
direct_only = false     # true: only evaluate packages you depend on directly

# Never evaluate these.
ignore = []

# Finished, not dying: skip release-drought, cadence and activity signals for these.
settled = []

[signals.release_drought]
warn_months = 12
fail_months = 24

[signals.bus_factor]
fail_below = 2
min_monthly_downloads = 1_000_000

# Per-package overrides:
# [overrides.some-package.release_drought]
# enabled = false
"""
