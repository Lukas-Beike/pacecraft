"""Dependency-light Intervals.icu transport and bounded collection reads."""

from __future__ import annotations

import base64
import hashlib
import json
import re
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any
from urllib.parse import quote, urlencode

from backend.errors import AppError

JsonGetter = Callable[[str, dict[str, Any]], Any]
ErrorFactory = Callable[[str], Exception]
INTERVALS_API_BASE_URL = "https://intervals.icu/api/v1"
# Pacecraft sends no training to Intervals.icu (#4866): it reads, and writes a
# day's nutrition totals (#4867) and the Garmin mirror's own private custom
# wellness fields and their values (#5132).
TRAINING_WRITES_STOPPED = "Fuelcraft sendet kein Training an Intervals.icu."
# The only fields of the one allowed write: kcal consumed, carbohydrates,
# protein and total fat of a day's wellness record (Intervals.icu API docs).
NUTRITION_WELLNESS_FIELDS = frozenset(
    {"kcalConsumed", "carbohydrates", "protein", "fatTotal"}
)
# Sent in all four fields, it empties them (#5175; reported in the Intervals.icu
# forum, https://forum.intervals.icu/t/api-and-clear-wellness-field/36819).
NUTRITION_CLEAR = -1
# The Garmin mirror (athlete, 2026-12-22, #5132): Pacecraft writes only into the
# private custom wellness fields it created itself, each coded ``Garmin...``.
GARMIN_FIELD_CODE = re.compile(r"Garmin[A-Z][A-Za-z0-9]*")
GARMIN_FIELD_ITEM_TYPE = "INPUT_FIELD"
GARMIN_FIELD_VALUE_TYPES = frozenset({"numeric", "text"})
# A mirrored text is a Garmin status word (``BALANCED``) or a time (``1:23:45``).
GARMIN_FIELD_TEXT = re.compile(r"[A-Z][A-Z_]{0,31}|\d{1,2}(?::[0-5]\d){1,2}")


