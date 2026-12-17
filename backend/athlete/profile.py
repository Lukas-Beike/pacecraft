"""Athlete profile normalization and persistence use cases."""

import json
import math
import os
from collections.abc import Mapping
from datetime import UTC, date, datetime, time
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from backend import change_history
from backend.canonical.decimal_text import comma_decimal_float
from backend.canonical.vocabulary import ProviderId
from backend.errors import AppError

DEFAULT_TIMEZONE = "Europe/Berlin"
# The athlete's preferred source for the body values (#1668). Nothing reads it
# and it has no control (#2084, #3640); it stays so a stored value is kept.
PREFERRED_SOURCE_FIELDS = ("preferred_source_body",)
PREFERRED_SOURCES = ("", ProviderId.GARMIN.value)
# The athlete's sex for sex-specific methods (the skinfold equations, #1774);
# empty means not set.
SEXES = ("", "male", "female")
# The energy goal (#3547): lose takes a deficit, build a surplus, in kcal per
# day; hold has none; empty means not set.
ENERGY_GOALS = ("", "lose", "hold", "build")
ENERGY_GOAL_KCAL = (0, 1500)
# The date the athlete took the learned everyday term of the energy table's
# formula rows over (#3577); empty until checked. Only the athlete sets it.
LEARNED_EVERYDAY_FIELD = "learned_everyday_checked"
# "Mahlzeitenvorschläge" (#5085): empty is on; "off" hides the draft meals,
# counts them nowhere and refuses new ones. Only the athlete switches it.
MEAL_DRAFTS_FIELD = "meal_drafts"
MEAL_DRAFTS = ("", "off")
# What the plan and shopping packs tell Claude while it is off.
MEAL_DRAFTS_OFF_FACT = (
    "off: the athlete turned draft meals off; suggest meals in the chat, "
    "never as drafts (saving or copying drafts is refused)"
)
# Fields the Coach and MCP can read but never write.
COACH_READ_ONLY_FIELDS = frozenset({LEARNED_EVERYDAY_FIELD, MEAL_DRAFTS_FIELD})


def meal_drafts_on(profile: Mapping[str, Any]) -> bool:
    """Whether draft meals are on (#5085): on unless the profile says "off"."""
    return profile.get(MEAL_DRAFTS_FIELD) != "off"


# Weight and body fat are measurements Körper enters (athlete decision, #3640):
# no profile save changes them, and no reader takes them as the current value.
# Their stored values and history stay data, read as dated weigh-ins and
# skinfold readings (#3557).
BODY_FIELDS = ("weight_kg", "body_fat_pct")
# How many meals (1 to 6) and snacks (0 to 4, those around a session
# included) a meal plan has on a training and on a rest day (#5010); empty
# is not set.
MEAL_COUNT_FIELDS = {
    "meals_training": (1, 6),
    "snacks_training": (0, 4),
    "meals_rest": (1, 6),
    "snacks_rest": (0, 4),
}


def coach_profile(profile: Mapping[str, Any]) -> dict[str, Any]:
    """The profile the Coach reads: the stored body fields are no current value."""
    return {key: value for key, value in profile.items() if key not in BODY_FIELDS}


DEFAULT_PROFILE = {
    "name": "",
    "goals": "",
    # Stored data only (#3640): Körper owns weight and body fat; see BODY_FIELDS.
    "weight_kg": "",
    "body_fat_pct": "",
    "height_cm": "",
    "sex": "",
    # Jackson-Pollock needs the age at each skinfold measurement (#3099).
    "birth_year": "",
    "coaching_style": "Supportive, direct, and evidence-aware",
    "timezone": os.environ.get("TZ", DEFAULT_TIMEZONE),
    "sleep_target_hours": "",
    "energy_goal": "",
    "energy_goal_kcal": "",
    # Meals and snacks a meal plan has per day, by day type (#5010).
    **dict.fromkeys(MEAL_COUNT_FIELDS, ""),
    MEAL_DRAFTS_FIELD: "",
    LEARNED_EVERYDAY_FIELD: "",
    **dict.fromkeys(PREFERRED_SOURCE_FIELDS, ""),
}


