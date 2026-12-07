"""Consumers of executed strength sets: summary, plan comparison and checks.

Synthetic stored sets in a temporary database; no provider data or accounts.
Planned exercises carry a stored Garmin pair, so no catalogue is needed.
"""

from __future__ import annotations

import sqlite3
import unittest
from datetime import UTC, date, datetime
from typing import Any
from unittest.mock import Mock, patch

from backend.activities.calendar_projection import workout_compliance
from backend.activities.strength_progress import (
    HARD_SET_REGIONS,
    hard_sets,
    strength_progress,
)
from backend.activities.strength_sets import (
    plan_comparison,
    select_strength_sets,
    strength_summaries,
    strength_summary,
    trained_structure,
    with_strength_summaries,
)
from backend.canonical.activity_detail import (
    ActivityStrengthSet,
    ActivityStrengthSetSet,
)
from backend.canonical.records import Provenance
from backend.canonical.vocabulary import (
    ActivityDetailOrigin,
    ExerciseCategory,
    ProviderId,
    RecordingOrigin,
    SourceKind,
    StrengthSetSource,
    StrengthSetType,
)
from backend.coach.activity_read_tools import _strength_plan
from backend.db import row_factory
from backend.db.activity_detail_store import StoredDetailSet, replace_detail_set
from backend.db.schema import initialize_schema
from backend.errors import AppError
from backend.performance import report_service
from backend.performance.report_service import TrainingReportReadService
from backend.planning.leg_strength import classify, completed_unit, sides
from backend.providers.garmin_exercise_stats import exercise_stats

STAMP = "2026-11-07T08:00:00+00:00"
ACTIVE = StrengthSetType.ACTIVE
REST = StrengthSetType.REST
SQUAT = ExerciseCategory.SQUAT
BENCH = ExerciseCategory.BENCH_PRESS


def provenance(provider: ProviderId = ProviderId.GARMIN) -> Provenance:
    return Provenance(
        provider=provider,
        source_kind=SourceKind.PROVIDER_REPORTED,
        source_record_id=None,
        recorded_by=RecordingOrigin.GARMIN,
        retrieved_at=datetime(2026, 11, 7, 7, 0, tzinfo=UTC),
        label=None,
    )


def set_list(
    rows: list[tuple[Any, ...]],
    *,
    source: StrengthSetSource = StrengthSetSource.GARMIN_EXERCISE_SETS,
    provider: ProviderId = ProviderId.GARMIN,
    activity: str = "g1",
) -> ActivityStrengthSetSet:
    """Rows are (type, category, name, reps, kg, duration)."""
    return ActivityStrengthSetSet(
        provider_activity_id=activity,
        provenance=provenance(provider),
        origin=ActivityDetailOrigin.FETCH,
        source=source,
        sets=tuple(
            ActivityStrengthSet(
                index=index,
                set_type=kind,
                exercise_category=category,
                exercise_name=name,
                reps=reps,
                weight_kg=kg,
                duration_s=duration,
            )
            for index, (kind, category, name, reps, kg, duration) in enumerate(rows)
        ),
    )


def stored(detail: ActivityStrengthSetSet, provider: str = "garmin") -> StoredDetailSet:
    return StoredDetailSet(
        provider=provider,
        provider_activity_id=detail.provider_activity_id,
        activity_id="act_1",
        mapper_version=4,
        summary_sha256=None,
        fetched_at=STAMP,
        detail=detail,
    )


SQUAT_SESSION = [
    (ACTIVE, SQUAT, "BARBELL_BACK_SQUAT", 5, 80.0, 30.0),
    (REST, None, None, None, None, 120.0),
    (ACTIVE, SQUAT, "BARBELL_BACK_SQUAT", 5, 82.5, 31.0),
    (REST, None, None, None, None, 125.0),
    (ACTIVE, SQUAT, "BARBELL_BACK_SQUAT", 3, 82.5, 25.0),
    (ACTIVE, BENCH, "BARBELL_BENCH_PRESS", 8, 60.0, 40.0),
    (ACTIVE, BENCH, "BARBELL_BENCH_PRESS", 8, 60.0, 40.0),
]


def planned(
    name: str,
    category: str,
    exercise: str,
    sets: int,
    reps: int,
    kg: float | None = None,
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "name": name,
        "sets": sets,
        "reps": reps,
        "garmin_exercise": name,
        "garmin_pair": {"category": category, "exercise": exercise},
    }
    if kg is not None:
        item["kg"] = kg
    return item


