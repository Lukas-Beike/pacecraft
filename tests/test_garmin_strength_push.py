"""Strength planned units reach Garmin only through the explicit plan_push job."""

from __future__ import annotations

import json
import unittest
import uuid
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from functools import partial
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock, patch

from support import dispatch_route, temp_database

from backend.activities.hr_cap import (
    HR_CAP_PERCENT,
    LOW_PERCENT_KEY,
    PERCENT_KEY,
    SOURCE_DEFAULT,
    SOURCE_KEY,
    resolved_range,
    stored_cap,
)
from backend.activities.zone_settings import ZoneSettings
from backend.canonical.vocabulary import RemoteEntityKind, RemoteLinkState
from backend.coach.proposal_creation import (
    _approved_garmin_arguments,
    _garmin_approval_details,
)
from backend.db import DatabaseManager, row_factory
from backend.db.remote_links import RemoteLink, RemoteLinkRepository
from backend.db.repositories import KeyValueRepository
from backend.diagnostics.plan_sync import (
    summarize_garmin_auto_send,
    summarize_garmin_own_workouts,
)
from backend.errors import AppError
from backend.http_api.garmin_post import (
    OWN_WORKOUTS_CANCEL_PATH,
    OWN_WORKOUTS_CHECK_PATH,
    OWN_WORKOUTS_CLEANUP_PATH,
    OWN_WORKOUTS_PATH,
    GarminOwnWorkoutRoutes,
)
from backend.http_api.route_table import Access
from backend.planning import planned_units, session_focus, strength_structure
from backend.planning.garmin_orphans import find_orphans, removal_entries
from backend.planning.push_state import (
    attach_push_state,
    garmin_baselines,
    garmin_fingerprint,
    pushable_fingerprint,
    run_sent_key,
)
from backend.planning.run_lthr import RunLthr
from backend.providers import garmin_strength_workout as mapping
from backend.sync.executor import GarminJobAdapter
from backend.sync.garmin_own_cleanup import GarminOwnCleanup
from backend.sync.garmin_strength_push import (
    APP_WORKOUT_CLEANUP_KEY,
    AUTO_OFF_KEY,
    AUTO_SEND_KEY,
    GarminStrengthPushService,
    _StopRun,
)
from backend.sync.jobs import JobValidationError, normalize_sync_job_request

U1 = "11111111-1111-4111-8111-111111111111"
U2 = "22222222-2222-4222-8222-222222222222"
U3 = "33333333-3333-4333-8333-333333333333"
NOW = datetime(2026, 11, 6, 8, 0, tzinfo=UTC)
TODAY = date(2026, 11, 6)
SQUAT = {"name": "Kniebeuge", "sets": 4, "reps": 5, "kg": 80, "rpe": 8, "rest_s": 180}
PLANK = {"name": "Seitstütz", "sets": 2, "reps": 1}
UNIT = {
    "sport": "WeightTraining",
    "name": "Kraft A",
    "date": "2026-11-09",
    "strength_structure": [SQUAT],
}
RUN = {
    "sport": "Run",
    "name": "Tempo",
    "date": "2026-11-09",
    "target": "AUTO",
    "description": (
        "Warmup\n- 10m 60-70% LTHR\n\nMain set 2x\n- 4m 5:00/km Pace\n- 1m 140-150bpm"
    ),
}
RUN_ABSOLUTE = {**RUN, "description": "- 10m 140-150bpm\n- 4m 5:00/km Pace"}
CAP = {PERCENT_KEY: 80.0, LOW_PERCENT_KEY: 65.0, SOURCE_KEY: SOURCE_DEFAULT}
needs_catalogue = unittest.skipUnless(
    mapping.catalogue_available(), "garminconnect is not installed"
)


@needs_catalogue
class MappingTests(unittest.TestCase):
    def test_explicit_name_then_exercise_name_then_alias(self) -> None:
        pairs = [
            mapping.resolve_exercise(item)
            for item in (
                {"name": "Kniebeuge", "garmin_exercise": "goblet squat"},
                {"name": "Romanian Deadlift"},
                {"name": "Klimmzüge"},
                {"name": "Copenhagen"},
            )
        ]
        self.assertEqual(
            [
                ("SQUAT", "GOBLET_SQUAT"),
                ("DEADLIFT", "ROMANIAN_DEADLIFT"),
                ("PULL_UP", "PULL_UP"),
                None,
            ],
            [(item.category, item.exercise) if item else None for item in pairs],
        )

    def test_every_alias_names_a_catalogue_exercise(self) -> None:
        for alias, name in mapping._ALIASES.items():
            with self.subTest(alias=alias):
                self.assertIsNotNone(mapping.catalogue_exercise(name))

    def test_no_alias_is_shadowed_by_a_catalogue_name(self) -> None:
        for name, aliases in mapping._ALIAS_GROUPS.items():
            for alias in aliases:
                with self.subTest(alias=alias):
                    found = mapping.resolve_exercise({"name": alias})
                    self.assertEqual(name, found.name if found else None)

    def test_the_athletes_upper_body_exercises_resolve(self) -> None:
        expected = {
            "Hyperextensions": "GHD Back Extensions",
            "Schulterdrücken": "Barbell Overhead Press",
            "Wadenheben": "Standing Calf Raise",
            "Schrägbankdrücken": "Incline Barbell Bench Press",
            "Lat-Pulldown": "Lat Pull-down",
            "Lat Pulldowns": "Lat Pull-down",
            "Face Pulls": "Face Pull",
            "Dips": "Body-weight Dip",
            "Enges Rudern im Sitzen": "V-grip Cable Row",
            "Seitenheben": "Dumbbell Lateral Raise",
            "Bizeps am Seilzug": "Cable Biceps Curl",
        }
        for name, catalogue_name in expected.items():
            with self.subTest(name=name):
                found = mapping.resolve_exercise({"name": name})
                self.assertEqual(catalogue_name, found.name if found else None)

    def test_word_fallback_needs_one_closest_entry(self) -> None:
        found = mapping.resolve_exercise({"name": "Pull Face"})
        self.assertEqual("Face Pull", found.name if found else None)
        # "Press" is part of many entries, none of them closest on its own.
        self.assertIsNone(mapping.resolve_exercise({"name": "Press"}))

    def test_warmup_sets_are_their_own_step_before_the_working_sets(self) -> None:
        document = mapping.strength_workout(
            name="Oberkörper",
            description="",
            exercises=[
                {
                    "name": "Schrägbankdrücken",
                    "sets": 3,
                    "reps": 8,
                    "kg": 40,
                    "rest_s": 90,
                    "warmup": {"sets": 1, "reps": 12, "kg": 20},
                    "note": "nicht bis zum Muskelversagen",
                    "rir": 2,
                },
                {"name": "Dips", "sets": 4, "reps": 10, "kg": 0},
            ],
        )
        warmup, working, dips = document["workoutSegments"][0]["workoutSteps"]
        warmup_step = warmup["workoutSteps"][0]
        self.assertEqual(
            ("warmup", 1, 12.0, 20.0),
            (
                warmup_step["stepType"]["stepTypeKey"],
                warmup["numberOfIterations"],
                warmup_step["endConditionValue"],
                warmup_step["weightValue"],
            ),
        )
        self.assertNotIn("description", warmup_step)
        working_step = working["workoutSteps"][0]
        self.assertEqual(
            ("interval", 3, 40.0, "2 RIR · nicht bis zum Muskelversagen"),
            (
                working_step["stepType"]["stepTypeKey"],
                working["numberOfIterations"],
                working_step["weightValue"],
                working_step["description"],
            ),
        )
        # Bodyweight sends no weight target.
        self.assertNotIn("weightValue", dips["workoutSteps"][0])
        orders = [
            order
            for group in (warmup, working, dips)
            for order in (
                group["stepOrder"],
                *(step["stepOrder"] for step in group["workoutSteps"]),
            )
        ]
        self.assertEqual(list(range(1, 9)), orders)
        self.assertEqual(
            [
                (
                    "warmup",
                    "BENCH_PRESS",
                    "INCLINE_BARBELL_BENCH_PRESS",
                    "reps",
                    12.0,
                    1.0,
                    20.0,
                ),
                (
                    "interval",
                    "BENCH_PRESS",
                    "INCLINE_BARBELL_BENCH_PRESS",
                    "reps",
                    8.0,
                    3.0,
                    40.0,
                ),
                (
                    "interval",
                    "TRICEPS_EXTENSION",
                    "BODY_WEIGHT_DIP",
                    "reps",
                    10.0,
                    4.0,
                    None,
                ),
            ],
            mapping.workout_exercise_steps(document),
        )

    def test_weights_are_sent_in_kilograms_not_grams(self) -> None:
        # Garmin Connect showed 40 kg as "40,000 kg" while the value was grams.
        for kg, expected in ((40, 40.0), (12.5, 12.5), (0.5, 0.5)):
            with self.subTest(kg=kg):
                document = mapping.strength_workout(
                    name="Kraft",
                    description="",
                    exercises=[
                        {**SQUAT, "kg": kg, "warmup": {"sets": 1, "reps": 5, "kg": kg}}
                    ],
                )
                warmup, working = document["workoutSegments"][0]["workoutSteps"][:2]
                for group in (warmup, working):
                    step = group["workoutSteps"][0]
                    self.assertEqual(expected, step["weightValue"])
                    self.assertEqual("kilogram", step["weightUnit"]["unitKey"])

    def test_document_has_a_repeat_group_per_exercise(self) -> None:
        document = mapping.strength_workout(
            name="Kraft A", description="Kniebeuge: 4x5", exercises=[SQUAT, PLANK]
        )
        self.assertEqual("strength_training", document["sportType"]["sportTypeKey"])
        squat, plank = document["workoutSegments"][0]["workoutSteps"]
        self.assertEqual(
            ("RepeatGroupDTO", 4, 1),
            (squat["type"], squat["numberOfIterations"], squat["stepOrder"]),
        )
        work, rest = squat["workoutSteps"]
        self.assertEqual(
            {
                "stepOrder": 2,
                "endConditionValue": 5.0,
                "category": "SQUAT",
                "exerciseName": "BARBELL_BACK_SQUAT",
                "weightValue": 80.0,
                "description": "RPE 8",
            },
            {
                key: work[key]
                for key in (
                    "stepOrder",
                    "endConditionValue",
                    "category",
                    "exerciseName",
                    "weightValue",
                    "description",
                )
            },
        )
        self.assertEqual("kilogram", work["weightUnit"]["unitKey"])
        self.assertEqual(
            ("rest", 180.0, 3),
            (
                rest["stepType"]["stepTypeKey"],
                rest["endConditionValue"],
                rest["stepOrder"],
            ),
        )
        # Without rest_s there is no rest step; orders stay unique.
        self.assertEqual(4, plank["stepOrder"])
        self.assertEqual([5], [step["stepOrder"] for step in plank["workoutSteps"]])
        self.assertNotIn("weightValue", plank["workoutSteps"][0])
        self.assertEqual(
            [
                ("interval", "SQUAT", "BARBELL_BACK_SQUAT", "reps", 5.0, 4.0, 80.0),
                ("interval", "PLANK", "SIDE_PLANK", "reps", 1.0, 2.0, None),
            ],
            mapping.workout_exercise_steps(document),
        )

    def test_a_hold_ends_on_time_and_a_per_side_set_is_a_left_and_a_right_step(
        self,
    ) -> None:
        # #4453: a Copenhagen plank of 3 x 30 s per side, a plank of 45 s and
        # Bulgarian split squats of 3 x 8 per side with one warm-up set.
        copenhagen = {
            "name": "Copenhagen Plank",
            "garmin_exercise": "Side Plank",
            "sets": 3,
            "seconds": 30,
            "per_side": True,
            "rest_s": 60,
            "note": "ruhig atmen",
        }
        hold = {"name": "Plank", "sets": 3, "seconds": 45}
        split = {
            "name": "Bulgarian Split Squat",
            "sets": 3,
            "reps": 8,
            "per_side": True,
            "kg": 12,
            "warmup": {"sets": 1, "reps": 10},
        }
        document = mapping.strength_workout(
            name="Rumpf", description="", exercises=[copenhagen, hold, split]
        )
        side, plank, warmup, working = document["workoutSegments"][0]["workoutSteps"]
        left, right, rest = side["workoutSteps"]
        self.assertEqual(3, side["numberOfIterations"])
        for step, note in (
            (left, "links · ruhig atmen"),
            (right, "rechts · ruhig atmen"),
        ):
            self.assertEqual(
                ("time", 30.0, note),
                (
                    step["endCondition"]["conditionTypeKey"],
                    step["endConditionValue"],
                    step["description"],
                ),
            )
        self.assertEqual(
            ("rest", 60.0), (rest["stepType"]["stepTypeKey"], rest["endConditionValue"])
        )
        self.assertEqual(
            ("time", 45.0),
            (
                plank["workoutSteps"][0]["endCondition"]["conditionTypeKey"],
                plank["workoutSteps"][0]["endConditionValue"],
            ),
        )
        self.assertEqual(
            [["links", "rechts"], ["links", "rechts"]],
            [
                [step["description"] for step in group["workoutSteps"]]
                for group in (warmup, working)
            ],
        )
        orders = [
            order
            for group in (side, plank, warmup, working)
            for order in (
                group["stepOrder"],
                *(step["stepOrder"] for step in group["workoutSteps"]),
            )
        ]
        self.assertEqual(list(range(1, 13)), orders)
        self.assertEqual(
            [
                ("interval", "PLANK", "SIDE_PLANK", "time", 30.0, 3.0, None),
                ("interval", "PLANK", "SIDE_PLANK", "time", 30.0, 3.0, None),
                ("interval", "PLANK", "PLANK", "time", 45.0, 3.0, None),
                (
                    "warmup",
                    "LUNGE",
                    "DUMBBELL_BULGARIAN_SPLIT_SQUAT",
                    "reps",
                    10.0,
                    1.0,
                    None,
                ),
                (
                    "warmup",
                    "LUNGE",
                    "DUMBBELL_BULGARIAN_SPLIT_SQUAT",
                    "reps",
                    10.0,
                    1.0,
                    None,
                ),
                (
                    "interval",
                    "LUNGE",
                    "DUMBBELL_BULGARIAN_SPLIT_SQUAT",
                    "reps",
                    8.0,
                    3.0,
                    12.0,
                ),
                (
                    "interval",
                    "LUNGE",
                    "DUMBBELL_BULGARIAN_SPLIT_SQUAT",
                    "reps",
                    8.0,
                    3.0,
                    12.0,
                ),
            ],
            mapping.workout_exercise_steps(document),
        )
        # Garmin turning a hold into reps fails the read-back check.
        saved = json.loads(json.dumps(document))
        step = saved["workoutSegments"][0]["workoutSteps"][1]["workoutSteps"][0]
        step["endCondition"] = dict(mapping._REPS_END)
        self.assertFalse(mapping.exercise_steps_match(saved, document))

    def test_the_read_back_compares_reps_sets_and_weight_in_kilograms(self) -> None:
        sent = mapping.strength_workout(name="Kraft", description="", exercises=[SQUAT])

        def read_back(change: Any) -> dict[str, Any]:
            saved = json.loads(json.dumps(sent))
            group = saved["workoutSegments"][0]["workoutSteps"][0]
            change(group, group["workoutSteps"][0])
            return saved

        def unit(key: str, value: float) -> Any:
            def change(_group: Any, step: Any) -> None:
                step["weightValue"] = value
                step["weightUnit"] = {"unitKey": key}

            return change

        def drop_weight(_group: Any, step: Any) -> None:
            del step["weightValue"]

        same = [
            lambda g, s: None,
            unit("pound", 176.4),
            unit("kilogram", 80.04),
            unit("stone", 12.6),
            lambda g, s: s.pop("weightUnit"),
        ]
        different = [
            lambda g, s: g.update(numberOfIterations=3),
            lambda g, s: s.update(endConditionValue=6),
            unit("kilogram", 60),
            unit("kilogram", 80000),
            unit("pound", 80),
            drop_weight,
        ]
        for change in same:
            self.assertTrue(mapping.exercise_steps_match(read_back(change), sent))
        for change in different:
            self.assertFalse(mapping.exercise_steps_match(read_back(change), sent))

    def test_a_pound_read_back_of_a_half_step_weight_still_matches(self) -> None:
        # 2.25 kg read back as 4.9604 lb lies on the other side of a 0.1 kg rounding.
        sent = mapping.strength_workout(
            name="Kraft", description="", exercises=[{**SQUAT, "kg": 2.25}]
        )
        saved = json.loads(json.dumps(sent))
        step = saved["workoutSegments"][0]["workoutSteps"][0]["workoutSteps"][0]
        step.update(weightValue=4.9604, weightUnit={"unitKey": "pound"})

        self.assertTrue(mapping.exercise_steps_match(saved, sent))

    def test_an_unresolved_exercise_blocks_the_whole_workout(self) -> None:
        with self.assertRaises(mapping.GarminStrengthMappingError) as raised:
            mapping.strength_workout(
                name="X",
                description="",
                exercises=[SQUAT, {"name": "Copenhagen Plank", "sets": 2, "reps": 8}],
            )
        message = str(raised.exception)
        self.assertIn("Copenhagen Plank", message)
        self.assertIn("Vorschläge", message)
        self.assertNotIn("Kniebeuge", message)


