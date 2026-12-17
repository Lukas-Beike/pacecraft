"""The cook of a saved pot and what is left of it (#5000).

A pot is a saved meal with ``cooked_weight_g``. "Heute gekocht" stores the local
day and the weighed cooked weight of that cook, replacing the cook before; the
app and an MCP client write it through ``PotCookService`` with a change receipt
and undo. The remainder is the cooked weight minus the cooked grams of the pot
eaten since the cook day, which holds only as far as every portion was logged
(athlete decision, #5000): a pot with nothing left or past its use-by day is not
listed, and drafts of the pot are summed apart as planned, never subtracted.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Mapping, Sequence
from datetime import date, timedelta
from typing import Any, Final

from backend import change_history
from backend.db import pot_cook_store
from backend.db.manager import DatabaseManager
from backend.db.repositories import NutritionRepository
from backend.errors import AppError
from backend.nutrition.meal_library import MAX_COOKED_WEIGHT_G, SAVED_MEAL_NOT_FOUND

ENTITY_TYPE: Final = "pot_cook"
# A cooked pot keeps three days after the cook day (athlete, #5000).
USE_BY_DAYS: Final = 3
NOTE: Final = "stimmt nur, wenn jede Portion erfasst ist"
# What ``log_template`` writes after a pot's name: "350 g von 2400 g" for cooked
# grams, "0,25 Portionen" for a share of the pot; a number may hold a comma.
_AMOUNT: Final = re.compile(
    r" · (?:(?P<grams>[0-9][0-9,]*) g von [0-9][0-9,]* g"
    r"|(?P<share>[0-9][0-9,e+-]*) Portionen?)(?=: )"
)
_FAR: Final = "9999-12-31"


def _refuse(detail: str) -> AppError:
    return AppError(400, f"Ungültiger Kochtag. {detail}", reason="invalid_pot_cook")


def _view(
    cook: Mapping[str, Any] | None, template: Mapping[str, Any] | None = None
) -> dict[str, Any] | None:
    """The cook, with the saved meal's name when its meal is given. Change
    history keeps the day and the weight only: the name is the meal's own and can
    change or go without an undo of the cook going stale."""
    if cook is None:
        return None
    named = {} if template is None else {"name": template.get("name")}
    return {
        **named,
        "cooked_on": cook["cooked_on"],
        "cooked_weight_g": cook["cooked_weight_g"],
    }


def _grams(entry: Mapping[str, Any], cooked_weight_g: float) -> float | None:
    """The cooked grams of the pot one entry holds, read from its description,
    or None when it cannot be read: cooked grams as written, a share of the pot
    times the weight of the cook."""
    found = _AMOUNT.search(str(entry.get("description") or ""))
    if found is None:
        return None
    try:
        if found["grams"] is not None:
            return float(found["grams"].replace(",", "."))
        return float(found["share"].replace(",", ".")) * cooked_weight_g
    except ValueError:
        return None


def _stem(entry: Mapping[str, Any]) -> str:
    return str(entry.get("description") or "").split(" · ", 1)[0].strip().casefold()


def _of_pot(
    entries: Sequence[Mapping[str, Any]],
    pot_id: str,
    name: str,
    weight: float,
    since: str = "",
) -> tuple[float, float, int]:
    """The cooked grams of the pot in the entries from the day ``since`` on, of
    those by name alone, and how many entries could not be read. An entry
    belongs to the pot by its link, or (an entry before v41, no link) by its name
    before " · "."""
    total = by_name = 0.0
    unknown = 0
    for entry in entries:
        linked = entry.get("template_id") == pot_id
        named = entry.get("template_id") is None and _stem(entry) == name.casefold()
        if not (linked or named) or entry["meal_date"] < since:
            continue
        grams = _grams(entry, weight)
        if grams is None:
            unknown += 1
            continue
        total += grams
        by_name += grams if named else 0
    return total, by_name, unknown


def _pot(
    cook: Mapping[str, Any],
    template: Mapping[str, Any],
    eaten: Sequence[Mapping[str, Any]],
    drafts: Sequence[Mapping[str, Any]],
) -> dict[str, Any] | None:
    """The pot with its remainder, or None when nothing is left."""
    pot_id = str(cook["template_id"])
    name = str(template["name"]).strip()
    weight = float(cook["cooked_weight_g"])
    eaten_g, name_g, unread = _of_pot(eaten, pot_id, name, weight, cook["cooked_on"])
    planned_g, _, unread_drafts = _of_pot(drafts, pot_id, name, weight)
    unknown = unread + unread_drafts
    remaining = weight - eaten_g
    # Under one gram is gone: the line would read "Rest 0 g".
    if round(remaining) < 1:
        return None
    return {
        "name": name,
        "template_id": pot_id,
        "cooked_on": cook["cooked_on"],
        "cooked_weight_g": round(weight, 1),
        "remaining_g": round(remaining, 1),
        "planned_g": round(planned_g, 1),
        "use_by": (
            date.fromisoformat(cook["cooked_on"]) + timedelta(days=USE_BY_DAYS)
        ).isoformat(),
        "name_derived_g": round(name_g, 1),
        "unknown_entries": unknown,
    }


def read_pot_remainders(
    db: Any,
    today: date,
    templates: Sequence[Mapping[str, Any]],
    repository: NutritionRepository,
    template_id: str | None = None,
    with_drafts: bool = True,
) -> dict[str, Any]:
    """The saved pots with a cook of the last ``USE_BY_DAYS`` days and something
    left, soonest use-by day first; with ``template_id`` that pot alone. Without
    ``with_drafts`` ("Mahlzeitenvorschläge" off, #5085) no draft takes a share."""
    saved = {str(t["id"]): t for t in templates if t.get("cooked_weight_g")}
    cooks = [
        cook
        for cook in pot_cook_store.read_all(db)
        if cook["template_id"] in saved
        and template_id in (None, cook["template_id"])
        and (date.fromisoformat(cook["cooked_on"]) + timedelta(days=USE_BY_DAYS))
        >= today
    ]
    pots: list[dict[str, Any]] = []
    if cooks:
        first = min(cook["cooked_on"] for cook in cooks)
        eaten = repository.list_by_range(db, first, _FAR)
        drafts = (
            repository.list_by_range(db, today.isoformat(), _FAR, planned=True)
            if with_drafts
            else []
        )
        pots = [
            pot
            for cook in cooks
            if (pot := _pot(cook, saved[cook["template_id"]], eaten, drafts))
        ]
    pots.sort(key=lambda pot: (pot["use_by"], pot["name"].casefold()))
    return {"pots": pots, "note": NOTE}


def pot_shares(
    drafts: Sequence[Mapping[str, Any]], pots: Sequence[Mapping[str, Any]]
) -> tuple[dict[str, float], list[dict[str, Any]]]:
    """What of each draft of a listed pot is still to buy, by draft id (0 when
    the pot's remainder covers it, 1 when nothing does), and the grams each pot
    covers (#5000). The drafts take the remainder in date and time order; a
    draft whose grams cannot be read is bought whole."""
    left = {str(pot["template_id"]): float(pot["remaining_g"]) for pot in pots}
    by_name = {str(pot["name"]).casefold(): str(pot["template_id"]) for pot in pots}
    weights = {str(p["template_id"]): float(p["cooked_weight_g"]) for p in pots}
    shares: dict[str, float] = {}
    covered = dict.fromkeys(left, 0.0)
    for draft in sorted(
        drafts, key=lambda d: (str(d.get("meal_date")), str(d.get("logged_at")))
    ):
        pot_id = draft.get("template_id") or by_name.get(_stem(draft))
        if pot_id not in left:
            continue
        grams = _grams(draft, weights[pot_id])
        if not grams:
            continue
        taken = min(grams, left[pot_id])
        left[pot_id] -= taken
        covered[pot_id] += taken
        shares[str(draft.get("id"))] = 1 - taken / grams
    used = [
        {"name": pot["name"], "covered_g": round(covered[str(pot["template_id"])], 1)}
        for pot in pots
        if covered[str(pot["template_id"])] > 0
    ]
    return shares, used


class PotCookService:
    """Store the cook of a saved pot with its change history; undo restores it."""

    def __init__(
        self,
        database_manager: DatabaseManager,
        utc_now: Callable[[], str],
        today: Callable[[], date],
        template: Callable[[Any, str], dict[str, Any] | None],
    ) -> None:
        self._database_manager = database_manager
        self._utc_now = utc_now
        self._today = today
        self._template = template

    def save(self, payload: Any) -> dict[str, Any]:
        """Cook the saved pot ``id`` today with the weighed ``cooked_weight_g``
        (default: the saved meal's own); the cook and whether it changed."""
        if not isinstance(payload, dict) or set(payload) - {"id", "cooked_weight_g"}:
            raise _refuse("Erwartet werden id und optional cooked_weight_g.")
        pot_id = payload.get("id")
        if not isinstance(pot_id, str) or not 1 <= len(pot_id) <= 64:
            raise _refuse("id braucht 1 bis 64 Zeichen.")
        with self._database_manager.unit_of_work() as db:
            template = self._template(db, pot_id)
            if template is None:
                raise AppError(404, SAVED_MEAL_NOT_FOUND)
            weight = payload.get("cooked_weight_g", template.get("cooked_weight_g"))
            if template.get("cooked_weight_g") is None:
                raise AppError(
                    400,
                    "Diese Mahlzeit hat kein gegartes Gesamtgewicht; sie ist kein Topf.",
                    reason="not_a_pot",
                )
            if (
                isinstance(weight, bool)
                or not isinstance(weight, (int, float))
                or not math.isfinite(weight)
                or not 0 < weight <= MAX_COOKED_WEIGHT_G
            ):
                raise _refuse("cooked_weight_g ist größer als 0 und höchstens 50000.")
            cook = {
                "template_id": pot_id,
                "cooked_on": self._today().isoformat(),
                "cooked_weight_g": float(weight),
            }
            before = pot_cook_store.get(db, pot_id)
            if before and all(before[key] == value for key, value in cook.items()):
                return {"pot_cook": _view(before, template), "changed": False}
            stored = pot_cook_store.put(db, {**cook, "updated_at": self._utc_now()})
            change_history.record_change(
                db,
                ENTITY_TYPE,
                pot_id,
                "update" if before else "create",
                _view(before),
                _view(stored),
            )
        return {"pot_cook": _view(stored, template), "changed": True}

    def current(
        self, db: Any, entity_id: str
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        value = _view(pot_cook_store.get(db, entity_id))
        return value, change_history.audit_projection(ENTITY_TYPE, value)

    def restore_in_transaction(
        self,
        db: Any,
        entity_id: str,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, Any] | None:
        """Put the cook back as recorded: an undone first cook removes it."""
        if target is None:
            pot_cook_store.delete(db, entity_id)
            return None
        # The target holds the changed fields; the stored values stand for the rest.
        cook = {**(current or {}), **target}
        stored = pot_cook_store.put(
            db,
            {
                "template_id": entity_id,
                "cooked_on": cook["cooked_on"],
                "cooked_weight_g": cook["cooked_weight_g"],
                "updated_at": self._utc_now(),
            },
        )
        return _view(stored)