class StrengthSummaryTests(unittest.TestCase):
    def test_summary_groups_exercises_with_rest_top_set_and_volume(self) -> None:
        summary = strength_summary(stored(set_list(SQUAT_SESSION)), set_list=True)
        self.assertEqual(summary["active_sets"], 5)
        self.assertEqual(summary["total_reps"], 29)
        self.assertEqual(
            summary["volume_kg"], round(5 * 80 + 5 * 82.5 + 3 * 82.5 + 16 * 60, 1)
        )
        self.assertTrue(summary["leg"])
        squat, bench = summary["exercises"]
        self.assertEqual(
            {
                key: squat[key]
                for key in (
                    "category",
                    "name",
                    "leg",
                    "sets",
                    "reps",
                    "top_kg",
                    "top_reps",
                )
            },
            {
                "category": "squat",
                "name": "BARBELL_BACK_SQUAT",
                "leg": True,
                "sets": 3,
                "reps": [5, 5, 3],
                "top_kg": 82.5,
                "top_reps": 5,
            },
        )
        self.assertEqual([s.get("rest_s") for s in squat["set_list"]], [120, 125, None])
        self.assertFalse(bench["leg"])
        compact = strength_summary(stored(set_list(SQUAT_SESSION)), set_list=False)
        self.assertNotIn("set_list", compact["exercises"][0])

    def test_leg_is_false_only_when_every_exercise_is_known(self) -> None:
        upper = set_list([(ACTIVE, BENCH, None, 8, 60.0, None)])
        self.assertIs(strength_summary(stored(upper), set_list=False)["leg"], False)
        unknown = set_list(
            [(ACTIVE, BENCH, None, 8, 60.0, None), (ACTIVE, None, None, 8, None, None)]
        )
        self.assertIsNone(strength_summary(stored(unknown), set_list=False)["leg"])

    def test_exercise_sets_win_over_file_sets_in_a_stable_order(self) -> None:
        file_sets = stored(
            set_list(SQUAT_SESSION, source=StrengthSetSource.FIT_SET_MESSAGES)
        )
        wahoo = stored(
            set_list(
                SQUAT_SESSION,
                source=StrengthSetSource.FIT_SET_MESSAGES,
                provider=ProviderId.WAHOO,
                activity="w1",
            ),
            provider="wahoo",
        )
        corrected = stored(set_list(SQUAT_SESSION))
        self.assertIs(select_strength_sets([wahoo, file_sets, corrected]), corrected)
        self.assertIs(select_strength_sets([wahoo, file_sets]), file_sets)
        self.assertIsNone(select_strength_sets([]))

    def test_provider_order_is_explicit_with_intervals_last(self) -> None:
        def file_set(provider: ProviderId, activity: str) -> Any:
            return stored(
                set_list(
                    SQUAT_SESSION,
                    source=StrengthSetSource.FIT_SET_MESSAGES,
                    provider=provider,
                    activity=activity,
                ),
                provider=provider.value,
            )

        garmin = file_set(ProviderId.GARMIN, "g1")
        wahoo = file_set(ProviderId.WAHOO, "w1")
        intervals = file_set(ProviderId.INTERVALS, "a-first-by-name")
        self.assertIs(select_strength_sets([intervals, wahoo, garmin]), garmin)
        self.assertIs(select_strength_sets([intervals, wahoo]), wahoo)


class PlanComparisonTests(unittest.TestCase):
    def summary(self) -> dict[str, Any]:
        return strength_summary(stored(set_list(SQUAT_SESSION)), set_list=False)

    def test_completed_sets_count_reps_proportionally_and_unknowns_are_no_miss(
        self,
    ) -> None:
        structure = [
            planned("Barbell Back Squat", "SQUAT", "BARBELL_BACK_SQUAT", 4, 5, 82.5),
            planned("Barbell Bench Press", "BENCH_PRESS", "BARBELL_BENCH_PRESS", 3, 8),
            {"name": "Mystery move", "sets": 3, "reps": 10},
        ]
        comparison = plan_comparison(structure, self.summary())
        assert comparison is not None
        # #3521, athlete 2026-11-18: a set counts done over planned reps. Squat:
        # 4 planned, 5 + 5 + 3 of 5 reps = 2.6; bench: 3 planned, 2 done at 8.
        self.assertEqual(
            (comparison["planned_sets"], comparison["completed_sets"]), (7, 4.6)
        )
        self.assertEqual(comparison["percentage"], 66)
        squat, bench, mystery = comparison["exercises"]
        self.assertEqual(
            (squat["done_sets"], squat["completed_sets"], squat["reps"]),
            (3, 2.6, [5, 5, 3]),
        )
        self.assertEqual(squat["planned_kg"], 82.5)
        self.assertEqual(bench["completed_sets"], 2)
        self.assertEqual(mystery["status"], "unknown")

    def test_twelve_planned_and_nine_done_is_75_percent(self) -> None:
        rows = [(ACTIVE, SQUAT, None, 5, 80.0, None)] * 9
        summary = strength_summary(stored(set_list(rows)), set_list=False)
        structure = [
            planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 6, 5),
            planned("Front", "SQUAT", "BARBELL_FRONT_SQUAT", 6, 5),
        ]
        comparison = plan_comparison(structure, summary)
        assert comparison is not None
        self.assertEqual(comparison["percentage"], 75)
        self.assertEqual([row["done_sets"] for row in comparison["exercises"]], [6, 3])

    def test_executed_warmup_sets_are_not_working_sets(self) -> None:
        def compare(reps: list[int]) -> dict[str, Any]:
            rows = [(ACTIVE, SQUAT, None, count, 80.0, None) for count in reps]
            summary = strength_summary(stored(set_list(rows)), set_list=False)
            item = {
                **planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 8),
                "warmup": {"sets": 1, "reps": 5},
            }
            comparison = plan_comparison([item], summary)
            assert comparison is not None
            return comparison["exercises"][0]

        # The warm-up was done first: all three working sets count.
        self.assertEqual(compare([5, 8, 8, 8])["reps"], [8, 8, 8])
        # A failed last working set stays visible behind a high-rep warm-up.
        failed = compare([12, 8, 8, 6])
        self.assertEqual((failed["reps"], failed["completed_sets"]), ([8, 8, 6], 2.75))
        # A skipped warm-up costs no working set.
        self.assertEqual(compare([8, 8, 8])["reps"], [8, 8, 8])

    def test_a_set_counts_its_share_of_the_planned_reps_at_most_once(self) -> None:
        # #3521: 12 of 15 reps is 0.8 of a set; 18 of 15 never counts above 1.
        rows = [(ACTIVE, SQUAT, None, reps, 60.0, None) for reps in (12, 18, 15)]
        summary = strength_summary(stored(set_list(rows)), set_list=False)
        comparison = plan_comparison(
            [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 15)], summary
        )
        assert comparison is not None
        self.assertEqual(comparison["exercises"][0]["completed_sets"], 2.8)
        self.assertEqual(comparison["percentage"], 93)

    def test_a_hold_counts_seconds_and_a_per_side_set_counts_twice(self) -> None:
        # #4453: 3 x 30 s per side expects 6 sets; 30, 30, 30, 30, 24, 15 s are
        # 1 + 1 + 1 + 1 + 0.8 + 0.5 = 5.3 of 6. Split squats 2 x 8 per side,
        # done 8, 8, 8, 4 = 3.5 of 4: 8.8 of 10 sets.
        plank = ExerciseCategory.PLANK
        lunge = ExerciseCategory.LUNGE
        rows = [
            (ACTIVE, plank, None, None, None, held) for held in (30, 30, 30, 30, 24, 15)
        ] + [(ACTIVE, lunge, None, reps, 12.0, 40.0) for reps in (8, 8, 8, 4)]
        summary = strength_summary(stored(set_list(rows)), set_list=False)
        hold = {
            **planned("Side Plank", "PLANK", "SIDE_PLANK", 3, 1),
            "seconds": 30,
            "per_side": True,
        }
        del hold["reps"]
        split = {
            **planned("Split Squat", "LUNGE", "DUMBBELL_BULGARIAN_SPLIT_SQUAT", 2, 8),
            "per_side": True,
        }
        comparison = plan_comparison([hold, split], summary)
        assert comparison is not None
        side, lunges = comparison["exercises"]
        self.assertEqual(
            (side["planned_sets"], side["expected_sets"], side["planned_seconds"]),
            (3, 6, 30),
        )
        self.assertIsNone(side["planned_reps"])
        self.assertEqual(side["seconds"], [30, 30, 30, 30, 24, 15])
        self.assertEqual(side["completed_sets"], 5.3)
        self.assertEqual((lunges["expected_sets"], lunges["completed_sets"]), (4, 3.5))
        self.assertEqual(comparison["planned_sets"], 10)
        self.assertEqual(comparison["percentage"], 88)

    def test_a_session_keeps_the_plan_it_trained_after_a_later_edit(self) -> None:
        # #3521: version A (2 x 5) was trained at 18:00; the Coach changed it to B
        # (3 x 15) at 20:00. The session is compared with A, a later one with B.
        version_a = [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 2, 5)]
        version_b = [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 15)]
        unit = {
            "strength_structure": version_b,
            "strength_structure_versions": [
                {"replaced_at": "2026-11-05T19:00:00+00:00", "structure": version_a}
            ],
        }
        self.assertIs(trained_structure(unit, "2026-11-05T17:00:00+00:00"), version_a)
        self.assertIs(trained_structure(unit, "2026-11-05T20:00:00+00:00"), version_b)
        # A start without an offset is UTC; an unreadable one keeps the current plan.
        self.assertIs(trained_structure(unit, "2026-11-05T17:00:00"), version_a)
        self.assertIs(trained_structure(unit, None), version_b)
        # A version the history could not keep (None: over its field limit) is
        # unknown, so the current plan stands in rather than no comparison.
        unknown = {
            **unit,
            "strength_structure_versions": [
                {"replaced_at": "2026-11-05T19:00:00+00:00", "structure": None}
            ],
        }
        self.assertIs(
            trained_structure(unknown, "2026-11-05T17:00:00+00:00"), version_b
        )
        self.assertIs(
            trained_structure({"strength_structure": version_b}, "2026-11-05T17:00:00"),
            version_b,
        )

    def test_no_usable_side_gives_no_comparison(self) -> None:
        self.assertIsNone(plan_comparison([], self.summary()))
        no_categories = strength_summary(
            stored(set_list([(ACTIVE, None, None, 5, 80.0, None)])), set_list=False
        )
        self.assertIsNone(
            plan_comparison([planned("Squat", "SQUAT", "X", 3, 5)], no_categories)
        )