def profile_body_fat_history(db: Any, since: date) -> dict[date, float]:
    """The body fat values once saved in the profile, by the athlete-local day
    of the save, 1 to 70 %: dated 3-site skinfold readings (athlete decisions,
    #3477, #3557; local day #3617)."""
    return _profile_history(db, "body_fat_pct", since, (1, 70))


def profile_weight_history(db: Any, since: date) -> dict[date, float]:
    """The weights once saved in the profile, by the athlete-local day of the
    save, 30 to 300 kg: dated weigh-ins entered in the app (athlete decision,
    #3557; local day #3617)."""
    return _profile_history(db, "weight_kg", since, (30, 300))


def _profile_history(
    db: Any, field: str, since: date, bounds: tuple[float, float]
) -> dict[date, float]:
    # The athlete's day, not the save's UTC day; from the local midnight of
    # ``since`` on, as every other reader counts days (#3617 item 5).
    zone = _profile_zone(db)
    start = datetime.combine(since, time(), zone).astimezone(UTC).isoformat()
    days: dict[date, float] = {}
    for saved_at, value in change_history.field_values(db, "profile", field, start):
        try:
            number = comma_decimal_float(value)
        except ValueError:
            continue
        if bounds[0] <= number <= bounds[1]:
            days[_local_day(saved_at, zone)] = number
    return days


def _local_day(saved_at: str, zone: ZoneInfo) -> date:
    """The athlete-local day of a stored time; a time without an offset is UTC."""
    stamp = datetime.fromisoformat(saved_at)
    stamp = stamp if stamp.tzinfo is not None else stamp.replace(tzinfo=UTC)
    return stamp.astimezone(zone).date()


def stored_profile_json(db: Any) -> str | None:
    """The stored profile JSON of a database, None without one."""
    has_store = db.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'kv'"
    ).fetchone()
    row = (
        db.execute("SELECT value FROM kv WHERE key = 'profile'").fetchone()
        if has_store
        else None
    )
    return None if row is None else row["value"]


def _profile_zone(db: Any) -> ZoneInfo:
    """The stored profile's timezone, else the default (#3617 item 5)."""
    try:
        stored = json.loads(stored_profile_json(db) or "{}").get("timezone")
    except TypeError, ValueError, AttributeError:
        stored = None
    return ZoneInfo(timezone_name(stored))


def timezone_name(value: Any, *, strict: bool = False) -> str:
    """Return a valid IANA timezone name, falling back when allowed."""
    candidate = str(value or DEFAULT_TIMEZONE).strip()[:120] or DEFAULT_TIMEZONE
    try:
        ZoneInfo(candidate)
    except ZoneInfoNotFoundError, ValueError:
        if strict:
            raise AppError(400, "Die Zeitzone muss eine gültige IANA-Zeitzone sein.")
        return DEFAULT_TIMEZONE
    return candidate


def _normalize_preferred_sources(result: dict[str, str], *, strict: bool) -> None:
    """Reject (strict) or clear an unknown preferred source."""
    for field_name in PREFERRED_SOURCE_FIELDS:
        if result[field_name] in PREFERRED_SOURCES:
            continue
        if strict:
            raise AppError(
                400,
                "Unbekannte bevorzugte Quelle; erlaubt: "
                + ", ".join(PREFERRED_SOURCES[1:])
                + " oder leer.",
            )
        result[field_name] = ""


def _normalize_sex(result: dict[str, str], *, strict: bool) -> None:
    """Reject (strict) or clear an unknown sex."""
    if result["sex"] in SEXES:
        return
    if strict:
        raise AppError(400, "Unbekanntes Geschlecht; erlaubt: male, female oder leer.")
    result["sex"] = ""


def _normalize_meal_drafts(result: dict[str, str], *, strict: bool) -> None:
    """Reject (strict) or clear an unknown draft setting, which is on."""
    if result[MEAL_DRAFTS_FIELD] in MEAL_DRAFTS:
        return
    if strict:
        raise AppError(
            400,
            "Mahlzeitenvorschläge: erlaubt sind off oder leer.",
            reason="invalid_meal_drafts",
        )
    result[MEAL_DRAFTS_FIELD] = ""


