# Development

## AI coding instructions

Keep shared policy in [AGENTS.md](../AGENTS.md) and its scoped files, PR review
criteria in [REVIEW.md](../REVIEW.md), and task workflows in the
[repository skill index](../.agents/skills/README.md). Load relevant workflows on
demand; keep deployment commands here. All project skills have one canonical
root, `.agents/skills/`; full review and `pr` were moved from the legacy `.codex/`
root without duplicate copies. No duplicate `CLAUDE.md` is needed.

Rules without exceptions are enforced, not just written down:
[`.claude/settings.json`](../.claude/settings.json) denies agent file access to any
`.env`/`.env.local` and to the `data/` directory of this checkout and the
primary checkout (its deny patterns still use the former repository name `ai-coach`). Before every shell command it runs
`scripts/hooks/guard_private_paths.py`, a tested text-matching safety net (not
a sandbox) that blocks clear `.env`, `data`, and Garmin token path forms with no
exceptions, so you run the Docker runbook commands that pass `.env` or mount
`data` yourself. It also blocks commands that merely mention such a path, such
as a commit message; pass that text through a file.
T3's secret folder may only be the `--password-file` value of `scripts/prod_diagnostics.py`, `prod_guards.py`, `prod_logs.py`,
`scripts/ui_walk.mjs` (fixed read-only walk), `scripts/ui_explore.mjs` (read-only
explorer of a JSON plan; it aborts every request but GET, HEAD, login and logout
and fails the run) and `scripts/post_release_actions.mjs` (#3758, #3913).
Importing or running `server.py` reads the checkout's and the data directory's
`.env` at import, so the hook also blocks a Python command that imports or runs
`server`, unless it sets `DATA_DIR` to a temporary directory and neither the
checkout root nor that directory holds a `.env` (#3076); tests set it through
their support module. Beside it,
`scripts/hooks/guard_destructive_git.py` blocks git commands that discard work
(`reset --hard`, `clean -f`, `branch -D`, `checkout .`, `restore .` and a force
push without `--force-with-lease`); normal and lease pushes stay allowed. It
also blocks `--no-verify`, `git add -A` or `.`, `gh pr merge --auto` without
`--squash`, `docker rm -v` and `ruff format` of a folder (#3923).
`scripts/hooks/guard_shell_backslashes.py` blocks Bash edits whose backslashes
the Windows shell tool collapses: a doubled backslash in a heredoc fed to an
interpreter or written to a file, or in `python -c`, `sed -i` and similar inline
edits; write such files and scripts with the Write or Edit tool.
`scripts/hooks/guard_inline_writes.py` blocks a Bash or PowerShell call whose
heredoc or `-c`/`-e`/`-Command` script writes a file (`write_text(`,
`open(..., 'w')`, `.write(`, `writeFile(`, `Set-Content`, `Out-File`), and a
`sed -i` or `perl -i` in-place edit, wherever the file is (a disguised name or
`$S -i` passes); read-only
scripts, scripts run by path, `cat > file <<EOF` and `tee` pass, and commit or PR
text that names these words belongs in `-F` or `--body-file` (#2723, #4568, #4699).
`scripts/hooks/guard_empty_body.py` blocks a `gh pr` or `gh issue` write whose
`--body-file` is empty or whose `--body` is empty, which would blank the public
text (#2954). One hook, `scripts/hooks/guard_shell.py`, runs these shell guards
and `guard_resolve_thread.py` in turn in a single Python process, so a loaded
machine does not time out five interpreter starts per command (#2982); a guard
that fails blocks the command, and each guard still runs on its own.
`.claude/agents/` defines the `explorer`, `implementer` and `reviewer` subagents
with the model and effort of the orchestration skill's tiers.
`scripts/hooks/thread_model_rule.py` blocks a T3 thread launch whose
model, effort or explicit runtime mode the rule in
`scripts/hooks/thread-model-rule.json` does not allow; an effort above `high` is
refused whatever the file says. The effort is the option `effort`, or
`thought_level` for Gemini 4 Hydrogen (allowed since 2026-12-05, #4655: such a
thread runs without the Claude Code hooks, so it gets bounded tasks and the
orchestrator arms its PRs). `delegate_task` and `t3_thread_configure` are held to
the effort cap only, with no model list and no runtime mode (#4666); so are
`t3_project_create` and `t3_project_update` (the default model selection every new
thread of the project inherits) and the native `Agent` tool's `effort` (#4695).
The `ultracode` option unless it is false, a level word above the cap under any
option id, a level given as a list or mapping and options nested too deeply to read
are refused. Not covered: the `Workflow` tool's subagent effort inside its script
and an agent definition's `effort:` frontmatter. After each `t3_thread_read`,
`scripts/hooks/orchestrator_question_flag.py` notes a lane item that was cut
off or an `ORCHESTRATOR:` question no later message answers.
The hooks in `.claude/settings.json` run in exec form (`python` with
`${CLAUDE_PROJECT_DIR}/scripts/...` as argument, no shell), so no host needs
PowerShell. They need Claude Code 2.1.295 or newer (exec form since 2.1.139,
`onFailure` since 2.1.295; an older client ignores `args` and `onFailure` and
would let every call through) and a `python` 3.14 or newer on `PATH`, on Windows
a real `python.exe`, not a `.cmd` or `.bat` shim. A host that has only
`python3` needs a `python` link or alias, as every script of this repository
does. The blocking hooks keep
`"onFailure": "block"`, so a missing `python` blocks the call (#4574).
`${CLAUDE_PROJECT_DIR}` is the directory the session started in.

Sessions default to `medium` effort (`effortLevel` in `.claude/settings.json`);
raise it with `/effort high` for tricky work. Agents may not go above `high`
without your approval. `/pr`, `/next-issue`, `/pacecraft-release-unraid`, and `/pacecraft-post-release-check` are user-only Claude Code
commands (`disable-model-invocation: true`); `/deliver-issue` is also model-invocable,
so agents deliver queued issues through it (#2274). All load the canonical
workflows in `.agents/skills/`.

To keep usage down, start a fresh session (`/clear`) for each unrelated task;
every turn re-sends the whole conversation. Check `/usage` occasionally to see
which skills and subagents earn their cost, and delete skills nobody loads.

The local [code-review skill](../.agents/skills/code-review/SKILL.md) adapts
Claude's review workflow for PRs and pre-push branch diffs. Agents read it
directly; the `pr` workflow requires no host-specific slash command.

The [orchestration skill](../.agents/skills/orchestrated-plan-implementation/SKILL.md)
decides per task whether delegating to subagents pays off; by default the main
model does the work. Delegated tasks use the skill's fixed tiers (models, effort
and thread rules) without a model question. Writers use isolated worktrees; the
main model reviews and integrates their branches.

The [retro skill](../.agents/skills/pacecraft-retro/SKILL.md) runs on request and
briefly after a `deliver-issue` run. It prefers removing or shortening
instructions; a new rule needs an observed failure that a hook or test cannot
prevent.

Coding tasks default to the repository's [Ponytail workflow](../.agents/skills/pacecraft-ponytail/SKILL.md)
in `full` mode: the smallest complete change, reusing existing code before adding
dependencies or abstractions. Any agent can read its Markdown directly;
the external Ponytail plugin is optional. Say `ponytail lite`, `ponytail full`,
`ponytail ultra`, or `stop ponytail` to change the session mode. Repository safety
rules and required checks still apply. This is instruction routing, not a CI gate.

For any coding agent, start in the task worktree and load root plus applicable
scoped AGENTS guidance. Identify the requested behavior, affected owner, and
acceptance check; select the relevant skill, implement the complete flow, inspect
the final diff, and run affected validation. Include final-state evidence and
unverified checks in the handoff. Source code and current workflow behavior take
precedence over remembered paths or stale operating assumptions.

## Local runtime on Windows

The athlete's own runtime runs in Docker ([setup](setup.md)); runtime data never
enters the image. Image builds and container validation of a change run only in
the PR's CI (#4539); agents build no image and start no container, and read a CI
failure from the run's logs and artifacts. Browser checks prefer the disposable
fixture in `.agents/skills/pacecraft-pwa-e2e/references/browser-validation.md`.

## Secret checks before Git pushes

Source reads, incoming prompts/provider data, and Graphify do not require a secret
scan. Outgoing Git objects are checked by `.githooks/pre-push`, which invokes
`python scripts/check_push_secrets.py`. It scans the lines the outgoing
commits add (so flagged lines already on the branch's base never block a push)
and commit/tag messages, including intermediate commits, in temporary storage and suppresses scanner payload output.
A finding, missing Sonar CLI, or scanner error blocks the push. Deleted refs need
no scan. After a clean scan the hook refuses a leftover merge-conflict marker (`<<<<<<<`,
`=======`, `>>>>>>>` or `|||||||`) in the lines each pushed tip adds against `origin/develop`
(`python scripts/check_conflict_markers.py --pushed`, which `scripts/check_changed.py` runs
for HEAD too; whitespace findings are left out, and a bare `=======` under a heading in a
Markdown or text file passes unless the file holds another marker, #4730), then runs CI's repository quality ratchet
(`python tools/quality_baseline.py`: mypy and Ruff, about 35 seconds
on Windows) on a clean export of HEAD; new findings block the push. It runs the
worktree's own Ruff and mypy, which `python scripts/prepare_worktree.py` installs
hash-locked into the git-ignored `.quality-tools/` (format with
`.quality-tools/bin/ruff`; its `bin/mypy` script runs as is on Linux and macOS, #4714), so worktrees on different tool pins no longer reset one
shared version (#3217); without that directory, as in CI, it uses the
interpreter's tools and says so. A Python
file `ruff format --check` would rewrite is a `format` finding (#3061): the
files unformatted when the check arrived are baseline debt, and a push that
leaves a formatted file unformatted is new. The check never rewrites a file;
format the files you change with `ruff format <files>`. Ruff's
executable-bit rules (`EXE001` shebang on a non-executable file, `EXE002`
executable file without a shebang) need a file mode Windows lacks, so there
the ratchet reports them itself from the git modes: the index in a working
tree, the clone's HEAD (`PACECRAFT_GIT_ROOT`) in the pre-push export (#3091).
Make a script executable with `git update-index --chmod=+x <file>`. It records
the word count of every `AGENTS.md` and skill `SKILL.md` (words, not lines: a
21-line skill held 1,027 words; #4290): a file that grows is a new finding, one that
shrank is removed from the baseline by `python tools/quality_baseline.py --prune`,
which removes obsolete entries and lowers sizes and records nothing new (#3925). The same ratchet reports a function above Sonar's cognitive complexity 15 (rule
`python:S3776`) as a `cognitive` finding named by function, not score, and a
conditional expression nested in another (`python:S3358`, #3271), and a
string literal used three times in one file (`python:S1192`, with
sonar-python's exclusions: under 5 characters, word-like, formatting or colour
literals, docstrings, f-strings, decorators, annotations, and files named
`test*`; #3381). The patterns of `re` calls go through `eslint-plugin-sonarjs`'s
`super-linear-regex` (`python:S8786`, an `eslint` finding, #3381) and
`regex-complexity` (`python:S5843`, #3792). Ruff's
`PLR0913` reports a function with more than 13 parameters, `self` not
counted, as Sonar's `python:S107` does (#3316). It
reports a selector list repeated in the same at-rule context of `public/*.css`
(Sonar's `css:S4666`, Stylelint `no-duplicate-selectors`) as a `css` finding,
since CI's Sonar gate otherwise is the first to see it (#3077). It
also checks the JavaScript Sonar analyzes (`public/*.js`, the `scripts/` and
`tools/` modules, the `e2e/` specs, `tests/*.cjs` and the root `*.cjs`, #3058)
for Sonar's cognitive complexity above 15 (S3776), nested ternaries (S3358),
nested template literals (S4624, #3271), super-linear regular expressions
(S8786), too complex ones (S5843, #3792) and commands found through `PATH`
(S4036, #3381) through
`eslint-plugin-sonarjs`; Sonar's
Set-membership rule (S7776) needs `eslint-plugin-unicorn`, which this repository
does not install, so it stays Sonar-only. It checks the page scripts for
identifiers declared nowhere (ESLint `no-undef`, #3016): page scripts may use
the browser globals and the names any page script declares in the shared
global scope or on `globalThis`, derived from `public/`; the service worker
only its own globals; only a file with the Node-test export guard
(`typeof module !== "undefined"`) may use `module`. It uses the
clone's `node_modules` (`npm ci`). In the pre-push hook and in
`scripts/check_changed.py` a clone without ESLint fails the ratchet (run
`npm ci`, #2832); CI's `quality` job runs `npm ci` first (#4718), and a run
without `node_modules` prints that it skipped the check. A `NOSONAR` comment on
the reported line suppresses a finding as it does in Sonar. Beside the ratchet, in the same
export, `python scripts/regenerate_docs.py --check` reruns the generators of
`docs/performance-methods/`, `docs/api-routes.md`, `docs/kv-catalogue.md` and
`docs/view-catalogue.md`, `docs/coach-tool-coverage.md` and
`openspec/COACH_TOOLS.md`
and blocks a push whose committed copies are stale (#2949, #4714; it needs the
clone's `node_modules` and adds no wall time). Run
`python scripts/regenerate_docs.py` to rewrite them. On a host that runs only
focused tests, `python scripts/check_changed.py --guards` runs that check and
the cheap repository-wide guard modules in about a minute (#4714). Also beside the ratchet,
the fast architecture guards run on the same export (#3071): provider coupling,
package layering and the server composition, module and ownership tests, about
half a minute without a database. A failure blocks the push with the guard's
finding. Do not use `--no-verify`.

Enable the hook in each clone (the relative path also works in its worktrees):

```powershell
git config core.hooksPath .githooks
```

For a one-off push without changing clone configuration, use
`git -c core.hooksPath=.githooks push <remote> <branch>`.