class ComplianceAndLegTests(unittest.TestCase):
    def activity(self) -> dict[str, Any]:
        return {
            "id": "act_1",
            "sport": "strength",
            "name": "Gym",
            "started_at_local": "2026-11-05T18:00:00",
            "moving_duration_s": 2700,
            "strength_sets": strength_summary(
                stored(set_list(SQUAT_SESSION)), set_list=False
            ),
        }

    def event(self, **extra: Any) -> dict[str, Any]:
        return {
            "id": "u1",
            "starts_at_local": "2026-11-05T18:00:00",
            "sport": "strength",
            "planned_duration_s": 2700,
            **extra,
        }

    def test_strength_basis_replaces_duration_when_both_sides_exist(self) -> None:
        structure = [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 5)]
        result = workout_compliance(
            self.event(strength_structure=structure), self.activity(), date(2026, 11, 7)
        )
        self.assertEqual(result["basis"], "strength_sets")
        # #3521: 5 + 5 + 3 of 5 reps count 2.6 of 3 sets.
        self.assertEqual(result["percentage"], 87)
        self.assertEqual((result["planned_value"], result["actual_value"]), (3, 2.6))
        self.assertEqual(result["strength_sets"]["exercises"][0]["status"], "matched")

    def test_compliance_uses_the_plan_the_session_trained(self) -> None:
        # #3521: the Coach changed 3 x 5 to 3 x 15 after the session; the calendar
        # keeps judging the session against 3 x 5.
        trained = [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 5)]
        edited = [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 15)]
        event = self.event(
            strength_structure=edited,
            strength_structure_versions=[
                {"replaced_at": "2026-11-05T20:00:00+00:00", "structure": trained}
            ],
        )
        activity = {**self.activity(), "started_at": "2026-11-05T17:00:00+00:00"}
        result = workout_compliance(event, activity, date(2026, 11, 7))
        self.assertEqual((result["planned_value"], result["actual_value"]), (3, 2.6))
        self.assertEqual(result["strength_sets"]["exercises"][0]["planned_reps"], 5)

    def test_without_sets_or_structure_the_old_basis_stays(self) -> None:
        plain = workout_compliance(self.event(), self.activity(), date(2026, 11, 7))
        self.assertEqual(plain["basis"], "duration")
        self.assertNotIn("strength_sets", plain)
        activity = {
            key: value
            for key, value in self.activity().items()
            if key != "strength_sets"
        }
        structure = [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 5)]
        result = workout_compliance(
            self.event(strength_structure=structure), activity, date(2026, 11, 7)
        )
        self.assertEqual(result["basis"], "duration")

    def test_a_squat_session_without_leg_words_is_leg_strength(self) -> None:
        found = classify(completed_unit(self.activity()))
        assert found is not None
        self.assertTrue(found.leg)
        upper = dict(self.activity(), name="Beintag", strength_sets={"leg": False})
        found = classify(completed_unit(upper))
        assert found is not None
        self.assertFalse(found.leg)
        keyword = dict(self.activity(), name="Beintag", strength_sets=None)
        found = classify(completed_unit(keyword))
        assert found is not None
        self.assertTrue(found.leg)