def _normalize_learned_check(result: dict[str, str], *, strict: bool) -> None:
    """Keep an ISO date or empty; reject (strict) anything else, else clear it."""
    value = result[LEARNED_EVERYDAY_FIELD].strip()
    try:
        result[LEARNED_EVERYDAY_FIELD] = (
            date.fromisoformat(value).isoformat() if value else ""
        )
    except ValueError:
        if strict:
            raise AppError(
                400, "Das Prüfdatum muss ein Datum (JJJJ-MM-TT) sein."
            ) from None
        result[LEARNED_EVERYDAY_FIELD] = ""


def _normalize_energy_goal(result: dict[str, str], *, strict: bool) -> None:
    """Keep a known goal with whole kcal (none for hold); reject (strict) an
    unknown goal or a lose or build without kcal in range, else clear it."""
    goal = result["energy_goal"]
    if goal not in ENERGY_GOALS:
        if strict:
            raise AppError(
                400, "Unbekanntes Energieziel; erlaubt: lose, hold, build oder leer."
            )
        goal = result["energy_goal"] = ""
    if goal in ("", "hold"):
        result["energy_goal_kcal"] = ""
        return
    low, high = ENERGY_GOAL_KCAL
    try:
        kcal = comma_decimal_float(result["energy_goal_kcal"])
    except ValueError:
        kcal = math.nan
    if math.isfinite(kcal) and low <= kcal <= high:
        result["energy_goal_kcal"] = str(round(kcal))
    elif strict:
        raise AppError(400, f"Das Energieziel braucht {low} bis {high} kcal pro Tag.")
    else:
        result["energy_goal"] = result["energy_goal_kcal"] = ""


def _normalize_meal_counts(result: dict[str, str], *, strict: bool) -> None:
    """Keep a whole count in its range; reject (strict) or clear another."""
    for field_name, (low, high) in MEAL_COUNT_FIELDS.items():
        text = result[field_name]
        if not text or (text.isascii() and text.isdigit() and low <= int(text) <= high):
            result[field_name] = str(int(text)) if text else ""
            continue
        if strict:
            raise AppError(
                400,
                f"Mahlzeiten pro Tag: {low} bis {high} als ganze Zahl.",
                reason="invalid_meal_count",
            )
        result[field_name] = ""


BIRTH_YEARS = (1920, 2010)


def _normalize_birth_year(result: dict[str, str], *, strict: bool) -> None:
    """Keep a whole birth year in range; reject (strict) or clear another."""
    text = result["birth_year"]
    low, high = BIRTH_YEARS
    if not text or (text.isdigit() and low <= int(text) <= high):
        return
    if strict:
        raise AppError(400, f"Das Geburtsjahr muss zwischen {low} und {high} liegen.")
    result["birth_year"] = ""


# Number fields with their inclusive bounds and the error shown for a bad entry.
_NUMBER_FIELDS = {
    "height_cm": (50, 250, "Die Größe muss zwischen 50 und 250 cm liegen."),
    "sleep_target_hours": (
        4,
        12,
        "Das Schlafziel muss zwischen 4 und 12 Stunden liegen.",
    ),
}


def _normalize_numbers(
    result: dict[str, str], previous: Mapping[str, str] | None, *, strict: bool
) -> None:
    """Parse the number fields (comma decimals allowed) and store normalized text.

    The sleep target is always checked. The body fields are checked only in strict
    mode, and then a value equal to the stored one is kept as is, so a legacy
    spelling never blocks an unrelated edit.
    """
    for field_name, (low, high, message) in _NUMBER_FIELDS.items():
        text = result[field_name]
        if not text or (not strict and field_name != "sleep_target_hours"):
            continue
        if previous is not None and text == previous.get(field_name):
            continue
        try:
            number = comma_decimal_float(text)
        except ValueError as exc:
            raise AppError(400, message) from exc
        if not math.isfinite(number) or not low <= number <= high:
            raise AppError(400, message)
        result[field_name] = f"{number:g}"


