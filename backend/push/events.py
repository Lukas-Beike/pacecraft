"""The notification types derived from durable state (#3914).

Every function maps state an owner already keeps to at most one lock-screen safe
``Notification``: a fixed German title and body without names, values, places,
provider error text or Coach content, an in-app route and a once-only key. Where
several items of one kind are new at once, one notification stands for all of
them (the first key, the others as ``covers``). The functions read only; the
checks decide when to run them and ``PushService`` sends each key once.
Pacecraft keeps the server and MCP notifications (#4866); the provider problems
live in the checks.
"""

from __future__ import annotations

from collections.abc import Iterable
from datetime import date
from typing import Any, Final

from backend.push.service import Notification, mcp_action, removed_label

# The nightly copy is missed once the newest is older than a day and a half: a
# day alone would fire every night in the minutes before the copy is written.
BACKUP_STALE_HOURS: Final = 36.0
# Free space in the data directory below which the server needs attention.
LOW_DISK_BYTES: Final = 1 << 30


def _one(
    kind: str, keys: Iterable[str], title: str, body: str, url: str
) -> Notification | None:
    """One notification for every new key, None without one."""
    ordered = sorted(keys)
    if not ordered:
        return None
    first, *rest = ordered
    return Notification(kind, first, title, body, url, covers=tuple(rest))


MCP_DIGEST_HOUR: Final = 20
MCP_STATE_KEY: Final = "mcp_write_state"


def mcp_digest_event(state: Any, today: date) -> Notification | None:
    """An evening push on a day a full MCP credential removed records: the
    counts per kind of the turns not undone, linking to the MCP card with its
    revoke (#4432). Keyed on the counts, so removals later in the evening are
    told again with the day's new total."""
    removed = state.get("removed") if isinstance(state, dict) else None
    if not isinstance(removed, dict) or removed.get("day") != today.isoformat():
        return None
    turns = removed.get("turns")
    counts: dict[str, int] = {}
    for turn in turns.values() if isinstance(turns, dict) else ():
        for kind, count in turn.items() if isinstance(turn, dict) else ():
            if isinstance(count, int):
                counts[kind] = counts.get(kind, 0) + count
    label = removed_label(counts)
    if not label:
        return None
    told = ",".join(f"{kind}:{counts[kind]}" for kind in sorted(counts))
    return mcp_action(
        f"digest:{today.isoformat()}:{told}",
        f"Über MCP heute: {label}. Prüfen oder den Zugang widerrufen.",
    )


def server_event(state: Any, today: date) -> Notification | None:
    """A failed or stale automatic backup or little free disk space; per problem and day."""
    state = state if isinstance(state, dict) else {}
    automatic = state.get("automatic")
    automatic = automatic if isinstance(automatic, dict) else {}
    newest = automatic.get("newest_age_hours")
    failed = automatic.get("last_failure_age_hours")
    free = state.get("free_bytes")
    problems = []
    if automatic.get("enabled"):
        # A failure counts until a copy newer than it exists.
        if failed is not None and (newest is None or failed < newest):
            problems.append("backup_failed")
        if newest is not None and newest > BACKUP_STALE_HOURS:
            problems.append("backup_stale")
    if isinstance(free, (int, float)) and free < LOW_DISK_BYTES:
        problems.append("disk_low")
    return _one(
        "server_backup",
        (f"server:{problem}:{today.isoformat()}" for problem in problems),
        "Server",
        "Backup oder Speicher braucht Aufmerksamkeit.",
        "#more/operations",
    )
