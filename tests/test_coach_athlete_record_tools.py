"""Focused authorization and dispatch tests for local Coach record tools."""

from __future__ import annotations

import unittest
from datetime import date
from unittest.mock import Mock

from support import temp_database

from backend.athlete.body_entry import BODY_FAT_ENTRY, WEIGHT_ENTRY, BodyEntryService
from backend.coach.athlete_record_tools import CoachAthleteRecordToolService
from backend.coach.dialogue_action import CoachDialogueActionService
from backend.errors import AppError


class CoachAthleteRecordToolServiceTests(unittest.TestCase):
    def setUp(self):
        self.nutrition = Mock()
        self.service = CoachAthleteRecordToolService(self.nutrition, self.nutrition)

    def test_the_nutrition_entry_tools_preserve_response_shapes(self):
        self.nutrition.log_meal.return_value = {"id": "nut-1", "meal_type": "lunch"}
        self.nutrition.delete_meal.return_value = {"status": "deleted", "id": "nut-1"}
        cases = (
            (
                "save_nutrition_entry",
                {"payload": {"description": "Oatmeal", "kcal": 450}},
                "local_nutrition",
            ),
            ("delete_nutrition_entry", {"id": "nut-1"}, "local_nutrition"),
        )
        expected = {
            "save_nutrition_entry": {
                "ok": True,
                "entry": {"id": "nut-1", "meal_type": "lunch"},
            },
            "delete_nutrition_entry": {"ok": True, "status": "deleted", "id": "nut-1"},
        }
        for name, arguments, scope in cases:
            with self.subTest(name=name):
                result = self.service.execute(
                    name,
                    arguments,
                    {"operation": name, "authorization_scope": [scope]},
                )
                self.assertEqual(result, expected[name])

        self.assertEqual(self.service.execute("other", {}, {}), None)
        self.nutrition.log_meal.assert_called_once_with(
            {"description": "Oatmeal", "kcal": 450}
        )
        self.nutrition.delete_meal.assert_called_once_with("nut-1")

    def test_the_body_tools_record_through_the_koerper_entries(self):
        # #3640: weight and body fat left the profile; the Coach records them as
        # Körper entries, with the dialogs' Garmin and Wahoo writes.
        manager = temp_database(self, schema=True)
        pushed: list[tuple[str, date]] = []

        def entries(kind):
            return BodyEntryService(
                manager,
                now=lambda: "2026-11-19T10:00:00+00:00",
                today=lambda: date(2026, 11, 19),
                entry=BODY_FAT_ENTRY if kind == "body_fat" else WEIGHT_ENTRY,
                on_change=lambda day: pushed.append((kind, day)) or "scheduled",
            )

        service = CoachAthleteRecordToolService(body_entries=entries)

        def run(name, arguments, scope="local_body"):
            return service.execute(
                name, arguments, {"operation": name, "authorization_scope": [scope]}
            )

        saved = run(
            "save_body_entry", {"kind": "weight", "date": "2026-11-18", "value": 80.4}
        )
        self.assertEqual(
            {"ok": True, "stored_locally": True, "kind": "weight",
             "date": "2026-11-18", "value": 80.4, "remote": "scheduled"},
            saved,
        )  # fmt: skip
        run(
            "save_body_entry", {"kind": "body_fat", "date": "2026-11-18", "value": 14.5}
        )
        # An existing day's value changes only on an explicit replace.
        with self.assertRaises(AppError) as exists:
            run(
                "save_body_entry", {"kind": "weight", "date": "2026-11-18", "value": 80}
            )
        self.assertEqual((409, "body_entry_exists"),
                         (exists.exception.status, exists.exception.reason))  # fmt: skip
        run(
            "save_body_entry",
            {"kind": "weight", "date": "2026-11-18", "value": 80, "replace": True},
        )
        self.assertEqual(
            [("weight", date(2026, 11, 18)), ("body_fat", date(2026, 11, 18)),
             ("weight", date(2026, 11, 18))],
            pushed,
        )  # fmt: skip
        # Scope, kind and authorization are checked before any write.
        for name, arguments, scope in (
            ("save_body_entry", {"kind": "weight", "date": "2026-11-17", "value": 80}, "local_profile"),
            ("save_body_entry", {"kind": "height", "date": "2026-11-17", "value": 180}, "local_body"),
        ):  # fmt: skip
            with self.subTest(arguments=arguments), self.assertRaises(AppError):
                run(name, arguments, scope)
        self.assertEqual(3, len(pushed))

    def test_the_product_tools_refuse_without_scope_or_action(self):
        # #3958: authorization, scope and the action are checked before any
        # product, clean-up or re-check is reached.
        cleanup = Mock()
        service = CoachAthleteRecordToolService(
            self.nutrition, self.nutrition,
            nutrition_services=Mock(product_cleanup=lambda: cleanup),
        )  # fmt: skip
        for name, payload, operation, scope, status in (
            ("manage_nutrition_products", {"action": "archive", "id": "p"}, "save_nutrition_entry", "local_nutrition", 403),
            ("manage_nutrition_products", {"action": "cleanup", "days": 90}, "manage_nutrition_products", "local_profile", 403),
            ("manage_nutrition_products", {"action": "delete", "id": "p"}, "manage_nutrition_products", "local_nutrition", 400),
        ):  # fmt: skip
            with self.subTest(name=name, payload=payload, operation=operation):
                with self.assertRaises(AppError) as refused:
                    service.execute(
                        name,
                        {"payload": payload},
                        {"operation": operation, "authorization_scope": [scope]},
                    )
                self.assertEqual(status, refused.exception.status)
        self.assertEqual([], self.nutrition.method_calls)
        self.assertEqual([], cleanup.method_calls)

    def test_operation_and_scope_denials_block_each_tool(self):
        cases = (
            (
                "save_nutrition_entry",
                {"payload": {}},
                "local_nutrition",
                "Die strukturierte Coach-Autorisierung erlaubt diesen Ernährungseintrag nicht.",
            ),
            (
                "delete_nutrition_entry",
                {"id": "nut-1"},
                "local_nutrition",
                "Die strukturierte Coach-Autorisierung erlaubt das Löschen dieses Eintrags nicht.",
            ),
        )
        for name, arguments, scope, operation_message in cases:
            with (
                self.subTest(name=name, denied="operation"),
                self.assertRaises(AppError) as raised,
            ):
                self.service.execute(name, arguments, {"authorization_scope": [scope]})
            self.assertEqual(raised.exception.status, 403)
            self.assertEqual(raised.exception.reason, "intent_scope_denied")
            self.assertEqual(raised.exception.message, operation_message)
            with (
                self.subTest(name=name, denied="scope"),
                self.assertRaises(AppError) as raised,
            ):
                self.service.execute(name, arguments, {"operation": name})
            self.assertEqual(raised.exception.status, 403)
            self.assertEqual(raised.exception.reason, "intent_scope_denied")
            self.assertEqual(
                raised.exception.message,
                "Die strukturierte Coach-Autorisierung umfasst dieses Objekt nicht.",
            )

    def test_meal_template_tools_require_operation_and_nutrition_scope(self):
        for name in (
            "save_nutrition_template",
            "log_nutrition_template",
            "delete_nutrition_template",
        ):
            for intent in (
                {"operation": name},
                {"authorization_scope": ["local_nutrition"]},
            ):
                with (
                    self.subTest(name=name, intent=intent),
                    self.assertRaises(AppError) as raised,
                ):
                    self.service.execute(name, {}, intent)
                self.assertEqual(raised.exception.status, 403)
        self.nutrition.save_template.assert_not_called()
        self.nutrition.log_template.assert_not_called()
        self.nutrition.delete_template.assert_not_called()

    def test_log_template_passes_cooked_grams_and_portions_unchanged(self):
        self.nutrition.log_template.return_value = {"id": "entry-1"}
        intent = {
            "operation": "log_nutrition_template",
            "authorization_scope": ["local_nutrition"],
        }
        for arguments, portions, cooked in (
            ({"id": "template-1", "cooked_g": 350}, None, 350),
            ({"id": "template-1", "portions": 0.25}, 0.25, None),
        ):
            with self.subTest(arguments=arguments):
                self.service.execute("log_nutrition_template", arguments, intent)
                args, kwargs = self.nutrition.log_template.call_args
                self.assertEqual(("template-1", portions), args)
                self.assertEqual(cooked, kwargs["cooked_g"])

    def test_existing_template_save_requires_its_template_scope(self):
        self.nutrition.save_template.return_value = {"id": "template-1"}
        with self.assertRaises(AppError) as raised:
            self.service.execute(
                "save_nutrition_template",
                {"payload": {"id": "template-1", "name": "Meal"}},
                {
                    "operation": "save_nutrition_template",
                    "authorization_scope": ["local_nutrition"],
                },
            )
        self.assertEqual(raised.exception.reason, "intent_scope_denied")
        self.nutrition.save_template.assert_not_called()

        result = self.service.execute(
            "save_nutrition_template",
            {"payload": {"id": "template-1", "name": "Meal"}},
            {
                "operation": "save_nutrition_template",
                "authorization_scope": [
                    "local_nutrition",
                    "nutrition_template:template-1",
                ],
            },
        )
        self.assertEqual(result, {"ok": True, "template": {"id": "template-1"}})
        self.nutrition.save_template.assert_called_once_with(
            {"id": "template-1", "name": "Meal"}
        )

    def test_template_update_needs_only_its_template_scope(self):
        self.nutrition.save_template.return_value = {"id": "template-1"}
        intent = {
            "operation": "save_nutrition_template",
            "authorization_scope": ["nutrition_template:template-1"],
        }
        result = self.service.execute(
            "save_nutrition_template",
            {"payload": {"id": "template-1", "name": "Meal"}},
            intent,
        )
        self.assertEqual(result, {"ok": True, "template": {"id": "template-1"}})
        CoachDialogueActionService._apply_nutrition_object_scope(
            "save_nutrition_template",
            {"payload": {"id": "template-1"}},
            intent,
        )
        with self.assertRaises(AppError):
            self.service.execute(
                "save_nutrition_template",
                {"payload": {"name": "Meal"}},
                intent,
            )

    def test_new_template_save_stays_within_local_nutrition_scope(self):
        self.nutrition.save_template.return_value = {"id": "template-2"}
        self.service.execute(
            "save_nutrition_template",
            {"payload": {"name": "Meal"}},
            {
                "operation": "save_nutrition_template",
                "authorization_scope": ["local_nutrition"],
            },
        )
        self.nutrition.save_template.assert_called_once_with(
            {"name": "Meal", "source": "coach"}
        )

    def test_dialogue_template_save_with_id_requires_template_token(self):
        with self.assertRaises(AppError) as raised:
            CoachDialogueActionService._apply_nutrition_object_scope(
                "save_nutrition_template",
                {"payload": {"id": "template-1"}},
                {"authorization_scope": ["local_nutrition"]},
            )
        self.assertEqual(raised.exception.reason, "intent_scope_denied")
        CoachDialogueActionService._apply_nutrition_object_scope(
            "save_nutrition_template",
            {"payload": {"id": "template-1"}},
            {
                "authorization_scope": [
                    "local_nutrition",
                    "nutrition_template:template-1",
                ]
            },
        )
        CoachDialogueActionService._apply_nutrition_object_scope(
            "save_nutrition_template",
            {"payload": {"name": "Meal"}},
            {"authorization_scope": ["local_nutrition"]},
        )

    def test_product_scope_only_authorizes_product_save(self):
        self.nutrition.product_catalog.save_product.return_value = {"id": "product-1"}
        result = self.service.execute(
            "save_nutrition_product",
            {"payload": {"name": "Synthetic product"}},
            {
                "operation": "save_nutrition_product",
                "authorization_scope": ["local_nutrition_product"],
            },
        )
        self.assertEqual(result, {"ok": True, "product": {"id": "product-1"}})
        self.nutrition.product_catalog.save_product.assert_called_once_with(
            {"name": "Synthetic product"}
        )

        for name, arguments in (
            ("save_nutrition_entry", {"payload": {"description": "Lunch"}}),
            ("update_nutrition_entry", {"id": "entry-1", "changes": {}}),
            ("delete_nutrition_entry", {"id": "entry-1"}),
            ("save_nutrition_template", {"payload": {"name": "Meal"}}),
            ("log_nutrition_template", {"id": "template-1"}),
            ("delete_nutrition_template", {"id": "template-1"}),
        ):
            with self.subTest(name=name), self.assertRaises(AppError) as raised:
                self.service.execute(
                    name,
                    arguments,
                    {
                        "operation": name,
                        "authorization_scope": ["local_nutrition_product"],
                    },
                )
            self.assertEqual(raised.exception.reason, "intent_scope_denied")

    def test_dialogue_action_keeps_product_scope_operation_specific(self):
        action = {"authorization_scope": ["local_nutrition_product"]}
        CoachDialogueActionService._apply_nutrition_object_scope(
            "save_nutrition_product", {"payload": {}}, action
        )
        for name in (
            "save_nutrition_template",
            "delete_nutrition_template",
            "log_nutrition_template",
            "save_nutrition_entry",
            "update_nutrition_entry",
            "delete_nutrition_entry",
        ):
            with self.subTest(name=name), self.assertRaises(AppError) as raised:
                CoachDialogueActionService._apply_nutrition_object_scope(
                    name, {}, action
                )
            self.assertEqual(raised.exception.reason, "intent_scope_denied")


if __name__ == "__main__":
    unittest.main()
