"""Merge of identified provider rows."""

from __future__ import annotations

from typing import Any

__all__ = ["deduplicate_api_records"]
_IDENTITY_KEYS = ("id", "activityId", "external_id")


def _identifier(record: dict[str, Any]) -> Any:
    return next(
        (record[key] for key in _IDENTITY_KEYS if record.get(key) not in (None, "")),
        None,
    )


def deduplicate_api_records(records: list[Any]) -> list[Any]:
    """Merge date-window responses without duplicating identified rows."""
    result: list[Any] = []
    seen: set[str] = set()
    for record in records:
        if not isinstance(record, dict):
            result.append(record)
            continue
        identifier = _identifier(record)
        if identifier in (None, ""):
            result.append(record)
            continue
        key = str(identifier)
        if key in seen:
            continue
        seen.add(key)
        result.append(record)
    return result