def normalize_profile(
    value: dict[str, Any],
    *,
    validate_timezone: bool = False,
    previous: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Copy and normalize known profile fields without mutating the input.

    ``validate_timezone`` selects strict mode, which rejects bad input; otherwise
    stored legacy values are tolerated. ``previous`` is the stored profile: a
    number field that equals it is not re-validated.
    """
    result = dict(DEFAULT_PROFILE)
    for key in result:
        if key in value:
            result[key] = "" if value[key] is None else str(value[key]).strip()[:4000]
    result["timezone"] = timezone_name(result.get("timezone"), strict=validate_timezone)
    _normalize_preferred_sources(result, strict=validate_timezone)
    _normalize_sex(result, strict=validate_timezone)
    _normalize_birth_year(result, strict=validate_timezone)
    _normalize_energy_goal(result, strict=validate_timezone)
    _normalize_meal_counts(result, strict=validate_timezone)
    _normalize_meal_drafts(result, strict=validate_timezone)
    _normalize_learned_check(result, strict=validate_timezone)
    _normalize_numbers(result, previous, strict=validate_timezone)
    if validate_timezone:  # a save keeps what is stored (#3640)
        for field_name in BODY_FIELDS:
            result[field_name] = (previous or {}).get(field_name, "")
    return result


def audit_view(stored: Mapping[str, Any]) -> dict[str, str]:
    """The profile as change history projects it."""
    return normalize_profile(dict(stored))


class ProfileService:
    """Own profile reads, writes, audit history, and cache invalidation."""

    def __init__(
        self,
        manager: Any,
        profile_repository: Any,
        key_value_repository: Any,
        *,
        mutation_coordinator: Any,
    ):
        self.mutation_coordinator = mutation_coordinator
        self._manager = manager
        self._profile_repository = profile_repository
        self._key_value_repository = key_value_repository

    def _stored(self, db: Any) -> dict[str, Any]:
        """The stored profile JSON as written, or an empty one when unreadable."""
        payload = self._profile_repository.get(db)
        try:
            stored = json.loads(payload or "{}")
        except TypeError, json.JSONDecodeError:
            return {}
        return stored if isinstance(stored, dict) else {}

    def get_from_db(self, db: Any) -> dict[str, str]:
        return normalize_profile(self._stored(db))

    def get(self) -> dict[str, str]:
        with self._manager.reader() as db:
            return self.get_from_db(db)

    def revision(self) -> str | None:
        """Identify the latest committed profile history entry for export ordering."""
        with self._manager.reader() as db:
            row = db.execute(
                "SELECT id FROM change_history WHERE entity_type=? AND entity_id=? ORDER BY rowid DESC LIMIT 1",
                ("profile", "profile"),
            ).fetchone()
            return str(row["id"]) if row else None

    def save_in_transaction(
        self,
        profile: dict[str, Any],
        db: Any,
        *,
        already_normalized: bool = False,
    ) -> dict[str, str]:
        """Store ``profile`` and record the change."""
        previous = self.get_from_db(db)
        normalized = (
            dict(profile)
            if already_normalized
            else normalize_profile(profile, validate_timezone=True, previous=previous)
        )
        stored = self._stored(db)
        self._profile_repository.set(db, json.dumps(normalized, ensure_ascii=False))
        change_history.record_change(
            db,
            "profile",
            "profile",
            "update",
            audit_view(stored),
            audit_view(normalized),
        )
        return self.get_from_db(db)

    def restore_in_transaction(
        self,
        db: Any,
        current: dict[str, Any] | None,
        target: dict[str, Any] | None,
    ) -> dict[str, str]:
        """Put a recorded profile back."""
        restored = dict(current or DEFAULT_PROFILE)
        restored.update(target or DEFAULT_PROFILE)
        normalized = normalize_profile(restored)
        self._profile_repository.set(db, json.dumps(normalized, ensure_ascii=False))
        return audit_view(normalized)

    def save(self, profile: dict[str, Any]) -> dict[str, str]:
        """Replace the whole profile; callers must send every field they keep."""
        # Reject bad input before waiting for the coordinator; the check inside the
        # transaction below is the authoritative one.
        normalize_profile(profile, validate_timezone=True, previous=self.get())
        with self.mutation_coordinator, self._manager.unit_of_work() as db:
            normalized = normalize_profile(
                profile, validate_timezone=True, previous=self.get_from_db(db)
            )
            return self.save_in_transaction(normalized, db, already_normalized=True)

    def patch(self, changes: dict[str, Any]) -> dict[str, str]:
        """Apply only the submitted fields onto the profile stored in this transaction."""
        if not isinstance(changes, dict):
            raise AppError(400, "Die Profiländerung muss ein Objekt sein.")
        with self.mutation_coordinator, self._manager.unit_of_work() as db:
            current = self.get_from_db(db)
            return self.save_in_transaction({**current, **changes}, db)
