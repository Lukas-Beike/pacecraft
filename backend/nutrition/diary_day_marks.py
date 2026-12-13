"""The athlete's own mark of a diary day for the energy model (#4922).

``complete`` makes a day with at least one entry count whatever its entries or
intake, ``exclude`` keeps it out of every figure built on complete days (its
weigh-in stays); no mark leaves the day to the completeness rule of
``energy_balance.day_reason``. The app and an MCP client write it through
``DiaryDayMarkService``; today and past days only, and ``complete`` needs an
entry (athlete decision, #4922).
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any, Final

from backend import change_history
from backend.db import diary_day_mark_store
from backend.db.manager import DatabaseManager
from backend.errors import AppError

ENTITY_TYPE: Final = "diary_day_mark"
MARKS: Final = ("complete", "exclude")


def _refuse(detail: str) -> AppError:
    return AppError(400, f"Ungültige Tageswertung. {detail}", reason="invalid_day_mark")


def _view(day: str, mark: str | None) -> dict[str, str] | None:
    """The mark as the change history keeps it, with the day naming its line."""
    return None if mark is None else {"date": day, "mark": mark}


class DiaryDayMarkService:
    """Store a day's mark with its change history; undo restores it."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        utc_now: Callable[[], str],
        today: Callable[[], date],
        entries_on: Callable[[Any, str], int],
    ) -> None:
        self._database_manager = database_manager
        self._utc_now = utc_now
        self._today = today
        self._entries_on = entries_on

    def save(self, payload: Any) -> dict[str, Any]:
        """Set the mark of a day, or clear it with ``mark`` None; the day, its
        mark afterwards and whether this call changed it (``changed``)."""
        if not isinstance(payload, dict) or set(payload) != {"date", "mark"}:
            raise _refuse("Erwartet werden genau date und mark.")
        mark = payload.get("mark")
        if mark is not None and mark not in MARKS:
            raise _refuse(f"mark ist {' oder '.join(MARKS)} oder null.")
        try:
            day = date.fromisoformat(str(payload.get("date"))).isoformat()
        except ValueError:
            raise _refuse("date muss JJJJ-MM-TT sein.") from None
        if date.fromisoformat(day) > self._today():
            raise _refuse("Ein künftiger Tag kann nicht markiert werden.")
        with self._database_manager.unit_of_work() as db:
            before = diary_day_mark_store.get(db, day)
            if before == mark:
                return {"date": day, "mark": mark, "changed": False}
            if mark == "complete" and not self._entries_on(db, day):
                raise AppError(
                    400,
                    "Ein Tag ohne Einträge kann nicht als vollständig markiert werden.",
                    reason="day_mark_without_entries",
                )
            if mark is None:
                diary_day_mark_store.delete(db, day)
            else:
                diary_day_mark_store.put(db, day, mark, self._utc_now())
            action = "update" if before else "create"
            change_history.record_change(
                db,
                ENTITY_TYPE,
                day,
                "delete" if mark is None else action,
                _view(day, before),
                _view(day, mark),
            )
        return {"date": day, "mark": mark, "changed": True}

    def current(
        self, db: Any, entity_id: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        value = _view(entity_id, diary_day_mark_store.get(db, entity_id))
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        entity_id: str,
        _current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Put the mark back as recorded: an undone creation removes it."""
        if target is None:
            diary_day_mark_store.delete(db, entity_id)
            return None
        # Only the mark ever changes, so every update and delete records it.
        diary_day_mark_store.put(db, entity_id, target["mark"], self._utc_now())
        return _view(entity_id, target["mark"])
