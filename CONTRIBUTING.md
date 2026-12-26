# Contributing

[English](README.md) · [中文](README.zh-CN.md) · [日本語](README.ja.md)

Run checks from the repository root. The unit tests use the Python standard library. The test command can run on its own when working without uv.

```sh
python3 -m unittest discover -s tests -v
```

To use the same pinned Ruff version as CI, sync the development dependencies with uv and run the linter.

```sh
uv sync --locked --no-install-project
uv run --no-sync ruff check .
```

The [CI workflow](.github/workflows/ci.yml) runs on macOS and uses `/usr/bin/python3` for the tests. The supported Python floor is 3.9, as declared in [pyproject.toml](pyproject.toml). The locked sync checks that `pyproject.toml` and `uv.lock` agree.

[Test cask records](tests/fixtures/casks.json) are derived from real `brew info --cask --json=v2` output with `zap` stanzas removed. The [cask gate tests](tests/test_cask_gate.py) run against fixtures and synthetic metadata without needing Homebrew or the network. The [CLI tests](tests/test_cli.py) check the install copy and schedule with a temporary home and mock LaunchAgent registration for install scenarios. The [status tests](tests/test_status.py) cover reporting from launchd state and retained logs.

`[[tool.uv.index]]` in [pyproject.toml](pyproject.toml) declares the package mirror. The [Renovate configuration](renovate.json) matches the same PyPI mirror and groups updates to GitHub Actions and linters.

When changing a user-facing command, update the affected examples in all three READMEs and check the [runtime reference](docs/reference.md) for related details.
