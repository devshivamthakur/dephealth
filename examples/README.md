# Examples

| Directory | What it shows |
|---|---|
| [`strict-policy/`](strict-policy/dephealth.toml) | A production policy: warnings fail, settled and ignored packages, per-package overrides |
| [`pyproject-config/`](pyproject-config/pyproject.toml) | Configuring dephealth inside `pyproject.toml` instead of a separate file |
| [`github-workflow/`](github-workflow/dephealth.yml) | The GitHub Action on pull requests plus a weekly scheduled scan |

Try one locally against the test fixtures:

```bash
dephealth scan tests/fixtures/uv.lock --policy examples/strict-policy/dephealth.toml
```
