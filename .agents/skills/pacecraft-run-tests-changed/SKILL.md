---
name: pacecraft-run-tests-changed
description: Base skill. Run the local checks for a change - affected Python tests, compileall, the quality ratchet and, when JavaScript changed, the Node tests. Use before a commit or PR; not for the full suite or browser tests (pacecraft-browser-tests).
---

# Run the checks for a change

From the repository root:

```powershell
python scripts/check_changed.py [--base origin/develop] [--js] [--fix-format]
                                [--tests-since <sha>]
```

- `--tests-since <sha>` selects the Python and Node tests and the workflow
  lint from `<sha>...HEAD` only; `--fix-format` still uses `--base`, and
  compile and quality always cover the whole tree. Use it only after a green
  full run of this branch (its head as `<sha>`) for small follow-up commits.
  It refuses (exit 2) a `<sha>` that is `HEAD`, unknown or not an ancestor of
  `HEAD`, so after a rebase run without it. CI runs the full suite on every
  head (#3813).

- `--fix-format` formats the changed Python files (committed, staged,
  unstaged, new, against the base) with the ratchet's Ruff, naming them;
  `--format-only` stops (#4705).
  Unchanged files are never touched, even unformatted baselined ones; never run
  `ruff format` on a whole folder (#3382). A changed file with a format baseline
  entry is formatted only in its changed lines (`ruff format --range`), keeping
  its baseline entry valid (#3526).
- Runs `tests/run_tests.py --changed --base <base>`, `compileall`,
  `tools/quality_baseline.py` and, with `--js` or when the diff against the base
  touches a `.js`, `.cjs` or `.mjs` file, `node --test tests/*.cjs`.
- When the diff touches a workflow under `.github/workflows/`, an `actionlint`
  step lints the changed workflows with the pinned image and flags of
  `workflow-lint.yml` in Docker (#3377). Without Docker, or with its daemon
  down, it prints `unrun actionlint: <reason>` (exit code unchanged); report
  it as an unrun check.
- When the diff touches `openspec/`, a `specs` step runs
  `scripts/spec_validate.py`, the strict main-spec validation of CI's
  `ai-docs` job (#3880).
- The quality step uses this checkout's `node_modules` for ESLint, as the
  pre-push hook does: a worktree without `npm ci` fails here with the hint,
  not at the push (#2832).
- On Windows a wide selection takes about 30 minutes (docs/testing.md, #4482):
  run it in the background with a timeout of at least 2 hours
  (`timeout: 7200000`); the default 30 minutes kills it.
- Every step runs even after a failure. One line per step
  (`ok|FAILED <step> (<seconds>s)`), then each failed step's unittest `FAIL:`/`ERROR:`
  lines, last 20 lines and the path of a temporary file with its full output;
  read that file instead of rerunning a step.
- Exit 0: all passed. Exit 1: a step failed; fix it and rerun, never relax a
  check. Exit 2: unknown base ref or a tool (such as `node`) is missing.
- `ok tests` shows the selection line; when the selector falls back to the full
  suite, it names why and the step stops (CI runs it); `--full` runs it here
  (#3924).
