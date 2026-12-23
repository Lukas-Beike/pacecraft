"""The Intervals.icu client (#4866, #4867).

Pacecraft sends no training to Intervals.icu: every write method refuses before
a request leaves (``IntervalsApiClient``), so only reads (the connection check,
the calendar read, the custom field list) and the named writes reach the
service: a day's nutrition totals (#4867), and the Garmin mirror's own private
custom wellness fields and their values (#5132).
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from contextlib import nullcontext
from datetime import datetime
from typing import Any
from urllib.parse import quote

from backend.config import Config
from backend.errors import AppError
from backend.providers.intervals import IntervalsApiClient
from backend.runtime.clock import local_now
from backend.runtime.ports import ProviderOperation


class IntervalsClient:
    def __init__(
        self,
        config: Config,
        *,
        request: Callable[..., Any],
        now: Callable[[], datetime] | None = None,
        operation: ProviderOperation | None = None,
    ):
        self.config = config
        self._now = now
        self._operation = operation or (lambda: nullcontext())
        self._own_athlete: tuple[str, str] | None = None
        self._api = IntervalsApiClient(
            api_key=self.config.intervals_api_key,
            request=lambda *args, **kwargs: request(*args, **kwargs),
        )

    def _get_now(self) -> datetime:
        if self._now is not None:
            return self._now()
        return local_now()

    def get(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        cancel_event: threading.Event | None = None,
    ) -> Any:
        if cancel_event is None:
            return self._api.get(path, params)
        return self._api.get(path, params, cancel_event=cancel_event)

    def get_paged_collection(
        self,
        path: str,
        params: dict[str, Any] | None,
        collection: str,
        page_size: int = 500,
        cancel_event: threading.Event | None = None,
    ) -> list[dict[str, Any]]:
        return self._api.get_paged_collection(
            path,
            params,
            collection,
            page_size=page_size,
            cancel_event=cancel_event,
        )

    def post(
        self, path: str, payload: Any, params: dict[str, Any] | None = None
    ) -> Any:
        return self._api.post(path, payload, params)

    def put(self, path: str, payload: Any, params: dict[str, Any] | None = None) -> Any:
        return self._api.put(path, payload, params)

    def delete(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return self._api.delete(path, params)

    def put_nutrition_totals(self, day: str, fields: dict[str, Any]) -> Any:
        """The one Intervals.icu write (#4867): a day's nutrition totals."""
        with self._operation():
            return self._api.put_nutrition_totals(
                self.config.intervals_athlete_id, day, fields
            )

    def list_custom_items(self) -> Any:
        """The athlete's custom items (fields, charts), read only."""
        athlete = quote(self.config.intervals_athlete_id, safe="")
        return self.get(f"/athlete/{athlete}/custom-item")

    def own_athlete_id(self) -> str:
        """The configured athlete's id as Intervals.icu spells it (#5146), read
        from the athlete record (only its ``id`` is kept): a configured ``0``
        or a differently written id resolves to the one its items carry."""
        configured = str(self.config.intervals_athlete_id).strip()
        if self._own_athlete is None or self._own_athlete[0] != configured:
            record = self.get(f"/athlete/{quote(configured, safe='')}")
            found = record.get("id") if isinstance(record, dict) else None
            if not isinstance(found, str) or found.strip() in {"", "0"}:
                raise AppError(502, "Invalid Intervals.icu athlete")
            self._own_athlete = (configured, found.strip())
        return self._own_athlete[1]

    def create_garmin_field(
        self, *, name: str, description: str, code: str, value_type: str
    ) -> dict[str, Any]:
        """Create one private ``Garmin...`` custom wellness field (#5132)."""
        athlete = self.own_athlete_id()
        with self._operation():
            return self._api.create_garmin_field(
                athlete,
                name=name,
                description=description,
                code=code,
                value_type=value_type,
            )

    def put_garmin_wellness(
        self, day: str, fields: dict[str, Any], registered: frozenset[str]
    ) -> Any:
        """A day's mirrored Garmin values in its own registered fields (#5132)."""
        with self._operation():
            return self._api.put_garmin_wellness(
                self.config.intervals_athlete_id, day, fields, registered
            )

    def local_today(self):
        return self._get_now().date()

    def list_events_window(
        self, *, oldest: str, newest: str, category: str | None, collection: str
    ) -> list[dict[str, Any]]:
        athlete = quote(self.config.intervals_athlete_id, safe="")
        params = {"oldest": oldest, "newest": newest}
        if category is not None:
            params["category"] = category
        return self.get_paged_collection(
            f"/athlete/{athlete}/events", params, collection
        )