class ProgressionTests(unittest.TestCase):
    def test_top_sets_per_exercise_newest_first(self) -> None:
        rows = []
        for day, kg in (
            ("2026-11-01", 80.0),
            ("2026-11-04", 82.5),
            ("2026-10-28", 77.5),
        ):
            rows.append(
                {
                    "started_at_local": f"{day}T18:00:00",
                    "strength_sets": strength_summary(
                        stored(
                            set_list(
                                [(ACTIVE, SQUAT, "BARBELL_BACK_SQUAT", 5, kg, None)] * 3
                            )
                        ),
                        set_list=False,
                    ),
                }
            )
        rows.append({"started_at_local": "2026-11-05T07:00:00", "sport": "run"})
        progress = strength_progress(rows)
        (squat,) = progress["exercises"]
        self.assertEqual(squat["exercise"], "BARBELL_BACK_SQUAT")
        self.assertEqual(
            [
                (s["date"], s["top_kg"], s["top_reps"], s["sets"])
                for s in squat["sessions"]
            ],
            [
                ("2026-11-04", 82.5, 5, 3),
                ("2026-11-01", 80.0, 5, 3),
                ("2026-10-28", 77.5, 5, 3),
            ],
        )

    def test_an_exercise_without_weight_keeps_its_most_reps_as_top_set(self) -> None:
        # #3764 review: stored pull-ups carry no weight (the FIT mapping keeps 0 kg as
        # None); their top set is the set with the most reps, so Kraft can chart it.
        pull = ExerciseCategory.PULL_UP
        summary = strength_summary(
            stored(
                set_list(
                    [(ACTIVE, pull, "PULL_UP", reps, None, None) for reps in (6, 8, 7)]
                )
            ),
            set_list=False,
        )
        progress = strength_progress(
            [{"started_at_local": "2026-11-17T18:00:00", "strength_sets": summary}]
        )
        self.assertEqual(
            progress["exercises"][0]["sessions"],
            [{"date": "2026-11-17", "sets": 3, "top_kg": None, "top_reps": 8}],
        )
        # A weighted set still wins over more reps without weight.
        mixed = strength_summary(
            stored(
                set_list(
                    [
                        (ACTIVE, pull, "PULL_UP", 12, None, None),
                        (ACTIVE, pull, "PULL_UP", 5, 10.0, None),
                    ]
                )
            ),
            set_list=False,
        )
        self.assertEqual(
            (mixed["exercises"][0]["top_kg"], mixed["exercises"][0]["top_reps"]),
            (10.0, 5),
        )

    def test_analyse_lifts_the_planning_caps(self) -> None:
        # #3764: the planning brief keeps 6 sessions and 10 exercises; Analyse › Kraft
        # lists every session and exercise of its window.
        rows = [
            {
                "started_at_local": f"2026-10-{day:02d}T18:00:00",
                "strength_sets": {
                    "exercises": [
                        {
                            "name": f"EX_{index}",
                            "sets": 3,
                            "top_kg": 20.0 + day,
                            "top_reps": 8,
                        }
                        for index in range(12)
                    ]
                },
            }
            for day in range(1, 9)
        ]
        capped = strength_progress(rows)
        self.assertEqual(
            (len(capped["exercises"]), len(capped["exercises"][0]["sessions"])), (10, 6)
        )
        full = strength_progress(rows, max_sessions=None, max_exercises=None)
        self.assertEqual(
            (len(full["exercises"]), len(full["exercises"][0]["sessions"])), (12, 8)
        )
        self.assertEqual(
            full["exercises"][0]["sessions"][0],
            {"date": "2026-10-08", "sets": 3, "top_kg": 28.0, "top_reps": 8},
        )


def session_row(day: str, rows: list[tuple[Any, ...]]) -> dict[str, Any]:
    return {
        "started_at_local": day,
        "strength_sets": strength_summary(stored(set_list(rows)), set_list=False),
    }