class IntervalsApiClient:
    """Own authenticated Intervals.icu transport and bounded collection reads."""

    def __init__(
        self,
        *,
        api_key: str,
        request: Callable[..., Any],
        base_url: str = INTERVALS_API_BASE_URL,
    ):
        credentials = base64.b64encode(f"API_KEY:{api_key}".encode()).decode()
        self._headers = {"Authorization": f"Basic {credentials}"}
        self._base = base_url.rstrip("/")
        self._request = request

    def _url(self, path: str, params: Mapping[str, Any] | None) -> str:
        query = "?" + urlencode(params, doseq=True) if params else ""
        return self._base + path + query

    def get(
        self,
        path: str,
        params: Mapping[str, Any] | None = None,
        *,
        cancel_event: Any = None,
    ) -> Any:
        request_kwargs = {"headers": self._headers, "service": "intervals"}
        if cancel_event is not None:
            request_kwargs["cancel_event"] = cancel_event
        return self._request("GET", self._url(path, params), **request_kwargs)

    def get_paged_collection(
        self,
        path: str,
        params: Mapping[str, Any] | None,
        collection: str,
        page_size: int = 500,
        cancel_event: Any = None,
    ) -> list[dict[str, Any]]:
        return fetch_paged_collection(
            self.get,
            path,
            params,
            collection,
            error=lambda message: AppError(502, message),
            page_size=page_size,
            cancel_event=cancel_event,
        )

    def put_nutrition_totals(
        self, athlete_id: str, day: str, fields: Mapping[str, Any]
    ) -> Any:
        """The one write (#4867): PUT the day's nutrition totals to its wellness
        record. Only the four nutrition fields of an ISO day, nothing else: each
        zero or more, or all four ``NUTRITION_CLEAR``."""
        values = list(fields.values())
        if set(fields) != NUTRITION_WELLNESS_FIELDS or not all(
            isinstance(value, int | float) and not isinstance(value, bool)
            for value in values
        ):
            raise _training_writes_stopped()
        clears = all(value == NUTRITION_CLEAR for value in values)
        if not clears and not all(value >= 0 for value in values):
            raise _training_writes_stopped()
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError:
            raise _training_writes_stopped() from None
        path = f"/athlete/{quote(athlete_id, safe='')}/wellness/{day}"
        return self._request(
            "PUT",
            self._url(path, None),
            {"id": day, **fields},
            self._headers,
            service="intervals",
        )

    def create_garmin_field(
        self,
        athlete_id: str,
        *,
        owner: Mapping[str, str] | None = None,
        name: str,
        description: str,
        code: str,
        value_type: str,
    ) -> dict[str, Any]:
        """Create one private ``Garmin...`` custom wellness field (#5132), never
        an update or a delete. Returns the created item once Intervals.icu
        confirms it is private, of this code and of the wellness field type."""
        if (
            not GARMIN_FIELD_CODE.fullmatch(code)
            or value_type not in GARMIN_FIELD_VALUE_TYPES
            or not name.startswith("Garmin ")
        ):
            raise _training_writes_stopped()
        path = f"/athlete/{quote(athlete_id, safe='')}/custom-item"
        created = self._request(
            "POST",
            self._url(path, None),
            {
                "type": GARMIN_FIELD_ITEM_TYPE,
                "visibility": "PRIVATE",
                "name": name,
                "description": description,
                "content": {"code": code, "type": value_type},
            },
            self._headers,
            service="intervals",
        )
        problem = garmin_field_problem(
            created, code, value_type, owner or athlete_id, sent_private=True
        )
        if problem is not None:
            # The failed check by its fixed name, never the answer (#5136).
            raise AppError(
                502, "Invalid Intervals.icu custom field", reason=f"not_own_{problem}"
            )
        return created

    def put_garmin_wellness(
        self,
        athlete_id: str,
        day: str,
        fields: Mapping[str, Any],
        registered: frozenset[str],
    ) -> Any:
        """PUT a day's mirrored Garmin values (#5132): only registered,
        self-created ``Garmin...`` codes with a number or an allowlisted text.
        Intervals.icu changes only the fields sent, so no other value moves."""
        if not fields or not all(
            key in registered and GARMIN_FIELD_CODE.fullmatch(key) and _garmin(value)
            for key, value in fields.items()
        ):
            raise _training_writes_stopped()
        try:
            day = date.fromisoformat(day).isoformat()
        except ValueError:
            raise _training_writes_stopped() from None
        path = f"/athlete/{quote(athlete_id, safe='')}/wellness/{day}"
        return self._request(
            "PUT",
            self._url(path, None),
            {"id": day, **fields},
            self._headers,
            service="intervals",
        )

    # Every other non-GET request is refused before it leaves (#4866): whatever
    # it names, Pacecraft sends no training to Intervals.icu.
    def post(self, *_args: Any, **_kwargs: Any) -> Any:
        raise _training_writes_stopped()

    def put(self, *_args: Any, **_kwargs: Any) -> Any:
        raise _training_writes_stopped()

    def delete(self, *_args: Any, **_kwargs: Any) -> Any:
        raise _training_writes_stopped()


def _training_writes_stopped() -> AppError:
    return AppError(409, TRAINING_WRITES_STOPPED, reason="training_writes_stopped")


def _garmin(value: Any) -> bool:
    """A mirrored value: a number, or a status word or time (never a free text)."""
    if isinstance(value, str):
        return GARMIN_FIELD_TEXT.fullmatch(value) is not None
    return isinstance(value, int | float) and not isinstance(value, bool)


# ``from_athlete`` is an ``AthleteSearchResult`` (Intervals.icu OpenAPI, on
# ``CustomItem`` and ``NewCustomItem``; every property a string). These keys name
# an athlete and must match the own athlete's record; the others only describe
# one. A key outside the published schema is refused (#5151).
SOURCE_NAMING_KEYS = ("id", "name", "email", "profile_medium", "website", "bio")
SOURCE_DESCRIBING_KEYS = ("sex", "city", "state", "country", "timezone")
# A naming key that is not the own athlete's, by why: not a text, the own
# record has none, or another text; a key outside the schema by its value's
# kind, never its name (#5151).
_NAMING_REFUSALS = ("not_text", "own_empty", "differs")
_OTHER_CLASSES = ("other_text", "other_number", "other_flag", "other_nested")
# The fixed names a refused source record's filled keys are counted under.
SOURCE_KEY_CLASSES = frozenset(
    {*SOURCE_NAMING_KEYS, *SOURCE_DESCRIBING_KEYS, *_OTHER_CLASSES}
    | {f"{key}_{why}" for key in SOURCE_NAMING_KEYS for why in _NAMING_REFUSALS}
)
# An avatar alone names no one: a record whose other naming keys are all
# empty may carry a default one (orchestrator, #5151).
_AVATAR = "profile_medium"


