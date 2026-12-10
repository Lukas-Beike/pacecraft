"""Which key names Garmin's stored daily summaries carry (#4798).

Observation only: the key tree of the newest stored daily summary with the type
of each value (``number``, ``string``, ``bool``, ``null``, ``object``, ``list``),
never a value. A path is the keys from the record down, each key a letter followed
by letters, digits or underscores (so no id, date or text can pass as a key), at
most 4 levels and 120 characters, and the tree holds at most 200 paths. A list of
objects contributes the keys of its first item under ``_item``. Counts say
how many of the summaries stored in the last 90 days carried each path and each
mapped block, and how many observations each new kind has. No Garmin call is made.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from datetime import date, timedelta
from typing import Any, Final

from backend.canonical.vocabulary import GARMIN_ID, MetricKind
from backend.db import canonical_store, garmin_store
from backend.providers.canonical_plans import current_observation_mapper_versions

MAX_DEPTH: Final = 4
MAX_PATHS: Final = 200
MAX_PATH_LENGTH: Final = 120
STORED_DAYS: Final = 90
# The day summary's blocks #4798 maps; ``jetLag`` is only observed.
BLOCKS: Final = ("hydration", "intensityMinutes", "pulseOx", "jetLag")
KINDS: Final = (
    MetricKind.HYDRATION_INTAKE,
    MetricKind.HYDRATION_GOAL,
    MetricKind.SWEAT_LOSS,
    MetricKind.HYDRATION_ACTIVITY_INTAKE,
    MetricKind.INTENSITY_MINUTES_MODERATE,
    MetricKind.INTENSITY_MINUTES_VIGOROUS,
    MetricKind.INTENSITY_MINUTES_GOAL,
    MetricKind.DAYTIME_SPO2,
    MetricKind.DAYTIME_SPO2_LOWEST,
)
_KEY: Final = re.compile(r"[A-Za-z]\w{0,59}", re.ASCII)
_SAFE_PATH: Final = re.compile(f"[A-Za-z0-9_.]{{1,{MAX_PATH_LENGTH}}}")


def _type_name(value: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int | float):
        return "number"
    if isinstance(value, str):
        return "string"
    return "object" if isinstance(value, Mapping) else "list"


def key_tree(record: Mapping[str, Any]) -> dict[str, str]:
    """The safe key paths of ``record`` with their value types, at most 200."""
    tree: dict[str, str] = {}

    def walk(node: Mapping[str, Any], prefix: tuple[str, ...]) -> None:
        for key in sorted(node, key=str):
            path = (*prefix, str(key))
            text = ".".join(path)
            if (
                len(tree) >= MAX_PATHS
                or _KEY.fullmatch(str(key)) is None
                or _SAFE_PATH.fullmatch(text) is None
            ):
                continue
            value = node[key]
            tree[text] = _type_name(value)
            if len(path) >= MAX_DEPTH:
                continue
            if isinstance(value, Mapping):
                walk(value, path)
            elif value and isinstance(value, list) and isinstance(value[0], Mapping):
                # A list of objects shows the keys of its first item as ``_item``.
                walk(value[0], (*path, "_item"))

    walk(record, ())
    return tree


def _records(db: Any, today: date) -> list[Mapping[str, Any]]:
    start = (today - timedelta(days=STORED_DAYS)).isoformat()
    rows = garmin_store.read_sections(db, ["daily_stats"], start=start).get(
        "daily_stats"
    )
    items = rows if isinstance(rows, list) else [rows]
    return [row for row in items if isinstance(row, Mapping)]


def _observation_counts(db: Any) -> dict[str, int]:
    found = {
        row["metric"]: int(row["observations"])
        for row in canonical_store.observation_metric_windows(
            db, current_observation_mapper_versions()
        )
        if row["provider"] == GARMIN_ID
    }
    return {kind.value: found.get(kind.value, 0) for kind in KINDS}


def _keys_by_type(records: list[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """The newest record's key paths by value type, each with the records carrying it."""
    carried: dict[str, int] = {}
    for record in records:
        for path in key_tree(record):
            carried[path] = carried.get(path, 0) + 1
    keys: dict[str, dict[str, int]] = {}
    for path, kind in (key_tree(records[-1]) if records else {}).items():
        keys.setdefault(kind, {})[path] = carried.get(path, 0)
    return keys


def summarize_summary_keys(db: Any, today: date) -> dict[str, Any]:
    """Key paths of the newest stored daily summary, never a value (#4798).

    ``keys`` groups the newest record's paths by value type, each with the number
    of stored summaries of the last 90 days that carried it. ``blocks`` counts the
    summaries carrying each mapped block and ``observations`` the stored
    observations of each new kind. Raw hydration rows are not stored: only the
    day summary's own ``hydration`` block is.
    """
    records = _records(db, today)
    return {
        "window_days": STORED_DAYS,
        "records": len(records),
        "blocks": {
            block: sum(
                record.get(block) not in (None, "", {}, []) for record in records
            )
            for block in BLOCKS
        },
        "keys": _keys_by_type(records),
        "hydration_row_stored": False,
        "observations": _observation_counts(db),
    }
