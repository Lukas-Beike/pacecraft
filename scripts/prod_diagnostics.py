"""Read named fields and counts from a running app's health and diagnostics.

    python scripts/prod_diagnostics.py {--url <app address> | --url-file <file>} --password-file <secret file>
        [--expect-version 2.1.2] [--expect-schema 27] [--out result.json]
        [--compare previous.json] [--ca-file ca.pem] [--require-current]
        [--check-docs]
    python scripts/prod_diagnostics.py {--url <app address> | --url-file <file>} --password-file <secret file>
        --section <name> [--section <name> ...]

Prints one line per check (`ok` / `FAIL` / `info`); never a response body,
cookie, password or error text. Exit 0 all ok, 1 a check failed (a count
dropped against --compare, a version mismatch, a stale or stuck sync), 2 the
app could not be reached or read. `--section <name>` (repeatable) prints,
instead of the checks, only the allow-listed counts, flags, state words and
ages in hours (a `*_at` time as `*_hours`) of the sections in SECTION_FIELDS,
or the sums of a section in DERIVED_SECTIONS (`coach_local_first`: the #3080
counts over the Coach history; `route_timings`: count, p50, p95 and maximum ms
per route pattern with the p50 and p95 of the share spent queueing for the
heavy-read gate or a reader slot, #3630, #4623; `provider_freshness`: one line
per provider area with its state, error code and ages in hours, #4735); the state words in FAIL_STATES and a missing
section print as FAIL. `--check-docs` also compares the production schema and
version with the production line in AGENTS.md and the db-migrations skill and
with the docs/schema-history.md row, and names the exact change when stale;
`--expect-schema` turns it on, so a post-release run never leaves it out (#3454).
"""

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from prod_client import (
    ROOT,
    ProdError,
    Session,
    app_url,
    checkout_current,
    read_result,
    write_result,
)

# The production schema line the docs keep by hand (#3351).
PRODUCTION_LINE = re.compile(
    r"Production\s+runs\s+v(\d+)\s+since\s+release\s+(\d+\.\d+\.\d+)"
)
PRODUCTION_LINE_DOCS = ("AGENTS.md", ".agents/skills/pacecraft-db-migrations/SKILL.md")
SCHEMA_HISTORY = "docs/schema-history.md"
SCHEMA_SOURCE = "backend/db/schema.py"
RELEASE = r"\d+\.\d+\.\d+"

COUNTS = (
    "change_history",
    # Diary entries (#3234).
    "nutrition_logs",
    # Weights and body fats the athlete entered by hand (#3252, #3402).
    "entered_weights",
    "entered_body_fats",
)
MEMORY = ("rss_bytes", "peak_rss_bytes")
# Storage and runtime health compared between releases (#2848).
STORAGE = ("file_bytes", "wal_bytes", "data_dir_free_bytes")
# Hours. The Garmin sync is due hourly (backend/sync/daily.py), so STALE_HOURS
# flags only a long outage.
STALE_HOURS = 36
# Providers only written to since #4866 (Wahoo's profile weight): judged by the
# outcome of their last push, never by a sync age, which only moves with a save (#4940).
PUSH_ONLY_PROVIDERS = {"wahoo": "wahoo_weight_push"}
WORD = re.compile(r"[a-z][a-z_]{0,31}")
OUTCOME_WORD = re.compile(r"[a-z][a-z0-9_]{0,31}")
# Key trees by value type and counts of the stored daily summary (#4798); no
# value, no date.
SUMMARY_KEY_FIELDS = (
    r"window_days|records|hydration_row_stored",
    r"blocks\.[A-Za-z]+",
    r"observations\.[a-z0-9_]+",
    r"keys\.[a-z]+\.[A-Za-z0-9_.]+",
)
# The fixed classes of a refused Intervals.icu source record's keys, as the
# mirror counts them (#5151, SOURCE_KEY_CLASSES in backend/providers/intervals.py).
_NAMING = ("id", "name", "email", "profile_medium", "website", "bio")
SOURCE_KEY_NAMES = (
    *_NAMING,
    *(
        f"{key}_{why}"
        for key in _NAMING
        for why in ("not_text", "own_empty", "differs")
    ),
    *("sex", "city", "state", "country", "timezone"),
    *("other_text", "other_number", "other_flag", "other_nested"),
)
# MCP use, budgets and skill version, counts only (#4401).
MCP_FIELDS = (
    r"status",
    r"cap_hits",
    r"wrong_peer",
    r"skill_version",
    r"calls_by_tool\.[a-z_]+",
    r"denials_by_reason\.[a-z_]+",
    r"result_size_chars\.[<>=0-9]+",
    r"protocol_revisions\.[a-z0-9-]+",
    # The stored credentials per level, the narrowed read_write ones too (#4519).
    r"credentials_by_scope\.(read|full|read_write)",
)


def _under(prefix: str, *tails: str) -> list[str]:
    """``prefix.tail`` for each tail; an empty tail is the prefix itself."""
    return [f"{prefix}.{tail}" if tail else prefix for tail in tails]


class FieldNames(frozenset[str]):
    """An allow-list of exact dotted field names that answers ``fullmatch`` like a
    compiled pattern; a long list stays out of one regular expression, which
    Sonar's complexity rule (S5843) measures as a whole (#4467)."""

    def fullmatch(self, path: str) -> bool:
        return path in self


