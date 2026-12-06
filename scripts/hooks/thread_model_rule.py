"""Claude Code PreToolUse hook: new T3 threads follow the athlete's model/effort rule.

The rule lives in thread-model-rule.json next to this file: "allowed" maps a
model name fragment (case-insensitive, e.g. "opus") to the highest effort
allowed for it. Edit that file to change the rule; no code change is needed.
Effort above "high" is never allowed without the athlete's explicit approval,
whatever the file says; the effort is the option `effort` (Claude),
`thought_level` (Gemini), `reasoningEffort` or `thinking_level`. Gemini 4 Hydrogen
lanes are allowed since the athlete's decision of 2026-12-05 (#4655); they run
without this and the other Claude Code hooks, so only bounded tasks and PRs the
orchestrator arms after reading the diff belong there.

`delegate_task` and `t3_thread_configure` are checked against the effort cap only
(#4666): no model list, no runtime mode, so the helper models of the orchestration
skill keep working; so are `t3_project_create` and `t3_project_update` (the
project's default selection) and the native `Agent` tool's `effort` (#4695).
Residuals not covered: a thread launched with an allowed model can be
reconfigured to another model up to the cap; the `Workflow` tool sets subagent
effort inside its script text; an agent definition's `effort:` frontmatter.

A launch that inherits the model or effort is checked only on the parts it sets.
"runtimeMode" names the only mode a launch may set explicitly, so a lane can
message the full-access orchestrator (#3753); an omitted or "inherit" mode passes.
Exit code 2 blocks the call and returns the message.
"""

import json
import re
import sys
from pathlib import Path

RULE_FILE = Path(__file__).with_name("thread-model-rule.json")
EFFORTS = ("low", "medium", "high", "xhigh", "max")
# The option ids that carry a level, compared lowercase without any character
# that is not a letter or digit: `effort` (Claude), `thought_level` (Gemini),
# `reasoningEffort`, `thinking_level`.
EFFORT_OPTIONS = ("effort", "thoughtlevel", "reasoningeffort", "thinkinglevel")
CAP = "high"
# Level words refused under any option id: above the cap, Claude's `ultrathink`,
# an `ultracode` option switched on, a level given as a container and an
# over-deep structure (the last three are marked with these words).
ABOVE_CAP = (
    *EFFORTS[EFFORTS.index(CAP) + 1 :],
    "ultrathink",
    "ultracode",
    "nested-too-deeply",
)
MAX_DEPTH = 8
NOT_A_LEVEL = "container-instead-of-a-level"
# Where each cap-only tool keeps the selection whose `options` it is held to.
CAP_ONLY_SELECTIONS = (
    ("t3_thread_configure", "modelSelection"),
    ("delegate_task", "target"),
    ("t3_project_create", "defaultModelSelection"),
    ("t3_project_update", "defaultModelSelection"),
)


def load_rule(path=RULE_FILE):
    """Return ({model fragment: max effort}, the allowed explicit runtime mode)."""
    data = json.loads(path.read_text(encoding="utf-8"))
    rule, mode = data["allowed"], data["runtimeMode"]
    if not rule or not all(
        isinstance(model, str) and model and effort in EFFORTS
        for model, effort in rule.items()
    ):
        raise ValueError("allowed must map model fragments to an effort level")
    if not isinstance(mode, str) or not mode:
        raise ValueError("runtimeMode must name a mode")
    return {model.lower(): effort for model, effort in rule.items()}, mode


def _key(name):
    return re.sub(r"[^a-z0-9]", "", str(name).lower())


def _pairs(options, name=None, depth=0):
    """(option id, value) of every leaf, through mappings, lists, `{id, value}`
    items (their other keys too) and nesting, so a malformed container cannot
    hide a level word. A container under a level id and anything past MAX_DEPTH
    is yielded as a marker word and refused."""
    containers = (dict, list)
    if depth > MAX_DEPTH:
        yield name, "nested-too-deeply"
    elif isinstance(options, containers) and _key(name) in (
        *EFFORT_OPTIONS,
        "ultracode",
    ):
        yield name, NOT_A_LEVEL
    elif isinstance(options, dict):
        for key, value in options.items():
            yield from _pairs(value, key, depth + 1)
    elif isinstance(options, list):
        for item in options:
            if isinstance(item, dict) and "id" in item and "value" in item:
                yield from _pairs(item["value"], item["id"], depth + 1)
                rest = {k: v for k, v in item.items() if k not in ("id", "value")}
                yield from _pairs(rest, name, depth + 1)
            else:
                yield from _pairs(item, name, depth + 1)
    else:
        yield name, options