class HardSetsTests(unittest.TestCase):
    """Weekly hard sets per region against the plan (M15, #4589)."""

    WEEKS = (date(2026, 11, 9), date(2026, 11, 16), date(2026, 11, 23))

    def _result(self) -> dict[str, Any]:
        row = session_row(
            "2026-11-17T18:00:00",
            [
                *[(ACTIVE, SQUAT, "BARBELL_BACK_SQUAT", 5, 80.0, 30.0)] * 3,
                (REST, None, None, None, None, 90.0),
                *[(ACTIVE, ExerciseCategory.WARM_UP, "WARM_UP", None, None, 60.0)] * 2,
                *[(ACTIVE, ExerciseCategory.ROW, "BARBELL_ROW", 8, 50.0, 30.0)] * 4,
                (ACTIVE, ExerciseCategory.TOTAL_BODY, "BURPEE", 10, None, 40.0),
                *[(ACTIVE, ExerciseCategory.OTHER, "MYSTERY_MOVE", 8, None, 30.0)] * 2,
            ],
        )
        plank = (ACTIVE, ExerciseCategory.PLANK, "PLANK", None, None, 45.0)
        bench = (ACTIVE, BENCH, "BARBELL_BENCH_PRESS", 8, 60.0, 30.0)
        completed: list[dict[str, Any]] = [
            row,
            # Sunday evening is still the week of the Monday before it.
            session_row("2026-11-15T23:30:00", [bench] * 3 + [plank] * 2),
            session_row("2026-11-16T00:10:00", [bench] * 2),
            # Outside the weeks and without sets: ignored.
            session_row("2026-10-01T18:00:00", [bench] * 9),
            {"started_at_local": "2026-11-18T07:00:00", "sport": "run"},
        ]
        units: list[dict[str, Any]] = [
            {
                "date": "2026-11-18",
                "strength_structure": [
                    planned("Back squat", "SQUAT", "BARBELL_BACK_SQUAT", 4, 5),
                    {
                        **planned("Walking lunge", "LUNGE", "DUMBBELL_LUNGE", 3, 10),
                        "per_side": True,
                    },
                    planned("Easy start", "WARM_UP", "WARM_UP", 2, 10),
                    planned("Row", "ROW", "BARBELL_ROW", 3, 8),
                    {"name": "Zzzqx unknown", "sets": 2, "reps": 8},
                ],
            },
            {
                "starts_at_local": "2026-11-25T18:00:00",
                "strength_structure": [
                    planned("Bench", "BENCH_PRESS", "BARBELL_BENCH_PRESS", 5, 8)
                ],
            },
            {
                "date": "2026-10-01",
                "strength_structure": [planned("S", "SQUAT", "X", 9, 5)],
            },
            {"date": "2026-11-19"},
        ]
        return hard_sets(completed, units, self.WEEKS, mapping=True)

    def test_done_sets_per_region_without_warmups_and_rest(self) -> None:
        weeks = {week["week_start"]: week for week in self._result()["weeks"]}
        self.assertEqual(
            weeks["2026-11-16"]["done"],
            {"legs": 3, "push": 2, "pull": 4, "core": 0, "other": 3},
        )
        self.assertEqual(weeks["2026-11-16"]["warmup_sets"], 2)
        # The Sunday session (a timed hold counts as a set) belongs to the week before.
        self.assertEqual(
            weeks["2026-11-09"]["done"],
            {"legs": 0, "push": 3, "pull": 0, "core": 2, "other": 0},
        )
        self.assertEqual(
            weeks["2026-11-23"]["done"], dict.fromkeys(weeks["2026-11-23"]["done"], 0)
        )

    def test_unmapped_categories_and_exercises_are_named(self) -> None:
        weeks = {week["week_start"]: week for week in self._result()["weeks"]}
        self.assertEqual(
            weeks["2026-11-16"]["unmapped"],
            ["MYSTERY_MOVE", "Zzzqx unknown", "total_body"],
        )
        self.assertEqual(weeks["2026-11-09"]["unmapped"], [])

    def test_planned_sets_by_region_double_per_side_and_skip_warmups(self) -> None:
        weeks = {week["week_start"]: week for week in self._result()["weeks"]}
        self.assertEqual(
            weeks["2026-11-16"]["planned"],
            {"legs": 10, "push": 0, "pull": 3, "core": 0, "other": 2},
        )
        self.assertEqual(
            weeks["2026-11-23"]["planned"],
            {"legs": 0, "push": 5, "pull": 0, "core": 0, "other": 0},
        )
        self.assertEqual(sum(weeks["2026-11-09"]["planned"].values()), 0)

    def test_planned_warmups_done_as_ordinary_sets_are_not_hard_sets(self) -> None:
        # The pushed workout records its warm-up sets first, as ordinary sets of
        # the same category (the plan comparison's rule, #4453).
        squat = (ACTIVE, SQUAT, "BARBELL_BACK_SQUAT", 5, 80.0, 30.0)
        lunge = (ACTIVE, ExerciseCategory.LUNGE, "DUMBBELL_LUNGE", 10, 20.0, 30.0)
        item = {
            **planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 4, 5),
            "warmup": {"sets": 2, "reps": 5},
        }
        split = {
            **planned("Lunge", "LUNGE", "DUMBBELL_LUNGE", 3, 10),
            "per_side": True,
            "warmup": {"sets": 1, "reps": 10},
        }
        unit = {"date": "2026-11-17", "strength_structure": [item, split]}
        week = (date(2026, 11, 16),)

        def result(rows: list[tuple[Any, ...]], day: str = "2026-11-17") -> dict:
            (found,) = hard_sets([session_row(f"{day}T18:00:00", rows)], [unit], week)[
                "weeks"
            ]
            return found

        # 2 warm-ups + 4 working squats; 2 per-side warm-ups + 6 working lunges.
        found = result([squat] * 6 + [lunge] * 8)
        self.assertEqual((found["done"]["legs"], found["warmup_sets"]), (10, 4))
        # Skipped warm-ups cost no working set.
        found = result([squat] * 4 + [lunge] * 6)
        self.assertEqual((found["done"]["legs"], found["warmup_sets"]), (10, 0))
        # One warm-up skipped: 5 squat sets are 1 warm-up and the 4 working sets.
        found = result([squat] * 5)
        self.assertEqual((found["done"]["legs"], found["warmup_sets"]), (4, 1))
        # No unit planned on the day: every set counts.
        found = result([squat] * 6, day="2026-11-18")
        self.assertEqual((found["done"]["legs"], found["warmup_sets"]), (6, 0))

    def test_a_strength_session_without_a_set_list_is_counted_apart(self) -> None:
        rows = [
            {"started_at_local": "2026-11-17T18:00:00", "sport": "strength"},
            {"started_at_local": "2026-11-18T18:00:00", "sport": "run"},
            session_row("2026-11-19T18:00:00", [(ACTIVE, SQUAT, "S", 5, 80.0, 30.0)]),
        ]
        (found,) = hard_sets(rows, [], (date(2026, 11, 16),))["weeks"]
        self.assertEqual(
            (found["sessions_without_sets"], found["done"]["legs"]), (1, 1)
        )

    def test_weeks_before_the_first_known_planned_day_have_no_plan(self) -> None:
        unit = {
            "date": "2026-11-18",
            "strength_structure": [planned("Squat", "SQUAT", "X", 4, 5)],
        }
        weeks = (date(2026, 11, 9), date(2026, 11, 16), date(2026, 11, 23))
        found = hard_sets([], [unit], weeks, planned_from=date(2026, 11, 17))["weeks"]
        self.assertIsNone(found[0]["planned"])
        self.assertEqual(found[1]["planned"]["legs"], 4)
        self.assertTrue(found[1]["planned_partial"])
        self.assertNotIn("planned_partial", found[2])
        self.assertIsNotNone(hard_sets([], [unit], weeks)["weeks"][0]["planned"])

    def test_result_carries_the_mapping_table_and_the_label(self) -> None:
        result = self._result()
        self.assertEqual(result["regions"], ["legs", "push", "pull", "core", "other"])
        self.assertIn("not measured", result["source"])
        self.assertEqual(result["mapping"]["warmup_excluded"], ["warm_up"])
        self.assertIn("row", result["mapping"]["pull"])
        self.assertNotIn("mapping", hard_sets([], [], self.WEEKS))

    def test_every_garmin_category_has_one_decided_place(self) -> None:
        regions = [
            category for group in HARD_SET_REGIONS.values() for category in group
        ]
        self.assertEqual(len(regions), len(set(regions)))
        undecided = set(ExerciseCategory) - set(regions) - {ExerciseCategory.WARM_UP}
        self.assertEqual(
            {category.value for category in undecided},
            {"total_body", "carry", "shoulder_stability", "cardio", "run", "other"},
        )

    def test_strength_progress_adds_hard_sets_only_for_given_weeks(self) -> None:
        rows = [
            session_row("2026-11-17T18:00:00", [(ACTIVE, SQUAT, "S", 5, 80.0, 30.0)])
        ]
        self.assertNotIn("hard_sets", strength_progress(rows))
        progress = strength_progress(rows, weeks=[date(2026, 11, 16)])
        (week,) = progress["hard_sets"]["weeks"]
        self.assertEqual((week["done"]["legs"], week["planned"]["legs"]), (1, 0))
        self.assertNotIn("mapping", progress["hard_sets"])