class Either(tuple[Any, ...]):
    """Allow-lists that answer ``fullmatch`` when any member does, so each member
    stays a small regular expression (#4571)."""

    def fullmatch(self, path: str) -> bool:
        return any(member.fullmatch(path) for member in self)


# What `--section` prints of a section: dotted paths of numbers and flags, and
# state words from STATES; nothing else of the section is printed (#2779, #2781).
# The leaves that hold a dotted version number, printed only as one (#4571).
VERSION_PATHS = FieldNames(("python", "libraries.sqlite", "libraries.sqlcipher"))

SECTION_FIELDS: dict[str, re.Pattern[str] | FieldNames | Either] = {
    # Storage and runtime health for the post-release check (#2848).
    "database": re.compile(
        "|".join(("schema_version", *COUNTS, *STORAGE))
        + r"|stored_payload_bytes\.[a-z_]+"
    ),
    "runtime": Either(
        (
            FieldNames(("uptime_s", "malloc_arena_max")),
            VERSION_PATHS,
            re.compile(r"process_memory\.[a-z_]+"),
            re.compile(r"(reader_slots|heavy_read_gate|read_caches)\.[a-z_0-9]+"),
        )
    ),
    # The stored Garmin error entries of the last sync by source and code, counts only (#4735).
    "garmin_errors": re.compile(
        r"total|skipped|by_(source|code)\.[a-z][a-z0-9_]{0,39}"
    ),
    "recovery_copies": re.compile(
        r"status|available|count|newest_age_hours|total_bytes"
    ),
    # The newest backup the app made (#2996).
    "backup": re.compile(
        r"status|known|age_hours|bytes|verified|automatic\.(enabled|nightly_count"
        r"|newest_age_hours|premigration_present|last_failure_age_hours)"
    ),
    # Past Garmin days without daily calories (#3157).
    "garmin_daily_calories": re.compile(
        r"status|days|complete|partial|without_calories|without_summary"
        r"|several_summaries"
    ),
    # Why closed days lack a Verlauf expenditure (#3157).
    "nutrition_expenditure_gaps": re.compile(
        r"status|days|with_total|emptied_by_refresh_mark|without_total"
        r"|with_active_only"
    ),
    # Web Push: subscribed devices and sent/failed per type, counts only (#3914).
    "push_notifications": re.compile(r"subscriptions|per_type\.[a-z_]+\.(sent|failed)"),
    # The energy table's basis and its formula rows' body fat (#3100, #3336, #3362).
    # Exact field names; it grows by one name per field (#4455, #4467).
    "energy_balance": FieldNames(
        (
            *["status", "latest_window_complete_days", "latest_window_weighins"],
            *["latest_window_insufficient", "windows", "windows_with_estimate"],
            *["calibration_windows", "days", "logged_days", "flagged_days", "weighins"],
            *["sessions", "unpriced_sessions", "rmr_source", "skinfolds_with_body_fat"],
            *["newest_skinfold_age_days", "body_resolved", "body_missing"],
            *["body_source", "today_resting_days_back"],
            # Every skinfold measurement and the body fat's kind and age (#4455).
            *["skinfold_measurements", "newest_measurement_age_days", "body_fat_kind"],
            *["body_fat_age_days"],
            *_under("body_source_windows", "skinfold", "entered", "device", "none"),
            # Formulas whose learned everyday fit lies below 0 (#3577), and per
            # state, counts only (#3723).
            "learned_everyday_negative",
            *_under("learned_everyday_state", "none", "provisional", "qualified"),
            # The 3-month deficit's weigh-ins per edge window, counts only (#3739).
            *_under("deficit_edge_weighins_91d", "", "first", "last"),
            # The source pricing the diary goal against the weighed TDEE, kcal
            # to 50 (#4542).
            *_under(
                "energy_goal_check",
                *["outlined", "best", "measured_deficit_28d", "goal_kcal"],
                *["neat_latest_vs_base", "calibration_factor"],
                # The week's protected days and cap, counts only (#4580).
                *["week", "week.protected_days", "week.capped"],
            ),
            *(
                f"energy_goal_check.signed_error_by_source.{span}.{source}"
                for span in ("4w", "6w")
                for source in ("katch_mcardle", "cunningham", "device")
            ),
            *_under(
                "energy_goal_check.learned_raw_by_formula",
                "katch_mcardle",
                "cunningham",
            ),
            # The daily estimate's 12-week base, counts only (#3687); days of the
            # last week whose Garmin summary names its wellness end (#3530); past
            # days of the latest window whose summary ended early (#3612).
            *["base_windows", "base_weight_sum_tenths", "base_unstable"],
            *["wellness_end_days", "latest_window_unfinished_days"],
            # Estimated windows by the measurements' weight in their fat share (#3555).
            *_under("fat_share_measured_windows", "0", "1-24", "25-49", "50-100"),
            # Weigh-in days per source and dropped days per provider (#3557).
            *_under("latest_window_weighin_sources.by_source", "app", "garmin"),
            *_under(
                "latest_window_weighin_sources.dropped_days",
                "garmin",
                "wahoo",
                "intervals",
            ),
            # Days with more than one weigh-in, in the window and the 12 weeks (#4927).
            *_under(
                "latest_window_weighin_sources.multi_days",
                *(multi := ("days", "timed_days", "spread_days")),
            ),
            *_under("history_weighin_sources.multi_days", *multi),
            *_under("history_weighin_sources.by_source", "app", "garmin"),
            *_under(
                "history_weighin_sources.dropped_days", "garmin", "wahoo", "intervals"
            ),
            # Weigh-in days left out as loading water around a race (#4913).
            "loading_water_weighins",
            # Complete days the former activity-scaled rule dropped (#3553), the
            # fit's estimated windows per store rule (#3554).
            "latest_window_former_rule_days",
            *_under("calibration_store_methods", "measured", "prior"),
            # Windows failing the neighbour check, their largest spread (#3614), the
            # fat share's prior source and percent (#3684), windows whose complete
            # days span too little to price (#3667).
            *["unstable_windows", "largest_unstable_spread_kcal", "fat_prior_source"],
            *["fat_prior_pct", "windows_span_short"],
            # Windows mixing both weigh-in sources and each source's mean residual
            # around their lines, to 0.1 kg (#3638).
            "weighin_source_offset.mixed_windows",
            *_under("weighin_source_offset.mean_residual_kg", "app", "garmin"),
            # The unstable windows' TDEE and logged-intake gaps to 50 kcal, and the
            # share of narrowly complete days (#3658), by weigh-in source.
            "unstable_tdee_gap_kcal",
            "unstable_intake_gap_kcal",
            *_under("narrow_complete_day_pct", "unstable", "stable"),
            *_under("unstable_span_weighin_sources", ""),
            *_under("unstable_span_weighin_sources.by_source", "app", "garmin"),
            *_under(
                "unstable_span_weighin_sources.dropped_days",
                "garmin",
                "wahoo",
                "intervals",
            ),
            # The walks behind NEAT's step length and its source (#3611).
            "step_source",
            *_under(
                "step_walks",
                *["walks", "used", "no_steps", "implausible", "without_recorded_steps"],
                *["zero_cadence", "short_moving_time", "cadence_over_80"],
                *["former_implausible"],
            ),
            # Garmin's weight rows by origin and the days before the first weigh-in
            # list day (#3718).
            *(
                f"garmin_weight_origins.{state}.{origin}"
                for state in ("current", "not_current")
                for origin in ("weigh_in_list", "performance_history", "other")
            ),
            *(
                f"garmin_weight_origins.{state}_days_before_first_weighin_list_day"
                for state in ("current", "not_current")
            ),
            *_under(
                "garmin_weight_origins",
                *["answer_weighin_days", "answer_days_without_current_row"],
                *["current_list_days_in_answer_span"],
                *["current_list_days_before_answer"],
            ),
        )
    ),
    # Garmin day steps of the last week and today's state, counts only (#4457).
    "garmin_day_steps": re.compile(
        r"steps_days|newest_steps_days_back|today_steps_state"
    ),
    # The change check's counts, times as ages, daytime reads and today's
    # summary freshness; its status holds no provider payload (#4471).
    "garmin_change_check": re.compile(r"[a-z_]+"),
    # The entered body days mirrored to Garmin Connect, counts only, failures by
    # error class (#3403, #4900).
    "garmin_body_push": re.compile(
        r"status|sent|removed|failed|retried|linked_days|pending_days"
        r"|unlinked_uploads|failed_by_error\.[a-z][a-z0-9_]*"
    ),
    # The diary days sent to Intervals.icu wellness, counts only, failures by
    # error class (#4867).
    "intervals_nutrition_push": re.compile(
        r"sent|retried|synced_days|pending_days|backfill_done|failed\.[a-z][a-z0-9_]*"
    ),
    # Garmin values in Pacecraft's own Intervals.icu fields, counts only: fills
    # by field code, failures by step and error class (#5132), collisions by
    # their fixed reason (#5136), a refused source record's keys by their
    # fixed class (#5151).
    "garmin_intervals_mirror": Either(
        (
            FieldNames(
                (
                    *["fields_registered", "fields_created", "fields_adopted"],
                    *["field_collisions", "field_mismatches", "days_written"],
                    *["days_dropped", "synced_days", "pending_days"],
                    "backfill_done",
                )
            ),
            re.compile(r"collisions_by_reason\.collision:[a-z_]+"),
            FieldNames(_under("collision_source_keys", *SOURCE_KEY_NAMES)),
            re.compile(r"filled\.Garmin[A-Za-z0-9]+|failed\.[a-z][A-Za-z0-9_:]*"),
        )
    ),
    "garmin_summary_keys": re.compile("|".join(SUMMARY_KEY_FIELDS)),
    # The Wahoo profile-weight write, counts only (#3559), and why the last push
    # ended as it did, an enum (#3677).
    "wahoo_weight_push": re.compile(r"status|sent|failed|retried|pending|last_outcome"),
    # MCP use, budgets and skill version, counts only (#4401).
    "mcp": re.compile("|".join(MCP_FIELDS)),
    # Garmin calls of the last hour and day by transport and method, counts only (#4765).
    "garmin_calls": re.compile(
        r"last_(hour|24h)\.(personal|sdk|writes)\.(total|by_source\.[a-z][a-z0-9_]{0,39})"
    ),
}
# Sums over the Coach history (`coach_commands`: the newest 20 commands, at most
# 40 steps each) for the local-first checks of #3080: how each searched food
# term was answered, records created beside an existing one, and steps refused
# for an existing record (a retried refusal counts again). Counts only: no
# message, id, name, date or single step is printed. The names are the
# backend's; tests/test_prod_checks.py pins them to it.
LOOKUP_OUTCOMES = ("local_hit", "external_after_miss", "external_requested")
DESPITE_TOOLS: tuple[str, ...] = ()
EXISTING_RECORD_REASONS = ("body_entry_exists",)
# A dotted version number, the only free-form string `--section` prints (#4571).
VERSION = re.compile(r"\d{1,5}(?:\.\d{1,5}){1,3}")
STATES = {
    "ready",
    "building",
    "pending",
    "ok",
    "skipped",
    "finished",
    "in_progress",
    "not_started",
    "failed",
    "unavailable",
    "blocked",
    # The canonical backfill's pass (#3595); pending and failed are above.
    "running",
    "complete",
    # A kind of the Offen list no source answers (#4678); ok and unavailable are above.
    "not_covered",
}
# The energy table's codes (#3100, #3336, #3362): its basis gap, the resting
# reference, why the formula rows lack a body and where their body fat came from.
STATES |= {
    "intake_days",
    "weighins",
    "weight_span",
    "katch_mcardle_skinfold",
    "katch_mcardle_body_fat",
    "garmin",
    "no_skinfold",
    "skinfold_too_old",
    "no_birth_year",
    "no_weight",
    "invalid",
    "skinfold",
    "entered",
    "device",
    # The body fat's kind: a skinfold measurement or a dated profile value (#4455).
    "measurement",
    "profile",
    # NEAT's step length source (#3611).
    "walks",
    "height",
    # Today's Garmin day steps (#4457).
    "no_steps",
    "behind",
    "counted",
}
VALUE_TYPES = ("str", "int", "float", "bool", "NoneType", "list", "dict")
FAIL_STATES = {"failed", "unavailable", "blocked"}
# By day today's Garmin summary is read every 10 minutes: over 30 minutes old,
# or 3 reads in a row kept from storing, fails the check (#4471).
DAYTIME_STALE_MINUTES = 30
DAYTIME_BUSY_FAIL = 3
# The day cadence must have run this long (since 05:00 or the restart) before
# the check judges: one stale window and one read interval (#4471).
DAYTIME_GRACE_MINUTES = 40
# A Garmin refresh job that kept the change check aside this long fails the
# check: the day read then runs beside it, but a refresh should not (#4507).
DAYTIME_REFRESH_FAIL_MINUTES = 60
DIAGNOSTICS = "/api/diagnostics"


