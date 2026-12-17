"""Week templates (#5004): the last 7 eaten days kept as a skeleton per week type.

One template per type (build, recovery, taper), in key/value state. It stores,
per day of the week (0 is the oldest of the 7 days), the eaten meals as
snapshots to copy (``frequent_meals.meal_snapshot``): never a draft, never a
link to the diary. Saving over a template needs ``replace``. Applying one plans
the meals of each day as drafts from a start day on: only days inside the draft
window, and only days that hold no draft yet, so nothing the athlete planned is
touched.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from datetime import date, datetime, timedelta
from typing import Any, Final

from backend.db.manager import DatabaseManager
from backend.db.repositories import NutritionRepository
from backend.errors import AppError
from backend.nutrition.diary import check_draft_day, in_draft_window
from backend.nutrition.frequent_meals import FrequentMealsService, meal_snapshot
from backend.nutrition.models import validate_iso_date

KV_KEY: Final = "week_templates"
KINDS: Final = {"build": "Aufbau", "recovery": "Erholung", "taper": "Tapering"}
DAYS: Final = 7


def _kind(value: Any) -> str:
    if not isinstance(value, str) or value not in KINDS:
        raise AppError(
            400,
            f"Ungültige Wochenvorlage. Erlaubt sind: {', '.join(KINDS)}.",
            reason="invalid_week_template",
        )
    return str(value)


def _week_days(value: Any) -> frozenset[int]:
    """The template days (1 to 7, day 1 on the start day) an apply plans;
    without ``days`` all of them."""
    if value is None:
        return frozenset(range(1, DAYS + 1))
    if (
        not isinstance(value, list)
        or not value
        or not all(type(day) is int and 1 <= day <= DAYS for day in value)
    ):
        raise AppError(
            400,
            f"days ist eine Liste von Tagen der Vorlage, 1 bis {DAYS}.",
            reason="invalid_days",
        )
    return frozenset(value)


def _plural(count: int, one: str, many: str) -> str:
    return f"{count} {one if count == 1 else many}"


class WeekTemplateService:
    """Save the last 7 eaten days as a week template and plan one as drafts."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        nutrition_repository: NutritionRepository,
        meals: FrequentMealsService,
        local_now: Callable[[], datetime],
        read_state: Callable[[], str | None],
        write_state: Callable[[str], None],
    ) -> None:
        self._database_manager = database_manager
        self._nutrition_repository = nutrition_repository
        self._meals = meals
        self._local_now = local_now
        self._read_state = read_state
        self._write_state = write_state

    def _stored(self) -> dict[str, dict[str, Any]]:
        try:
            stored = json.loads(self._read_state() or "{}")
        except ValueError:
            return {}
        return (
            {k: v for k, v in stored.items() if k in KINDS and isinstance(v, dict)}
            if isinstance(stored, dict)
            else {}
        )

    @staticmethod
    def _summary(kind: str, template: dict[str, Any]) -> dict[str, Any]:
        days = template["days"]
        kcal = [sum(meal["kcal"] for meal in day) for day in days if day]
        return {
            "kind": kind,
            "name": KINDS[kind],
            "days": DAYS,
            "meals": sum(len(day) for day in days),
            "avg_kcal": round(sum(kcal) / len(kcal)) if kcal else None,
            "saved_at": template.get("saved_at"),
        }

    def read(self) -> dict[str, Any]:
        """The saved templates and the three week types."""
        stored = self._stored()
        return {
            "kinds": [{"kind": kind, "name": name} for kind, name in KINDS.items()],
            "templates": [
                self._summary(kind, stored[kind]) for kind in KINDS if kind in stored
            ],
        }

    def pack(self) -> list[dict[str, Any]]:
        """The saved templates for the plan pack: kind, label, meals and the
        average kcal of a day with meals; never the meals themselves."""
        return [
            {
                "kind": item["kind"],
                "label": item["name"],
                "meals": item["meals"],
                "avg_kcal": item["avg_kcal"],
            }
            for item in self.read()["templates"]
        ]

    def save(self, payload: Any) -> dict[str, Any]:
        """Keep the eaten meals of yesterday and the 6 days before as the
        template of ``kind``; a template of that type is replaced only with
        ``replace`` true (else 409)."""
        if not isinstance(payload, dict):
            raise AppError(400, "Wochenvorlage muss ein Objekt sein.")
        kind = _kind(payload.get("kind"))
        today = self._local_now().date()
        with self._database_manager.unit_of_work() as db:
            stored = self._stored()
            existed = kind in stored
            if existed and payload.get("replace") is not True:
                raise AppError(
                    409,
                    f"Die Vorlage „{KINDS[kind]}“ gibt es schon; Ersetzen braucht die Bestätigung.",
                    reason="week_template_exists",
                )
            first = today - timedelta(days=DAYS)
            eaten = self._nutrition_repository.list_by_range(
                db, first.isoformat(), (today - timedelta(days=1)).isoformat()
            )
            days: list[list[dict[str, Any]]] = [[] for _ in range(DAYS)]
            for entry in eaten:
                offset = (date.fromisoformat(entry["meal_date"]) - first).days
                days[offset].append(meal_snapshot(entry))
            if not eaten:
                raise AppError(
                    400,
                    "In den letzten 7 Tagen sind keine Mahlzeiten erfasst.",
                    reason="week_template_empty",
                )
            stored[kind] = {"saved_at": self._local_now().isoformat(), "days": days}
            self._write_state(json.dumps(stored, ensure_ascii=False, sort_keys=True))
        return {
            "template": self._summary(kind, stored[kind]),
            "replaced": existed,
        }

    def apply(self, payload: Any, limit: int | None = None) -> dict[str, Any]:
        """Plan the template of ``kind`` as drafts from ``start_date`` (default
        today): day 1 of the template on that day, day 2 on the next, and so on;
        ``days`` (a list of 1 to 7) plans only those days. A day outside
        the draft window or with a draft already is skipped and named. With a
        ``limit`` a plan of more drafts is refused (400) before any write."""
        if not isinstance(payload, dict):
            raise AppError(400, "Wochenvorlage muss ein Objekt sein.")
        self._meals.require_drafts()
        kind = _kind(payload.get("kind"))
        chosen = _week_days(payload.get("days"))
        today = self._local_now().date()
        start = date.fromisoformat(
            validate_iso_date(payload.get("start_date") or today.isoformat())
        )
        check_draft_day(start.isoformat(), today)
        template = self._stored().get(kind)
        if template is None:
            raise AppError(
                404,
                f"Die Vorlage „{KINDS[kind]}“ gibt es nicht.",
                reason="week_template_missing",
            )
        skipped: list[dict[str, str]] = []
        plan: list[tuple[str, list[dict[str, Any]]]] = []
        with self._database_manager.unit_of_work() as db:
            for offset, meals in enumerate(template["days"]):
                day = start + timedelta(days=offset)
                if not meals or offset + 1 not in chosen:
                    continue
                if not in_draft_window(day, today):
                    skipped.append(
                        {"date": day.isoformat(), "reason": "outside_window"}
                    )
                elif self._nutrition_repository.list_by_date(
                    db, day.isoformat(), planned=True
                ):
                    skipped.append({"date": day.isoformat(), "reason": "drafts_exist"})
                else:
                    plan.append((day.isoformat(), meals))
            # Refused before the first draft is written.
            count = sum(len(meals) for _, meals in plan)
            if limit is not None and count > limit:
                raise AppError(
                    400,
                    f"Die Vorlage würde {count} Entwürfe anlegen: höchstens {limit} "
                    "Entwürfe je Aufruf; mit days einen Teil der Woche planen.",
                    reason="too_many_drafts",
                )
            created = [
                self._meals.plan_snapshot(db, meal, day)
                for day, meals in plan
                for meal in meals
            ]
        planned = [day for day, _ in plan]
        existing = sum(item["reason"] == "drafts_exist" for item in skipped)
        outside = len(skipped) - existing
        parts = [_plural(len(planned), "Tag geplant", "Tage geplant")]
        if existing:
            parts.append(
                _plural(
                    existing, "Tag hatte schon Entwürfe", "Tage hatten schon Entwürfe"
                )
            )
        if outside:
            parts.append(
                _plural(
                    outside,
                    "Tag liegt außerhalb des Entwurfszeitraums",
                    "Tage liegen außerhalb des Entwurfszeitraums",
                )
            )
        return {
            "entries": created,
            "planned": planned,
            "skipped": skipped,
            "message": f"„{KINDS[kind]}“: {', '.join(parts)}.",
        }