class GarminExerciseStatsTests(unittest.TestCase):
    """Garmin's strength totals per exercise, read from the stored section (#4801)."""

    TODAY = date(2026, 11, 20)

    @staticmethod
    def day(calendar_date: str, *summaries: dict[str, Any]) -> dict[str, Any]:
        return {"calendarDate": calendar_date, "exerciseSummaries": list(summaries)}

    def test_each_exercise_lists_its_newest_days_and_its_heaviest_weight(self) -> None:
        bench = {"category": "BENCH_PRESS", "subCategory": "BARBELL_BENCH_PRESS"}
        rows = [
            self.day(
                "2026-11-02",
                {
                    **bench,
                    "totalSets": 3,
                    "totalReps": 24,
                    "totalVolume": 1920.0,
                    "maxWeight": 90.0,
                    "totalTimeInSeconds": 400,
                },
            ),
            self.day(
                "2026-11-18",
                {**bench, "totalSets": 4, "totalReps": 20, "maxWeight": 70.0},
                {"category": "PULL_UP", "totalSets": 5, "totalReps": 30},
            ),
            # Older than 28 days (the window starts 2026-10-24), a future day,
            # and rows that are no rows.
            self.day("2026-10-23", {**bench, "maxWeight": 150.0}),
            self.day("2026-11-21", {**bench, "maxWeight": 160.0}),
            {"calendarDate": "2026-11-10", "exerciseSummaries": [{"totalSets": 9}]},
            "junk",
        ]

        stats = exercise_stats(rows, self.TODAY)

        self.assertEqual(
            stats,
            {
                "source": "Garmin Connect",
                "days": 28,
                "exercises": [
                    {
                        "exercise": "BENCH_PRESS/BARBELL_BENCH_PRESS",
                        "days": [
                            {
                                "date": "2026-11-18",
                                "sets": 4,
                                "reps": 20,
                                "max_weight": 70.0,
                            },
                            {
                                "date": "2026-11-02",
                                "sets": 3,
                                "reps": 24,
                                "volume": 1920.0,
                                "max_weight": 90.0,
                                "seconds": 400,
                            },
                        ],
                        "max_weight": 90.0,
                    },
                    {
                        "exercise": "PULL_UP",
                        "days": [{"date": "2026-11-18", "sets": 5, "reps": 30}],
                    },
                ],
            },
        )

    def test_the_brief_keeps_few_days_and_exercises_and_no_answer_gives_none(
        self,
    ) -> None:
        rows = [
            self.day(
                f"2026-11-{day:02d}",
                *(
                    {"category": f"EX_{index}", "maxWeight": float(day)}
                    for index in range(12)
                ),
            )
            for day in range(1, 11)
        ]

        stats = exercise_stats(rows, self.TODAY)

        assert stats is not None
        self.assertEqual(len(stats["exercises"]), 10)
        self.assertEqual({len(item["days"]) for item in stats["exercises"]}, {6})
        self.assertEqual(stats["exercises"][0]["days"][0]["date"], "2026-11-10")
        # The heaviest weight counts the days past the six shown.
        self.assertEqual(stats["exercises"][0]["max_weight"], 10.0)
        no_exercise: list[Any] = [None, [], {}, [self.day("2026-11-10")]]
        for empty in no_exercise:
            self.assertIsNone(exercise_stats(empty, self.TODAY))


