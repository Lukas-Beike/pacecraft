import io
import tokenize
import unittest
from pathlib import Path

from backend.athlete.profile import DEFAULT_PROFILE
from backend.coach.tool_schemas import build_structured_tool_schemas

ROOT = Path(__file__).resolve().parents[1]


def _tools():
    return {
        tool["name"]: tool for tool in build_structured_tool_schemas(default_profile={})
    }


def _nested_objects(node, path=""):
    if isinstance(node, dict):
        if node.get("type") == "object" and "properties" in node and path:
            yield path, node
        for key, value in node.items():
            yield from _nested_objects(value, f"{path}.{key}" if path else key)
    elif isinstance(node, list):
        for index, value in enumerate(node):
            yield from _nested_objects(value, f"{path}[{index}]")


class CoachToolSchemaTests(unittest.TestCase):
    def test_nutrition_tools_take_a_volume_and_a_session_link(self):
        # #4912 (partly reversing #4866): a logged meal may name a session slot
        # and a Garmin activity; a saved meal never does.
        save = _tools()["save_nutrition_entry"]["parameters"]["properties"]["payload"]
        update = _tools()["update_nutrition_entry"]["parameters"]["properties"][
            "changes"
        ]
        template = _tools()["log_nutrition_template"]["parameters"]["properties"]
        for properties in (save["properties"], update["properties"]):
            with self.subTest(properties=sorted(properties)[:3]):
                self.assertIn("volume_ml", properties)
                self.assertEqual(["string", "null"], properties["session_id"]["type"])
                self.assertIn("during_session", properties["meal_type"]["enum"])
        self.assertIn("volume_ml", template)
        self.assertNotIn("session_id", template)
        self.assertNotIn("meal_type", template)
        self.assertEqual(0, template["cooked_g"]["exclusiveMinimum"])
        saved = _tools()["save_nutrition_template"]["parameters"]["properties"]
        pot = saved["payload"]["properties"]["cooked_weight_g"]
        self.assertEqual((["number", "null"], 50000), (pot["type"], pot["maximum"]))
        self.assertEqual(10000, save["properties"]["volume_ml"]["maximum"])

    def test_the_profile_tool_offers_no_weight_or_body_fat(self):
        # #3640: Körper owns them.
        tools = build_structured_tool_schemas(default_profile=DEFAULT_PROFILE)
        update = next(tool for tool in tools if tool["name"] == "update_profile")
        change = update["parameters"]["properties"]["changes"]
        fields = change["items"]["properties"]["field"]["enum"]
        self.assertNotIn("weight_kg", fields)
        self.assertNotIn("body_fat_pct", fields)
        self.assertIn("height_cm", fields)
        self.assertEqual(len(fields), change["maxItems"])

    def test_schema_texts_take_an_apostrophe_without_escaping(self):
        # #3750: a single-quoted literal (the formatter keeps one only where
        # the text holds double quotes) broke the module on every apostrophe an
        # edit added; such texts are triple-quoted. f-strings count too.
        source = (ROOT / "backend" / "coach" / "tool_schemas.py").read_text(
            encoding="utf-8"
        )
        opening = {tokenize.STRING, getattr(tokenize, "FSTRING_START", tokenize.STRING)}
        single = [
            token.start[0]
            for token in tokenize.generate_tokens(io.StringIO(source).readline)
            if token.type in opening and token.string.lstrip("rRbBuUfF").startswith("'")
        ]
        self.assertEqual([], single)

    def test_energy_read_names_the_formula_body_fat_source(self):
        # #3419: the formula rows' body fat comes from skinfolds, an entered
        # value, a device or the profile (#3362, #3402), named in ``body``.
        tool = _tools()["read_nutrition"]
        energy = tool["parameters"]["properties"]["energy"]["description"]
        self.assertNotIn("from skinfold lean mass", energy)
        for source in ("skinfold", "entered", "device", "profile"):
            self.assertIn(source, energy)
        self.assertIn("body.label", energy)
        # #3618 item 6: the Verlauf parts of the read say what they mean.
        for field in ("deficit", "fit_scale", "goal", "wellness"):
            with self.subTest(field=field):
                self.assertRegex(energy, rf"\b{field} (is|holds)\b")
        self.assertIn("unflagged.end", energy)

    def test_energy_labels_use_the_diary_names_everywhere(self):
        # #3703: "Schritte & Treppen", "Übriger Alltag" (the learned term),
        # "übriger Alltag" (the own residual) and "Offene Kalorien" replace the
        # old names in the cards and in the Coach's description of the read.
        energy = _tools()["read_nutrition"]["parameters"]["properties"]["energy"][
            "description"
        ]
        for name in (
            "Schritte & Treppen",
            "Übriger Alltag",
            "übriger Alltag",
            "Offene Kalorien",
        ):
            with self.subTest(name=name):
                self.assertIn(name, energy)
        old = ("gelernter Alltag", "nicht erfasster Alltag", "Heute noch essen")
        sources = [
            ROOT / "backend/coach/tool_schemas.py",
            *(ROOT / "public").glob("*.js"),
            *(ROOT / "public").glob("*.css"),
            ROOT / "public/index.html",
        ]
        for path in sources:
            text = path.read_text(encoding="utf-8").lower()
            for phrase in old:
                with self.subTest(path=path.name, phrase=phrase):
                    self.assertNotIn(phrase.lower(), text)

    def test_read_coach_context_promises_no_further_tools(self):
        # #4288 C5: the turn's tools are sent up front (all, or read-only in an
        # advisory run); reading context unlocks none.
        description = _tools()["read_coach_context"]["description"]
        self.assertIn("it enables no further tools", description)
        self.assertNotIn("enable remaining tools", description)

    def test_nested_object_schemas_reject_unknown_keys(self):
        open_objects = [
            f"{name}.{path}"
            for name, tool in _tools().items()
            for path, node in _nested_objects(tool["parameters"])
            if node.get("additionalProperties") is not False
        ]
        self.assertEqual(open_objects, [])

    def test_read_limits_declare_server_clamp_bounds(self):
        tools = _tools()
        expected = {
            ("list_change_history", "limit"): {"minimum": 1, "maximum": 500},
        }
        for (name, key), bounds in expected.items():
            prop = tools[name]["parameters"]["properties"][key]
            for bound, value in bounds.items():
                with self.subTest(tool=name, key=key, bound=bound):
                    self.assertEqual(prop.get(bound), value)

    def test_refresh_days_allow_all_days_or_bounded_window(self):
        days = _tools()["start_provider_refresh"]["parameters"]["properties"]["days"]
        self.assertEqual(
            days["anyOf"],
            [
                {"type": "integer", "enum": [-1]},
                {"type": "integer", "minimum": 1, "maximum": 365},
            ],
        )
        self.assertIn("Set to 30", days["description"])


if __name__ == "__main__":
    unittest.main()
