# dephealth

[![PyPI](https://img.shields.io/pypi/v/dephealth-scan)](https://pypi.org/project/dephealth-scan/)

**Which of your dependencies is one exhausted maintainer away from trouble?**

`dephealth` reads your Python, JavaScript or Rust lockfile, walks the full resolved tree, and
reports which packages
carry *maintenance and takeover risk*: a single active committer on a package with millions of
downloads, a project that has stopped releasing, a sudden new publisher, a quiet relicense. It
does not look for CVEs. Dependabot, pip-audit, npm audit and cargo-audit already do that. This tool covers the gap they
leave, the gap the xz-utils backdoor came through.

```text
$ dephealth scan
✗ sniffio 1.3.1  via anyio, httpx
    ✗ Release drought        last release 34 months ago
! h11 0.14.0  via httpcore
    ! Release drought        last release 20 months ago

7 packages · 1 fail · 2 warn · 4 pass  (2.1s, 0 cached lookups)
```

- **One command, no server.** A lockfile plus a GitHub token is everything it needs.
- **Python, JavaScript and Rust.** Eleven lockfile formats across PyPI, npm and crates.io. A
  repository with a Python backend, a JavaScript frontend and a Rust service is scanned in one run,
  with one report and one verdict.
- **No runtime dependencies.** Pure standard library: `tomllib`, `sqlite3`, `urllib`. It installs
  in about a second and does not add to the supply chain it is checking.
- **A gate, not a dashboard.** A policy file in your repository decides what fails the build.
  The exit codes are meant for CI.
- **Cheap to run.** Everything is cached on disk. GitHub is queried through batched GraphQL,
  about 40 requests for a 300-package tree, and a repeat scan typically takes well under a second.
- **Evidence, not a score.** Eight separate signals, each with its own threshold and the facts
  shown beneath it. There is deliberately no combined number.

## Install

```bash
pipx install dephealth-scan       # or: uv tool install dephealth-scan / pip install dephealth-scan
```

Requires Python 3.11+. The package is called `dephealth-scan` on PyPI (the name `dephealth` belongs
to an unrelated project). The command it installs is `dephealth`.

## Use

```bash
export GITHUB_TOKEN=...       # any token with public read access; without it, GitHub signals are "unknown"

dephealth scan                       # every supported lockfile in this directory, one per ecosystem
dephealth scan backend/ frontend/    # several directories or lockfiles in one report
dephealth scan poetry.lock -v        # show every signal, not just the flagged ones
dephealth scan -o report.html        # also write a self-contained HTML report
dephealth scan -f json > out.json    # machine-readable
dephealth scan -f markdown           # what the GitHub Action posts on PRs
dephealth scan --baseline old/uv.lock  # compare licenses against a previous lockfile
dephealth tree                       # print the resolved tree
dephealth init                       # write a starter dephealth.toml
dephealth cache prune                # drop expired cache entries
```

| Exit code | Meaning |
|---|---|
| `0` | Policy passed |
| `1` | At least one package reached the policy's `fail_on` level |
| `2` | Usage error: missing or unparseable lockfile, invalid policy |

`unknown` never fails a build. Missing data is reported as missing; it is never treated as a risk.

### Supported lockfiles

| Ecosystem | File | Produced by | Direct vs transitive |
|---|---|---|---|
| Python | `uv.lock` | uv | From the root project's entry, including dev and optional groups |
| Python | `poetry.lock` | Poetry 1 and 2 | From the neighbouring `pyproject.toml` |
| Python | `pdm.lock` | PDM | From `pyproject.toml`, including `[tool.pdm.dev-dependencies]` |
| Python | `pylock.toml`, `pylock.*.toml` | Any PEP 751 tool (uv, pip, PDM) | From `pyproject.toml` and the lockfile's own dependency edges |
| Python | `Pipfile.lock` | Pipenv | From the neighbouring `Pipfile`. The lockfile records no edges, so transitive packages show no "via" |
| Python | `requirements.txt` | pip-compile, `uv pip compile`, `pip freeze` | From `# via` annotations; without them, every pin is treated as direct |
| JavaScript | `package-lock.json`, `npm-shrinkwrap.json` | npm 5+ (lockfile v1, v2, v3) | From the root `package.json` entry, including workspaces and devDependencies |
| JavaScript | `yarn.lock` | Yarn 1 and Yarn 2+ (berry) | From `package.json` (Yarn 1) or the workspace entries in the lockfile (Yarn 2+) |
| JavaScript | `pnpm-lock.yaml` | pnpm 6–10 (lockfile v5, v6, v9) | From the lockfile's importers, including every workspace package |
| Rust | `Cargo.lock` | Cargo (lockfile v1–v4) | From the workspace's own crates (entries with no `source`) |

The parser recognises a lockfile by its filename. In a directory with several lockfiles, it takes
one per ecosystem, in the order of the table above.

**Works with any framework** (Django, FastAPI, React, Next.js, Express, Axum, Tauri…). It reads only the
lockfile and never imports or runs your code.

**Not yet supported:** Conda environments, Bun's `bun.lock`, private or alternative Cargo
registries (git and non-crates.io crates are skipped with a note), and other languages such as Go
or Java. An ecosystem needs a lockfile parser in
[`lockfiles/`](src/dephealth/lockfiles/) and a registry module in
[`sources/`](src/dephealth/sources/). The signals, cache, policy and reports are shared.

## GitHub Action

```yaml
# .github/workflows/dephealth.yml
on:
  pull_request:
    paths: ["uv.lock", "poetry.lock", "pdm.lock", "pylock*.toml", "Pipfile.lock",
            "requirements*.txt", "package-lock.json", "yarn.lock", "pnpm-lock.yaml",
            "Cargo.lock", "dephealth.toml"]
  schedule:
    - cron: "0 6 * * 1"   # weekly: decay happens without anyone opening a PR

permissions:
  contents: read
  pull-requests: write

jobs:
  dephealth:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: devshivamthakur/dephealth@v0.1
```

The Action posts a single summary comment on the PR and updates it on later pushes. It also
writes the same summary to the job page, uploads the HTML report as a build artifact, and
compares licenses against the base branch's lockfiles. The default `github.token` is enough.
Inputs: `lockfile`, `policy`, `fail-on`, `comment`, `github-token`, `python-version`.

## Policy

Put a `dephealth.toml` next to the lockfile, or add a `[tool.dephealth]` table to `pyproject.toml`.
Unknown keys are rejected, so a typo cannot silently disable a check.

```toml
fail_on = "fail"          # "fail", "warn" (stricter) or "never" (report only)
direct_only = false
ignore = ["internal-lib"] # never evaluated
settled = ["six"]         # finished, not dying: skips drought, cadence and activity signals

[signals.release_drought]
warn_months = 12
fail_months = 24

[signals.bus_factor]
fail_below = 2
min_monthly_downloads = 1_000_000

[overrides.legacy-sdk.archived_or_yanked]
level = "warn"
```

More in [`examples/`](examples/).

## Methodology

Each signal is computed independently. All time windows are measured back from the moment of the
scan. This section documents how each one works and where it is wrong.

| Signal | Measures | Source | Default |
|---|---|---|---|
| **Bus factor** | Contributors with ≥ 5% of commits in the last 12 months | GitHub commits | Fail at 1 when downloads > 1M/month; otherwise warn at 1 |
| **Release drought** | Months since the most recent non-yanked release | Registry | Warn at 12, fail at 24 |
| **Cadence decay** | Releases in the last 12 months vs the 12 before | Registry | Warn on a drop > 70% (needs ≥ 3 prior releases) |
| **Activity drop** | Commits in the last 6 months vs the 6 before | GitHub | Warn on a drop > 80% (needs ≥ 10 prior commits) |
| **Backlog growth** | Of issues opened in the last 12 months, open : closed | GitHub search | Warn above 2:1 *and* higher than the previous 12 months |
| **New release authority** *(experimental)* | Latest release published by an account that published none of the previous ten, with no commits older than 90 days | GitHub releases + commits | Warn |
| **License change** | License family of the pinned version vs the previous release, or `--baseline` | Registry metadata | Fail |
| **Archived or yanked** | Repository archived; pinned release yanked (PyPI, crates.io) or unpublished (npm); project marked inactive (PyPI classifier) or deprecated (npm) | GitHub, registry | Fail. A deprecation notice on only the pinned npm version is a warn |

**Known limitations, stated plainly:**

- **Bus factor samples the 100 most recent commits** in the window. That is accurate for most
  projects. For very busy ones it reflects recent contributors rather than the full year. Bot
  accounts (Dependabot, Renovate, pre-commit.ci, GitHub Actions) are excluded. Co-authored
  commits count only for the primary author.
- **Download counts** come from pypistats.org and are fetched only for packages whose bus-factor
  verdict depends on them. If pypistats is unavailable, a single-committer package is a warn,
  never a fail.
- **"Done" is not "dying."** Some small libraries are simply finished. A release drought is
  capped at *warn* when the repository has five or fewer open issues. For known-finished
  packages, list them under `settled`.
- **Backlog growth** compares cohorts of issues: those opened in the last 12 months against
  those opened in the 12 months before. Recent issues have had less time to close, so the
  recent ratio is biased upward. The "rising" requirement and the 2:1 threshold are set
  conservatively for that reason.
- **New release authority** is the xz signal, and it is the hardest to get right. PyPI does not
  expose a clean history of maintainer changes, so v0.1 infers a change from GitHub release
  publishers. Projects that do not use GitHub Releases report *unknown*. Expect false positives
  when maintainers rotate release duty. This is why it defaults to *warn*.
- **License change** compares license *families* (MIT, Apache, GPL, BUSL…) rather than raw
  strings. PEP 639 metadata rewrites, such as the classifier `MIT License` becoming the
  expression `MIT`, therefore do not trigger it. A version bump within one family, such as
  GPL-2.0 to GPL-3.0, does not trigger it either.
- **Only GitHub-hosted projects** get repository signals. A package with no discoverable GitHub
  URL in its registry metadata reports *unknown* for those signals.
- **Download thresholds differ by ecosystem.** npm and crates.io counts include CI installs and
  run far higher than PyPI's. With the default `min_monthly_downloads` of 1M, most popular
  single-maintainer npm and Rust packages fail the bus-factor check. That is the risk working as
  designed, but you may want a higher threshold or a `warn` level for JavaScript- or Rust-heavy
  trees.
- **npm specifics.** npm can install several versions of one package side by side. Each installed
  version is evaluated and reported separately, because yank and deprecation status and license
  can differ between versions. Deprecation notices on old npm versions are common and usually
  mean "upgrade", so on their own they cap at *warn*. npm download counts include CI installs and
  run far higher than PyPI's. Consider raising `min_monthly_downloads` in the policy for
  JavaScript-heavy trees.
- **pnpm without a YAML library.** dephealth keeps zero runtime dependencies, so it reads
  `pnpm-lock.yaml` with a small built-in reader for the subset of YAML that pnpm writes. If a
  future pnpm release writes something it cannot read, the scan stops with the line number
  rather than guessing.
- **Cargo specifics.** Like npm, Cargo can lock several versions of one crate, and each is
  reported separately. crates.io asks API clients for at most one request per second, so cold
  scans of large Rust trees are throttled (about 1 second per crate; cached runs are instant).
  Set `DEPHEALTH_CONTACT` to an email or URL to include it in the User-Agent, as crates.io's
  policy requests. Download counts come from the same response, so they cost nothing extra.
- **Registry bandwidth.** The npm registry only publishes per-version release dates in its full
  package document, which can be several megabytes for large packages. That document is
  downloaded once and reduced to a few hundred bytes before caching. A cold scan of a large npm
  tree therefore downloads noticeably more data than a PyPI scan of the same size.

## Stance on maintainers

This tool computes facts about unpaid volunteers' activity. Handled carelessly, that is hostile to
the people the ecosystem depends on. So:

- Every signal is phrased as **risk the consumer carries**, for example "you depend on a package
  with one active committer". None is phrased as a judgement of a maintainer.
- **No individual is ever named.** Commit authors and release publishers are reduced to salted
  hashes in [`sources/github.py`](src/dephealth/sources/github.py) before anything is cached or
  reported.
- A flagged package is a prompt to act on your side: pin, vendor, fund, contribute, or replace.
  It is not a verdict on the project.

## How it works

```
lockfiles ──► parse + resolve tree ──► PyPI / npm / crates.io metadata (parallel; crates.io 1 req/s)
                                     │
                                     ├─► GitHub GraphQL (8 repos/request, serial)
                                     ├─► OSV advisory count (1 batch request, overlapped)
                                     └─► pypistats (only where bus factor depends on it)
                                                     │
                       SQLite cache (~/.cache/dephealth) ◄──┘
                                     │
              signals ──► policy ──► text / JSON / Markdown / HTML ──► exit code
```

When the GitHub quota runs low, the scan stops calling GitHub. It reports what it already has and
marks the rest *unknown*, so the run still succeeds. Cache lifetimes are 24 hours for project
data, 30 days for immutable release metadata, and 7 days for download counts.

## Development

```bash
uv venv && uv pip install -e '.[dev]'
uv run pytest
uv run ruff check src tests
```

The tests are fully offline. Contributions are welcome. The most valuable is a fourth ecosystem, such as Go
(`go.sum`) or Java (Maven, Gradle), and whoever adds an ecosystem becomes a co-maintainer.

## Releasing

Publishing a GitHub Release runs [`release.yml`](.github/workflows/release.yml), which tests,
builds and uploads the package to PyPI as `dephealth-scan` through
[Trusted Publishing](https://docs.pypi.org/trusted-publishers/), so no PyPI token is stored
anywhere. To cut a release:

1. Bump `version` in `pyproject.toml` and commit.
2. Tag it (`git tag v0.2.0 && git push origin v0.2.0`) and publish a GitHub Release for the tag.

The one-time PyPI setup is a trusted publisher for owner `devshivamthakur`, repository
`dephealth`, workflow `release.yml` and environment `pypi`.

## License

Apache-2.0
