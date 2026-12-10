# Dependency lock maintenance

`requirements.in`, `requirements-dev.in` and `requirements-graphify.in` contain
direct requirements. Their matching `.txt` files are pip-tools outputs with
hashes. Docker and CI install only the app/development locks with `--require-hashes`;
the Graphify lock is used only by its separate shared development environment.
Dependabot recognizes this `.in`/`.txt` pairing and updates both files for the
app and development pairs. When
regenerating locally, use Python 3.15 on Linux, the platform of Docker and CI:

```text
pip-compile --allow-unsafe --generate-hashes --output-file=requirements.txt requirements.in
pip-compile --allow-unsafe --generate-hashes --output-file=requirements-dev.txt requirements-dev.in
pip-compile --allow-unsafe --generate-hashes --strip-extras --output-file=requirements-graphify.txt requirements-graphify.in
```

Compile the Graphify pair on Windows/Python 3.14 instead (its `tree-sitter` and
`pyyaml` pins have no 3.15 wheels yet): a Linux resolution
drops the Windows-only `pywin32` pin that `mcp` needs, and a hash-only Windows
setup then fails. Dependabot therefore ignores the direct Graphify requirements
`graphifyy` and `pywin32` (#2554): when `python scripts/prepare_worktree.py`
reports a newer version, or a Dependabot alert names one of them, raise the pin
in `requirements-graphify.in` and run the Graphify command above on Windows.
`prepare_worktree.py` reports only `==` pins, so it names `graphifyy`; `pywin32`
(`>=`) moves to its newest release whenever that command regenerates the lock.
The pip updater excludes `requirements-graphify.*` (`exclude-paths`) and never
touches that pair: it runs Python 3.15 and `graphifyy` requires `<3.15`, so
resolving the pair failed every pip run (#4570). After a change here read one
"Check for updates" log: no `dependency_file_not_resolvable`. A Dependabot
alert for another package in that lock is fixed by hand on Windows: run the
Graphify command with `--upgrade-package <name>`. The
lock contract test accepts the options in any order, as pip-tools releases
differ, but requires exactly the options shown.

The incremental quality check also records the `ruff` and `mypy` versions in
`tests/fixtures/quality_baseline.json`. After changing either pin, record the new
versions without running the tools, then commit the baseline with the lock files:

```text
python tools/quality_baseline.py --align-versions
```

This changes only the version record. New diagnostics from the newer tool still
fail the check until the code is fixed or the baseline is regenerated on purpose.
While the auto-rebase workflow is off during a lane delivery, it does not align a
Dependabot ruff or mypy bump: run the command above on that branch and commit the
baseline with the bump (#3211).

CI's browser shards run in the prepared image pinned by `scripts/browser_environment.json`,
and the runner refuses an image whose `version` is not the locked `@playwright/test`
("Prepared image differs from locked declared environment"). A Dependabot bump of
`@playwright/test` changes only `package.json` and `package-lock.json`, so it fails
every shard: supersede it with one PR that also sets `version` and the
`mcr.microsoft.com/playwright:v<version>-noble` image with its multi-platform index
digest (`docker buildx imagetools inspect <image>`, the top-level `Digest`), then
install the new Chromium locally (`node node_modules/@playwright/test/cli.js install
chromium`) for a native run (#3332).

A Dependabot PR for the Python base image (the `python:*-slim` tag of the
Dockerfile) that is closed unmerged always leaves a tracking issue, filed before
it is closed, naming the blocker and the next step; a hand-made bump of
a CI `python-version` (Dependabot does not raise those inputs) follows the same
rule. A closed bump without one left the runtime on Python 3.14 for about two
months after 3.15.0 (#4570, #4561). The orchestrator skill carries the rule for
whoever closes such a PR. Dependabot's pip updater picks its own Python
(`pyenv local`); after a runtime move read one "Check for updates" log (`gh run
view <id> --log`, the line "Dependabot is using Python version") to see which
Python it compiles `requirements.txt` and `requirements-dev.txt` with; the
Graphify lock is compiled by hand and out of scope.