@needs_catalogue
class StructureTests(unittest.TestCase):
    def test_explicit_garmin_exercise_is_stored_with_its_pair(self) -> None:
        stored = strength_structure.normalize_structure(
            [{**SQUAT, "garmin_exercise": " barbell  back squat "}]
        )
        assert stored is not None
        self.assertEqual("Barbell Back Squat", stored[0]["garmin_exercise"])
        self.assertEqual(
            {"category": "SQUAT", "exercise": "BARBELL_BACK_SQUAT"},
            stored[0]["garmin_pair"],
        )
        # A stored pair is derived again, never trusted.
        again = strength_structure.normalize_structure(
            [{**stored[0], "garmin_pair": {"category": "X", "exercise": "Y"}}]
        )
        self.assertEqual(stored, again)

    def test_a_request_pair_never_bypasses_the_catalogue(self) -> None:
        for pair in ({"category": "FOO", "exercise": "BAR"}, None):
            with self.subTest(pair=pair), self.assertRaises(AppError):
                strength_structure.normalize_structure(
                    [{**SQUAT, "garmin_exercise": "Frnt Squat", "garmin_pair": pair}]
                )
        # A stored structure keeps its pair after a catalogue rename (#2135);
        # the pair itself is one Garmin keeps (#4796).
        renamed = {
            **SQUAT,
            "garmin_exercise": "Retired Squat",
            "garmin_pair": {"category": "SQUAT", "exercise": "BARBELL_BACK_SQUAT"},
        }
        self.assertEqual(
            [renamed],
            strength_structure.normalize_structure([renamed], stored=True),
        )
        payload = {"sport": "WeightTraining", "strength_structure": [renamed]}
        self.assertIsNone(pushable_fingerprint(payload, {})[1])

    def test_a_category_only_entry_is_never_resolved_suggested_or_sent(self) -> None:
        # "Calf Raise" is category-only in the catalogue: Garmin keeps a blank step.
        with self.assertRaises(AppError):
            strength_structure.normalize_structure(
                [{**SQUAT, "garmin_exercise": "Calf Raise"}]
            )
        self.assertNotIn("Calf Raise", mapping.suggestions("calf raise"))
        self.assertTrue(all(entry.exercise for entry in mapping._INDEX.values()))
        # A pair stored under an older catalogue that is now category-only, or
        # one Garmin never kept, asks for a new pairing instead of a blank step.
        for pair in (
            {"category": "CALF_RAISE", "exercise": "CALF_RAISE"},
            {"category": "SHOULDER_PRESS", "exercise": "BARBELL_SHOULDER_PRESS"},
        ):
            old = {**SQUAT, "garmin_exercise": "Calf Raise", "garmin_pair": pair}
            payload = {"sport": "WeightTraining", "strength_structure": [old]}
            with self.subTest(pair=pair):
                self.assertIsNone(mapping.push_exercise(old))
                self.assertEqual("unmapped", pushable_fingerprint(payload, {})[1])
                stored = mapping.stored_pair(old)
                assert stored is not None
                remembered = {mapping.name_key("Wadenheben"): stored}
                self.assertIsNone(
                    mapping.push_exercise({"name": "Wadenheben"}, remembered)
                )

    def test_a_reconcile_keeps_a_structure_with_a_retired_garmin_name(self) -> None:
        stored = {
            **SQUAT,
            "garmin_exercise": "Retired Squat",
            "garmin_pair": {"category": "SQUAT", "exercise": "RETIRED"},
        }
        rendered = strength_structure.render([SQUAT])
        target: dict[str, Any] = {"sport": "WeightTraining", "description": rendered}
        session_focus.carry_focus(target, {"strength_structure": [stored]})
        kept = target["strength_structure"]
        self.assertEqual("Kniebeuge", kept[0]["name"])
        self.assertNotIn("garmin_exercise", kept[0])

    def test_unknown_garmin_exercise_is_rejected_with_suggestions(self) -> None:
        with self.assertRaises(AppError) as raised:
            strength_structure.normalize_structure(
                [{**SQUAT, "garmin_exercise": "Squat of Doom"}]
            )
        self.assertEqual("invalid_strength_structure", raised.exception.reason)
        self.assertIn("Vorschläge", str(raised.exception))

    def test_no_garmin_field_leaves_the_structure_unchanged(self) -> None:
        self.assertEqual(
            [
                {
                    key: SQUAT[key]
                    for key in ("name", "sets", "reps", "kg", "rpe", "rest_s")
                }
            ],
            strength_structure.normalize_structure([SQUAT]),
        )


class JobValidationTests(unittest.TestCase):
    def normalize(self, provider: str, entries: list) -> dict:
        return normalize_sync_job_request(
            provider, "plan_push", {"entries": entries}, all_sync_days=90
        )

    def test_garmin_accepts_hashed_and_remove_entries(self) -> None:
        result = self.normalize(
            "garmin",
            [
                {"library_workout_id": U1, "expected_payload_hash": "a" * 64},
                {"library_workout_id": U2, "remove": True},
            ],
        )
        self.assertEqual(
            [
                {"library_workout_id": U1, "expected_payload_hash": "a" * 64},
                {"library_workout_id": U2, "remove": True},
            ],
            result["payload"]["entries"],
        )

    def test_remove_is_garmin_and_wahoo_only_and_must_be_true(self) -> None:
        self.assertEqual(
            [{"library_workout_id": U1, "remove": True}],
            self.normalize("wahoo", [{"library_workout_id": U1, "remove": True}])[
                "payload"
            ]["entries"],
        )
        for provider, entry in (
            ("wahoo", {"library_workout_id": U1, "remove": False}),
            ("intervals", {"library_workout_id": U1, "remove": True}),
            ("garmin", {"library_workout_id": U1, "remove": False}),
            ("garmin", {"library_workout_id": U1}),
        ):
            with (
                self.subTest(provider=provider, entry=entry),
                self.assertRaises(JobValidationError),
            ):
                self.normalize(provider, [entry])

    def test_the_adapter_routes_only_plan_push_to_the_push_service(self) -> None:
        push, jobs = Mock(), Mock()
        push.sync.return_value = {"ok": True}
        adapter = GarminJobAdapter(jobs=jobs, plan_push=push)
        entries = [{"library_workout_id": U1, "remove": True}]
        adapter.execute({"id": "j"}, {"entries": entries}, "r", job_type="plan_push")
        push.sync.assert_called_once_with({"entries": entries})
        adapter.execute(
            {"id": "j"},
            {"entries": entries, "repair": True},
            "r",
            job_type="plan_push",
        )
        self.assertEqual(
            {"entries": entries, "repair": True}, push.sync.call_args.args[0]
        )
        adapter.execute({"id": "j"}, {}, "r", job_type="refresh")
        jobs.execute.assert_called_once()


class FakeGarmin:
    """In-memory Garmin workouts and schedules; records calls, never the network."""

    def __init__(self) -> None:
        self.workouts: dict[str, dict] = {}
        self.schedules: dict[str, tuple[str, str]] = {}
        self.calls: list[tuple] = []
        self.next_id = 500
        self.blank_names = False
        self.fail: BaseException | None = None

    def _id(self) -> str:
        self.next_id += 1
        return str(self.next_id)

    def _check(self) -> None:
        if self.fail is not None:
            raise self.fail

    def upload_workout(self, document):
        self._check()
        workout_id = self._id()
        self.calls.append(("upload", workout_id))
        stored = json.loads(json.dumps(document))
        if self.blank_names:
            for group in stored["workoutSegments"][0]["workoutSteps"]:
                group["workoutSteps"][0]["exerciseName"] = None
        self.workouts[workout_id] = stored
        return {"workoutId": int(workout_id), "workoutName": document["workoutName"]}

    def update_workout(self, workout_id, document):
        self._check()
        self.calls.append(("update", workout_id))
        if workout_id not in self.workouts:
            raise _not_found()
        self.workouts[workout_id] = json.loads(json.dumps(document))
        return {}

    def get_workout_by_id(self, workout_id):
        self.calls.append(("get", workout_id))
        if workout_id not in self.workouts:
            raise _not_found()
        return self.workouts[workout_id]

    def delete_workout(self, workout_id):
        self.calls.append(("delete", workout_id))
        if self.workouts.pop(workout_id, None) is None:
            raise _not_found()

    def schedule_workout(self, workout_id, day):
        self._check()
        schedule_id = self._id()
        self.calls.append(("schedule", workout_id, day))
        self.schedules[schedule_id] = (workout_id, day)
        return {"workoutScheduleId": int(schedule_id), "calendarDate": day}

    def get_scheduled_workouts_by_period(self, start, end):
        self.calls.append(("period", start))
        return [
            {
                "workoutScheduleId": int(sid),
                "date": day,
                "workout": {"workoutId": int(wid)},
            }
            for sid, (wid, day) in self.schedules.items()
            if start <= day <= end
        ]

    def unschedule_workout(self, schedule_id):
        self.calls.append(("unschedule", schedule_id))
        if self.schedules.pop(schedule_id, None) is None:
            raise _not_found()

    def get_workouts(self, start, limit):
        self._check()
        self.calls.append(("list", start))
        rows = [
            {
                "workoutId": int(workout_id),
                "workoutName": workout.get("workoutName"),
                "sportType": {
                    "sportTypeKey": workout.get("sport")
                    or (workout.get("sportType") or {}).get("sportTypeKey")
                    or "strength_training"
                },
            }
            for workout_id, workout in self.workouts.items()
        ]
        return rows[start : start + limit]


