"""Every Coach-use-case SQL statement on ``coach_commands`` (#2119).

``StateVersionRepository`` (``repositories.py``) and the retention purge
(``bootstrap.py``) keep theirs. Functions take the caller's
connection; transactions stay with the use case. Receipt and intent arguments
are dictionaries stored as JSON; rows come back unparsed.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

ACTIVE = ("queued", "running")
OPEN_TURN_ENDED = "Der Coach in der App ist entfernt; dieser offene Zug wurde beendet."
# Statuses and column lists are written into the statement text; only these
# values and plain column names pass.
_STATUSES = frozenset({"queued", "running", "completed"})
_COLUMNS = re.compile(r"(\*|1|\w+(, \w+)*)")


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _columns(columns: str) -> str:
    if not _COLUMNS.fullmatch(columns):
        raise ValueError("invalid column list")
    return columns


def _status(statuses: Sequence[str]) -> str:
    if not statuses or not set(statuses) <= _STATUSES:
        raise ValueError("unknown Coach command status")
    if len(statuses) == 1:
        return f"status='{statuses[0]}'"
    return f"status IN ({', '.join(f"'{status}'" for status in statuses)})"


# Coach commands: reads.


def command_row(db: Any, client_turn_id: str, columns: str = "receipt") -> Any:
    return db.execute(
        f"SELECT {_columns(columns)} FROM coach_commands WHERE client_turn_id=?",
        (client_turn_id,),
    ).fetchone()


def turns_with_prefix(db: Any, prefix: str, limit: int) -> list[Any]:
    """The newest commands whose client turn id starts with ``prefix`` (MCP turns)."""
    return db.execute(
        "SELECT client_turn_id, receipt, created_at, updated_at FROM coach_commands "
        "WHERE substr(client_turn_id, 1, ?) = ? ORDER BY created_at DESC LIMIT ?",
        (len(prefix), prefix, int(limit)),
    ).fetchall()


_KEPT_UNDOABLE = (
    "FROM coach_commands c JOIN kv ON kv.key = ? || c.client_turn_id "
    "WHERE json_valid(c.receipt) "
    "AND json_extract(c.receipt, '$.change_summary.undoable') = 1 "
    "AND json_extract(c.receipt, '$.change_summary.undone_at') IS NULL"
)


def kept_undoable_turns(db: Any, key_prefix: str, limit: int) -> tuple[list[Any], int]:
    """The newest ``limit`` undoable turns whose undo snapshot is still kept
    under ``key_prefix`` plus the turn id, and how many there are (#4432)."""
    rows = db.execute(
        "SELECT c.client_turn_id, c.receipt, c.created_at, c.updated_at "
        f"{_KEPT_UNDOABLE} ORDER BY c.created_at DESC LIMIT ?",
        (key_prefix, int(limit)),
    ).fetchall()
    total = db.execute(
        f"SELECT COUNT(*) AS count {_KEPT_UNDOABLE}", (key_prefix,)
    ).fetchone()["count"]
    return rows, int(total)


def command_history_rows(db: Any) -> list[Any]:
    return db.execute(
        "SELECT client_turn_id, receipt, created_at, updated_at FROM coach_commands "
        "ORDER BY created_at DESC, client_turn_id DESC LIMIT 20"
    ).fetchall()


def command_export_rows(db: Any) -> Iterable[Any]:
    return db.execute(
        "SELECT id, client_turn_id, conversation_id, intent, target_system, artifact_id, status, receipt, error_class, created_at, updated_at "
        "FROM coach_commands ORDER BY created_at"
    )


# Coach commands: writes.


def insert_command(
    db: Any,
    command_id: str,
    client_turn_id: str,
    conversation_id: str | None,
    intent: Mapping[str, Any],
    *,
    target_system: str,
    status: str,
    receipt: Mapping[str, Any],
    created_at: str,
    updated_at: str,
) -> None:
    db.execute(
        "INSERT INTO coach_commands(id, client_turn_id, conversation_id, intent, "
        "target_system, status, receipt, created_at, updated_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            command_id,
            client_turn_id,
            conversation_id,
            _json(intent),
            target_system,
            status,
            _json(receipt),
            created_at,
            updated_at,
        ),
    )


def end_open_turns(db: Any, now: str) -> int:
    """Complete every queued or running in-app turn with a failed receipt (#4404).

    No worker runs them any more, and a turn resumed later would act on stale
    context. Each keeps its receipt, tracked changes included. MCP turns
    (``mcp:`` ids) are stored completed and never match.
    """
    return db.execute(
        "UPDATE coach_commands SET status='completed', receipt=json_remove("
        "json_set(CASE WHEN json_valid(receipt) AND json_type(receipt)='object' "
        "THEN receipt ELSE '{}' END, '$.status', 'failed', '$.error', ?, "
        "'$.awaiting_clarification', json('false')), "
        "'$.pending_tool_calls', '$.openai_reached'), updated_at=? "
        f"WHERE {_status(ACTIVE)} AND client_turn_id NOT LIKE 'mcp:%'",
        (OPEN_TURN_ENDED, now),
    ).rowcount


def merge_command_receipt(
    db: Any,
    client_turn_id: str,
    updates: Mapping[str, Any],
    now: str,
    *,
    only: Sequence[str] = ACTIVE,
    repair: bool = True,
) -> None:
    """Write only the given top-level receipt keys while the status is in ``only``
    (any status when empty).

    ``json_set`` stores each key in place, so a progress step does not decode
    and re-encode the receipt's other, possibly large, values. ``repair`` starts
    a malformed receipt from ``{}``; without it SQLite refuses malformed JSON.
    """
    if not updates:
        return
    values: list[str] = []
    for key, value in updates.items():
        values += ["$." + json.dumps(str(key)), _json(value)]
    base = (
        "CASE WHEN json_valid(receipt) AND json_type(receipt)='object' "
        "THEN receipt ELSE '{}' END"
        if repair
        else "receipt"
    )
    db.execute(
        f"UPDATE coach_commands SET receipt=json_set({base}, "
        f"{', '.join('?, json(?)' for _ in updates)}), updated_at=? "
        "WHERE client_turn_id=?" + (f" AND {_status(only)}" if only else ""),
        (*values, now, client_turn_id),
    )
