"""One-tap relog of frequent meals (#4915).

The ranking reads the diary only: the entries of one meal type in the last
``WINDOW_DAYS`` days, grouped by their description and values, most often
first, then newest. A relog copies stored entries, with their nutrient basis
and estimate flag, onto a day as new entries; no value is recalculated.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime, timedelta
from typing import Any

from backend import change_history
from backend.db.manager import DatabaseManager
from backend.db.repositories import NutritionRepository
from backend.errors import AppError
from backend.nutrition.diary import check_draft_day
from backend.nutrition.models import normalize_nutrition_entry, validate_iso_date

ENTITY_TYPE = "nutrition_entry"
MEAL_TYPES = ("breakfast", "lunch", "dinner", "snack")
WINDOW_DAYS = 60
LIMIT = 3
# The most one "copy the day's meal" takes over.
MAX_COPY = 20
# The most chosen meals one copy as drafts takes (#5004).
MAX_COPY_DRAFTS = 30
UNKNOWN_MEAL = "Mahlzeit nicht gefunden."
NOTHING_TO_COPY = "An diesem Tag gibt es keine Mahlzeit dieser Art."
ONLY_EATEN = "Nur erfasste Mahlzeiten lassen sich als Entwurf kopieren."


def meal_snapshot(entry: Mapping[str, Any]) -> dict[str, Any]:
    """What a copy keeps of a stored meal: its values, basis, type and, when
    known, its clock time (``HH:MM``); never its day or a session link."""
    return {
        "description": entry["description"],
        "meal_type": entry["meal_type"],
        "time": entry["logged_at"][11:16] if entry["logged_time_known"] else None,
        "kcal": entry["kcal"],
        "carbs_g": entry["carbs_g"],
        "protein_g": entry["protein_g"],
        "fat_g": entry["fat_g"],
        "source": entry["source"],
        "nutrition_basis": entry["nutrition_basis"],
        "estimate_uncertain": entry["estimate_uncertain"],
        **({"volume_ml": entry["volume_ml"]} if entry.get("volume_ml") else {}),
        # A pot's portion stays one of that pot (#5000).
        **({"template_id": entry["template_id"]} if entry.get("template_id") else {}),
    }


def _meal_type(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text not in MEAL_TYPES:
        raise AppError(
            400, f"Ungültiger Mahlzeittyp. Erlaubt sind: {', '.join(MEAL_TYPES)}."
        )
    return text


class FrequentMealsService:
    """Rank the meals the athlete logs again and again, and log a stored one again."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        nutrition_repository: NutritionRepository,
        local_now: Callable[[], datetime],
        on_change: Callable[[Any, Iterable[str]], str | None] | None = None,
        on_draft: Callable[[Any, Mapping[str, Any]], None] | None = None,
    ) -> None:
        # Told each draft made inside its transaction, as the diary does (#4994, #5004).
        self._on_draft = on_draft
        self._database_manager = database_manager
        self._nutrition_repository = nutrition_repository
        self._local_now = local_now
        # Told the changed day inside the transaction: the Intervals.icu totals (#4867).
        self._on_change = on_change

    def read(self, meal_type: Any, day: Any = None) -> dict[str, Any]:
        """The most frequent meals of ``meal_type`` and what ``day`` minus one holds of it.

        Frequent first by how often the same meal was logged, then by how recently;
        ``previous`` names the day before ``day`` (default today) and how many meals
        of this type it has, for "copy yesterday's".
        """
        kind = _meal_type(meal_type)
        today = self._local_now().date()
        shown = (
            today if day in (None, "") else date.fromisoformat(validate_iso_date(day))
        )
        previous = (shown - timedelta(days=1)).isoformat()
        with self._database_manager.reader() as db:
            rows = db.execute(
                "SELECT id, description, kcal, carbs_g, protein_g, fat_g FROM nutrition_logs "
                "WHERE meal_type = ? AND meal_date >= ? AND meal_date <= ? "
                "AND planned = 0 "
                "ORDER BY meal_date DESC, logged_at DESC, id",
                (
                    kind,
                    (today - timedelta(days=WINDOW_DAYS)).isoformat(),
                    today.isoformat(),
                ),
            ).fetchall()
            copied = db.execute(
                "SELECT COUNT(*) AS n FROM nutrition_logs WHERE meal_type = ? AND meal_date = ? AND planned = 0",
                (kind, previous),
            ).fetchone()["n"]
        groups: dict[tuple[Any, ...], dict[str, Any]] = {}
        for row in rows:
            key = (
                str(row["description"]).strip().casefold(),
                row["kcal"],
                row["carbs_g"],
                row["protein_g"],
                row["fat_g"],
            )
            # Newest first: the first row of a group is its latest entry.
            group = groups.setdefault(
                key,
                {
                    "id": row["id"],
                    "description": row["description"],
                    "kcal": row["kcal"],
                    "count": 0,
                },
            )
            group["count"] += 1
        # The sort is stable, so equal counts keep the newest first.
        frequent = sorted(groups.values(), key=lambda item: -item["count"])[:LIMIT]
        return {
            "meal_type": kind,
            "frequent": frequent,
            "previous": {"date": previous, "count": min(copied, MAX_COPY)},
        }

    def relog(self, payload: Any, limit: int | None = None) -> dict[str, Any]:
        """Copy one stored entry (``id``) or the meals of one day and type (``from_date``
        with ``meal_type``) onto ``meal_date`` (default today) as new entries.

        A ``meal_type`` with an ``id`` puts the copy in that meal. Chosen eaten
        entries (``ids`` with ``planned`` true) become drafts of ``meal_date`` at
        their time and type, at most ``limit`` of them (MCP, #5004; the app
        copies a day uncapped)."""
        if not isinstance(payload, dict):
            raise AppError(400, "Ernährungseintrag muss ein Objekt sein.")
        today = self._local_now().date().isoformat()
        target_day = validate_iso_date(payload.get("meal_date") or today)
        if "ids" in payload:
            return self._copy_as_drafts(payload, target_day, limit)
        target_type = (
            _meal_type(payload["meal_type"]) if payload.get("meal_type") else None
        )
        with self._database_manager.unit_of_work() as db:
            sources = self._sources(db, payload)
            created = [
                self._copy(db, source, target_day, target_type or source["meal_type"])
                for source in sources
            ]
            remote = self._on_change(db, [target_day]) if self._on_change else None
        return {"entries": created, "remote": remote}

    def _sources(self, db: Any, payload: dict[str, Any]) -> list[dict[str, Any]]:
        if payload.get("id"):
            entry = self._nutrition_repository.get(db, str(payload["id"]).strip())
            if entry is None:
                raise AppError(404, UNKNOWN_MEAL)
            return [entry]
        # The meals of one day keep their type unless another is named: both need it here.
        rows = db.execute(
            "SELECT id FROM nutrition_logs WHERE meal_type = ? AND meal_date = ? "
            "AND planned = 0 ORDER BY logged_at, id LIMIT ?",
            (
                _meal_type(payload.get("meal_type")),
                validate_iso_date(payload.get("from_date")),
                MAX_COPY,
            ),
        ).fetchall()
        entries = [self._nutrition_repository.get(db, row["id"]) for row in rows]
        if not entries:
            raise AppError(404, NOTHING_TO_COPY)
        return [entry for entry in entries if entry]

    def _copy(
        self, db: Any, source: dict[str, Any], day: str, meal_type: str
    ) -> dict[str, Any]:
        raw = {
            "meal_date": day,
            "meal_type": meal_type,
            "description": source["description"],
            "kcal": source["kcal"],
            "carbs_g": source["carbs_g"],
            "protein_g": source["protein_g"],
            "fat_g": source["fat_g"],
            "source": source["source"],
            "nutrition_basis": source["nutrition_basis"],
            "estimate_uncertain": source["estimate_uncertain"],
        }
        return self._store(
            db,
            normalize_nutrition_entry(raw, local_now_factory=self._local_now),
            source.get("template_id"),
        )

    def _store(
        self, db: Any, entry: dict[str, Any], template_id: str | None
    ) -> dict[str, Any]:
        entry["id"] = uuid.uuid4().hex
        # A copy of a pot's portion stays one of that pot (#5000).
        entry["template_id"] = template_id
        created = self._nutrition_repository.create(db, entry)
        change_history.record_change(
            db, ENTITY_TYPE, str(created["id"]), "create", None, created
        )
        if created["planned"] and self._on_draft is not None:
            # The day's target the draft was planned against is kept with it (#4994).
            self._on_draft(db, created)
        return created

    def plan_snapshot(
        self, db: Any, snapshot: Mapping[str, Any], day: str
    ) -> dict[str, Any]:
        """Create a stored meal's snapshot (``meal_snapshot``) as a draft on
        ``day`` at the same clock time; the draft rules of the diary apply."""
        check_draft_day(day, self._local_now().date())
        time = snapshot.get("time")
        raw = {k: v for k, v in snapshot.items() if k not in ("time", "template_id")}
        raw.update(meal_date=day, logged_time_known=bool(time))
        if time:
            raw["logged_at"] = f"{day}T{time}"
        entry = normalize_nutrition_entry(raw, local_now_factory=self._local_now)
        return self._store(db, {**entry, "planned": True}, snapshot.get("template_id"))

    def _copy_as_drafts(
        self, payload: dict[str, Any], day: str, limit: int | None
    ) -> dict[str, Any]:
        ids = payload["ids"]
        if payload.get("planned") is not True or not isinstance(ids, list) or not ids:
            raise AppError(400, "ids (eine Liste) und planned true sind erforderlich.")
        if limit is not None and len(ids) > limit:
            raise AppError(
                400,
                f"Höchstens {limit} Mahlzeiten lassen sich auf einmal kopieren.",
                reason="too_many_meals",
            )
        with self._database_manager.unit_of_work() as db:
            sources = [
                self._nutrition_repository.get(db, entry_id)
                for entry_id in dict.fromkeys(str(item).strip() for item in ids)
            ]
            if not all(sources):
                raise AppError(404, UNKNOWN_MEAL)
            if any(source["planned"] for source in sources if source):
                raise AppError(400, ONLY_EATEN)
            # A draft changes no total, so nothing goes to Intervals.icu (#4932).
            created = [
                self.plan_snapshot(db, meal_snapshot(source), day)
                for source in sources
                if source
            ]
        return {"entries": created, "remote": None}