def hours_since(stamp: str | None, now: datetime) -> float | None:
    if not stamp:
        return None
    try:
        then = datetime.fromisoformat(stamp)
    except ValueError:
        return None
    if then.tzinfo is None:
        then = then.replace(tzinfo=UTC)
    return (now - then).total_seconds() / 3600


def numbers(value: Any) -> dict[str, int | float]:
    """Only numeric leaves: summaries may hold text that must not be printed."""
    if not isinstance(value, dict):
        return {}
    return {
        key: item
        for key, item in value.items()
        if isinstance(item, int | float) and not isinstance(item, bool)
    }


def word(value: Any) -> str:
    """A provider or status word; `?` for anything else, so no text is printed."""
    text = str(value or "")
    return text if WORD.fullmatch(text) else "?"


def push_outcome(section: Any) -> str | None:
    """The `last_outcome` enum word of a push section, None when it holds none."""
    outcome = section.get("last_outcome") if isinstance(section, dict) else None
    return (
        outcome
        if isinstance(outcome, str) and OUTCOME_WORD.fullmatch(outcome)
        else None
    )


def extract(report: dict[str, Any], now: datetime) -> dict[str, Any]:
    database = report.get("database") or {}
    sync = report.get("sync") or {}
    runtime = report.get("runtime") or {}
    memory = numbers(runtime.get("process_memory"))
    copies = report.get("recovery_copies") or {}
    steps = report.get("garmin_day_steps")
    daytime = report.get("garmin_change_check")
    storage = {name: database.get(name) for name in STORAGE}
    storage |= {name: runtime.get(name) for name in ("uptime_s", "malloc_arena_max")}
    storage |= {f"recovery_{name}": value for name, value in copies.items()}
    return {
        "kind": "diagnostics",
        "generated_at": now.isoformat(timespec="seconds"),
        "version": (report.get("app") or {}).get("version"),
        "schema": database.get("schema_version"),
        "sync_error_set": bool(sync.get("last_error")),
        "providers": {
            name: {"last_sync_hours": hours_since(times.get("last_sync_at"), now)}
            for name, times in (sync.get("providers") or {}).items()
            if isinstance(times, dict)
        },
        # The last push outcome of each push-only provider: an enum word or None (#4940).
        "pushes": {
            name: {"last_outcome": push_outcome(report.get(section))}
            for name, section in PUSH_ONLY_PROVIDERS.items()
        },
        "counts": {name: database.get(name) for name in COUNTS},
        "memory": {key: memory[key] for key in MEMORY if key in memory},
        "storage": numbers(storage),
        "backup": backup_state(report.get("backup")),
        # Garmin's day steps counts, None without the section (#4457).
        "garmin_day_steps": {
            **numbers(steps),
            "unavailable": steps.get("status") == "unavailable",
        }
        if isinstance(steps, dict)
        else None,
        # The change check's daytime reads, None without the section (#4471).
        "garmin_daytime": {
            **numbers(daytime),
            "active": daytime.get("active") is True,
            "day_cadence": daytime.get("day_cadence") is True,
            "unavailable": daytime.get("status") == "unavailable",
        }
        if isinstance(daytime, dict)
        else None,
    }