class GarminConnectNotFoundError(Exception):
    """Named like the SDK's 404 error, which the service recognizes by name."""


def _not_found() -> Exception:
    return GarminConnectNotFoundError("API Error 404")


def _http_error(status: int) -> Exception:
    error = Exception(f"API Error {status} - SECRET detail")
    error.response = Mock(status_code=status)  # type: ignore[attr-defined]
    return error


class PushHarness(unittest.TestCase):
    """A temporary database, the in-memory Garmin and a push service over both."""

    def setUp(self) -> None:
        self.database_manager = temp_database(
            self, "push.sqlite", row_factory=row_factory, schema=True
        )
        self.garmin = FakeGarmin()
        self.sessions = 0
        self.zones: ZoneSettings | None = None

        @contextmanager
        def session():
            self.sessions += 1
            yield self.garmin

        self.service = GarminStrengthPushService(
            configured=lambda: True,
            database_manager=lambda: self.database_manager,
            sdk_session=session,
            today=lambda: TODAY,
            now=lambda: NOW,
            redactor=lambda text: text.replace("SECRET", "[redacted]"),
            run_zones=lambda: lambda unit: (self.zones, stored_cap(unit)),
        )

    def insert(self, local_id: str, payload: dict, *, tombstone: int = 0) -> str:
        raw = json.dumps(payload)
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO planned_units(id, local_id, payload, tombstone, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (local_id, local_id, raw, tombstone, "2026-11-01", "2026-11-01"),
            )
        return planned_units.plan_push_payload_hash(raw)

    def update(self, local_id: str, payload: dict) -> str:
        raw = json.dumps(payload)
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "UPDATE planned_units SET payload=? WHERE local_id=?", (raw, local_id)
            )
        return planned_units.plan_push_payload_hash(raw)

    def push(self, *entries: tuple[str, str]) -> dict:
        return self.service.sync(
            {
                "entries": [
                    {"library_workout_id": i, "expected_payload_hash": h}
                    for i, h in entries
                ]
            }
        )

    def link(self, local_id: str):
        with self.database_manager.unit_of_work() as db:
            return RemoteLinkRepository().get(
                db, RemoteEntityKind.PLANNED_UNIT, local_id, "garmin"
            )