class StrengthAnalysisTests(unittest.TestCase):
    """Analyse › Kraft: sessions per week for the upper body and the legs."""

    def _service(self) -> TrainingReportReadService:
        return TrainingReportReadService(
            read_plan=dict,
            read_checkins=list,
            read_feedback=lambda _ids: [],
            today=lambda: date(2026, 11, 20),
            canonical=Mock(),
            strength_sides=sides,
        )

    def _strength(self, summaries: list[Any], weeks: int | None = None):
        with patch.object(
            report_service,
            "activity_summaries_with_sync_time",
            return_value=(summaries, None),
        ):
            return (
                self._service().strength(weeks)
                if weeks is not None
                else self._service().strength()
            )

    def test_weeks_count_the_upper_body_the_legs_and_the_unknown(self) -> None:
        summaries = [
            # Executed sets decide: legs only, upper only.
            {
                "sport": "strength",
                "started_at_local": "2026-11-19T18:00:00",
                "strength_sets": {"leg": True, "upper": False},
            },
            {
                "sport": "strength",
                "started_at_local": "2026-11-17T18:00:00",
                "strength_sets": {"leg": False, "upper": True},
            },
            # Without sets the focus decides: a full body session counts for both.
            {
                "sport": "strength",
                "started_at_local": "2026-11-12T18:00:00",
                "name": "Ganzkörper Kraft",
            },
            # Neither sets nor a recognisable focus: its own count, not guessed.
            {"sport": "strength", "started_at_local": "2026-11-10T18:00:00"},
            {
                "sport": "strength",
                "started_at_local": "2026-09-01T18:00:00",
                "strength_sets": {"leg": True, "upper": True},
            },
            # Before the window, and another sport.
            {
                "sport": "strength",
                "started_at_local": "2026-08-17T18:00:00",
                "strength_sets": {"leg": True, "upper": True},
            },
            {"sport": "run", "started_at_local": "2026-11-18T07:00:00"},
        ]
        result = self._strength(summaries)
        self.assertEqual((result["start"], result["end"]), ("2026-08-24", "2026-11-20"))
        self.assertEqual(len(result["weeks"]), 13)
        by_week = {
            week["week_start"]: (
                week["sessions"],
                week["upper"],
                week["legs"],
                week["unknown"],
            )
            for week in result["weeks"]
        }
        self.assertEqual(by_week["2026-11-16"], (2, 1, 1, 0))
        self.assertEqual(by_week["2026-11-09"], (2, 1, 1, 1))
        self.assertEqual(by_week["2026-08-31"], (1, 1, 1, 0))
        self.assertEqual(by_week["2026-10-05"], (0, 0, 0, 0))
        self.assertEqual(set(result), {"start", "end", "weeks", "hard_sets"})
        self.assertEqual(
            [week["week_start"] for week in result["hard_sets"]["weeks"]],
            [week["week_start"] for week in result["weeks"]],
        )
        self.assertIn("mapping", result["hard_sets"])
        # Only the running week is not judged; earlier weeks keep their plan.
        self.assertEqual(
            [week.get("planned_partial") for week in result["hard_sets"]["weeks"]][-2:],
            [None, True],
        )
        self.assertEqual(result["hard_sets"]["weeks"][-1]["week_start"], "2026-11-16")

    def test_the_period_is_one_of_the_shared_selector(self) -> None:
        for weeks in (4, 13, 26, 52):
            with self.subTest(weeks=weeks):
                self.assertEqual(len(self._strength([], weeks)["weeks"]), weeks)
        with self.assertRaises(AppError):
            self._strength([], 12)

    def test_the_upper_side_is_classified_like_the_legs(self) -> None:
        def side(row: dict[str, Any]) -> tuple[bool | None, bool | None]:
            found = classify(completed_unit({"sport": "strength", **row}))
            assert found is not None
            return found.upper, found.leg

        self.assertEqual(
            side({"strength_sets": {"leg": False, "upper": True}}), (True, False)
        )
        # By focus: upper and full body train the upper body, legs do not.
        self.assertEqual(side({"name": "Oberkörper"}), (True, False))
        self.assertEqual(side({"name": "Beintag"}), (False, True))
        self.assertEqual(side({"name": "Ganzkörper"}), (True, True))
        self.assertIsNone(sides({"sport": "run"}))

    def test_a_total_body_exercise_counts_for_both_sides(self) -> None:
        from backend.activities.strength_sets import _category_leg, _category_upper

        self.assertEqual(
            (
                _category_upper(ExerciseCategory.TOTAL_BODY),
                _category_leg(ExerciseCategory.TOTAL_BODY),
            ),
            (True, True),
        )
        self.assertEqual(
            (
                _category_upper(SQUAT),
                _category_upper(BENCH),
                _category_upper(ExerciseCategory.CARDIO),
            ),
            (False, True, None),
        )


class SessionReadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = row_factory
        self.addCleanup(self.db.close)
        initialize_schema(self.db)
        self.db.execute("PRAGMA foreign_keys = ON")
        for activity_id, provider_id, state, merged in (
            ("act_1", "g1", "active", None),
            ("act_2", "g2", "duplicate", "act_1"),
            ("act_3", "g3", "deleted", None),
        ):
            self.db.execute(
                "INSERT INTO activity_sessions(activity_id, primary_provider, "
                "primary_provider_activity_id, state, merged_into, started_at, created_at, updated_at) "
                "VALUES (?, 'garmin', ?, ?, ?, ?, ?, ?)",
                (activity_id, provider_id, state, merged, STAMP, STAMP, STAMP),
            )
            self.db.execute(
                "INSERT INTO activity_records(provider, provider_activity_id, activity_id, state, "
                "mapper_version, source_kind, recorded_by, sport, environment, started_at, load_model, "
                "fetched_at, created_at, updated_at) VALUES ('garmin', ?, ?, 'active', 1, "
                "'provider_reported', 'garmin', 'strength', 'indoor', ?, 'unknown', ?, ?, ?)",
                (provider_id, activity_id, STAMP, STAMP, STAMP, STAMP),
            )

    def test_merged_lists_belong_to_the_survivor_and_deleted_ones_are_skipped(
        self,
    ) -> None:
        replace_detail_set(
            self.db,
            set_list(
                SQUAT_SESSION, source=StrengthSetSource.FIT_SET_MESSAGES, activity="g1"
            ),
            mapper_version=3,
            summary_sha256=None,
            now=STAMP,
        )
        replace_detail_set(
            self.db,
            set_list(SQUAT_SESSION, activity="g2"),
            mapper_version=4,
            summary_sha256=None,
            now=STAMP,
        )
        replace_detail_set(
            self.db,
            set_list(SQUAT_SESSION, activity="g3"),
            mapper_version=4,
            summary_sha256=None,
            now=STAMP,
        )
        summaries = strength_summaries(self.db, ["act_1", "act_3"])
        self.assertEqual(set(summaries), {"act_1"})
        self.assertEqual(summaries["act_1"]["source"], "garmin_exercise_sets")
        # A corrupt header of one list skips that list, not the whole read.
        self.db.execute("PRAGMA ignore_check_constraints = ON")
        self.db.execute(
            "UPDATE activity_detail_sets SET set_source = 'bogus' WHERE provider_activity_id = 'g2'"
        )
        self.db.execute("PRAGMA ignore_check_constraints = OFF")
        with self.assertLogs("intervals_coach", level="WARNING"):
            fallback = strength_summaries(self.db, ["act_1"])
        self.assertEqual(fallback["act_1"]["source"], "fit_set_messages")
        many = strength_summaries(
            self.db, ["act_1", *(f"act_x{i}" for i in range(1200))]
        )
        self.assertEqual(set(many), {"act_1"})
        merged = with_strength_summaries([{"id": "act_1"}, {"id": "act_9"}], summaries)
        self.assertIn("strength_sets", merged[0])
        self.assertNotIn("strength_sets", merged[1])