def leaves(value: Any, path: str = "") -> list[tuple[str, Any]]:
    """The dotted path and value of every leaf, sorted by path."""
    if not isinstance(value, dict):
        return [(path, value)]
    return [
        leaf
        for key in sorted(value, key=str)
        for leaf in leaves(value[key], f"{path}.{key}" if path else str(key))
    ]


def printable(value: Any) -> bool:
    if isinstance(value, str):
        return value in STATES
    return value is None or isinstance(value, int | float)


def version_text(path: str, value: Any) -> bool:
    """A dotted version number on one of the VERSION_PATHS leaves."""
    return (
        VERSION_PATHS.fullmatch(path)
        and isinstance(value, str)
        and VERSION.fullmatch(value) is not None
    )


def aged(leaf: tuple[str, Any], now: datetime) -> tuple[str, Any]:
    """A `*_at` time as its age `*_hours` (none yet: null); every other leaf unchanged."""
    path, value = leaf
    if not path.endswith("_at"):
        return leaf
    age = hours_since(value if isinstance(value, str) else None, now)
    return path[:-3] + "_hours", None if age is None else round(age, 1)


def section_lines(
    report: dict[str, Any], name: str, now: datetime | None = None
) -> list[tuple[str, str]]:
    """The allow-listed fields of one section, sorted by path."""
    section = report.get(name)
    if not isinstance(section, dict):
        return [("FAIL", f"section {name} missing")]
    allowed = SECTION_FIELDS[name]
    lines = []
    for leaf in leaves(section):
        path, value = aged(leaf, now or datetime.now(UTC))
        if allowed.fullmatch(path) and (
            printable(value)
            or version_text(path, value)
            or (path.startswith("meals_shape.") and value in VALUE_TYPES)
        ):
            state = "FAIL" if value in FAIL_STATES else "info"
            lines.append((state, f"{name}.{path} {json.dumps(value)}"))
    return lines or [("info", f"section {name} empty")]