def athlete_key(value: Any) -> str:
    """An athlete id as compared: trimmed, otherwise exact (Intervals.icu has
    plain numeric and ``i``-prefixed ids as different athletes)."""
    return str(value).strip()


def own_athlete_source(record: Mapping[str, Any]) -> dict[str, str]:
    """The own athlete's naming values (``SOURCE_NAMING_KEYS``) from its
    athlete record, trimmed; held in memory for the ownership check only."""
    return {
        key: value.strip()
        for key in SOURCE_NAMING_KEYS
        if isinstance(value := record.get(key), str) and value.strip()
    }


def _own_athlete(value: Any, athlete_id: str) -> bool:
    """An athlete id that is absent, or exactly the own athlete's id."""
    if value is None or not str(value).strip():
        return True
    return athlete_key(value) == athlete_key(athlete_id)


def _filled(value: Any) -> bool:
    """A value other than null, a blank text or an empty list or record."""
    if isinstance(value, str):
        return bool(value.strip())
    return value is not None and value != [] and value != {}


def _other_class(value: Any) -> str:
    """A key outside the published schema, by its value's kind only."""
    if isinstance(value, bool):
        return "other_flag"
    if isinstance(value, int | float):
        return "other_number"
    return "other_nested" if isinstance(value, dict | list) else "other_text"


def _naming_class(key: str, value: Any, owner: Mapping[str, str]) -> str:
    """A naming key by its name when it is the own athlete's value, else why not."""
    if not isinstance(value, str):
        return f"{key}_not_text"
    if not owner.get(key):
        return f"{key}_own_empty"
    return key if value.strip() == owner[key] else f"{key}_differs"


def source_key_classes(item: Any, owner: Mapping[str, str]) -> list[str]:
    """The filled keys of an item's ``from_athlete`` record by fixed class
    (#5151, ``SOURCE_KEY_CLASSES``): a describing key by its name; a naming
    key by its name when it is the own athlete's, else ``<key>_not_text``,
    ``<key>_own_empty`` or ``<key>_differs``; an avatar beside no other
    naming key as describing; a key outside the schema as ``other_<kind>``.
    Never a value, nor the name of an unpublished key."""
    source = item.get("from_athlete") if isinstance(item, dict) else None
    if not isinstance(source, dict):
        return []
    filled = {key: value for key, value in source.items() if _filled(value)}
    named = any(key in filled for key in SOURCE_NAMING_KEYS if key != _AVATAR)
    classes = set()
    for key, value in filled.items():
        if key in SOURCE_DESCRIBING_KEYS or (key == _AVATAR and not named):
            # The schema's values are texts; any other kind is refused (#5152).
            classes.add(key if isinstance(value, str) else _other_class(value))
        elif key in SOURCE_NAMING_KEYS:
            classes.add(_naming_class(key, value, owner))
        else:
            classes.add(_other_class(value))
    return sorted(classes)


def _refused(source_class: str) -> bool:
    return source_class not in SOURCE_NAMING_KEYS + SOURCE_DESCRIBING_KEYS


def _private(visibility: Any, sent_private: bool) -> bool:
    if visibility is None:
        return sent_private  # a create answer may leave out what was sent
    return isinstance(visibility, str) and visibility.upper() == "PRIVATE"


def _not_copied(item: dict[str, Any], owner: Mapping[str, str]) -> str | None:
    """``from_id`` or ``from_athlete`` when the item was copied from another
    athlete's item. An own item has ``from_id`` absent or 0 and a source
    record that is absent or names no one but the own athlete (#5151): each
    filled naming key equal to the own athlete's, describing keys free (and
    an avatar beside no other naming key)."""
    if item.get("from_id") not in (None, 0) or isinstance(item.get("from_id"), bool):
        return "from_id"
    source = item.get("from_athlete")
    if source is None:
        return None
    if not isinstance(source, dict):
        return "from_athlete"
    if any(_refused(found) for found in source_key_classes(item, owner)):
        return "from_athlete" if _filled(source.get("id")) else "from_athlete_no_id"
    return None


