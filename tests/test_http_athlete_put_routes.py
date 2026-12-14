from __future__ import annotations

import unittest
from threading import RLock
from unittest.mock import MagicMock, Mock, call

from support import dispatch_route

from backend import change_history
from backend.errors import AppError
from backend.http_api.athlete_put import AthletePutRoutes


class AthletePutRoutesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.profile = Mock()
        self.profile.mutation_coordinator = RLock()
        self.profile_factory = Mock(return_value=self.profile)
        self.handler = Mock()
        self.manager = MagicMock()
        self.routes = AthletePutRoutes(self.profile_factory, lambda: self.manager)

    def test_profile_write_runs_in_one_unit_of_work(self) -> None:
        payload = {"name": "Example", "timezone": "Europe/Berlin"}
        self.handler.read_json.return_value = payload
        unit_of_work = self.manager.unit_of_work.return_value
        self.profile.patch.side_effect = lambda _value: (
            {"name": "Example"}
            if unit_of_work.__enter__.called
            else self.fail("profile writes must run in a unit of work")
        )
        self.handler.send_json.side_effect = lambda *_args: (
            unit_of_work.__exit__.assert_called_once()
        )

        self.assertTrue(
            dispatch_route(self.routes, self.handler, "/api/profile", method="PUT")
        )
        unit_of_work.__exit__.assert_called_once()

    def test_a_profile_save_answers_its_undo_reference(self) -> None:
        # #5024: the Körper dialogs show the save's receipt with "Rückgängig".
        reference = {"id": "c1", "entity_type": "profile", "action": "update"}

        def patch(_value: dict[str, str]) -> dict[str, str]:
            collected = change_history._collected_changes.get()
            assert collected is not None
            collected.append(reference)
            return {"name": "Example"}

        self.handler.read_json.return_value = {"name": "Example"}
        self.profile.patch.side_effect = patch
        dispatch_route(self.routes, self.handler, "/api/profile", method="PUT")
        self.assertEqual(
            {"name": "Example", "change": reference},
            self.handler.send_json.call_args.args[1],
        )
        # Nothing changed: no reference.
        self.profile.patch.side_effect = lambda _value: {"name": "Example"}
        dispatch_route(self.routes, self.handler, "/api/profile", method="PUT")
        self.assertIsNone(self.handler.send_json.call_args.args[1]["change"])

    def test_athlete_context_route_is_gone(self) -> None:
        self.assertFalse(
            dispatch_route(
                self.routes, self.handler, "/api/athlete-context", method="PUT"
            )
        )

        self.handler.read_json.assert_not_called()
        self.handler.send_json.assert_not_called()

    def test_profile_route_passes_submitted_fields_as_patch(self) -> None:
        payload = {"name": "Example", "timezone": "Europe/Berlin"}
        result = {"name": "Example", "timezone": "Europe/Berlin"}
        self.handler.read_json.return_value = payload
        self.profile.patch.return_value = result

        self.assertTrue(
            dispatch_route(self.routes, self.handler, "/api/profile", method="PUT")
        )

        self.profile_factory.assert_called_once_with()
        self.profile.patch.assert_called_once_with(payload)
        self.handler.read_json.assert_called_once_with()
        # A mocked patch records no change, so the receipt is empty (#5024).
        self.handler.send_json.assert_called_once_with(200, {**result, "change": None})

    def test_body_routes_exist_only_with_their_services(self) -> None:
        for path, method in (
            ("/api/body/skinfolds", "PUT"),
            ("/api/body/weight", "PUT"),
            ("/api/body/body-fat", "PUT"),
        ):
            with self.subTest(path=path):
                self.assertFalse(
                    dispatch_route(self.routes, self.handler, path, method=method)
                )
        self.handler.read_json.assert_not_called()

    def test_weight_routes_save_and_remove_through_the_weight_service(self) -> None:
        weights = Mock()
        weights.save.return_value = {"weight": "saved"}
        weights.remove.return_value = {"weight": "removed"}
        routes = AthletePutRoutes(
            self.profile_factory,
            lambda: self.manager,
            weight_service=Mock(return_value=weights),
        )
        self.handler.read_json.return_value = {"date": "2026-10-01", "weight_kg": 80.5}

        self.assertTrue(
            dispatch_route(routes, self.handler, "/api/body/weight", method="PUT")
        )
        self.assertTrue(
            dispatch_route(
                routes, self.handler, "/api/body/weight/remove", method="PUT"
            )
        )

        self.handler.send_json.assert_has_calls(
            [call(200, {"weight": "saved"}), call(200, {"weight": "removed"})]
        )

    def test_unknown_path_has_no_side_effects(self) -> None:
        self.assertFalse(
            dispatch_route(self.routes, self.handler, "/api/other", method="PUT")
        )

        self.handler.read_json.assert_not_called()
        self.handler.send_json.assert_not_called()
        self.profile_factory.assert_not_called()

    def test_service_app_error_propagates_without_response(self) -> None:
        self.handler.read_json.return_value = {"name": "invalid"}
        self.profile.patch.side_effect = AppError(400, "invalid profile")

        with self.assertRaisesRegex(AppError, "invalid profile"):
            dispatch_route(self.routes, self.handler, "/api/profile", method="PUT")

        self.handler.read_json.assert_called_once_with()
        self.handler.send_json.assert_not_called()


if __name__ == "__main__":
    unittest.main()