def local_first_counts(commands: list[Any]) -> dict[str, int]:
    """The #3080 counts over the history's steps; every named count, zeros too."""
    counts = dict.fromkeys(
        [
            *(f"lookup_outcomes.{name}" for name in LOOKUP_OUTCOMES),
            *(f"created_despite_candidate.{name}" for name in DESPITE_TOOLS),
            *(f"refusals.{name}" for name in EXISTING_RECORD_REASONS),
        ],
        0,
    )
    counted = [command for command in commands if isinstance(command, dict)]
    counts["commands"] = len(counted)
    steps = [
        step
        for command in counted
        for step in command.get("steps") or ()
        if isinstance(step, dict)
    ]
    for step in steps:
        for name, value in step_counts(step):
            counts[name] += value
    return counts


def step_counts(step: dict[str, Any]) -> list[tuple[str, int]]:
    """The named counts one history step adds; unknown names add nothing."""
    outcomes = step.get("lookup_outcomes")
    added = [
        (f"lookup_outcomes.{name}", value)
        for name, value in (outcomes if isinstance(outcomes, dict) else {}).items()
        if name in LOOKUP_OUTCOMES and type(value) is int
    ]
    despite = step.get("created_despite_candidate")
    if step.get("tool") in DESPITE_TOOLS and type(despite) is int:
        added.append((f"created_despite_candidate.{step['tool']}", despite))
    error = step.get("error")
    reason = error.get("reason") if isinstance(error, dict) else None
    if reason in EXISTING_RECORD_REASONS:
        added.append((f"refusals.{reason}", 1))
    return added


def local_first_lines(report: dict[str, Any]) -> list[tuple[str, str]]:
    commands = report.get("coach_commands")
    if not isinstance(commands, list):
        return [("FAIL", "section coach_commands missing")]
    return [
        ("info", f"coach_local_first.{name} {value}")
        for name, value in sorted(local_first_counts(commands).items())
    ]


ROUTE_TIMING_FIELDS = (
    "count",
    "p50_ms",
    "p95_ms",
    # The queueing share (heavy-read gate and reader slot) of the same samples (#4623).
    "wait_p50_ms",
    "wait_p95_ms",
    "max_ms",
    "disconnects",
)