def garmin_field_problem(
    item: Any,
    code: str,
    value_type: str,
    athlete: str | Mapping[str, str],
    *,
    sent_private: bool = False,
) -> str | None:
    """Why a custom item is not Pacecraft's own private wellness field ``code``
    of ``value_type`` (#5132), as one fixed check name, or None when it is.
    ``athlete`` is the own athlete's id, or its naming values with ``id``.
    Accepts each shape Intervals.icu gives its own item (#5136, #5151):
    ``from_id`` 0, a ``from_athlete`` naming no one but the own athlete, the
    visibility in any case or, in the answer to a create that sent
    ``PRIVATE``, left out. Refuses a copied, shared or other athlete's item and
    another type, code or content type."""
    owner = {"id": athlete_key(athlete)} if isinstance(athlete, str) else athlete
    athlete_id = owner.get("id", "")
    if not isinstance(item, dict) or not isinstance(item.get("content"), dict):
        return "shape"
    checks = (
        (
            "id",
            isinstance(item.get("id"), int) and not isinstance(item.get("id"), bool),
        ),
        ("type", item.get("type") == GARMIN_FIELD_ITEM_TYPE),
        ("code", item["content"].get("code") == code),
        ("content_type", item["content"].get("type") == value_type),
        ("visibility", _private(item.get("visibility"), sent_private)),
        ("athlete", _own_athlete(item.get("athlete_id"), athlete_id)),
    )
    failed = next((name for name, passed in checks if not passed), None)
    return failed or _not_copied(item, owner)


def _fetch_page(
    get: JsonGetter,
    path: str,
    params: Mapping[str, Any] | None,
    collection: str,
    error: ErrorFactory,
    offset: int,
    page_size: int,
    cancel_event: Any,
) -> list[dict[str, Any]]:
    page_params = {
        **(dict(params) if params else {}),
        "limit": page_size,
        "offset": offset,
    }
    page = (
        get(path, page_params)
        if cancel_event is None
        else get(path, page_params, cancel_event=cancel_event)
    )
    if not isinstance(page, list):
        raise error(f"Invalid {collection} page")
    page_rows = [item for item in page if isinstance(item, dict)]
    if len(page_rows) != len(page):
        raise error(f"Invalid {collection} records")
    return page_rows


def _page_fingerprint(page_rows: list[dict[str, Any]]) -> str:
    return hashlib.sha256(
        json.dumps(page_rows, sort_keys=True, ensure_ascii=False, default=str).encode(
            "utf-8"
        )
    ).hexdigest()


def _remember_page(
    fingerprints: set[str],
    fingerprint: str,
    page_rows: list[dict[str, Any]],
    collection: str,
    error: ErrorFactory,
) -> None:
    if fingerprint in fingerprints and page_rows:
        raise error(f"Repeated {collection} page")
    fingerprints.add(fingerprint)


def fetch_paged_collection(
    get: JsonGetter,
    path: str,
    params: Mapping[str, Any] | None,
    collection: str,
    error: ErrorFactory,
    page_size: int = 500,
    max_pages: int = 100,
    cancel_event: Any = None,
) -> list[dict[str, Any]]:
    """Read and validate a bounded provider collection through pagination."""
    rows: list[dict[str, Any]] = []
    offset = 0
    pages = 0
    fingerprints: set[str] = set()
    while True:
        page_rows = _fetch_page(
            get, path, params, collection, error, offset, page_size, cancel_event
        )
        pages += 1
        fingerprint = _page_fingerprint(page_rows)
        _remember_page(fingerprints, fingerprint, page_rows, collection, error)
        rows.extend(page_rows)
        if len(page_rows) < page_size:
            break
        offset += len(page_rows)
        if pages >= max_pages:
            raise error(f"Page limit exceeded for {collection}.")
    return rows