class ReviewRegressionTests(unittest.TestCase):
    """Unrecognized exercises, supersets and long histories (review of PR 2)."""

    def test_unrecognized_sets_decide_neither_leg_nor_a_miss(self) -> None:
        other = ExerciseCategory.OTHER
        rows = [(ACTIVE, other, "UNKNOWN", 5, 80.0, None)] * 6
        summary = strength_summary(stored(set_list(rows)), set_list=False)
        self.assertIsNone(summary["leg"])
        self.assertEqual(summary["unrecognized_sets"], 6)
        structure = [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 5)]
        self.assertIsNone(plan_comparison(structure, summary))
        mixed = strength_summary(
            stored(set_list([*rows, (ACTIVE, BENCH, None, 8, 60.0, None)])),
            set_list=False,
        )
        comparison = plan_comparison(
            [*structure, planned("Bench", "BENCH_PRESS", "BARBELL_BENCH_PRESS", 1, 8)],
            mixed,
        )
        assert comparison is not None
        # The squat may hide in the unrecognized sets: unknown, not missed.
        self.assertEqual(
            [row["status"] for row in comparison["exercises"]], ["unknown", "matched"]
        )
        self.assertEqual(comparison["percentage"], 100)

    def test_total_body_is_leg_and_neutral_categories_decide_nothing(self) -> None:
        total = set_list([(ACTIVE, ExerciseCategory.TOTAL_BODY, None, 10, None, None)])
        self.assertTrue(strength_summary(stored(total), set_list=False)["leg"])
        cardio_and_bench = set_list(
            [
                (ACTIVE, ExerciseCategory.CARDIO, None, None, None, 300.0),
                (ACTIVE, BENCH, None, 8, 60.0, None),
            ]
        )
        self.assertIs(
            strength_summary(stored(cardio_and_bench), set_list=False)["leg"], False
        )

    def test_superset_sets_group_per_exercise_over_the_session(self) -> None:
        row = ExerciseCategory.ROW
        rows = []
        for kg in (40.0, 80.0, 80.0):
            rows += [
                (ACTIVE, BENCH, "BARBELL_BENCH_PRESS", 5, kg, None),
                (ACTIVE, row, "BENT_OVER_ROW", 8, 50.0, None),
            ]
        summary = strength_summary(stored(set_list(rows)), set_list=True)
        bench, rowing = summary["exercises"]
        self.assertEqual(
            (bench["sets"], bench["top_kg"], bench["reps"]), (3, 80.0, [5, 5, 5])
        )
        self.assertEqual(rowing["sets"], 3)
        progress = strength_progress(
            [{"started_at_local": "2026-11-05T18:00:00", "strength_sets": summary}]
        )
        self.assertEqual(progress["exercises"][0]["sessions"][0]["top_kg"], 80.0)

    def test_the_comparison_uses_every_set_beyond_the_display_limit(self) -> None:
        rows = [(ACTIVE, SQUAT, f"SQUAT_{index}", 5, 60.0, None) for index in range(25)]
        summary = strength_summary(stored(set_list(rows)), set_list=False)
        self.assertEqual(len(summary["exercises"]), 20)
        self.assertEqual(summary["omitted_exercises"], 5)
        comparison = plan_comparison(
            [planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 25, 5)], summary
        )
        assert comparison is not None
        self.assertEqual(comparison["percentage"], 100)


class CoachStrengthPlanTests(unittest.TestCase):
    def test_the_matched_unit_structure_is_compared(self) -> None:
        detail = {
            "strength_sets": strength_summary(
                stored(set_list(SQUAT_SESSION)), set_list=True
            )
        }
        session = {"sport": "strength", "started_at_local": "2026-11-05T18:00:00"}
        unit = {
            "id": "u1",
            "date": "2026-11-05",
            "sport": "strength",
            "strength_structure": [
                planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 5)
            ],
        }
        result = _strength_plan(detail, session, None, [unit])
        assert result is not None
        # #3521: 5 + 5 + 3 of 5 reps count 2.6 of 3 sets.
        self.assertEqual((result["planned_unit_id"], result["percentage"]), ("u1", 87))
        self.assertIsNone(
            _strength_plan(detail, {**session, "sport": "run"}, None, [unit])
        )
        # #3521: a structure the Coach replaced after the session stays the plan.
        edited = {
            **unit,
            "strength_structure": [
                planned("Squat", "SQUAT", "BARBELL_BACK_SQUAT", 3, 15)
            ],
            "strength_structure_versions": [
                {
                    "replaced_at": "2026-11-05T20:00:00+00:00",
                    "structure": unit["strength_structure"],
                }
            ],
        }
        trained = {**session, "started_at": "2026-11-05T17:00:00+00:00"}
        result = _strength_plan(detail, trained, None, [edited])
        assert result is not None
        self.assertEqual(
            (result["percentage"], result["exercises"][0]["planned_reps"]), (87, 5)
        )
        self.assertIsNone(_strength_plan({}, session, None, [unit]))


if __name__ == "__main__":
    unittest.main()