def route_timing_lines(report: dict[str, Any]) -> list[tuple[str, str]]:
    """The slowest routes since start by route pattern (no ids or queries):
    counts and milliseconds only (#3017, #3630), with the count per duration
    bucket (#4269)."""
    routes = (report.get("runtime") or {}).get("slowest_routes")
    if not isinstance(routes, list):
        return [("FAIL", "section runtime.slowest_routes missing")]
    lines = []
    for row in routes:
        if not isinstance(row, dict) or not isinstance(row.get("route"), str):
            continue
        values = " ".join(
            f"{name} {json.dumps(row.get(name))}"
            for name in ROUTE_TIMING_FIELDS
            if printable(row.get(name))
        )
        buckets = row.get("buckets_ms")
        if isinstance(buckets, dict):
            values += "".join(
                f" {name} {count}"
                for name, count in buckets.items()
                if re.fullmatch(r"[<>]=?\d+", str(name)) and type(count) is int
            )
        lines.append(("info", f"route_timings.{row['route']} {values}"))
    return lines or [("info", "section route_timings empty")]


SAFE_WORD = re.compile(r"[a-z][a-z0-9_]{0,39}")


def provider_freshness_lines(
    report: dict[str, Any], now: datetime | None = None
) -> list[tuple[str, str]]:
    """One line per provider area: state, error code and the ages in hours of
    its last attempt and success, and the hours until its next retry (#4735).
    Words of the known shape and numbers only."""
    entries = report.get("provider_freshness")
    if not isinstance(entries, list):
        return [("FAIL", "section provider_freshness missing")]
    current = now or datetime.now(UTC)
    lines = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        provider, area = entry.get("provider"), entry.get("area")
        if safe_word(provider) and safe_word(area):
            values = freshness_values(entry, current)
            lines.append(
                ("info", f"provider_freshness.{provider}.{area} {' '.join(values)}")
            )
    return lines or [("info", "section provider_freshness empty")]


def safe_word(value: Any) -> bool:
    return isinstance(value, str) and SAFE_WORD.fullmatch(value) is not None


def freshness_values(entry: dict[str, Any], now: datetime) -> list[str]:
    values = [
        f"{name} {entry[name]}"
        for name in ("state", "error_code")
        if safe_word(entry.get(name))
    ]
    ages = (
        ("last_attempt_hours", entry.get("last_attempt_at"), 1),
        ("last_success_hours", entry.get("last_success_at"), 1),
        # Negative before the retry time: the hours still to wait.
        ("next_retry_in_hours", entry.get("next_retry_at"), -1),
    )
    for name, stamp, sign in ages:
        hours = hours_since(stamp, now)
        if hours is not None:
            values.append(f"{name} {round(sign * hours, 1)}")
    return values


# Sections `--section` derives from the report instead of printing its leaves.
DERIVED_SECTIONS = {
    "coach_local_first": local_first_lines,
    "route_timings": route_timing_lines,
    "provider_freshness": provider_freshness_lines,
}


def named_section_lines(report: dict[str, Any], name: str) -> list[tuple[str, str]]:
    derived = DERIVED_SECTIONS.get(name)
    return derived(report) if derived else section_lines(report, name)


def mark(ok: bool, text: str) -> tuple[str, str]:
    return ("ok" if ok else "FAIL", text)


def expected(name: str, value: Any, wanted: Any) -> tuple[str, str]:
    suffix = "" if wanted is None else f" (expected {wanted})"
    return mark(wanted in (None, value), f"{name} {value}{suffix}")


def push_line(name: str, push: dict[str, Any]) -> tuple[str, str]:
    """A push-only provider (Wahoo, #4940) has no sync to age; its last push
    outcome decides. A failed push fails, a sent one is ok, before the first or
    while the connection is off it is only info."""
    outcome = push.get("last_outcome")
    if outcome in (None, "off"):
        return ("info", f"provider {name} last push {outcome or 'never'}")
    return mark(outcome == "sent", f"provider {name} last push {outcome}")


def freshness_lines(result: dict[str, Any]) -> list[tuple[str, str]]:
    lines = []
    for name, ages in result["providers"].items():
        if name in PUSH_ONLY_PROVIDERS:
            lines.append(push_line(name, result.get("pushes", {}).get(name) or {}))
            continue
        age = ages["last_sync_hours"]
        # An unconfigured provider never syncs.
        if age is None:
            text = "never" if age is None else f"{age:.1f} h ago"
            lines.append(("info", f"provider {name} last sync {text}"))
        else:
            lines.append(
                mark(age <= STALE_HOURS, f"provider {name} last sync {age:.1f} h ago")
            )
    return lines


def steps_line(result: dict[str, Any]) -> tuple[str, str]:
    """A gap of Garmin day steps over one day fails, and so does a failed
    section (#4457); a report without it, or no steps at all, is only info."""
    steps = result.get("garmin_day_steps")
    if not isinstance(steps, dict):
        return ("info", "Garmin day steps: no section")
    if steps.get("unavailable"):
        return mark(False, "Garmin day steps: section unavailable")
    back = steps.get("newest_steps_days_back")
    if back is None:
        return ("info", "Garmin day steps: none in the last week")
    return mark(back <= 1, f"Garmin day steps newest {back} days back")


