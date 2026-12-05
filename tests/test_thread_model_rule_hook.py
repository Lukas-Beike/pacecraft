"""The T3 thread launch hook enforces the configured model/effort rule."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HOOK = Path(__file__).resolve().parents[1] / "scripts/hooks/thread_model_rule.py"
RULE = HOOK.with_name("thread-model-rule.json")


def run_hook(payload, rule=None):
    with tempfile.TemporaryDirectory() as temp:
        hook = Path(temp) / HOOK.name
        hook.write_text(HOOK.read_text(encoding="utf-8"), encoding="utf-8")
        if rule is not None:
            hook.with_name(RULE.name).write_text(rule, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(hook)],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            check=False,
            timeout=30,
        )


def launch(model=None, effort=None, mode=None):
    selection = {}
    if model is not None:
        selection["model"] = model
    if effort is not None:
        selection["options"] = {"effort": effort}
    tool_input = (
        {"title": "t", "modelSelection": selection} if selection else {"title": "t"}
    )
    if mode is not None:
        tool_input["runtimeMode"] = mode
    return {"tool_name": "mcp__t3-code__t3_thread_launch", "tool_input": tool_input}


def rule_json(allowed, mode="full-access"):
    return json.dumps({"allowed": allowed, "runtimeMode": mode})


OPUS_LOW = rule_json({"opus": "low"})


def gemini(level, model="gemini-4-hydrogen", form="list", **more):
    """A launch of the Gemini provider: its effort option is `thought_level`."""
    named = {"thought_level": level, **more}
    options = (
        [{"id": key, "value": value} for key, value in named.items()]
        if form == "list"
        else named
    )
    return {
        "tool_name": "mcp__t3-code__t3_thread_launch",
        "tool_input": {
            "title": "t",
            "modelSelection": {"model": model, "options": options},
        },
    }


class ThreadModelRuleHookTests(unittest.TestCase):
    def test_repository_rule_is_opus_fable_sonnet_and_gemini_up_to_high(self):
        # Mechanical lanes run Sonnet at high (athlete decision 2026-11-16, #3753);
        # Gemini 4 Hydrogen is allowed up to high (athlete decision 2026-12-05, #4655).
        self.assertEqual(
            json.loads(RULE.read_text(encoding="utf-8")),
            {
                "allowed": {
                    "opus": "high",
                    "fable": "high",
                    "sonnet": "high",
                    "gemini-4-hydrogen": "high",
                },
                "runtimeMode": "full-access",
            },
        )
        rule = RULE.read_text(encoding="utf-8")
        for payload, code in (
            (launch("claude-fable-5-2", "high"), 0),
            (launch("claude-fable-5-2", "xhigh"), 2),
            (launch("claude-sonnet-5-5", "high"), 0),
            (launch("claude-sonnet-5-5", "xhigh"), 2),
            (launch("claude-haiku-5-5", "low"), 2),
            # Gemini 4 Hydrogen up to thought level high (#4655), in the list and
            # in the mapping form; above high, another Gemini model, an unknown
            # level, or a second option naming a higher one is refused.
            (gemini("high"), 0),
            (gemini("high", form="mapping"), 0),
            (gemini("medium"), 0),
            (gemini("xhigh"), 2),
            (gemini("xhigh", form="mapping"), 2),
            (gemini("max"), 2),
            (gemini("high", effort="xhigh"), 2),
            (gemini("low", effort="high"), 0),
            (gemini("high", model="gemini-4-flash"), 2),
            (gemini("extreme"), 2),
            # An empty level is refused, not a crash; the highest of several wins
            # in either order; a level above the cap under an id the hook does not
            # know is refused too, and an unrelated option value passes.
            (gemini(""), 2),
            (launch("claude-opus-5-5", ""), 2),
            (gemini("xhigh", effort="low"), 2),
            (gemini("high", thoughtLevel="xhigh"), 2),
            (gemini("high", thinking_level="MAX", form="mapping"), 2),
            (gemini("high", fastMode=False, thinking=True), 0),
            # No model named: the strictest limit applies to the level.
            (gemini("high", model=None), 0),
            (gemini("xhigh", model=None), 2),
        ):
            with self.subTest(payload=payload):
                self.assertEqual(run_hook(payload, rule).returncode, code)

    def test_matching_launch_is_allowed(self):
        for payload in (launch("claude-opus-5-5", "low"), launch(), launch("opus")):
            with self.subTest(payload=payload):
                self.assertEqual(run_hook(payload, OPUS_LOW).returncode, 0)

    def test_wrong_model_or_effort_is_rejected_with_the_rule(self):
        for payload in (
            launch("claude-sonnet-5-5", "low"),
            launch("claude-opus-5-5", "medium"),
            launch(effort="max"),
            launch(effort="high"),
        ):
            with self.subTest(payload=payload):
                result = run_hook(payload, OPUS_LOW)
                self.assertEqual(result.returncode, 2)
                self.assertIn("opus up to effort low", result.stderr)

    def test_create_threads_targets_are_checked(self):
        payload = {
            "tool_name": "mcp__t3-code__create_threads",
            "tool_input": {
                "threads": [
                    {"target": {"model": "claude-opus-5-5", "options": []}},
                    {
                        "target": {
                            "model": "claude-opus-5-5",
                            "options": [{"id": "effort", "value": "high"}],
                        }
                    },
                ]
            },
        }
        self.assertEqual(run_hook(payload, OPUS_LOW).returncode, 2)

    def test_an_off_scale_level_is_named_as_unknown_not_as_above_the_cap(self):
        rule = RULE.read_text(encoding="utf-8")
        empty = run_hook(gemini(""), rule)
        self.assertEqual(empty.returncode, 2)
        self.assertIn("not a known level", empty.stderr)
        high = run_hook(gemini("xhigh"), rule)
        self.assertIn("above the high cap", high.stderr)

    def test_delegated_and_reconfigured_threads_are_held_to_the_effort_cap_only(self):
        # #4666: no model list and no runtime mode for these two tools, so the L1
        # helpers (Haiku, Gemini Flash) and supervised children keep working.
        def delegate(model, options, mode="approval-required"):
            target = {"model": model, "options": options}
            return {
                "tool_name": "mcp__t3-code__delegate_task",
                "tool_input": {"task": "t", "target": target, "runtimeMode": mode},
            }

        def configure(model, options):
            return {
                "tool_name": "mcp__t3-code__t3_thread_configure",
                "tool_input": {"modelSelection": {"model": model, "options": options}},
            }

        rule = RULE.read_text(encoding="utf-8")

        def effort(level):
            return [{"id": "effort", "value": level}]

        def thought(level):
            return {"thought_level": level}

        for build in (delegate, configure):
            for model, options, code in (
                ("claude-haiku-5-5", effort("low"), 0),
                ("claude-haiku-5-5", effort("high"), 0),
                ("gemini-4-flash", thought("medium"), 0),
                ("gpt-6", effort("high"), 0),
                ("claude-haiku-5-5", None, 0),
                (None, [], 0),
                ("claude-haiku-5-5", effort("xhigh"), 2),
                ("claude-opus-5-5", effort("max"), 2),
                ("gemini-4-flash", thought("xhigh"), 2),
                ("claude-haiku-5-5", [{"id": "Reasoning", "value": "MAX"}], 2),
                ("claude-haiku-5-5", effort(""), 2),
                (None, thought("max"), 2),
                ("claude-haiku-5-5", [{"id": "mode", "value": "ultrathink"}], 2),
                # Padding around a level word does not hide it, under any id.
                ("claude-haiku-5-5", [{"id": "mode", "value": " xhigh "}], 2),
                ("claude-haiku-5-5", {"reasoningEffort": "\tMax\n"}, 2),
                ("claude-haiku-5-5", effort(" high "), 0),
            ):
                with self.subTest(tool=build.__name__, model=model, options=options):
                    result = run_hook(build(model, options), rule)
                    self.assertEqual(result.returncode, code, result.stderr)
                    if code:
                        # The cap-only text, not the lane models of a launch.
                        self.assertIn("may use any model", result.stderr)
                        self.assertNotIn("New threads must use", result.stderr)
                        if model == "claude-haiku-5-5" and "ultrathink" in str(options):
                            self.assertIn("above the high cap", result.stderr)
        # The plain calls carry no selection: a delegation without a target and a
        # read of a thread's configuration pass; a malformed selection is refused.
        for tool, tool_input, code in (
            ("delegate_task", {"task": "t"}, 0),
            ("t3_thread_configure", {}, 0),
            ("t3_thread_configure", {"threadId": "x"}, 0),
            ("delegate_task", {"task": "t", "target": "x"}, 2),
            ("t3_thread_configure", {"modelSelection": "x"}, 2),
        ):
            with self.subTest(tool=tool, tool_input=tool_input):
                payload = {
                    "tool_name": f"mcp__t3-code__{tool}",
                    "tool_input": tool_input,
                }
                result = run_hook(payload, rule)
                self.assertEqual(result.returncode, code, result.stderr)
        # A narrower runtime mode is the caller's own choice for a delegated child.
        self.assertEqual(
            run_hook(delegate("claude-haiku-5-5", None, mode="auto"), rule).returncode,
            0,
        )

    def test_project_defaults_the_agent_tool_and_malformed_options_hold_the_cap(self):
        # #4695: the project default every new thread inherits, the native
        # subagent tool's own `effort`, `ultracode`, and option shapes that hid a level.
        def project(tool, options):
            selection = {"model": "claude-sonnet-5-5", "options": options}
            return {
                "tool_name": f"mcp__t3-code__{tool}",
                "tool_input": {"title": "t", "defaultModelSelection": selection},
            }

        def agent(**parameters):
            return {"tool_name": "Agent", "tool_input": {"prompt": "p", **parameters}}

        rule = RULE.read_text(encoding="utf-8")
        cases = [
            (agent(), 0),
            (agent(effort="low"), 0),
            (agent(effort="high", model="haiku"), 0),
            (agent(effort="xhigh"), 2),
            (agent(effort="max"), 2),
            (agent(effort=""), 2),
            (agent(effort=" Max "), 2),
        ]
        for tool in ("t3_project_create", "t3_project_update"):
            cases += [
                (project(tool, [{"id": "effort", "value": "high"}]), 0),
                (project(tool, {"fastMode": True, "ultracode": False}), 0),
                (project(tool, [{"id": "effort", "value": "xhigh"}]), 2),
                (project(tool, {"thought_level": "max"}), 2),
                (project(tool, {"ultracode": True}), 2),
                (project(tool, [{"id": "ultracode", "value": "true"}]), 2),
            ]
        cases += [
            # Spellings of the level option, nesting and bare items are read too.
            (project("t3_project_update", {"reasoningEffort": "xhigh"}), 2),
            (project("t3_project_update", {"Thinking-Level": "ultrathink"}), 2),
            (project("t3_project_update", {"reasoningEffort": "high"}), 0),
            (project("t3_project_update", ["xhigh"]), 2),
            (project("t3_project_update", {"x": {"effort": "max"}}), 2),
            (
                project("t3_project_update", [{"x": [{"id": "mode", "value": "MAX"}]}]),
                2,
            ),
            (
                project(
                    "t3_project_update",
                    {
                        "a": {
                            "b": {
                                "c": {
                                    "d": {"e": {"f": {"g": {"h": {"i": {"j": "low"}}}}}}
                                }
                            }
                        }
                    },
                ),
                2,
            ),
            # A level given as a container is refused, whatever it holds.
            (project("t3_project_update", {"effort": {"value": "low"}}), 2),
            (project("t3_project_update", {"effort": ["low"]}), 2),
            (project("t3_project_update", {"ultracode": {"on": False}}), 2),
            # `ultracode` is on unless it is plainly false; other keys of an item count.
            (project("t3_project_update", {"ultracode": "yes"}), 2),
            (project("t3_project_update", {"ultracode": 1}), 2),
            (project("t3_project_update", {"ultracode": "False"}), 0),
            (
                project(
                    "t3_project_update", [{"id": "mode", "value": "x", "effort": "max"}]
                ),
                2,
            ),
        ]
        for payload, code in cases:
            with self.subTest(payload=payload):
                self.assertEqual(run_hook(payload, rule).returncode, code)
        # A project call without a default selection passes: nothing to cap.
        plain = {"tool_name": "mcp__t3-code__t3_project_update", "tool_input": {}}
        self.assertEqual(run_hook(plain, rule).returncode, 0)
        # The cap holds without the rule file; a launch still needs it.
        for broken in ("{", "[]"):
            self.assertEqual(run_hook(agent(effort="low"), broken).returncode, 0)
            self.assertEqual(run_hook(agent(effort="max"), broken).returncode, 2)
            self.assertEqual(run_hook(launch("opus"), broken).returncode, 2)

    def test_create_threads_checks_the_gemini_thought_level_of_every_target(self):
        def threads(*levels):
            return {
                "tool_name": "mcp__t3-code__create_threads",
                "tool_input": {
                    "threads": [
                        {
                            "target": {
                                "model": "gemini-4-hydrogen",
                                "options": [{"id": "thought_level", "value": level}],
                            }
                        }
                        for level in levels
                    ]
                },
            }

        rule = RULE.read_text(encoding="utf-8")
        self.assertEqual(run_hook(threads("high", "medium"), rule).returncode, 0)
        self.assertEqual(run_hook(threads("high", "xhigh"), rule).returncode, 2)

    def test_malformed_launch_input_fails_closed(self):
        for tool_input in ({"threads": ["x"]}, {"threads": [{"target": "x"}]}):
            with self.subTest(tool_input=tool_input):
                payload = {
                    "tool_name": "mcp__t3-code__create_threads",
                    "tool_input": tool_input,
                }
                result = run_hook(payload, OPUS_LOW)
                self.assertEqual(result.returncode, 2)
                self.assertIn("unreadable thread input", result.stderr)

    def test_missing_or_invalid_rule_fails_closed(self):
        for rule in (
            None,
            "{}",
            rule_json({"opus": "huge"}),
            json.dumps({"allowed": {"opus": "low"}}),
            rule_json({"opus": "low"}, ""),
            "not json",
        ):
            with self.subTest(rule=rule):
                result = run_hook(launch("claude-opus-5-5", "low"), rule)
                self.assertEqual(result.returncode, 2)
                self.assertIn("missing or invalid", result.stderr)

    def test_editing_the_rule_changes_the_result(self):
        payload = launch("claude-sonnet-5-5", "high")
        self.assertEqual(run_hook(payload, OPUS_LOW).returncode, 2)
        rule = rule_json({"sonnet": "high"})
        self.assertEqual(run_hook(payload, rule).returncode, 0)

    def test_effort_without_a_model_must_fit_the_strictest_limit(self):
        rule = rule_json({"opus": "low", "sonnet": "high"})
        self.assertEqual(run_hook(launch(effort="high"), rule).returncode, 2)
        self.assertEqual(run_hook(launch(effort="low"), rule).returncode, 0)
        self.assertEqual(
            run_hook(launch("claude-sonnet-5-5", "high"), rule).returncode, 0
        )

    def test_effort_above_high_stays_blocked_whatever_the_rule(self):
        rule = rule_json({"opus": "max"})
        result = run_hook(launch("claude-opus-5-5", "xhigh"), rule)
        self.assertEqual(result.returncode, 2)
        self.assertIn("above the high cap", result.stderr)

    def test_explicit_runtime_mode_must_be_the_configured_one(self):
        def created(*modes):
            threads = [
                {"title": "t"} if m is None else {"runtimeMode": m} for m in modes
            ]
            return {
                "tool_name": "mcp__t3-code__create_threads",
                "tool_input": {"threads": threads},
            }

        for payload, code in (
            (launch("claude-opus-5-5", "low", "full-access"), 0),
            (launch("claude-opus-5-5", "low"), 0),
            (launch(mode="auto"), 2),
            (launch(mode="approval-required"), 2),
            (launch(mode="auto-accept-edits"), 2),
            (created(None, "inherit", "full-access"), 0),
            (created("full-access", "auto"), 2),
        ):
            with self.subTest(payload=payload):
                result = run_hook(payload, OPUS_LOW)
                self.assertEqual(result.returncode, code)
                if code:
                    self.assertIn("runtime mode", result.stderr)


if __name__ == "__main__":
    unittest.main()
