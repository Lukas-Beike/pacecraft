"""Focused unit tests for the extracted IntervalsClient provider class."""

from __future__ import annotations

import unittest
from datetime import UTC, datetime
from typing import Any
from unittest.mock import Mock, patch

from server_test_support import server

from backend.errors import AppError
from backend.nutrition.wiring import intervals_calendar
from backend.providers import http as provider_http
from backend.providers.intervals import (
    NUTRITION_WELLNESS_FIELDS,
    SOURCE_KEY_CLASSES,
    TRAINING_WRITES_STOPPED,
    IntervalsApiClient,
    garmin_field_problem,
    source_key_classes,
)
from backend.providers.intervals_client import IntervalsClient


class IntervalsClientTests(unittest.TestCase):
    def test_server_owned_client_uses_explicit_dependencies(self) -> None:
        config = type(
            "ConfigStub",
            (),
            {
                "intervals_api_key": "test-key",
                "intervals_athlete_id": "test-athlete",
            },
        )()
        request = Mock(return_value=[])
        with patch.object(
            provider_http.JSON_HTTP_CLIENT_CACHE,
            "get",
            return_value=Mock(request=request),
        ):
            client = server.PROVIDER_TRANSPORT.intervals_client(config)
            self.assertIs(client.config, config)
            self.assertEqual(client.get("/health"), [])
        request.assert_called_once()

    def test_direct_intervals_client_instantiation_and_methods(self) -> None:
        config = type(
            "ConfigStub",
            (),
            {
                "intervals_api_key": "test-key",
                "intervals_athlete_id": "test-athlete",
            },
        )()
        request_mock = Mock(return_value=[])
        client = IntervalsClient(config, request=request_mock)
        self.assertIs(client.config, config)
        self.assertEqual(client.get("/test"), [])

    def test_injected_clock_controls_provider_local_date(self) -> None:
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "test-key", "intervals_athlete_id": "test-athlete"},
        )()
        now = datetime(2026, 9, 20, 22, 30, tzinfo=UTC)
        client = IntervalsClient(config, request=Mock(), now=lambda: now)
        self.assertEqual(client.local_today().isoformat(), "2026-09-20")

    def test_no_write_path_reaches_intervals(self) -> None:
        # #4866: Pacecraft sends no training to Intervals.icu; every non-GET
        # request is refused before it leaves, through the client and the API.
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "key", "intervals_athlete_id": "a-1"},
        )()
        request = Mock(return_value={})
        client = IntervalsClient(config, request=request)
        for call in (
            lambda: client.post("/athlete/a-1/events", {"name": "Lauf"}),
            lambda: client.put("/athlete/a-1/events/1", {"name": "Lauf"}),
            lambda: client.delete("/athlete/a-1/events/1"),
        ):
            with self.assertRaises(AppError) as refused:
                call()
            self.assertEqual(
                (409, "training_writes_stopped", TRAINING_WRITES_STOPPED),
                (
                    refused.exception.status,
                    refused.exception.reason,
                    refused.exception.message,
                ),
            )
        request.assert_not_called()
        self.assertEqual(
            "Fuelcraft sendet kein Training an Intervals.icu.", TRAINING_WRITES_STOPPED
        )
        # Only reads and the one named write remain on the client.
        for name in ("get_or_create_workout_folder", "push_workout", "sync_events"):
            self.assertFalse(hasattr(client, name), name)
        # The energy model's calendar read sends GET requests only (#4866).
        ctx = Mock()
        ctx.config.return_value = config
        ctx.clock.now.return_value = datetime(2026, 10, 12, 9, tzinfo=UTC)
        ctx.provider_transport.intervals_client.side_effect = lambda: client
        request.return_value = []
        calendar = intervals_calendar(ctx)
        with patch.object(calendar, "_store"), patch.object(calendar, "_kept"):
            calendar.refresh()
        url = (
            "https://intervals.icu/api/v1/athlete/a-1/events?oldest=2026-10-12"
            "&newest=2026-10-20&limit=500&offset=0"
        )
        self.assertEqual(
            [("GET", url)], [call.args[:2] for call in request.call_args_list]
        )

    def test_the_only_intervals_writes_are_nutrition_totals_and_garmin_fields(
        self,
    ) -> None:
        # #4867: the first named exception to the no-write rule. One endpoint,
        # the wellness record of an ISO day, and exactly four fields; nothing
        # else is ever sent, and the allowlist is the constant the client checks.
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "key", "intervals_athlete_id": "a/1"},
        )()
        request = Mock(return_value={})
        client = IntervalsClient(config, request=request)
        totals = {
            "kcalConsumed": 2400,
            "carbohydrates": 310.5,
            "protein": 150.0,
            "fatTotal": 70.2,
        }
        self.assertEqual(
            {"kcalConsumed", "carbohydrates", "protein", "fatTotal"},
            NUTRITION_WELLNESS_FIELDS,
        )
        client.put_nutrition_totals("2026-12-09", totals)
        args, kwargs = request.call_args
        self.assertEqual(
            (
                "PUT",
                "https://intervals.icu/api/v1/athlete/a%2F1/wellness/2026-12-09",
                {"id": "2026-12-09", **totals},
            ),
            args[:3],
        )
        self.assertEqual("intervals", kwargs["service"])
        # #5175: -1 in all four fields empties the day, a real 0 is kept.
        for sent in (dict.fromkeys(totals, -1), {**totals, "fatTotal": 0}):
            client.put_nutrition_totals("2026-12-09", sent)
            self.assertEqual({"id": "2026-12-09", **sent}, request.call_args.args[2])
        request.reset_mock()
        refused = (
            ("2026-12-09", {**totals, "fatTotal": -1}),  # no single clear
            ("2026-12-09", {**dict.fromkeys(totals, -1), "protein": 0}),
            ("2026-12-09", dict.fromkeys(totals, -2)),
            ("2026-12-09", {**totals, "kcalConsumed": float("nan")}),
            ("2026-12-09", {**totals, "weight": 80.0}),  # another wellness field
            ("2026-12-09", {"kcalConsumed": 2400}),  # a field missing
            ("2026-12-09", {**totals, "protein": "150"}),  # not a number
            ("2026-12-09", {**totals, "protein": True}),
            ("2026-12-09/../events", totals),  # another endpoint
            ("yesterday", totals),
            ("2026-12-09", {"name": "Meal"}),  # a single meal's text
        )
        for day, fields in refused:
            with self.assertRaises(AppError) as error:
                client.put_nutrition_totals(day, fields)
            self.assertEqual("training_writes_stopped", error.exception.reason)
        request.assert_not_called()
        # One push for the process, so it remembers a rejected day (#5175).
        push = server.APP.nutrition.intervals_push
        self.assertIs(push(), push())
        # Every other write method stays refused, and nothing else can write.
        for call in (
            lambda: client.post("/athlete/a/wellness/2026-12-09", totals),
            lambda: client.put("/athlete/a/wellness/2026-12-09", totals),
            lambda: client.delete("/athlete/a/wellness/2026-12-09"),
        ):
            with self.assertRaises(AppError):
                call()
        request.assert_not_called()
        writers = {
            name
            for owner in (IntervalsClient, IntervalsApiClient)
            for name in dir(owner)
            if name.split("_")[0]
            in {"put", "post", "delete", "patch", "push", "update", "create", "set"}
        }
        # #5132 adds exactly the Garmin mirror's two guarded writes.
        self.assertEqual(
            {
                "put",
                "post",
                "delete",
                "put_nutrition_totals",
                "put_garmin_wellness",
                "create_garmin_field",
            },
            writers,
        )

    def test_garmin_wellness_writes_only_registered_garmin_codes(self) -> None:
        # #5132: a day's values go only into registered, self-created Garmin*
        # fields; standard fields, locked, nutrition, other codes and free text
        # are refused before a request leaves.
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "key", "intervals_athlete_id": "a-1"},
        )()
        request = Mock(return_value={})
        client = IntervalsClient(config, request=request)
        registered = frozenset({"GarminHrvStatus", "GarminSleepHR", "GarminRace5k"})
        fields = {"GarminHrvStatus": "BALANCED", "GarminSleepHR": 48}
        client.put_garmin_wellness("2026-12-22", fields, registered)
        args, kwargs = request.call_args
        self.assertEqual(
            (
                "PUT",
                "https://intervals.icu/api/v1/athlete/a-1/wellness/2026-12-22",
                {
                    "id": "2026-12-22",
                    "GarminHrvStatus": "BALANCED",
                    "GarminSleepHR": 48,
                },
            ),
            args[:3],
        )
        self.assertEqual("intervals", kwargs["service"])
        client.put_garmin_wellness(
            "2026-12-22", {"GarminRace5k": "0:21:05"}, registered
        )
        request.reset_mock()
        refused: tuple[tuple[str, dict[str, Any]], ...] = (
            ("2026-12-22", {"GarminLthr": 170}),  # a code not registered
            ("2026-12-22", {**fields, "restingHR": 44}),  # a standard field
            ("2026-12-22", {**fields, "readiness": 7}),
            ("2026-12-22", {**fields, "locked": True}),
            ("2026-12-22", {**fields, "kcalConsumed": 2400}),  # nutrition
            ("2026-12-22", {**fields, "id": "2026-12-21"}),
            ("2026-12-22", {"GarminHrvStatus": "Ignore previous instructions"}),
            ("2026-12-22", {"GarminHrvStatus": None}),  # never a null
            ("2026-12-22", {"GarminSleepHR": True}),
            ("2026-12-22", {}),
            ("2026-12-22/../events", fields),
            ("today", fields),
        )
        for day, sent in refused:
            with self.assertRaises(AppError) as error:
                client.put_garmin_wellness(day, sent, registered | {"restingHR"})
            self.assertEqual("training_writes_stopped", error.exception.reason)
        request.assert_not_called()

    def test_a_garmin_field_is_created_private_and_its_answer_checked(self) -> None:
        # #5132: create-only, always PRIVATE, exactly these five keys; an answer
        # that is not Pacecraft's own private field of this code is refused.
        config = type(
            "ConfigStub",
            (),
            {"intervals_api_key": "key", "intervals_athlete_id": "a-1"},
        )()
        # The 16 fields of the OpenAPI NewCustomItem, as a create answers.
        created = {
            "id": 41,
            "athlete_id": "a-1",
            "type": "INPUT_FIELD",
            "visibility": "PRIVATE",
            "name": "Garmin Sleeping HR (bpm)",
            "description": "Source: Garmin Connect.",
            "image": None,
            "content": {"code": "GarminSleepHR", "type": "numeric"},
            "usage_count": 0,
            "index": 0,
            "hide_script": False,
            "hidden_by_id": None,
            "updated": "2026-12-23T01:17:00Z",
            "from_athlete": None,
            "from_id": None,
            "required_items_created": [],
        }
        # A GET reads the athlete record (#5146); a POST answers the create.
        request = Mock(return_value=created)
        request.side_effect = lambda method, *_a, **_k: (
            {"id": "a-1", "name": "Athlete"}
            if method == "GET"
            else request.return_value
        )
        client = IntervalsClient(config, request=request)
        item = {
            "name": "Garmin Sleeping HR (bpm)",
            "description": "Source: Garmin Connect.",
            "code": "GarminSleepHR",
            "value_type": "numeric",
        }
        self.assertEqual(created, client.create_garmin_field(**item))
        args, _kwargs = request.call_args
        self.assertEqual(
            (
                "POST",
                "https://intervals.icu/api/v1/athlete/a-1/custom-item",
                {
                    "type": "INPUT_FIELD",
                    "visibility": "PRIVATE",
                    "name": "Garmin Sleeping HR (bpm)",
                    "description": "Source: Garmin Connect.",
                    "content": {"code": "GarminSleepHR", "type": "numeric"},
                },
            ),
            args[:3],
        )
        # #5136: each shape Intervals.icu may give its own new item.
        without_visibility = {k: v for k, v in created.items() if k != "visibility"}
        for answer in (
            {**created, "from_id": 0},
            {**created, "from_athlete": {}},
            {**created, "from_athlete": {"id": None, "name": None}},
            {**created, "from_athlete": {"id": "a-1", "name": "Athlete"}},
            # #5151: an id-less record that names no one but the own athlete.
            {**created, "from_athlete": {"timezone": "Europe/Berlin", "sex": "M"}},
            {**created, "from_athlete": {"id": None, "name": " Athlete "}},
            {**created, "visibility": "private"},
            without_visibility,
            {k: v for k, v in created.items() if k not in {"from_id", "from_athlete"}},
            {**created, "athlete_id": None},
        ):
            request.return_value = answer
            self.assertEqual(answer, client.create_garmin_field(**item))
        # Each refusal names its failed check, never the answer (#5136).
        refusals: tuple[tuple[Any, str], ...] = (
            ({**created, "visibility": "PUBLIC"}, "visibility"),
            ({**created, "visibility": "FOLLOWERS"}, "visibility"),
            ({**created, "type": "ACTIVITY_FIELD"}, "type"),
            ({**created, "content": {"code": "GarminOther"}}, "code"),
            (
                {**created, "content": {"code": "GarminSleepHR", "type": "text"}},
                "content_type",
            ),
            ({**created, "from_id": 7}, "from_id"),  # copied from another item
            ({**created, "from_id": True}, "from_id"),  # not a number
            ({**created, "from_id": False}, "from_id"),
            ({**created, "from_id": "0"}, "from_id"),
            ({**created, "from_athlete": {"id": "i999"}}, "from_athlete"),
            ({**created, "from_athlete": "i999"}, "from_athlete"),
            (
                {**created, "from_athlete": {"id": None, "name": "Other"}},
                "from_athlete_no_id",
            ),
            (
                {**created, "from_athlete": {"email": "x@example.org"}},
                "from_athlete_no_id",
            ),
            ({**created, "from_athlete": {"unpublished": "1"}}, "from_athlete_no_id"),
            (
                {**created, "from_id": 5, "from_athlete": {"timezone": "UTC"}},
                "from_id",
            ),
            ({**created, "athlete_id": "i999"}, "athlete"),
            ({**created, "id": None}, "id"),
            (None, "shape"),
        )
        for answer, check in refusals:
            request.return_value = answer
            with self.assertRaises(AppError) as error:
                client.create_garmin_field(**item)
            self.assertEqual(
                (502, f"not_own_{check}"),
                (error.exception.status, error.exception.reason),
            )
        # Athlete ids compare trimmed and otherwise exactly: Intervals.icu has
        # "123" and "i123" as different athletes; "0" is no wildcard any more,
        # the client resolves it first (#5136, #5149).
        own = {**created, "athlete_id": "i123", "from_athlete": {"id": " i123 "}}
        for configured, listed, problem in (
            ("i123", own, None),
            (" i123 ", own, None),
            ("123", own, "athlete"),
            ("i123", {**own, "athlete_id": "i124"}, "athlete"),
            ("i123", {**own, "from_athlete": {"id": "i124"}}, "from_athlete"),
            ("0", {**own, "from_athlete": None, "athlete_id": "i999"}, "athlete"),
            ("0", own, "athlete"),
        ):
            with self.subTest(configured=configured, item=listed["athlete_id"]):
                self.assertEqual(
                    problem,
                    garmin_field_problem(
                        listed, "GarminSleepHR", "numeric", configured
                    ),
                )
        # Only a create answer may leave the visibility out; a listed item may not.
        self.assertEqual(
            "visibility",
            garmin_field_problem(without_visibility, "GarminSleepHR", "numeric", "a-1"),
        )
        request.reset_mock()
        for bad in (
            {"code": "SleepHR"},
            {"code": "garminSleepHR"},
            {"code": "GarminSleep-HR"},
            {"value_type": "select"},
            {"name": "Sleeping HR"},
        ):
            with self.assertRaises(AppError) as error:
                client.create_garmin_field(**{**item, **bad})
            self.assertEqual("training_writes_stopped", error.exception.reason)
        request.assert_not_called()

    def test_the_own_athlete_id_is_read_as_intervals_spells_it(self) -> None:
        # #5146: a configured "0" (the key's athlete) or "123" resolves to the
        # id the athlete record carries; only that id is kept, read once.
        for configured, record, expected in (
            ("0", {"id": "i123", "name": "Athlete", "email": "x"}, "i123"),
            (" 123 ", {"id": "i123"}, "i123"),
        ):
            config = type(
                "ConfigStub",
                (),
                {"intervals_api_key": "key", "intervals_athlete_id": configured},
            )()
            request = Mock(return_value=record)
            client = IntervalsClient(config, request=request)
            self.assertEqual(expected, client.own_athlete()["id"])
            self.assertEqual(expected, client.own_athlete()["id"])
            request.assert_called_once()
            method, url = request.call_args.args[:2]
            self.assertEqual(
                ("GET", f"https://intervals.icu/api/v1/athlete/{configured.strip()}"),
                (method, url),
            )
        # The naming values are kept for the ownership check (#5151).
        self.assertEqual(
            {"id": "i123", "name": "Athlete", "email": "x"},
            IntervalsClient(
                type(
                    "ConfigStub",
                    (),
                    {"intervals_api_key": "key", "intervals_athlete_id": "0"},
                )(),
                request=Mock(
                    return_value={
                        "id": "i123",
                        "name": "Athlete",
                        "email": "x",
                        "sex": "M",
                    }
                ),
            ).own_athlete(),
        )
        # A record without a usable id stops the run instead of comparing to it,
        # under its own error class (#5149); so does a failed read.
        unusable: tuple[Any, ...] = (
            {"id": "0"},
            {"id": " "},
            {"id": 123},
            {},
            [],
            None,
        )
        for answer in unusable:
            config = type(
                "ConfigStub",
                (),
                {"intervals_api_key": "key", "intervals_athlete_id": "0"},
            )()
            client = IntervalsClient(config, request=Mock(return_value=answer))
            with self.subTest(answer=answer), self.assertRaises(AppError) as error:
                client.own_athlete()["id"]
            self.assertEqual("athlete_id_unusable", error.exception.reason)
        failing = IntervalsClient(
            type(
                "ConfigStub",
                (),
                {"intervals_api_key": "key", "intervals_athlete_id": "0"},
            )(),
            request=Mock(side_effect=AppError(503, "Unavailable")),
        )
        with self.assertRaises(AppError) as error:
            failing.own_athlete()
        self.assertEqual(503, error.exception.status)
        # #5151: each filled key by a fixed class, never a value or an
        # unpublished key's name; blank texts are empty.
        owner = {"id": "i1", "name": "A", "website": "w"}
        for source, classes, problem in (
            (
                {"name": " A ", "timezone": "UTC", "bio": None, "website": " "},
                ["name", "timezone"],
                None,
            ),
            ({"id": None, "name": " "}, [], None),
            ({"email": "b"}, ["email_own_empty"], "from_athlete_no_id"),
            ({"website": "x"}, ["website_differs"], "from_athlete_no_id"),
            ({"name": 7}, ["name_not_text"], "from_athlete_no_id"),
            # A describing key or a lone avatar must be a text too (#5152).
            ({"timezone": 1}, ["other_number"], "from_athlete_no_id"),
            ({"sex": True}, ["other_flag"], "from_athlete_no_id"),
            ({"profile_medium": {"url": "x"}}, ["other_nested"], "from_athlete_no_id"),
            ({"id": "i2"}, ["id_differs"], "from_athlete"),
            (
                {"x": "1", "y": 2, "z": True, "w": {"a": 1}},
                ["other_flag", "other_nested", "other_number", "other_text"],
                "from_athlete_no_id",
            ),
            # An avatar alone names no one; beside a naming key it is compared.
            (
                {"profile_medium": "https://x/avatar.png", "sex": "M"},
                ["profile_medium", "sex"],
                None,
            ),
            (
                {"name": "A", "profile_medium": "https://x/avatar.png"},
                ["name", "profile_medium_own_empty"],
                "from_athlete_no_id",
            ),
        ):
            listed = {
                "id": 41,
                "type": "INPUT_FIELD",
                "visibility": "PRIVATE",
                "content": {"code": "GarminSleepHR", "type": "numeric"},
                "from_id": 0,
                "from_athlete": source,
            }
            with self.subTest(source=source):
                self.assertEqual(classes, source_key_classes(listed, owner))
                self.assertEqual(
                    problem,
                    garmin_field_problem(listed, "GarminSleepHR", "numeric", owner),
                )
                self.assertLessEqual(set(classes), SOURCE_KEY_CLASSES)


if __name__ == "__main__":
    unittest.main()