def daytime_line(result: dict[str, Any]) -> tuple[str, str]:
    """By day with a Personal API key, once the day cadence ran 40 minutes,
    today's Garmin summary read over 30 minutes ago or not at all fails, and so
    do 3 daytime reads in a row that another Garmin read kept from storing,
    or a failed section (#4471). A Garmin refresh active for 60 minutes fails
    at any hour (#4507)."""
    daytime = result.get("garmin_daytime")
    if not isinstance(daytime, dict):
        return ("info", "Garmin daytime reads: no section")
    if daytime.get("unavailable"):
        return mark(False, "Garmin daytime reads: section unavailable")
    if not daytime.get("active"):
        return ("info", "Garmin daytime reads: no Personal API key")
    active = daytime.get("active_refresh_minutes")
    if isinstance(active, int) and active >= DAYTIME_REFRESH_FAIL_MINUTES:
        return mark(False, f"Garmin refresh active for {active} min")
    minutes = daytime.get("today_summary_fetched_minutes")
    text = (
        "Garmin day summary not read today"
        if minutes is None
        else f"Garmin day summary fetched {minutes} min ago"
    )
    running = daytime.get("day_cadence_minutes")
    if not daytime.get("day_cadence") or running is None:
        return ("info", text)
    busy = daytime.get("daytime_busy_streak") or 0
    if busy >= DAYTIME_BUSY_FAIL:
        return mark(False, f"Garmin daytime store busy {busy} reads in a row")
    if running < DAYTIME_GRACE_MINUTES:
        return ("info", text)
    return mark(minutes is not None and minutes <= DAYTIME_STALE_MINUTES, text)


def comparison_lines(
    result: dict[str, Any], previous: dict[str, Any] | None
) -> list[tuple[str, str]]:
    """Record counts must not drop against the previous result.

    Memory and storage (database, WAL, free space, uptime, arena limit,
    recovery copies) are shown with the previous value.

    """
    before = (previous or {}).get("counts") or {}
    lines = []
    for name, count in result["counts"].items():
        old = before.get(name)
        if isinstance(count, int) and isinstance(old, int):
            lines.append(mark(count >= old, f"count {name} {old} -> {count}"))
        else:
            lines.append(("info", f"count {name} {count}"))
    return lines + shown_lines(result, previous)


def shown_lines(
    result: dict[str, Any], previous: dict[str, Any] | None
) -> list[tuple[str, str]]:
    """Memory and storage values, each with the previous release's value."""
    lines = []
    for group in ("memory", "storage"):
        old = (previous or {}).get(group) or {}
        for name, value in (result.get(group) or {}).items():
            was = old.get(name)
            suffix = "" if was is None else f" (was {was})"
            lines.append(("info", f"{group} {name} {value}{suffix}"))
    return lines


def backup_state(section: Any) -> dict[str, Any]:
    """Known, verified, age and size of the newest app backup, and the
    automatic copies' counts and ages (#3760); nothing else."""
    if not isinstance(section, dict):
        return {"known": False}
    state: dict[str, Any] = {"known": section.get("known") is True}
    state["verified"] = section.get("verified") is True
    state |= numbers({key: section.get(key) for key in ("age_hours", "bytes")})
    automatic = section.get("automatic")
    if isinstance(automatic, dict):
        state["automatic"] = {
            "enabled": automatic.get("enabled") is True,
            "premigration_present": automatic.get("premigration_present") is True,
        } | numbers(
            {
                key: automatic.get(key)
                for key in (
                    "nightly_count",
                    "newest_age_hours",
                    "last_failure_age_hours",
                )
            }
        )
    return state


def backup_line(result: dict[str, Any], max_hours: float | None) -> tuple[str, str]:
    """The newest app backup; with ``max_hours`` it must be younger and checked.

    A schema release needs a backup younger than 24 h whose check passed
    (#2996); an unknown backup fails then, so the check never passes blind.
    An automatic copy counts too: only a checked copy is kept (#3760).
    """
    state = result.get("backup") or {"known": False}
    age = state.get("age_hours")
    automatic = state.get("automatic") or {}
    auto_age = automatic.get("newest_age_hours")
    text = (
        f"backup {age} h old, {state.get('bytes')} bytes, verified {state.get('verified') is True}"
        if state.get("known") and age is not None
        else "backup unknown"
    ) + (f", automatic {auto_age} h old" if auto_age is not None else "")
    if max_hours is None:
        return ("info", text)
    # A future record time (a clock that jumped back) never counts as fresh.
    ok = bool(state.get("known") and state.get("verified") is True) and (
        age is not None and 0 <= age < max_hours
    )
    ok = ok or (isinstance(auto_age, (int, float)) and 0 <= auto_age < max_hours)
    return mark(ok, f"{text} (needs under {max_hours:g} h, verified)")


def read_doc(root: Path, name: str) -> str:
    try:
        return (root / name).read_text(encoding="utf-8")
    except OSError:
        return ""


def schema_releases(root: Path, schema: int, version: str) -> tuple[str, str | None]:
    """The first release tag up to `version` whose code wrote `schema`, and the
    tag before it, from the checkout's git tags; `(version, None)` without them."""

    def git(*args: str) -> str:
        done = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        return done.stdout if done.returncode == 0 else ""

    def key(tag: str) -> tuple[int, ...]:
        return tuple(int(part) for part in tag.split("."))

    tags = sorted(
        (t for t in git("tag", "--list").split() if re.fullmatch(RELEASE, t)),
        key=key,
    )
    since, before = version, None
    for tag in reversed([t for t in tags if key(t) <= key(version)]):
        source = git("show", f"{tag}:{SCHEMA_SOURCE}")
        found = re.search(r"^CURRENT_SCHEMA_VERSION = (\d+)", source, re.MULTILINE)
        if not found or int(found[1]) != schema:
            before = tag
            break
        since = tag
    return since, before