def _effort(options):
    """The effort a call asks for, from the options. The highest level named by an
    effort option counts; a word outside the scale is returned as it stands and
    refused. The level words above the cap (`xhigh`, `max`, `ultrathink`) count
    under any other id too, and so does the `ultracode` option unless it is
    false, so a spelling this hook does not know cannot carry them past the cap;
    other values under unknown ids are not read as levels."""
    levels = []
    for name, value in _pairs(options):
        if value is None:
            continue
        word = str(value).strip().lower()
        key = _key(name)
        if key == "ultracode" and word != "false":
            word = "ultracode"
        if key in EFFORT_OPTIONS or word in (*ABOVE_CAP, NOT_A_LEVEL):
            levels.append(word)
    unknown = next((level for level in levels if level not in EFFORTS), None)
    return (
        unknown if unknown is not None else max(levels, key=EFFORTS.index, default=None)
    )


def _launch(selection, runtime_mode):
    selection = selection or {}
    return selection.get("model"), _effort(selection.get("options")), runtime_mode


def requested(tool_name, tool_input):
    """Yield (model, effort, runtime mode, cap only) for each thread the call
    would start or change. Delegated and reconfigured threads, project defaults and
    the native subagent tool are held to the effort cap only (#4666, #4695): the
    helpers the orchestration skill prescribes, such as Haiku or Gemini Flash,
    are not lane models."""
    if tool_name.endswith("t3_thread_launch"):
        yield (
            *_launch(tool_input.get("modelSelection"), tool_input.get("runtimeMode")),
            False,
        )
    elif tool_name.endswith("create_threads"):
        for thread in tool_input.get("threads") or []:
            target = (thread or {}).get("target")
            yield (*_launch(target, (thread or {}).get("runtimeMode")), False)
    elif tool_name == "Agent":
        yield None, _effort({"effort": tool_input.get("effort")}), None, True
    else:
        for suffix, field in CAP_ONLY_SELECTIONS:
            if tool_name.endswith(suffix):
                selection = tool_input.get(field) or {}
                yield None, _effort(selection.get("options")), None, True


def cap_violation(effort):
    """The effort rule every model and every tool shares."""
    if effort in ABOVE_CAP:
        return f"effort {effort} is above the {CAP} cap"
    if effort is not None and effort not in EFFORTS:
        return (
            f"effort {effort!r} is not a known level (use one of {', '.join(EFFORTS)})"
        )
    return None


def violation(model, effort, rule, mode=None, allowed_mode=None):
    if mode not in (None, "inherit", allowed_mode):
        return f"runtime mode {mode} is not allowed (use {allowed_mode} or inherit)"
    if problem := cap_violation(effort):
        return problem
    if model is None:
        # The inherited model is unknown: the effort must fit every allowed
        # model's limit, so the strictest one applies.
        limit = min(rule.values(), key=EFFORTS.index)
        if effort is not None and EFFORTS.index(effort) > EFFORTS.index(limit):
            return f"effort {effort} is above {limit} for any allowed model"
        return None
    limit = next((rule[key] for key in rule if key in str(model).lower()), None)
    if limit is None:
        return f"model {model} is not allowed"
    if effort is not None and EFFORTS.index(effort) > EFFORTS.index(limit):
        return f"effort {effort} is above {limit} for {model}"
    return None


def main(rule_file=RULE_FILE):
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8-sig"))
    except ValueError:
        print("Blocked: unreadable hook input.", file=sys.stderr)
        return 2
    try:
        threads = list(
            requested(
                str(payload.get("tool_name") or ""), payload.get("tool_input") or {}
            )
        )
    except AttributeError, TypeError:
        print("Blocked: unreadable thread input.", file=sys.stderr)
        return 2
    rule, allowed_mode, text = {}, None, ""
    if any(not cap_only for *_, cap_only in threads):
        # Only a launch needs the rule file; the cap holds without it.
        try:
            rule, allowed_mode = load_rule(rule_file)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as error:
            print(
                f"Blocked: thread model rule {rule_file.name} is missing or invalid ({error}).",
                file=sys.stderr,
            )
            return 2
        text = ", ".join(
            f"{model} up to effort {effort}" for model, effort in rule.items()
        )
        text += f"; runtime mode {allowed_mode} or inherited"
    for model, effort, mode, cap_only in threads:
        problem = (
            cap_violation(effort)
            if cap_only
            else violation(model, effort, rule, mode, allowed_mode)
        )
        if problem:
            rule_text = (
                f"Delegated, reconfigured and subagent calls and project defaults may use any model, effort at most {CAP}"
                if cap_only
                else f"New threads must use: {text}"
            )
            print(
                f"Blocked: {problem}. {rule_text} (scripts/hooks/{rule_file.name}).",
                file=sys.stderr,
            )
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
