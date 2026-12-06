"""The synthetic long-run state the MCP size test reads (from the removed live evaluation, #4136).

A long run with 86 minutes of streams, the earlier long and easy runs it is
compared with, a plan unit with its cap, weather and the diary, written through
the real services into the test's temporary storage.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

FTP_WATTS = 250

TEMPLATE_NAMES = {
    "WeightTraining": "Oberkörper Standard",
    "Run": "Lockerer Lauf",
    "Ride": "Lockere Radeinheit",
}


def _workout(day: str, name: str, sport: str, **extra: Any) -> dict[str, Any]:
    from backend.activities.hr_cap import effective_caps

    workout: dict[str, Any] = {
        "date": day,
        "name": name,
        "sport": sport,
        "description": "- 30m 60% Synthetic workout",
        "duration_minutes": 30,
        "target": "AUTO",
        "rationale": "Synthetic training goal",
    }
    if sport == "WeightTraining":
        workout["strength_structure"] = [{"name": "Rudern", "sets": 3, "reps": 10}]
        workout["session_focus"] = "upper"
        workout["strength_intensity"] = "moderate"
    elif sport in {"Run", "Ride"}:
        workout["session_focus"] = "easy"
        if sport == "Run":
            workout["hr_cap"] = effective_caps(None)["easy"]
    return {**workout, **extra}


def _seed_blocker(server: Any) -> None:
    with server.database_manager().unit_of_work() as db:
        db.execute(
            "INSERT INTO external_calendar_events VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                "blocker",
                "uid-blocker",
                "Termin, kein Training",
                "2026-09-10",
                "2026-09-10T09:00:00",
                "2026-09-10T18:00:00",
                540,
                0,
                1,
                1,
                0,
                0,
                "seed",
            ),
        )


# The athlete's long-run example (#4136), synthetic: yesterday's long run with
# a heart-rate target of 130-140 bpm, four earlier long runs with that target,
# and runs of other types, two of them in the same heart-rate band.
LONG_RUN_ID = "synthetic-long-run"
LONG_RUN_TARGET = "130-140bpm Langer Lauf locker"
PLANNED_AT = datetime(2026, 8, 1, 8, tzinfo=UTC)
LONG_RUN_ZONES = {
    "sport": "run",
    "metric": "heart_rate",
    "threshold": 167,
    "maximum": 190,
    "limits": [125, 140, 152, 167, 178, 190],
}
# Activity id, day, plan focus, minutes, km, average HR, HR rise in the 2nd half.
LONG_RUN_SESSIONS = (
    (LONG_RUN_ID, "2026-09-06", "long", 86, 15.0, 132, 4),
    ("synthetic-long-0830", "2026-08-30", "long", 80, 13.8, 133, 5),
    ("synthetic-long-0823", "2026-08-23", "long", 80, 13.7, 133, 6),
    ("synthetic-long-0816", "2026-08-16", "long", 78, 13.3, 134, 6),
    ("synthetic-long-0809", "2026-08-09", "long", 75, 12.7, 134, 7),
    ("synthetic-easy-0902", "2026-09-02", "easy", 60, 10.6, 131, 2),
    ("synthetic-easy-0827", "2026-08-27", "easy", 58, 10.2, 133, 2),
    ("synthetic-tempo-0903", "2026-09-03", "threshold", 55, 11.0, 158, 3),
)
# Diary: three days of about 1700 kcal, breakfast 2.5 hours before the long
# run, and a can and a gel logged after it.
LONG_RUN_MEALS: tuple[dict[str, Any], ...] = (
    *(
        {"meal_date": day, "meal_type": slot, "description": text, "kcal": kcal}
        for day in ("2026-09-03", "2026-09-04", "2026-09-05")
        for slot, text, kcal in (
            ("breakfast", "Haferflocken mit Milch", 450),
            ("lunch", "Reis mit Gemüse", 650),
            ("dinner", "Brot mit Käse", 600),
        )
    ),
    {
        "meal_date": "2026-09-06",
        "logged_at": "07:30",
        "logged_time_known": True,
        "description": "Haferflocken mit Banane und Honig",
        "kcal": 620,
        "carbs_g": 119,
        "protein_g": 18,
        "fat_g": 10,
    },
    {
        "meal_date": "2026-09-06",
        "logged_at": "11:57",
        "logged_time_known": True,
        "description": "Energydrink",
        "kcal": 110,
        "carbs_g": 27,
    },
    {
        "meal_date": "2026-09-06",
        "logged_at": "12:00",
        "logged_time_known": True,
        "description": "Gel",
        "kcal": 90,
        "carbs_g": 22,
    },
)


def _long_run_streams(minutes: int, km: float, heart: int, rise: int) -> dict:
    """Five-second streams: heart rate up from 90 bpm in ten minutes, then
    ``rise`` bpm higher in the second half at nearly the same pace, around
    ``heart`` on average; the main run touches 143 bpm for a minute."""
    import math

    total = minutes * 60
    speed = km * 1000 / total
    time = list(range(0, total + 1, 5))
    heartrate = []
    half = (total - 600) / 2
    for t in time:
        # After the warm-up the heart rate climbs evenly, so the second half of
        # the main part averages ``rise`` bpm above the first.
        steady = heart + 1 + rise * (t - 600 - half) / half
        if t < 600:
            steady = 90 + (heart - 6 - 90) * t / 600
        if minutes == 86 and 4200 <= t < 4260:
            steady = 143
        heartrate.append(round(steady))
    return {
        "time": time,
        "distance": [round(speed * t, 1) for t in time],
        "velocity_smooth": [round(speed * (1 - 0.01 * t / total), 3) for t in time],
        "heartrate": heartrate,
        "altitude": [round(40 + 2 * math.sin(t / 300), 1) for t in time],
        "cadence": [86.5] * len(time),
    }


def _seed_long_runs(server: Any, unit: Any) -> None:
    """The long-run sessions with Garmin streams, their plan units, recovery,
    weather and diary (#4136); each through the real stores."""
    from unittest.mock import patch

    from canonical_detail_support import store_garmin_streams
    from support import (
        complete_canonical_backfill,
        mark_tables_serving,
        store_garmin_activities,
    )

    from backend.activities.hr_cap import effective_caps
    from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter

    manager = server.database_manager()
    # Own run zones; 84 % of the 167 bpm threshold caps a long run at 140 bpm.
    server.ATHLETE_DATA.zones().save({**LONG_RUN_ZONES, "from_beginning": True})
    listed: list[dict[str, Any]] = []
    streams: dict[str, dict[str, Any]] = {}
    for activity_id, day, focus, minutes, km, heart, rise in LONG_RUN_SESSIONS:
        name = {"long": "Langer Lauf", "easy": "Lockerer Lauf"}.get(focus, "Schwelle")
        listed.append(
            {
                "activityId": activity_id,
                "activityName": name,
                "activityType": {"typeKey": "running"},
                "startTimeLocal": f"{day} 10:00:00",
                "duration": minutes * 60.0,
                "movingDuration": minutes * 60.0,
                "distance": km * 1000,
                "averageHR": heart,
            }
        )
        streams[activity_id] = _long_run_streams(minutes, km, heart, rise)
        target = {"long": LONG_RUN_TARGET, "easy": "Z2 HR"}.get(focus, "Z4 HR")
        description = f"- {minutes}m {target}"
        # A unit is planned before its day, so the clock stands before them all.
        with patch.object(server.ATHLETE_CLOCK, "now", return_value=PLANNED_AT):
            unit(
                f"run:{day}",
                day,
                name,
                "Run",
                session_focus=focus,
                description=description,
                duration_minutes=minutes,
                hr_cap=effective_caps(None)["long"] if focus == "long" else None,
            )
    # Garmin sessions with their summaries and full streams, as a sync stores them.
    store_garmin_activities(server, listed)
    for activity_id, values in streams.items():
        store_garmin_streams(manager, activity_id, values)
    nights = [f"2026-08-{day:02d}" for day in range(7, 32)] + [
        f"2026-09-{day:02d}" for day in range(1, 8)
    ]
    with manager.unit_of_work() as db:
        GarminSnapshotWriter(server.KEY_VALUE_REPOSITORY, lambda: UTC).write(
            db,
            {
                "synced_at": "2026-09-07T08:00:00",
                # Whole-day totals of the three days before the long run: with
                # about 1700 kcal logged, about 700 kcal short a day.
                "daily_stats": [
                    {
                        "calendarDate": d,
                        "totalKilocalories": 2400,
                        "bmrKilocalories": 1700,
                    }
                    for d in ("2026-09-03", "2026-09-04", "2026-09-05")
                ],
                "sleep": [
                    {"calendarDate": d, "sleepTimeSeconds": 26_640} for d in nights
                ],
                "hrv": [{"calendarDate": d, "lastNightAvg": 59} for d in nights],
                "resting_hr": [
                    {"calendarDate": d, "restingHeartRate": 47} for d in nights
                ],
            },
        )
    complete_canonical_backfill(server)
    mark_tables_serving(server)
    _seed_activity_weather(server, LONG_RUN_ID, 14.0, 3.0)
    for entry in LONG_RUN_MEALS:
        server.NUTRITION_SERVICES.diary_service().log_meal(dict(entry))


def _seed_activity_weather(
    server: Any, activity_id: str, temperature: float, wind_mps: float
) -> None:
    """The session's stored activity weather, as the weather stage writes it."""
    from backend.canonical.vocabulary import MetricKind
    from backend.db import canonical_store

    # The stage's own observation builder, so the seeded row is the one the
    # weather stage writes (no public writer takes a fetched value).
    from backend.sync.activity_weather import _observation
    from backend.weather.activity_weather_store import LOCATION_START

    with server.database_manager().unit_of_work() as db:
        summary = dict(
            db.execute(
                "SELECT activity_id AS id, sport, started_at, recorded_by, "
                "local_date || 'T10:00:00' AS started_at_local FROM activity_records WHERE provider_activity_id = ?",
                (activity_id,),
            ).fetchone()
        )
        for kind, value in (
            (MetricKind.ACTIVITY_WEATHER_TEMPERATURE, temperature),
            (MetricKind.ACTIVITY_WEATHER_WIND_SPEED, wind_mps),
        ):
            canonical_store.upsert_observation(
                db,
                _observation(summary, kind, value, LOCATION_START, "0" * 64),
                mapper_version=2,
                now="2026-09-07T08:00:00+00:00",
                owner=summary["id"],
                derivation={"location_kind": LOCATION_START},
            )


def seed_long_run(server: Any) -> None:
    """The synthetic state of the evaluation's long-run setup, through the real services."""
    creation = server.PLANNING_WORKFLOWS.local_plan_creation_service()
    library = server.PLANNING_DATA.workout_library()

    def template(workout: dict[str, Any]) -> str:
        """Units come only from the athlete's library templates (#2379)."""
        return library.create_template(
            {k: v for k, v in workout.items() if k not in {"date", "rationale"}}
        )["id"]

    # One plain template per sport for new units, as the athlete's library has.
    for sport, name in TEMPLATE_NAMES.items():
        template(_workout("2026-09-07", name, sport))

    def unit(tag: str, day: str, name: str, sport: str, **extra: Any) -> None:
        workout = _workout(day, name, sport, **extra)
        workout["template_id"] = template(workout)
        creation.save([workout])

    unit("strength", "2026-09-09", "Oberkörper moderat + Core", "WeightTraining")
    unit("later", "2026-10-05", "Nach dem Giro", "Ride", environment="indoor")
    server.PLANNING_DATA.competition().save(
        {
            "name": "Münsterland Giro",
            "event_date": "2026-10-03",
            "sport": "Ride",
            "priority": "A",
        }
    )
    server.ATHLETE_DATA.profile().save(
        {
            "sports": "Running, Cycling, Strength",
            "performance_notes": f"Gespeicherte Rad-FTP: {FTP_WATTS} W.",
            "first_threshold_hr": "",
            "first_threshold_origin": "",
        }
    )
    _seed_blocker(server)
    _seed_long_runs(server, unit)