def open_history_rows(history: str) -> dict[int, str]:
    """The schema-history rows still open (`| N | since X |`): schema to X."""
    opened = {}
    for text in history.splitlines():
        cells = [cell.strip() for cell in text.strip().strip("|").split("|")]
        if len(cells) == 2 and cells[0].isdigit() and cells[1].startswith("since "):
            opened[int(cells[0])] = cells[1].removeprefix("since ")
    return opened


def docs_lines(root: Path, schema: int, version: str) -> list[tuple[str, str]]:
    """Compare the production schema and version with the docs' production
    line and schema-history row; a stale one names the exact change (#3351)."""
    if type(schema) is not int or not re.fullmatch(RELEASE, str(version)):
        return [mark(False, "docs: production schema or version unknown")]
    opened = open_history_rows(read_doc(root, SCHEMA_HISTORY))
    if list(opened) == [schema]:
        since = opened[schema]
        lines = [mark(True, f"{SCHEMA_HISTORY}: schema {schema} row since {since}")]
    else:
        since, before = schema_releases(root, schema, version)
        last = before or f"the release before {since}"
        closes = "".join(
            f"; set `| {n} | {first if first == last else f'{first} to {last}'} |`"
            for n, first in sorted(opened.items())
            if n != schema
        )
        stale = f"stale; set `| {schema} | since {since} |`{closes}"
        lines = [mark(False, f"{SCHEMA_HISTORY}: schema {schema} row {stale}")]
    want = f"v{schema} since release {since}"
    for name in PRODUCTION_LINE_DOCS:
        found = PRODUCTION_LINE.search(read_doc(root, name))
        have = f"v{found[1]} since release {found[2]}" if found else "missing"
        change = "" if have == want else f"; change it to `Production runs {want}`"
        lines.append(mark(have == want, f"{name}: production runs {have}{change}"))
    return lines


def checks(
    result: dict[str, Any],
    previous: dict[str, Any] | None,
    expect_version: str | None,
    expect_schema: int | None,
    expect_backup_hours: float | None = None,
    check_docs: bool = False,
) -> list[tuple[str, str]]:
    # A post-release run (with an expected schema) always checks the docs (#3454).
    docs_asked = check_docs or expect_schema is not None
    docs = docs_lines(ROOT, result["schema"], result["version"]) if docs_asked else []
    return [
        expected("version", result["version"], expect_version),
        expected("schema", result["schema"], expect_schema),
        backup_line(result, expect_backup_hours),
        mark(
            not result["sync_error_set"],
            f"sync last_error set: {result['sync_error_set']}",
        ),
        *freshness_lines(result),
        steps_line(result),
        daytime_line(result),
        *comparison_lines(result, previous),
        *docs,
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    target = parser.add_mutually_exclusive_group(required=True)
    target.add_argument("--url")
    target.add_argument("--url-file")
    parser.add_argument("--password-file", required=True)
    parser.add_argument("--expect-version")
    parser.add_argument("--expect-schema", type=int)
    parser.add_argument("--expect-backup-hours", type=float)
    parser.add_argument("--out")
    parser.add_argument("--compare")
    parser.add_argument("--ca-file")
    parser.add_argument("--check-docs", action="store_true")
    parser.add_argument(
        "--section",
        action="append",
        choices=sorted({*SECTION_FIELDS, *DERIVED_SECTIONS}),
    )
    parser.add_argument("--require-current", action="store_true")
    args = parser.parse_args(argv)
    if not checkout_current(args.require_current):
        return 2
    checks_asked = (
        args.out,
        args.compare,
        args.expect_version,
        args.expect_schema,
        args.expect_backup_hours,
        args.check_docs or None,
    )
    if args.section and any(value is not None for value in checks_asked):
        parser.error("--section prints sections; it runs no checks or results")
    try:
        previous = read_result(args.compare)
        session = Session(app_url(args.url, args.url_file), args.ca_file)
        health = session.get_json("/api/health")
        healthy = isinstance(health, dict) and health.get("status") == "ok"
        print(f"{'ok' if healthy else 'FAIL'} health")
        session.login(args.password_file)
        try:
            report = session.get_json(DIAGNOSTICS)
        finally:
            logout = session.logout()
            print(f"{'ok' if logout == 200 else 'FAIL'} logout {logout}")
        if not args.section:
            result = extract(report, datetime.now(UTC))
            write_result(args.out, result)
    except ProdError as exc:
        print(f"FAIL {exc}")
        return 2
    lines = (
        [line for name in args.section for line in named_section_lines(report, name)]
        if args.section
        else checks(
            result,
            previous,
            args.expect_version,
            args.expect_schema,
            args.expect_backup_hours,
            args.check_docs,
        )
    )
    for state, text in lines:
        print(f"{state} {text}")
    failed = not healthy or logout != 200 or any(s == "FAIL" for s, _ in lines)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