@needs_catalogue
class PushTests(PushHarness):
    def test_push_uploads_verifies_schedules_and_links(self) -> None:
        digest = self.insert(U1, UNIT)

        result = self.push((U1, digest))

        self.assertEqual("ok", result["status"])
        self.assertEqual(
            [
                ("list", 0),
                ("upload", "501"),
                ("get", "501"),
                ("schedule", "501", "2026-11-09"),
            ],
            self.garmin.calls,
        )
        # The description ends with the unit's token (#4456).
        self.assertEqual(
            f"pacecraft:{U1}",
            self.garmin.workouts["501"]["description"].splitlines()[-1],
        )
        link = self.link(U1)
        # The link keeps the Garmin fingerprint, not the payload hash, so later
        # Intervals.icu rewrites of the unit do not mark it pending again.
        self.assertEqual(
            ("501", "502", garmin_fingerprint(UNIT)),
            (link.remote_id, link.remote_external_id, link.baseline_hash),
        )
        steps = self.garmin.workouts["501"]["workoutSegments"][0]["workoutSteps"]
        self.assertEqual(
            "BARBELL_BACK_SQUAT", steps[0]["workoutSteps"][0]["exerciseName"]
        )

    def test_second_push_updates_the_workout_and_moves_its_own_schedule(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        moved = self.update(U1, {**UNIT, "date": "2026-11-10"})
        self.garmin.calls.clear()

        self.push((U1, moved))

        self.assertEqual(
            [
                ("update", "501"),
                ("get", "501"),
                ("unschedule", "502"),
                ("schedule", "501", "2026-11-10"),
            ],
            self.garmin.calls,
        )
        self.assertEqual(["501"], list(self.garmin.workouts))
        self.assertEqual({"503": ("501", "2026-11-10")}, self.garmin.schedules)

    def test_a_resend_replaces_the_workout_sent_with_gram_weights(self) -> None:
        digest = self.insert(U1, UNIT)
        self.push((U1, digest))
        sent = self.garmin.workouts["501"]["workoutSegments"][0]["workoutSteps"]
        sent[0]["workoutSteps"][0]["weightValue"] = 80000.0  # the old, wrong form
        self.garmin.calls.clear()

        result = self.push((U1, digest))

        self.assertEqual("ok", result["status"])
        # The same Garmin workout is updated and rescheduled; nothing is added.
        self.assertEqual(
            [
                ("update", "501"),
                ("get", "501"),
                ("unschedule", "502"),
                ("schedule", "501", "2026-11-09"),
            ],
            self.garmin.calls,
        )
        self.assertEqual(["501"], list(self.garmin.workouts))
        self.assertEqual({"503": ("501", "2026-11-09")}, self.garmin.schedules)
        steps = self.garmin.workouts["501"]["workoutSegments"][0]["workoutSteps"]
        self.assertEqual(80.0, steps[0]["workoutSteps"][0]["weightValue"])

    def test_a_workout_deleted_at_garmin_is_uploaded_again(self) -> None:
        digest = self.insert(U1, UNIT)
        self.push((U1, digest))
        self.garmin.workouts.clear()
        self.garmin.schedules.clear()

        result = self.push((U1, digest))

        self.assertEqual("ok", result["status"])
        self.assertEqual("503", self.link(U1).remote_id)

    def test_a_failed_schedule_keeps_the_link_so_the_retry_updates(self) -> None:
        digest = self.insert(U1, UNIT)
        original = self.garmin.schedule_workout
        self.garmin.schedule_workout = Mock(side_effect=_http_error(500))  # type: ignore[method-assign]

        self.assertEqual("error", self.push((U1, digest))["status"])
        self.assertEqual(
            ("501", None), (self.link(U1).remote_id, self.link(U1).baseline_hash)
        )

        self.garmin.schedule_workout = original  # type: ignore[method-assign]
        self.assertEqual("ok", self.push((U1, digest))["status"])
        self.assertEqual(["501"], list(self.garmin.workouts))
        self.assertEqual(garmin_fingerprint(UNIT), self.link(U1).baseline_hash)

    def test_a_schedule_without_id_is_looked_up_or_left_incomplete(self) -> None:
        digest = self.insert(U1, UNIT)
        original = self.garmin.schedule_workout

        def no_id(workout_id, day):
            original(workout_id, day)
            return {}

        self.garmin.schedule_workout = no_id  # type: ignore[method-assign]
        self.assertEqual("ok", self.push((U1, digest))["status"])
        self.assertEqual("502", self.link(U1).remote_external_id)

        self.garmin.get_scheduled_workouts_by_period = lambda start, end: []  # type: ignore[method-assign]
        result = self.push((U1, digest))
        self.assertEqual("error", result["status"])
        self.assertIn("Termin-ID", result["results"][0]["error"])
        self.assertIsNone(self.link(U1).baseline_hash)

    def test_a_schedule_without_id_is_reused_by_the_retry(self) -> None:
        digest = self.insert(U1, UNIT)
        original = self.garmin.schedule_workout
        lookup = self.garmin.get_scheduled_workouts_by_period

        def no_id(workout_id, day):
            original(workout_id, day)
            return {}

        self.garmin.schedule_workout = no_id  # type: ignore[method-assign]
        self.garmin.get_scheduled_workouts_by_period = lambda start, end: []  # type: ignore[method-assign]
        self.assertEqual("error", self.push((U1, digest))["status"])
        self.assertIsNone(self.link(U1).remote_external_id)

        self.garmin.get_scheduled_workouts_by_period = lookup  # type: ignore[method-assign]
        self.assertEqual("ok", self.push((U1, digest))["status"])

        # The retry found the earlier schedule instead of adding a second one.
        self.assertEqual({"502": ("501", "2026-11-09")}, self.garmin.schedules)
        self.assertEqual("502", self.link(U1).remote_external_id)

    def test_a_changed_read_back_is_never_scheduled(self) -> None:
        def altered(change):
            plain = FakeGarmin.upload_workout

            def upload(document):
                saved = plain(self.garmin, document)
                stored = self.garmin.workouts[str(saved["workoutId"])]
                group = stored["workoutSegments"][0]["workoutSteps"][0]
                change(group, group["workoutSteps"][0])
                return saved

            return upload

        def drop_weight(_group, step):
            del step["weightValue"]

        digest = self.insert(U1, UNIT)
        for name, change in (
            ("reps", lambda g, s: s.update(endConditionValue=6.0)),
            ("sets", lambda g, s: g.update(numberOfIterations=3)),
            ("weight", lambda g, s: s.update(weightValue=60.0)),
            ("dropped weight", drop_weight),
        ):
            with self.subTest(name):
                self.garmin.upload_workout = altered(change)  # type: ignore[method-assign]
                result = self.push((U1, digest))
                self.assertEqual("error", result["status"])
                self.assertIn(
                    "nicht vollständig übernommen", result["results"][0]["error"]
                )
                self.assertEqual({}, self.garmin.schedules)

        # A weight in a unit this code does not know is not a mismatch.
        self.garmin.upload_workout = altered(  # type: ignore[method-assign]
            lambda g, s: s.update(weightValue=12.6, weightUnit={"unitKey": "stone"})
        )
        self.assertEqual("ok", self.push((U1, digest))["status"])

    def test_without_an_sdk_login_nothing_is_started(self) -> None:
        digest = self.insert(U1, UNIT)
        self.service._write_ready = lambda: False

        with self.assertRaises(AppError) as raised:
            self.push((U1, digest))

        self.assertEqual("garmin_sdk_required", raised.exception.reason)
        self.assertEqual(0, self.sessions)
        self.assertIsNone(self.link(U1))

    def test_blanked_exercise_names_are_deleted_and_never_scheduled(self) -> None:
        self.garmin.blank_names = True

        result = self.push((U1, self.insert(U1, UNIT)))

        self.assertEqual("error", result["status"])
        self.assertIn("nicht vollständig übernommen", result["results"][0]["error"])
        self.assertEqual({}, self.garmin.workouts)
        self.assertNotIn("schedule", [call[0] for call in self.garmin.calls])
        self.assertIsNone(self.link(U1))

    def test_a_failed_read_back_keeps_the_new_workout_linked(self) -> None:
        digest = self.insert(U1, UNIT)
        original = self.garmin.get_workout_by_id
        self.garmin.get_workout_by_id = Mock(side_effect=_http_error(503))  # type: ignore[method-assign]

        self.assertEqual("error", self.push((U1, digest))["status"])
        self.assertEqual("501", self.link(U1).remote_id)

        self.garmin.get_workout_by_id = original  # type: ignore[method-assign]
        self.push((U1, digest))
        self.assertEqual(["501"], list(self.garmin.workouts))

    def test_a_blanked_update_is_unscheduled_and_kept_linked(self) -> None:
        digest = self.insert(U1, UNIT)
        self.push((U1, digest))
        original = self.garmin.update_workout

        def blanking_update(workout_id, document):
            original(workout_id, document)
            group = self.garmin.workouts[workout_id]["workoutSegments"][0]
            group["workoutSteps"][0]["workoutSteps"][0]["exerciseName"] = None
            return {}

        self.garmin.update_workout = blanking_update  # type: ignore[method-assign]

        result = self.push((U1, digest))

        self.assertEqual("error", result["status"])
        self.assertEqual({}, self.garmin.schedules)
        link = self.link(U1)
        self.assertEqual(
            ("501", None, None),
            (link.remote_id, link.remote_external_id, link.baseline_hash),
        )

    def test_local_problems_write_nothing_and_skip_the_login(self) -> None:
        cases = {
            U1: {
                **UNIT,
                "strength_structure": [{"name": "Copenhagen", "sets": 2, "reps": 8}],
            },
            U2: {**UNIT, "date": "2026-11-05"},
            U3: {**UNIT, "sport": "Ride"},
            # 14 days ahead lies past Garmin's horizon (#4456).
            "44444444-4444-4444-8444-444444444444": {**UNIT, "date": "2026-11-20"},
        }
        entries = [
            (local_id, self.insert(local_id, unit)) for local_id, unit in cases.items()
        ]

        result = self.push(*entries)

        self.assertEqual("error", result["status"])
        self.assertEqual(0, self.sessions)
        errors = [item["error"] for item in result["results"]]
        self.assertIn("Keine Garmin-Übung zugeordnet: Copenhagen", errors[0])
        self.assertIn("Vergangene", errors[1])
        self.assertIn("Nur Kraft- und Laufeinheiten", errors[2])
        self.assertEqual("Garmin bekommt nur die nächsten 14 Tage.", errors[3])

    def test_stale_hash_and_tombstone_are_conflicts(self) -> None:
        self.insert(U1, UNIT)
        digest = self.insert(U2, UNIT, tombstone=1)

        result = self.push((U1, "b" * 64), (U2, digest))

        self.assertEqual(
            ["conflict", "conflict"], [item["status"] for item in result["results"]]
        )
        self.assertEqual([], self.garmin.calls)

    def test_an_outage_stops_the_remaining_units_without_garmin_text(self) -> None:
        first, second = self.insert(U1, UNIT), self.insert(U2, UNIT)
        self.garmin.fail = _http_error(503)

        result = self.push((U1, first), (U2, second))

        # The first upload failed before any call was recorded; the second never ran.
        self.assertEqual([], self.garmin.calls)
        messages = [item["error"] for item in result["results"]]
        self.assertIn("HTTP 503", messages[0])
        self.assertIn("beendet", messages[1])
        self.assertNotIn("SECRET", " ".join(messages))

    def test_a_client_rejection_fails_only_that_unit(self) -> None:
        first, second = self.insert(U1, UNIT), self.insert(U2, UNIT)
        rejected = _http_error(400)
        original = self.garmin.upload_workout
        calls = {"count": 0}

        def upload(document):
            calls["count"] += 1
            if calls["count"] == 1:
                raise rejected
            return original(document)

        self.garmin.upload_workout = upload  # type: ignore[method-assign]

        result = self.push((U1, first), (U2, second))

        self.assertEqual(
            ["error", "synced"], [item["status"] for item in result["results"]]
        )
        self.assertIn("abgelehnt (HTTP 400)", result["results"][0]["error"])

    def test_remove_deletes_only_the_linked_workout_and_schedule(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.garmin.workouts["999"] = {"workoutName": "Fremd"}
        self.garmin.schedules["998"] = ("999", "2026-11-09")
        self.garmin.calls.clear()

        result = self.service.sync(
            {"entries": [{"library_workout_id": U1, "remove": True}]}
        )

        self.assertEqual(
            ("synced", "removed"),
            (result["results"][0]["status"], result["results"][0]["action"]),
        )
        self.assertEqual([("unschedule", "502"), ("delete", "501")], self.garmin.calls)
        self.assertEqual(["999"], list(self.garmin.workouts))
        self.assertEqual(["998"], list(self.garmin.schedules))
        self.assertIsNone(self.link(U1))

    # --- Orphans: workouts sent for units that no longer exist --------------

    def sync_with_cleanup(self, *entries: tuple[str, str]) -> dict:
        """Run the job the calendar button or the Coach card creates."""
        selected = [
            {"library_workout_id": i, "expected_payload_hash": h} for i, h in entries
        ]
        orphans = find_orphans_listed(self.database_manager)
        return self.service.sync({"entries": [*selected, *removal_entries(orphans)]})

    def orphan_ids(self) -> list[str]:
        return [item.local_id for item in find_orphans_listed(self.database_manager)]

    def retire(self, local_id: str, payload: dict) -> None:
        self.update(local_id, {**payload, "local_deleted": True, "archived": True})

    def test_a_replaced_unit_is_removed_and_its_successor_scheduled(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.retire(U1, UNIT)
        replacement = self.insert(U2, {**UNIT, "name": "Kraft B"})
        self.assertEqual([U1], self.orphan_ids())

        result = self.sync_with_cleanup((U2, replacement))

        self.assertEqual("ok", result["status"])
        self.assertEqual(
            ["synced", "synced"], [item["status"] for item in result["results"]]
        )
        self.assertEqual(["503"], list(self.garmin.workouts))
        self.assertEqual({"504": ("503", "2026-11-09")}, self.garmin.schedules)
        self.assertEqual("503", self.link(U2).remote_id)
        self.assertIsNone(self.link(U1))
        self.assertEqual([], self.orphan_ids())

    def test_a_moved_unit_keeps_one_schedule_and_is_no_orphan(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        moved = self.update(U1, {**UNIT, "date": "2026-11-12"})

        self.assertEqual([], self.orphan_ids())
        self.sync_with_cleanup((U1, moved))

        self.assertEqual(
            ["2026-11-12"], [day for _wid, day in self.garmin.schedules.values()]
        )

    def test_deleted_and_vanished_units_are_removed_on_the_next_sync(self) -> None:
        self.push((U1, self.insert(U1, UNIT)), (U2, self.insert(U2, UNIT)))
        with self.database_manager.unit_of_work() as db:
            db.execute("UPDATE planned_units SET tombstone=1 WHERE local_id=?", (U1,))
            db.execute("DELETE FROM planned_units WHERE local_id=?", (U2,))
        self.assertEqual({U1, U2}, set(self.orphan_ids()))
        # #4456: the diagnostics count both links, the deleted one without a day.
        with self.database_manager.reader() as db:
            self.assertEqual(
                {
                    "total": 2,
                    "past": 0,
                    "future": 1,
                    "without_day": 1,
                    "orphans": 2,
                    "future_days": {
                        "days_0_6": 1,
                        "days_7_13": 0,
                        "days_14_27": 0,
                        "days_28_plus": 0,
                    },
                },
                summarize_garmin_own_workouts(db, TODAY),
            )

        result = self.service.sync(
            {"entries": removal_entries(find_orphans_listed(self.database_manager))}
        )

        self.assertEqual("ok", result["status"])
        self.assertEqual({}, self.garmin.workouts)
        self.assertEqual({}, self.garmin.schedules)
        self.assertEqual([], self.orphan_ids())

    def test_a_unit_that_is_no_strength_unit_any_more_is_an_orphan(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.update(U1, {**UNIT, "sport": "Ride"})

        self.assertEqual([U1], self.orphan_ids())

    def test_a_linked_unit_that_became_unpushable_is_an_orphan(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        unmapped = [{"name": "Copenhagen Plank", "sets": 2, "reps": 8}]
        for name, structure in (("empty", []), ("unmapped", unmapped)):
            with self.subTest(structure=name):
                self.update(U1, {**UNIT, "strength_structure": structure})

                self.assertEqual([U1], self.orphan_ids())
                result = self.service.sync(
                    {
                        "entries": removal_entries(
                            find_orphans_listed(self.database_manager)
                        )
                    }
                )

                self.assertEqual("ok", result["status"])
                self.assertIsNone(self.link(U1))
                self.assertEqual({}, self.garmin.workouts)
                self.push((U1, self.update(U1, UNIT)))

    def test_a_linked_unit_with_a_mappable_structure_is_no_orphan(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))

        self.assertEqual([], self.orphan_ids())

    def test_a_unit_with_an_unreadable_payload_is_no_orphan(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        with self.database_manager.unit_of_work() as db:
            db.execute("UPDATE planned_units SET payload='[]' WHERE local_id=?", (U1,))

        self.assertEqual([], self.orphan_ids())

    def test_a_listed_leftover_removed_meanwhile_is_not_a_failure(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.retire(U1, UNIT)
        stale = removal_entries(find_orphans_listed(self.database_manager))
        self.service.sync({"entries": stale})

        result = self.service.sync({"entries": stale})

        self.assertEqual("ok", result["status"])
        self.assertEqual("already_synced", result["results"][0]["status"])

    def test_the_card_shows_a_selected_archived_unit_as_a_push(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.retire(U1, UNIT)

        arguments = _approved_garmin_arguments(
            {"entries": [{"local_id": U1, "remove": False}]},
            {},
            self.database_manager,
            TODAY,
        )
        details = _garmin_approval_details(arguments, self.database_manager, TODAY)

        self.assertEqual(
            [("Kraft A", "An Garmin")],
            [(item["name"], item["sport"]) for item in details],
        )

    def test_a_foreign_garmin_workout_is_never_touched(self) -> None:
        self.garmin.workouts["999"] = {"workoutName": "Mein eigenes"}
        self.garmin.schedules["998"] = ("999", "2026-11-09")
        self.push((U1, self.insert(U1, UNIT)))
        self.retire(U1, UNIT)
        self.garmin.calls.clear()

        result = self.sync_with_cleanup()

        self.assertEqual("ok", result["status"])
        self.assertEqual({"999": {"workoutName": "Mein eigenes"}}, self.garmin.workouts)
        self.assertEqual({"998": ("999", "2026-11-09")}, self.garmin.schedules)
        touched = {call[1] for call in self.garmin.calls}
        self.assertTrue({"999", "998"}.isdisjoint(touched))

    def test_a_failed_orphan_removal_keeps_its_link_for_the_next_sync(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.retire(U1, UNIT)
        original = self.garmin.delete_workout
        self.garmin.delete_workout = Mock(side_effect=_http_error(500))  # type: ignore[method-assign]

        failed = self.sync_with_cleanup()
        self.assertEqual("error", failed["status"])
        self.assertIn(
            "Altes Garmin-Workout nicht entfernt", failed["results"][0]["error"]
        )
        self.assertEqual([U1], self.orphan_ids())

        self.garmin.delete_workout = original  # type: ignore[method-assign]
        self.assertEqual("ok", self.sync_with_cleanup()["status"])
        self.assertEqual([], self.orphan_ids())

    def test_the_fallback_upload_removes_what_it_replaces(self) -> None:
        digest = self.insert(U1, UNIT)
        self.push((U1, digest))
        # Garmin lost the workout but kept its schedule entry.
        del self.garmin.workouts["501"]
        self.garmin.calls.clear()

        result = self.push((U1, digest))

        self.assertEqual("ok", result["status"])
        self.assertEqual(
            [
                ("update", "501"),
                ("unschedule", "502"),
                ("delete", "501"),
                # An earlier upload whose answer was lost is looked for first.
                ("list", 0),
                ("upload", "503"),
                ("get", "503"),
                ("schedule", "503", "2026-11-09"),
            ],
            self.garmin.calls,
        )
        self.assertEqual({"504": ("503", "2026-11-09")}, self.garmin.schedules)
        self.assertEqual(["503"], list(self.garmin.workouts))

    def test_every_sent_workout_carries_the_marker(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))

        description = self.garmin.workouts["501"]["description"]
        self.assertTrue(description.startswith("Pacecraft\n"))
        self.assertIn("Kniebeuge", description)

    def test_the_card_lists_the_removals_it_adds(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.retire(U1, UNIT)
        digest = self.insert(U2, {**UNIT, "name": "Kraft B"})

        arguments = _approved_garmin_arguments(
            {"entries": [{"local_id": U2, "remove": False}]},
            {},
            self.database_manager,
            TODAY,
        )
        details = _garmin_approval_details(arguments, self.database_manager, TODAY)

        self.assertEqual(
            [
                {"library_workout_id": U2, "expected_payload_hash": digest},
                {"library_workout_id": U1, "remove": True},
            ],
            arguments["entries"],
        )
        self.assertEqual(
            [("Kraft B", "An Garmin"), ("Kraft A", "Wird bei Garmin entfernt")],
            [(item["name"], item["sport"]) for item in details],
        )

    def test_the_calendar_lists_the_removals_on_a_unit_garmin_waits_for(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        self.retire(U1, UNIT)
        self.insert(U2, {**UNIT, "name": "Kraft B"})
        with self.database_manager.reader() as db:
            rows = db.execute(
                "SELECT local_id, payload, sync_state FROM planned_units "
                "WHERE local_id=?",
                (U2,),
            ).fetchall()
        pairs = [(row, json.loads(row["payload"])) for row in rows]

        attach_push_state(
            pairs,
            {},
            orphans=find_orphans_listed(self.database_manager),
            today=TODAY,
        )

        self.assertEqual(
            {"garmin": [{"id": U1, "name": "Kraft A", "date": "2026-11-09"}]},
            pairs[0][1]["push_cleanup"],
        )

    def test_undoing_a_created_unit_keeps_its_garmin_link(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        with self.database_manager.unit_of_work() as db:
            db.execute("DELETE FROM planned_units WHERE local_id=?", (U1,))
            RemoteLinkRepository().delete_for_entity(
                db, RemoteEntityKind.PLANNED_UNIT, U1, keep=("garmin",)
            )

        self.assertEqual([U1], self.orphan_ids())
        self.assertEqual(
            "Gelöschte Einheit", find_orphans_listed(self.database_manager)[0].name
        )

    def test_remove_without_a_link_has_nothing_left_to_do(self) -> None:
        # e.g. a listed leftover another sync removed first
        result = self.service.sync(
            {"entries": [{"library_workout_id": U1, "remove": True}]}
        )

        self.assertEqual("ok", result["status"])
        self.assertEqual("already_synced", result["results"][0]["status"])
        self.assertEqual(0, self.sessions)


@needs_catalogue
class AutoSendTests(PushHarness):
    """After a refresh Garmin gets the units it waits for inside the horizon
    (athlete decision 2026-12-01, #4456)."""

    def setUp(self) -> None:
        super().setUp()
        self.illness: set[str] = set()
        self.service._auto_candidates = self.candidates
        self.service._illness_unit_ids = lambda: set(self.illness)

    def candidates(self) -> list[dict]:
        """The calendar's projection, as ``PlannedUnitService.list`` makes it."""
        with self.database_manager.reader() as db:
            rows = db.execute(
                "SELECT * FROM planned_units WHERE tombstone=0"
            ).fetchall()
            pairs = [(row, json.loads(row["payload"])) for row in rows]
            for _row, payload in pairs:
                payload["local_id"] = _row["local_id"]
            attach_push_state(pairs, garmin_baselines(db), {}, set(), today=TODAY)
        return [payload for _row, payload in pairs]

    def state(self) -> dict:
        with self.database_manager.reader() as db:
            return json.loads(KeyValueRepository(str).get(db, AUTO_SEND_KEY) or "{}")

    def test_it_sends_the_nearest_units_within_the_run_and_day_bounds(self) -> None:
        units = [f"{index:08d}-1111-4111-8111-111111111111" for index in range(9)]
        for index, local_id in enumerate(units):
            self.insert(local_id, {**UNIT, "date": f"2026-11-{6 + index:02d}"})
        # Past the horizon and a ride: Garmin never waits for them.
        self.insert(U1, {**UNIT, "date": "2026-11-20"})
        self.insert(U2, {**UNIT, "sport": "Ride"})

        # A Garmin refresh job removes, then sends.
        GarminJobAdapter(jobs=Mock(), plan_push=self.service).execute(
            {"id": "j"}, {}, "r", job_type="refresh"
        )

        self.assertEqual(units[:7], sorted(u for u in units if self.link(u)))
        self.assertEqual({"budget": 2}, self.state()["last"]["skipped"])
        with self.database_manager.reader() as db:
            report = summarize_garmin_auto_send(db, TODAY)
            # A later day has sent nothing yet.
            later = summarize_garmin_auto_send(db, date(2026, 11, 7))
        self.assertEqual(
            (7, 7, 2, "ok"),
            (
                report["sent_today"],
                report["created"],
                report["skipped"]["budget"],
                report["last_outcome"],
            ),
        )
        self.assertNotIn(units[0], json.dumps(report))
        self.assertEqual(0, later["sent_today"])
        self.assertEqual(2, self.service.auto_send())
        self.assertEqual(0, self.service.auto_send())
        self.assertIsNone(self.link(U1))
        self.assertIsNone(self.link(U2))
        self.assertEqual(
            (9, "ok"), (self.state()["sent"], self.state()["last_outcome"])
        )
        # 28 a day: a day that already sent 27 sends one more.
        changed = [
            self.update(local_id, {**UNIT, "name": "B", "date": f"2026-11-{6 + i:02d}"})
            for i, local_id in enumerate(units)
        ]
        self.assertEqual(9, len(changed))
        with self.database_manager.unit_of_work() as db:
            KeyValueRepository(str).set(
                db, AUTO_SEND_KEY, json.dumps({**self.state(), "sent": 27})
            )
        self.assertEqual(1, self.service.auto_send())

    def test_illness_removal_on_purpose_and_blocked_units_wait(self) -> None:
        self.push((U1, self.insert(U1, UNIT)))
        # "Aus Garmin entfernen" in the app: the unit stays off.
        self.service.sync({"entries": [{"library_workout_id": U1, "remove": True}]})
        self.insert(U2, UNIT)
        self.illness.add(U2)
        self.insert(U3, {**UNIT, "strength_structure": []})
        self.garmin.calls.clear()

        self.assertEqual(0, self.service.auto_send())

        self.assertEqual([], self.garmin.calls)
        self.assertEqual(
            {"left_off": 1, "illness": 1, "blocked": 1},
            self.state()["last"]["skipped"],
        )
        # The athlete's own send ends the removal on purpose.
        self.push((U1, planned_units.plan_push_payload_hash(json.dumps(UNIT))))
        self.update(U1, {**UNIT, "name": "Kraft B"})
        self.illness.clear()
        self.assertEqual(2, self.service.auto_send())

    def test_a_workout_deleted_in_garmin_connect_is_not_uploaded_again(self) -> None:
        self.insert(U1, UNIT)
        self.assertEqual(1, self.service.auto_send())
        del self.garmin.workouts["501"]
        self.update(U1, {**UNIT, "name": "Kraft B"})
        self.garmin.calls.clear()

        self.assertEqual(0, self.service.auto_send())

        self.assertNotIn("upload", [call[0] for call in self.garmin.calls])
        self.assertIsNone(self.link(U1))
        self.assertEqual({}, self.garmin.schedules)
        self.assertEqual(1, self.state()["last"]["left_off"])
        self.assertEqual(0, self.service.auto_send())

    def test_a_lost_upload_answer_is_taken_instead_of_a_second_upload(self) -> None:
        digest = self.insert(U1, UNIT)
        upload = self.garmin.upload_workout

        def lost(document):
            upload(document)
            raise _http_error(503)

        with patch.object(self.garmin, "upload_workout", side_effect=lost):
            self.assertEqual("error", self.push((U1, digest))["status"])
        self.assertIsNone(self.link(U1))
        # Another unit of the same name without the token is never taken.
        self.garmin.workouts["900"] = {
            "workoutName": "Kraft A",
            "description": "Pacecraft\npacecraft:other",
        }
        self.garmin.calls.clear()

        self.assertEqual("ok", self.push((U1, digest))["status"])

        self.assertEqual({"501", "900"}, set(self.garmin.workouts))
        self.assertEqual("501", self.link(U1).remote_id)
        self.assertNotIn("upload", [call[0] for call in self.garmin.calls])
        self.assertIn(("update", "501"), self.garmin.calls)

    def test_a_unit_failing_twice_waits_for_the_next_day(self) -> None:
        self.insert(U1, UNIT)
        with patch.object(
            self.garmin, "upload_workout", side_effect=_http_error(400)
        ) as upload:
            self.assertEqual(0, self.service.auto_send())
            self.assertEqual(0, self.service.auto_send())
            self.assertEqual(0, self.service.auto_send())

        self.assertEqual(2, upload.call_count)
        self.assertEqual({"failed_today": 1}, self.state()["last"]["skipped"])

    def test_a_failing_unit_goes_last_and_backs_off_over_days(self) -> None:
        # Fable on #4466: failures never starve the others, and a unit that keeps
        # failing waits 1, 2, 4 ... days.
        self.insert(U1, {**UNIT, "date": "2026-11-06"})
        self.insert(U2, {**UNIT, "name": "Kraft B", "date": "2026-11-08"})
        upload = self.garmin.upload_workout

        def refuse_first(document):
            if document["workoutName"] == "Kraft A":
                raise _http_error(400)
            return upload(document)

        with (
            patch.object(self.garmin, "upload_workout", side_effect=refuse_first),
            patch(f"{GarminStrengthPushService.__module__}._AUTO_PER_RUN", 1),
        ):
            self.assertEqual(0, self.service.auto_send())  # U1, the nearest, fails
            self.assertEqual(1, self.service.auto_send())  # U2 goes before it now
            self.assertEqual(0, self.service.auto_send())  # U1's second attempt
            self.assertEqual(0, self.service.auto_send())
            self.assertEqual({"failed_today": 1}, self.state()["last"]["skipped"])
            # A second failing day makes it wait two days.
            self.update(U1, {**UNIT, "date": "2026-11-12"})
            for day, tried in (
                (date(2026, 11, 7), 2),
                (date(2026, 11, 8), 0),
                (date(2026, 11, 9), 2),
            ):
                self.service._today = partial(_same, day)
                with self.subTest(day=day):
                    calls = len(self.garmin.calls)
                    self.service.auto_send()
                    self.service.auto_send()
                    uploads = [c for c in self.garmin.calls[calls:] if c[0] == "list"]
                    self.assertEqual(tried, len(uploads))

    def test_the_reconcile_takes_the_newest_copy_of_the_unit(self) -> None:
        # Fable on #4466: an older copy must not win over the lost upload.
        digest = self.insert(U1, UNIT)
        for workout_id in ("300", "950"):
            self.garmin.workouts[workout_id] = {
                "workoutName": "Kraft A",
                "description": f"Pacecraft\nKniebeuge\npacecraft:{U1}",
            }

        self.assertEqual("ok", self.push((U1, digest))["status"])

        self.assertEqual("950", self.link(U1).remote_id)
        self.assertNotIn(("get", "300"), self.garmin.calls)

    def test_a_unit_refused_locally_uses_no_send(self) -> None:
        self.insert(U1, {**UNIT, "date": "2026-11-06"})
        self.insert(U2, {**UNIT, "name": "Kraft B", "date": "2026-11-08"})
        stale = self.candidates()
        for unit in stale:
            if unit["local_id"] == U1:
                unit["payload_hash"] = "0" * 64  # changed since the projection
        self.service._auto_candidates = lambda: stale

        with patch(f"{GarminStrengthPushService.__module__}._AUTO_PER_RUN", 1):
            self.assertEqual(1, self.service.auto_send())

        self.assertIsNone(self.link(U1))
        self.assertIsNotNone(self.link(U2))

    def test_a_unit_completed_today_is_not_sent(self) -> None:
        self.insert(U1, {**UNIT, "date": "2026-11-06"})
        self.service._completed_unit_ids = lambda: {U1}

        self.assertEqual(0, self.service.auto_send())

        self.assertEqual({"completed": 1}, self.state()["last"]["skipped"])

    def test_left_off_marks_of_gone_units_are_pruned(self) -> None:
        self.insert(U1, {**UNIT, "date": "2026-11-06"})
        with self.database_manager.unit_of_work() as db:
            KeyValueRepository(str).set(db, AUTO_OFF_KEY, json.dumps([U1, U2]))

        self.assertEqual(0, self.service.auto_send())

        with self.database_manager.reader() as db:
            marks = json.loads(KeyValueRepository(str).get(db, AUTO_OFF_KEY) or "[]")
        self.assertEqual([U1], marks)

    def test_an_outage_uses_no_attempt_of_the_units_it_left_untried(self) -> None:
        self.insert(U1, UNIT)
        self.insert(U2, {**UNIT, "date": "2026-11-07"})
        self.garmin.fail = _http_error(503)

        self.assertEqual(0, self.service.auto_send())

        # The nearer unit failed; the later one was never tried and keeps its tries.
        self.assertEqual({U2: 1}, self.state()["attempts"])
        self.assertEqual(
            (1, 1), (self.state()["last"]["failed"], self.state()["last"]["stopped"])
        )
        self.garmin.fail = None
        self.assertEqual(2, self.service.auto_send())

    def test_a_broken_state_read_never_fails_the_refresh(self) -> None:
        self.insert(U1, UNIT)
        with patch.object(self.service, "_auto_state", side_effect=RuntimeError("db")):
            GarminJobAdapter(jobs=Mock(), plan_push=self.service).execute(
                {"id": "j"}, {}, "r", job_type="refresh"
            )
        self.assertEqual({}, self.state())

    def test_a_removal_on_purpose_landing_before_the_run_is_respected(self) -> None:
        self.insert(U1, UNIT)
        candidates = self.candidates()
        with self.database_manager.unit_of_work() as db:
            KeyValueRepository(str).set(db, AUTO_OFF_KEY, json.dumps([U1]))
        self.service._auto_candidates = lambda: candidates

        self.assertEqual(0, self.service.auto_send())

        self.assertIsNone(self.link(U1))
        self.assertEqual({"left_off": 1}, self.state()["last"]["skipped"])


class RunPushTests(PushHarness):
    """Run units reach Garmin as running workouts; they need no exercise catalogue."""

    def setUp(self) -> None:
        super().setUp()
        self.zones = ZoneSettings(lthr=170.0, max_hr=190.0)

    def steps(self, workout_id: str = "501") -> list[dict]:
        return self.garmin.workouts[workout_id]["workoutSegments"][0]["workoutSteps"]

    def test_push_uploads_a_running_workout_with_resolved_targets(self) -> None:
        result = self.push((U1, self.insert(U1, RUN)))

        self.assertEqual("ok", result["status"])
        self.assertEqual(
            [
                ("list", 0),
                ("upload", "501"),
                ("get", "501"),
                ("schedule", "501", "2026-11-09"),
            ],
            self.garmin.calls,
        )
        workout = self.garmin.workouts["501"]
        self.assertEqual("running", workout["sportType"]["sportTypeKey"])
        self.assertEqual(
            f"Pacecraft\n{RUN['description']}\npacecraft:{U1}", workout["description"]
        )
        first = self.steps()[0]
        self.assertEqual((102, 119), (first["targetValueOne"], first["targetValueTwo"]))
        link = self.link(U1)
        self.assertEqual(
            ("501", "502", garmin_fingerprint(RUN)),
            (link.remote_id, link.remote_external_id, link.baseline_hash),
        )

    def garmin_pending(self, unit: dict, *, local_id: str = U1) -> bool:
        """Whether the calendar offers the pushed run to Garmin with today's zones."""
        thresholds: Any = SimpleNamespace(
            unavailable=False,
            for_sport=lambda *_args: self.zones,
        )
        run_lthr = RunLthr(
            lambda: thresholds, lambda: TODAY, KeyValueRepository(lambda: "")
        )
        payload: dict[str, Any] = {**unit, "local_id": local_id}
        row = {"local_id": local_id, "payload": json.dumps(unit), "sync_state": "local"}
        with self.database_manager.reader() as db:
            resync = run_lthr.resync(db, [payload])
            attach_push_state([(row, payload)], garmin_baselines(db), {}, resync)
        return payload["push_pending"]["garmin"]

    def test_a_threshold_move_marks_a_pushed_relative_run_pending_until_resent(
        self,
    ) -> None:
        digest = self.insert(U1, RUN)
        self.push((U1, digest))
        self.assertFalse(self.garmin_pending(RUN))

        self.zones = ZoneSettings(lthr=175.0, max_hr=190.0)
        self.assertTrue(self.garmin_pending(RUN))

        self.push((U1, digest))
        self.assertFalse(self.garmin_pending(RUN))

    def test_a_threshold_move_marks_a_pushed_capped_run_pending(self) -> None:
        unit = {
            **RUN,
            "description": "- 10m Z1 HR",
            "session_focus": next(iter(HR_CAP_PERCENT)),
            "hr_cap": CAP,
        }
        self.push((U1, self.insert(U1, unit)))
        self.assertFalse(self.garmin_pending(unit))

        self.zones = ZoneSettings(lthr=175.0, max_hr=190.0)
        self.assertTrue(self.garmin_pending(unit))

    def test_a_threshold_move_leaves_an_absolute_only_run_alone(self) -> None:
        self.push((U1, self.insert(U1, RUN_ABSOLUTE)))

        self.zones = ZoneSettings(lthr=175.0, max_hr=190.0)

        self.assertFalse(self.garmin_pending(RUN_ABSOLUTE))

    def test_a_run_pushed_without_a_recorded_digest_is_never_flagged(self) -> None:
        self.push((U1, self.insert(U1, RUN)))
        with self.database_manager.unit_of_work() as db:
            KeyValueRepository(lambda: "").delete(db, run_sent_key(U1))

        self.zones = ZoneSettings(lthr=175.0, max_hr=190.0)

        self.assertFalse(self.garmin_pending(RUN))

    def test_a_run_that_cannot_be_built_now_is_not_flagged_here(self) -> None:
        self.push((U1, self.insert(U1, RUN)))

        self.zones = None

        self.assertFalse(self.garmin_pending(RUN))

    def test_the_heart_rate_cap_is_sent_as_bpm(self) -> None:
        unit = {
            **RUN,
            "description": "- 10m Z1 HR",
            "session_focus": next(iter(HR_CAP_PERCENT)),
            "hr_cap": CAP,
        }

        self.push((U1, self.insert(U1, unit)))

        resolved = resolved_range(CAP, 170.0)
        assert resolved is not None
        low, high = resolved
        step = self.steps()[0]
        self.assertEqual((low, high), (step["targetValueOne"], step["targetValueTwo"]))
        self.assertEqual("heart.rate.zone", step["targetType"]["workoutTargetTypeKey"])

    def test_a_heart_rate_cap_without_threshold_hr_writes_nothing(self) -> None:
        # The cap is percent of the threshold HR: without it the cap would be lost.
        self.zones = ZoneSettings(max_hr=190.0)
        unit = {
            **RUN,
            "description": "- 10m 140-150bpm",
            "session_focus": next(iter(HR_CAP_PERCENT)),
            "hr_cap": CAP,
        }

        result = self.push((U1, self.insert(U1, unit)))

        self.assertEqual("error", result["status"])
        self.assertIn("LSHF", result["results"][0]["error"])
        self.assertEqual([], self.garmin.calls)

    def test_a_second_push_updates_the_same_workout(self) -> None:
        self.push((U1, self.insert(U1, RUN)))
        moved = self.update(U1, {**RUN, "date": "2026-11-10"})
        self.garmin.calls.clear()

        self.push((U1, moved))

        self.assertEqual(
            [
                ("update", "501"),
                ("get", "501"),
                ("unschedule", "502"),
                ("schedule", "501", "2026-11-10"),
            ],
            self.garmin.calls,
        )
        self.assertEqual(["501"], list(self.garmin.workouts))

    def test_without_zones_only_absolute_targets_map(self) -> None:
        self.service = past_removal_service(self.database_manager, self.garmin)
        relative = self.insert(U1, RUN)
        absolute = self.insert(U2, RUN_ABSOLUTE)

        result = self.push((U1, relative), (U2, absolute))

        self.assertEqual("partial", result["status"])
        self.assertIn("LSHF", result["results"][0]["error"])
        self.assertEqual("synced", result["results"][1]["status"])
        self.assertIsNone(self.link(U1))
        self.assertEqual([("list", 0), ("upload", "501")], self.garmin.calls[:2])
        self.assertEqual(["501"], list(self.garmin.workouts))

    def test_a_relative_target_without_zones_writes_nothing(self) -> None:
        self.zones = None

        result = self.push((U1, self.insert(U1, RUN)))

        self.assertEqual("error", result["status"])
        self.assertIn("LSHF", result["results"][0]["error"])
        self.assertEqual([], self.garmin.calls)
        self.assertEqual(0, self.sessions)
        self.assertIsNone(self.link(U1))

    def test_other_sports_and_unparsable_text_are_refused(self) -> None:
        ride = self.insert(U1, {**RUN, "sport": "Ride"})
        plain = self.insert(U2, {**RUN, "description": "Locker laufen"})

        result = self.push((U1, ride), (U2, plain))

        self.assertIn("Nur Kraft- und Laufeinheiten", result["results"][0]["error"])
        self.assertEqual("error", result["results"][1]["status"])
        self.assertEqual([], self.garmin.calls)

    def test_a_workout_read_back_changed_is_deleted_and_never_scheduled(self) -> None:
        upload = self.garmin.upload_workout

        def altered(document):
            saved = upload(document)
            self.steps(str(saved["workoutId"]))[0]["targetValueOne"] = 1.0
            return saved

        with patch.object(self.garmin, "upload_workout", side_effect=altered):
            result = self.push((U1, self.insert(U1, RUN)))

        self.assertEqual("error", result["status"])
        self.assertIn("nicht vollständig übernommen", result["results"][0]["error"])
        self.assertEqual({}, self.garmin.workouts)
        self.assertEqual({}, self.garmin.schedules)
        self.assertIsNone(self.link(U1))

    def test_a_deleted_run_unit_is_an_orphan_and_a_valid_one_is_not(self) -> None:
        self.push((U1, self.insert(U1, RUN)))
        self.assertEqual(
            [], [i.local_id for i in find_orphans_listed(self.database_manager)]
        )

        self.update(U1, {**RUN, "local_deleted": True, "archived": True})
        self.assertEqual(
            [U1], [i.local_id for i in find_orphans_listed(self.database_manager)]
        )

        self.update(U1, {**RUN, "description": "Locker laufen"})
        self.assertEqual(
            [U1], [i.local_id for i in find_orphans_listed(self.database_manager)]
        )

        # A step Garmin can never take (a ramp) blocks the unit like missing steps.
        self.update(U1, {**RUN, "description": "- 10m ramp 120-140bpm"})
        self.assertEqual(
            [U1], [i.local_id for i in find_orphans_listed(self.database_manager)]
        )


def _same(value: Any) -> Any:
    return value


def find_orphans_listed(database_manager: DatabaseManager) -> list:
    with database_manager.reader() as db:
        return find_orphans(db, TODAY, limit=None)[0]


def past_removal_service(database_manager, garmin) -> GarminStrengthPushService:
    """A push service over ``database_manager`` that writes to the in-memory Garmin."""

    @contextmanager
    def session():
        yield garmin

    return GarminStrengthPushService(
        configured=lambda: True,
        database_manager=lambda: database_manager,
        sdk_session=session,
        today=lambda: TODAY,
        now=lambda: NOW,
        redactor=lambda text: text,
    )


def garmin_link(database_manager, local_id: str):
    with database_manager.unit_of_work() as db:
        return RemoteLinkRepository().get(
            db, RemoteEntityKind.PLANNED_UNIT, local_id, "garmin"
        )


class PastWorkoutRemovalTests(unittest.TestCase):
    """A refresh removes the app's own Garmin workouts of past days (#2185)."""

    def setUp(self) -> None:
        self.database_manager = temp_database(
            self, "past.sqlite", row_factory=row_factory, schema=True
        )
        self.garmin = FakeGarmin()
        self.service = past_removal_service(self.database_manager, self.garmin)
        # The one-time removal of unlinked workouts has its own tests below.
        self.cleanup({"done": True})

    def cleanup(self, state: dict | None = None) -> dict:
        """Set, or read, the one-time removal's stored progress (#2373)."""
        values = KeyValueRepository(str)
        with self.database_manager.unit_of_work() as db:
            if state is not None:
                values.set(db, APP_WORKOUT_CLEANUP_KEY, json.dumps(state))
            return json.loads(values.get(db, APP_WORKOUT_CLEANUP_KEY) or "{}")

    def link(self, local_id: str):
        return garmin_link(self.database_manager, local_id)

    def linked(
        self, local_id: str, day: str, *, tombstone: int = 0, unit: dict = UNIT
    ) -> str:
        payload = json.dumps({**unit, "date": day})
        with self.database_manager.unit_of_work() as db:
            db.execute(
                "INSERT INTO planned_units(id, local_id, payload, tombstone, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (local_id, local_id, payload, tombstone, "2026-11-01", "2026-11-01"),
            )
        workout_id = self.garmin._id()
        schedule_id = self.garmin._id()
        self.garmin.workouts[workout_id] = {"workoutName": "Kraft A"}
        self.garmin.schedules[schedule_id] = (workout_id, day)
        with self.database_manager.unit_of_work() as db:
            RemoteLinkRepository().upsert(
                db,
                RemoteLink(
                    entity_kind=RemoteEntityKind.PLANNED_UNIT,
                    local_id=local_id,
                    provider="garmin",
                    sync_state=RemoteLinkState.SYNCED,
                    remote_id=workout_id,
                    remote_external_id=schedule_id,
                ),
            )
        return workout_id

    def test_refresh_deletes_linked_workouts_of_past_days_only(self) -> None:
        self.linked(U1, "2026-11-05")
        today = self.linked(U2, "2026-11-06")
        self.linked(U3, "2026-11-04", tombstone=1)
        self.garmin.workouts["999"] = {"workoutName": "eigenes Workout"}
        adapter = GarminJobAdapter(jobs=Mock(), plan_push=self.service)

        adapter.execute({"id": "j"}, {}, "r", job_type="refresh")

        # The past ones are unscheduled and deleted, oldest day first; today's
        # workout and a workout the app never linked stay.
        self.assertEqual(
            [
                ("unschedule", "506"),
                ("delete", "505"),
                ("unschedule", "502"),
                ("delete", "501"),
            ],
            self.garmin.calls,
        )
        self.assertEqual({today, "999"}, set(self.garmin.workouts))
        self.assertEqual(
            [None, today, None],
            [getattr(self.link(u), "remote_id", None) for u in (U1, U2, U3)],
        )

    def test_a_linked_run_workout_of_a_past_day_is_removed(self) -> None:
        past = self.linked(U1, "2026-11-05", unit=RUN)
        upcoming = self.linked(U2, "2026-11-07", unit=RUN)

        self.assertEqual(1, self.service.remove_past())

        self.assertEqual({upcoming}, set(self.garmin.workouts))
        self.assertIsNone(self.link(U1))
        self.assertEqual(upcoming, self.link(U2).remote_id)
        self.assertNotIn(past, self.garmin.workouts)

    def test_a_refresh_removes_upcoming_workouts_of_gone_or_later_units(self) -> None:
        # Athlete decision 2026-12-01 (#4456): a deleted, archived or tombstoned
        # unit and one moved past the 14-day horizon lose their workout at once;
        # a unit inside the horizon, a live unit that only became unsendable
        # and a workout the app never linked stay.
        archived, blocked = (
            "44444444-4444-4444-8444-444444444444",
            "55555555-5555-4555-8555-555555555555",
        )
        tombstoned = self.linked(U1, "2026-11-10", tombstone=1)
        later = self.linked(U2, "2026-11-20")  # 14 days ahead: beyond
        inside = self.linked(U3, "2026-11-19")  # 13 days ahead: the last one
        self.linked(archived, "2026-11-08", unit={**UNIT, "archived": True})
        kept = self.linked(
            blocked, "2026-11-08", unit={**UNIT, "strength_structure": []}
        )
        # A unit deleted in the calendar, and one deleted for good (the undo of
        # its creation keeps only its link, no unit row).
        deleted, gone = (
            "77777777-7777-4777-8777-777777777777",
            "88888888-8888-4888-8888-888888888888",
        )
        self.linked(deleted, "2026-11-12", unit={**UNIT, "local_deleted": True})
        self.linked(gone, "2026-11-11")
        with self.database_manager.unit_of_work() as db:
            db.execute("DELETE FROM planned_units WHERE local_id=?", (gone,))
        self.garmin.workouts["999"] = {"workoutName": "eigenes Workout"}

        self.assertEqual(5, self.service.remove_past())

        self.assertEqual({inside, kept, "999"}, set(self.garmin.workouts))
        self.assertNotIn(tombstoned, self.garmin.workouts)
        self.assertNotIn(later, self.garmin.workouts)
        self.assertEqual(
            [None, None, inside, None, kept, None, None],
            [
                getattr(self.link(u), "remote_id", None)
                for u in (U1, U2, U3, archived, blocked, deleted, gone)
            ],
        )
        # Each removed workout's calendar entry went too: no orphan schedule.
        self.assertEqual(
            {inside, kept}, {owner for owner, _day in self.garmin.schedules.values()}
        )
        # A gone unit's workout Garmin refuses still waits, and says so.
        waiting = "66666666-6666-4666-8666-666666666666"
        refused = self.linked(waiting, "2026-11-09", tombstone=1)
        with patch.object(self.garmin, "delete_workout", side_effect=_http_error(403)):
            self.assertEqual(0, self.service.remove_past())
        self.assertEqual(refused, self.link(waiting).remote_id)
        self.assertEqual(1, self.cleanup()["pending"])

    def test_a_refused_workout_keeps_its_link_and_the_others_still_go(self) -> None:
        refused = self.linked(U3, "2026-11-04")
        self.linked(U1, "2026-11-05")
        delete = self.garmin.delete_workout

        def refuse(workout_id):
            if workout_id == refused:
                raise _http_error(403)
            return delete(workout_id)

        with patch.object(self.garmin, "delete_workout", side_effect=refuse):
            self.assertEqual(1, self.service.remove_past())

        self.assertIsNone(self.link(U1))
        self.assertEqual(refused, self.link(U3).remote_id)

    def test_refusals_bound_the_attempts_of_one_refresh(self) -> None:
        units = [f"{index:08d}-1111-4111-8111-111111111111" for index in range(41)]
        for index, local_id in enumerate(units):
            self.linked(local_id, f"2026-10-{index % 28 + 1:02d}")

        with patch.object(
            self.garmin, "delete_workout", side_effect=_http_error(403)
        ) as delete:
            self.assertEqual(0, self.service.remove_past())

        # Every workout is refused: 40 attempts, then the next refresh goes on.
        self.assertEqual(40, delete.call_count)

    def test_refused_past_links_never_starve_a_gone_unit(self) -> None:
        # Fable on #4464: the gone units keep their own share of the attempts.
        units = [f"{index:08d}-1111-4111-8111-111111111111" for index in range(41)]
        refused = {
            self.linked(local_id, f"2026-10-{index % 28 + 1:02d}")
            for index, local_id in enumerate(units)
        }
        self.linked(U1, "2026-11-10", tombstone=1)
        delete = self.garmin.delete_workout

        def refuse(workout_id):
            if workout_id in refused:
                raise _http_error(403)
            return delete(workout_id)

        with patch.object(self.garmin, "delete_workout", side_effect=refuse) as calls:
            self.assertEqual(1, self.service.remove_past())

        self.assertIsNone(self.link(U1))
        self.assertEqual(40, calls.call_count)

    def test_a_unit_edited_during_the_run_keeps_its_workout(self) -> None:
        # Fable on #4464: a local edit takes no service lock, so each removal
        # checks its unit again right before it.
        self.linked(U1, "2026-11-10", tombstone=1)
        moved = self.linked(U2, "2026-11-20")
        discard = self.service._discard

        def edit_then_discard(client, workout_id, schedule_id):
            # The athlete moves U2 back inside the horizon meanwhile.
            with self.database_manager.unit_of_work() as db:
                db.execute(
                    "UPDATE planned_units SET payload=json_set(payload, '$.date', "
                    "'2026-11-12') WHERE local_id=?",
                    (U2,),
                )
            discard(client, workout_id, schedule_id)

        with patch.object(self.service, "_discard", side_effect=edit_then_discard):
            self.assertEqual(1, self.service.remove_past())

        self.assertIsNone(self.link(U1))
        self.assertEqual(moved, self.link(U2).remote_id)
        self.assertIn(moved, self.garmin.workouts)

    def test_a_workout_already_gone_still_drops_its_link(self) -> None:
        workout_id = self.linked(U1, "2026-11-05")
        del self.garmin.workouts[workout_id]
        self.garmin.schedules.clear()

        self.assertEqual(1, self.service.remove_past())

        self.assertIsNone(self.link(U1))

    def test_a_garmin_failure_keeps_the_links_and_never_raises(self) -> None:
        self.linked(U1, "2026-11-05")
        self.linked(U2, "2026-11-04")
        with patch.object(
            self.garmin, "unschedule_workout", side_effect=_http_error(500)
        ) as unschedule:
            self.assertEqual(0, self.service.remove_past())

        # One remote failure stops the run; both links stay for the next refresh.
        self.assertEqual(1, unschedule.call_count)
        self.assertIsNotNone(self.link(U1))
        self.assertIsNotNone(self.link(U2))

    def test_once_only_the_apps_workouts_without_an_upcoming_day_go(self) -> None:
        # Athlete decision 2026-11-12 (#2373): old app workouts that lost their
        # unit go once; the athlete's own, Intervals.icu copies, upcoming and
        # scheduled ones stay.
        self.cleanup({})
        app = {"description": "Pacecraft\nKniebeuge 4x5"}
        self.garmin.workouts.update(
            {
                "701": dict(app),
                "702": dict(app),
                "703": {"description": "Eigenes Workout\nPacecraft"},
                "704": {"description": ""},
                "705": {**app, "sport": "running"},
            }
        )
        self.garmin.schedules["801"] = ("702", "2026-11-07")
        upcoming = self.linked(U1, "2026-11-08")
        self.garmin.workouts[upcoming] = dict(app)
        # A unit deleted for good keeps its link; its old workout goes too.
        gone = self.linked(U2, "2026-11-02")
        with self.database_manager.unit_of_work() as db:
            db.execute("DELETE FROM planned_units WHERE local_id=?", (U2,))
        self.garmin.workouts[gone] = dict(app)

        self.assertEqual(2, self.service.remove_past())

        self.assertEqual(
            {"702", "703", "704", "705", upcoming}, set(self.garmin.workouts)
        )
        self.assertIsNone(self.link(U2))
        self.assertEqual(upcoming, self.link(U1).remote_id)
        self.assertEqual(
            {
                "done": True,
                "checked": ["703", "704"],
                "removed": 2,
                "last_run_at": NOW.isoformat(),
                "last_outcome": "ok",
                "pending": 0,
            },
            self.cleanup(),
        )
        self.garmin.calls.clear()
        self.garmin.workouts["706"] = dict(app)
        self.assertEqual(0, self.service.remove_past())
        self.assertEqual([], self.garmin.calls)

    def test_the_one_time_removal_reads_a_bounded_number_per_refresh(self) -> None:
        self.cleanup({})
        for index in range(45):
            self.garmin.workouts[str(600 + index)] = {"description": "Eigenes"}
        self.garmin.workouts["700"] = {"description": "Pacecraft"}

        self.assertEqual(0, self.service.remove_past())
        self.assertEqual(40, len(self.cleanup()["checked"]))
        self.assertFalse(self.cleanup()["done"])
        self.assertEqual(1, self.service.remove_past())

        self.assertNotIn("700", self.garmin.workouts)
        self.assertEqual(45, len(self.garmin.workouts))
        self.assertTrue(self.cleanup()["done"])

    def test_a_refused_workout_never_stalls_the_one_time_removal(self) -> None:
        self.cleanup({})
        self.garmin.workouts.update(
            {
                "701": {"description": "Pacecraft"},
                "702": {"description": "Eigenes"},
                "703": {"description": "Pacecraft"},
            }
        )
        delete = self.garmin.delete_workout

        def refuse(workout_id):
            if workout_id == "701":
                raise _http_error(403)
            return delete(workout_id)

        with patch.object(self.garmin, "delete_workout", side_effect=refuse):
            self.assertEqual(1, self.service.remove_past())

        self.assertEqual({"701", "702"}, set(self.garmin.workouts))
        self.assertEqual(
            {"done": True, "checked": ["701", "702"]},
            {key: self.cleanup()[key] for key in ("done", "checked")},
        )

    def test_a_garmin_outage_keeps_the_progress_of_the_pass(self) -> None:
        self.cleanup({})
        self.garmin.workouts.update(
            {"701": {"description": "Eigenes"}, "702": {"description": "Pacecraft"}}
        )
        with patch.object(self.garmin, "delete_workout", side_effect=_http_error(500)):
            self.assertEqual(0, self.service.remove_past())

        self.assertEqual(
            {"done": False, "checked": ["701"]},
            {key: self.cleanup()[key] for key in ("done", "checked")},
        )
        self.assertEqual(1, self.service.remove_past())
        self.assertTrue(self.cleanup()["done"])

    def own_cleanup(self, now: datetime = NOW) -> GarminOwnCleanup:
        return GarminOwnCleanup(
            database_manager=lambda: self.database_manager,
            today=lambda: TODAY,
            now=lambda: now,
        )

    def own(self, workout_id: str, *, name: str = "Kraft A", token: str = "") -> str:
        """An unlinked workout the app sent: marker first, the token last."""
        lines = [
            "Pacecraft",
            "Kniebeuge 4x5",
            *([f"pacecraft:{token}"] if token else []),
        ]
        self.garmin.workouts[workout_id] = {
            "workoutName": name,
            "description": "\n".join(lines),
        }
        return workout_id

    def test_the_check_sorts_the_apps_surplus_and_counts_intervals_copies(
        self,
    ) -> None:
        # Athlete decision 2026-12-01 (#4456): the check reads only and counts.
        planned = self.linked(U1, "2026-11-09")
        unlinked = self.linked(U2, "2026-11-10")
        with self.database_manager.unit_of_work() as db:
            db.execute("DELETE FROM remote_links WHERE local_id=?", (U2,))
        del self.garmin.workouts[unlinked]
        self.own("901", token=U1)  # a second copy of a planned unit
        self.own("902")  # an old one, scheduled on a past day
        self.garmin.schedules["951"] = ("902", "2026-10-20")
        self.own("903", token="deleted-unit")  # its unit is gone
        self.own("904", token=U2)  # U2 waits without a workout: the send takes it
        # Not the app's: an Intervals.icu upload of U1 and the athlete's own.
        self.garmin.workouts["905"] = {"workoutName": "Kraft A", "description": ""}
        self.garmin.schedules["952"] = ("905", "2026-11-09")
        self.garmin.workouts["906"] = {"workoutName": "Eigenes", "description": ""}
        cleanup = self.own_cleanup()

        self.assertEqual("checking", cleanup.request_check()["status"])
        # #4688: a check id that contains the workout id must not fail the test;
        # the view's other fields name no workout, the id is only the check's.
        with patch(
            "backend.sync.garmin_own_cleanup.uuid.uuid4",
            return_value=uuid.UUID(int=0x901),
        ):
            cleanup.run(self.garmin)
        view = cleanup.view()

        self.assertEqual(
            {
                "status": "preview",
                "planned": 1,
                "surplus": 3,
                "counts": {"vergangen": 1, "doppelt": 1, "ohne_einheit": 1},
                "intervals_copies": 1,
            },
            {
                key: view[key]
                for key in (
                    "status",
                    "planned",
                    "surplus",
                    "counts",
                    "intervals_copies",
                )
            },
        )
        self.assertIn(
            "901", view["check_id"]
        )  # the patched id: the guard below must not care
        self.assertNotIn(
            "901", json.dumps({k: v for k, v in view.items() if k != "check_id"})
        )
        self.assertNotIn(
            "delete", [call[0] for call in self.garmin.calls]
        )  # reading only
        self.assertIn(planned, self.garmin.workouts)

    def test_only_a_fresh_check_is_confirmed_and_exactly_its_ids_go(self) -> None:
        planned = self.linked(U1, "2026-11-09")
        self.own("901", token=U1)
        self.own("902")
        self.garmin.schedules["951"] = ("902", "2026-10-20")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        check_id = cleanup.view()["check_id"]
        for stale in (
            ("other", cleanup),
            (check_id, self.own_cleanup(NOW + timedelta(hours=25))),
        ):
            with self.subTest(stale=stale[0]), self.assertRaises(AppError) as raised:
                stale[1].confirm(stale[0])
            self.assertEqual("garmin_cleanup_stale", raised.exception.reason)
        # A workout sent after the check is never part of the confirmed set.
        self.own("907")

        self.assertEqual("running", cleanup.confirm(check_id)["status"])
        # A new check while it runs neither extends it nor starts.
        self.assertEqual("running", cleanup.request_check()["status"])
        with self.assertRaises(AppError) as raised:
            cleanup.confirm(check_id)
        self.assertEqual("garmin_cleanup_running", raised.exception.reason)
        cleanup.run(self.garmin)

        # The schedule went first, then the workout; the re-check found 907.
        self.assertLess(
            self.garmin.calls.index(("unschedule", "951")),
            self.garmin.calls.index(("delete", "902")),
        )
        self.assertEqual({planned, "907"}, set(self.garmin.workouts))
        self.assertEqual(
            ("preview", 1, 1),
            tuple(cleanup.view()[k] for k in ("status", "planned", "surplus")),
        )

    def test_a_clean_up_runs_20_per_refresh_and_ends_clean(self) -> None:
        planned = self.linked(U1, "2026-11-09")
        for index in range(25):
            self.own(str(700 + index), name=f"Alt {index}")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        cleanup.confirm(cleanup.view()["check_id"])
        # Refresh jobs run it through the push service, which holds the lock.
        self.service._own_cleanup = cleanup
        adapter = GarminJobAdapter(jobs=Mock(), plan_push=self.service)

        adapter.execute({"id": "j"}, {}, "r", job_type="refresh")
        self.assertEqual(
            ("running", 20, 25),
            tuple(cleanup.view()[k] for k in ("status", "done", "total")),
        )
        adapter.execute({"id": "j"}, {}, "r", job_type="refresh")

        self.assertEqual({planned}, set(self.garmin.workouts))
        self.assertEqual(
            ("clean", 1, 0),
            tuple(cleanup.view()[k] for k in ("status", "planned", "surplus")),
        )

    def test_a_refused_workout_never_blocks_the_clean_up(self) -> None:
        # Review of part 3: one workout Garmin keeps refusing leaves after 3
        # refusals; the others go, and the clean-up ends with its re-check.
        planned = self.linked(U1, "2026-11-09")
        for workout_id in ("801", "802", "803"):
            self.own(workout_id, name=f"Alt {workout_id}")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        cleanup.confirm(cleanup.view()["check_id"])
        delete = self.garmin.delete_workout

        def refuse(workout_id):
            if workout_id == "801":
                raise _http_error(403)
            return delete(workout_id)

        with patch.object(self.garmin, "delete_workout", side_effect=refuse):
            for _ in range(3):
                cleanup.run(self.garmin)

        self.assertEqual({planned, "801"}, set(self.garmin.workouts))
        self.assertEqual(
            ("preview", 1, 3, 3),
            tuple(cleanup.view()[k] for k in ("status", "surplus", "done", "total")),
        )

    def test_a_failed_final_check_never_shows_the_used_check_again(self) -> None:
        self.linked(U1, "2026-11-09")
        self.own("801")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        check_id = cleanup.view()["check_id"]
        cleanup.confirm(check_id)

        with (
            patch.object(cleanup, "_check_step", side_effect=RuntimeError("outage")),
            self.assertRaises(RuntimeError),
        ):
            cleanup.run(self.garmin)

        # The removal is done; the re-check still waits, the old check is gone.
        self.assertEqual("checking", cleanup.view()["status"])
        with self.assertRaises(AppError):
            cleanup.confirm(check_id)
        cleanup.run(self.garmin)
        self.assertEqual("clean", cleanup.view()["status"])

    def test_a_check_that_could_not_read_everything_is_never_clean(self) -> None:
        self.linked(U1, "2026-11-09")
        self.own("801")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        # Fable on #4476: a refused detail read leaves the check incomplete.
        with patch.object(
            self.garmin, "get_workout_by_id", side_effect=_http_error(403)
        ):
            cleanup.run(self.garmin)

        self.assertEqual(
            ("partial", 0), tuple(cleanup.view()[k] for k in ("status", "surplus"))
        )

    def test_a_long_library_is_checked_over_several_refreshes(self) -> None:
        # Fable on #4476: 60 detail reads per refresh, the check goes on; a
        # listed description is used without a read, and ids read as not the
        # app's are not read again by the next check.
        self.linked(U1, "2026-11-09")
        for index in range(3):
            self.own(str(800 + index), name=f"Alt {index}")
        self.garmin.workouts["900"] = {"workoutName": "Eigenes", "description": ""}
        cleanup = self.own_cleanup()
        cleanup.request_check()
        with patch(f"{GarminOwnCleanup.__module__}._CHECK_READS", 2):
            cleanup.run(self.garmin)
            self.assertEqual("checking", cleanup.view()["status"])
            cleanup.run(self.garmin)
            cleanup.run(self.garmin)

        self.assertEqual(
            ("preview", 3), tuple(cleanup.view()[k] for k in ("status", "surplus"))
        )
        self.garmin.calls.clear()
        cleanup.request_check()
        cleanup.run(self.garmin)
        self.assertNotIn(("get", "900"), self.garmin.calls)
        # Every calendar read spans at most 90 days.
        periods = [call for call in self.garmin.calls if call[0] == "period"]
        self.assertEqual(6, len(periods))

    def test_an_outage_moves_the_workout_behind_the_others(self) -> None:
        self.linked(U1, "2026-11-09")
        for workout_id in ("801", "802"):
            self.own(workout_id, name=f"Alt {workout_id}")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        cleanup.confirm(cleanup.view()["check_id"])
        with self.database_manager.reader() as db:
            first = json.loads(
                KeyValueRepository(str).get(db, "garmin_own_cleanup") or "{}"
            )["confirmed"][0]

        with (
            patch.object(self.garmin, "delete_workout", side_effect=_http_error(503)),
            self.assertRaises(_StopRun),
        ):
            cleanup.run(self.garmin)

        with self.database_manager.reader() as db:
            state = json.loads(
                KeyValueRepository(str).get(db, "garmin_own_cleanup") or "{}"
            )
        self.assertEqual(first, state["confirmed"][-1])

    def test_a_running_clean_up_can_be_stopped_or_replaced_when_stalled(self) -> None:
        self.linked(U1, "2026-11-09")
        self.own("801")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        cleanup.confirm(cleanup.view()["check_id"])
        self.assertEqual("idle", cleanup.cancel()["status"])
        self.assertIn("801", self.garmin.workouts)
        # Stalled for more than 24 hours: a new check runs and replaces it.
        cleanup.request_check()
        cleanup.run(self.garmin)
        cleanup.confirm(cleanup.view()["check_id"])
        later = self.own_cleanup(NOW + timedelta(hours=25))
        with patch.object(self.garmin, "delete_workout", side_effect=_http_error(503)):
            self.assertRaises(_StopRun, later.run, self.garmin)
        later.request_check()
        later.run(self.garmin)
        view = later.view()
        self.assertEqual(("preview", 1), (view["status"], view["surplus"]))
        self.assertEqual("running", later.confirm(view["check_id"])["status"])

    def test_the_card_routes_check_confirm_and_name_no_workout(self) -> None:
        self.linked(U1, "2026-11-09")
        self.own("902")
        cleanup = self.own_cleanup()
        queued: list[str] = []

        def enqueue() -> dict:
            queued.append("r")
            return {"type": "refresh"}

        configured = [True]
        routes = GarminOwnWorkoutRoutes(lambda: cleanup, enqueue, lambda: configured[0])
        sent: list[tuple[int, dict]] = []
        body: dict = {}

        class Handler:
            def read_json(self) -> dict:
                return body

            def send_json(self, status: int, payload: dict) -> None:
                sent.append((status, payload))

        # Reading is a session route; both writes need the CSRF token too.
        self.assertEqual(
            {
                ("GET", OWN_WORKOUTS_PATH): Access.SESSION,
                ("POST", OWN_WORKOUTS_CHECK_PATH): Access.SESSION_CSRF,
                ("POST", OWN_WORKOUTS_CLEANUP_PATH): Access.SESSION_CSRF,
                ("POST", OWN_WORKOUTS_CANCEL_PATH): Access.SESSION_CSRF,
            },
            {(r.method, r.path): r.access for r in routes.routes()},
        )
        dispatch_route(routes, Handler(), OWN_WORKOUTS_CHECK_PATH, method="POST")
        self.assertEqual(
            (202, "checking", ["r"]), (sent[-1][0], sent[-1][1]["status"], queued)
        )
        # #4550: a check id that contains the workout id must not fail the test;
        # the card's other fields name no workout, the id is only the check's.
        with patch(
            "backend.sync.garmin_own_cleanup.uuid.uuid4",
            return_value=uuid.UUID(int=0x902),
        ):
            cleanup.run(self.garmin)
        dispatch_route(routes, Handler(), OWN_WORKOUTS_PATH, method="GET")
        self.assertEqual((1, 1), (sent[-1][1]["surplus"], sent[-1][1]["planned"]))
        card = {k: v for k, v in sent[-1][1].items() if k != "check_id"}
        self.assertNotIn("902", json.dumps(card))
        body["check_id"] = sent[-1][1]["check_id"]
        dispatch_route(routes, Handler(), OWN_WORKOUTS_CLEANUP_PATH, method="POST")
        self.assertEqual((202, "running"), (sent[-1][0], sent[-1][1]["status"]))
        self.assertEqual(2, len(queued))
        # Gitar on #4476: without Garmin the card hides the section; a 200
        # keeps the browser console free of a refused load.
        configured[0] = False
        dispatch_route(routes, Handler(), OWN_WORKOUTS_PATH, method="GET")
        self.assertEqual((200, {"status": "unconfigured"}), sent[-1])

    def test_a_stop_during_a_refresh_is_never_overwritten(self) -> None:
        # Gitar on #4476: the run writes back only while nothing stopped or
        # replaced the clean-up; a check asked for meanwhile stays asked.
        self.linked(U1, "2026-11-09")
        for workout_id in ("801", "802"):
            self.own(workout_id, name=f"Alt {workout_id}")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        cleanup.confirm(cleanup.view()["check_id"])
        remove_one = cleanup._remove_one
        stopped: list[dict] = []

        def stop_meanwhile(client, workout_id, entries):
            if not stopped:
                stopped.append(cleanup.cancel())
            return remove_one(client, workout_id, entries)

        with patch.object(cleanup, "_remove_one", side_effect=stop_meanwhile):
            cleanup.run(self.garmin)

        # The workout in flight went; the stop ended the batch and stays.
        self.assertEqual(
            ("idle", 0), tuple(cleanup.view()[k] for k in ("status", "total"))
        )
        self.assertEqual(1, len({"801", "802"} & set(self.garmin.workouts)))
        self.assertFalse(cleanup.pending())

    def test_a_check_asked_for_during_a_refresh_stays_asked(self) -> None:
        self.linked(U1, "2026-11-09")
        for index in range(3):
            self.own(str(800 + index), name=f"Alt {index}")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        with patch(f"{GarminOwnCleanup.__module__}._PER_RUN", 1):
            cleanup.run(self.garmin)
            cleanup.confirm(cleanup.view()["check_id"])
            remove_one = cleanup._remove_one

            def ask_meanwhile(client, workout_id, entries):
                cleanup.request_check()
                return remove_one(client, workout_id, entries)

            with patch.object(cleanup, "_remove_one", side_effect=ask_meanwhile):
                cleanup.run(self.garmin)

        state = cleanup._state()
        self.assertTrue(state["requested"])
        self.assertEqual(2, len(state["confirmed"]))

    def test_a_refused_read_before_the_delete_counts_as_a_refusal(self) -> None:
        self.linked(U1, "2026-11-09")
        for workout_id in ("801", "802"):
            self.own(workout_id, name=f"Alt {workout_id}")
        cleanup = self.own_cleanup()
        cleanup.request_check()
        cleanup.run(self.garmin)
        cleanup.confirm(cleanup.view()["check_id"])
        read = self.garmin.get_workout_by_id

        def refuse_801(workout_id):
            if workout_id == "801":
                raise _http_error(403)
            return read(workout_id)

        with patch.object(self.garmin, "get_workout_by_id", side_effect=refuse_801):
            cleanup.run(self.garmin)

        # 801 waits at the end for its next try; 802 is gone.
        self.assertEqual(
            ("running", 1, 2),
            tuple(cleanup.view()[k] for k in ("status", "done", "total")),
        )
        self.assertIn("801", self.garmin.workouts)
        self.assertNotIn("802", self.garmin.workouts)

    def test_a_busy_or_unconfigured_garmin_removes_nothing(self) -> None:
        self.linked(U1, "2026-11-05")

        @contextmanager
        def busy():
            raise AppError(409, "busy", reason="garmin_busy")
            yield  # pragma: no cover

        self.service._sdk_session = busy
        self.assertEqual(0, self.service.remove_past())
        self.service._configured = lambda: False
        self.assertEqual(0, self.service.remove_past())
        # A refresh that could not log the SDK in (login or MFA) tries no login.
        self.service._configured = lambda: True
        self.service._sdk_session = Mock(side_effect=AssertionError("no login"))
        self.service._write_ready = lambda: False
        with self.assertLogs("intervals_coach", "INFO") as logs:
            self.assertEqual(0, self.service.remove_past())
        self.assertEqual(
            ["garmin_past_workout_removal_skipped"],
            [getattr(record, "event", None) for record in logs.records],
        )
        self.assertEqual(
            {"reason": "sdk_skipped"}, getattr(logs.records[0], "context", None)
        )
        self.assertEqual(
            ("skipped", 1), (self.cleanup()["last_outcome"], self.cleanup()["pending"])
        )
        self.assertIsNotNone(self.link(U1))
        self.assertEqual([], self.garmin.calls)

    def test_an_unreadable_readiness_state_never_fails_the_refresh(self) -> None:
        self.service._write_ready = Mock(side_effect=RuntimeError("database locked"))
        adapter = GarminJobAdapter(
            jobs=Mock(execute=Mock(return_value={"ok": True})), plan_push=self.service
        )

        with self.assertLogs("intervals_coach", "INFO") as logs:
            result = adapter.execute({"id": "j"}, {}, "r", job_type="refresh")

        self.assertEqual({"ok": True}, result)
        self.assertEqual(
            ["garmin_past_workout_removal_failed"],
            [getattr(record, "event", None) for record in logs.records],
        )
        self.assertEqual([], self.garmin.calls)

    def test_every_run_logs_and_records_its_count_zero_included(self) -> None:
        # #2408: a quiet run must be told apart from one that never ran.
        later = datetime(2026, 11, 7, 9, 30, tzinfo=UTC)
        self.service._now = lambda: later
        with self.assertLogs("intervals_coach", "INFO") as logs:
            self.assertEqual(0, self.service.remove_past())
        self.assertEqual(
            [("garmin_past_workouts_removed", {"count": 0})],
            [
                (getattr(record, "event", None), getattr(record, "context", None))
                for record in logs.records
            ],
        )
        # Nothing to remove: no SDK session is opened, the run is still recorded.
        self.assertEqual([], self.garmin.calls)
        self.assertEqual(later.isoformat(), self.cleanup()["last_run_at"])
        self.linked(U1, "2026-11-05")

        self.assertEqual(1, self.service.remove_past())
        self.assertEqual(1, self.cleanup()["removed"])
        self.assertTrue(self.cleanup()["done"])

    def test_a_failed_run_logs_the_failure_only(self) -> None:
        self.linked(U1, "2026-11-05")
        with (
            patch.object(
                self.garmin, "unschedule_workout", side_effect=_http_error(500)
            ),
            self.assertLogs("intervals_coach", "INFO") as logs,
        ):
            self.assertEqual(0, self.service.remove_past())
        self.assertEqual(
            ["garmin_past_workout_removal_failed"],
            [getattr(record, "event", None) for record in logs.records],
        )
        self.assertEqual(NOW.isoformat(), self.cleanup()["last_run_at"])
        self.assertEqual(
            ("failed", 1), (self.cleanup()["last_outcome"], self.cleanup()["pending"])
        )


if __name__ == "__main__":
    unittest.main()
