"""Authenticated local athlete PUT routes."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend import change_history
from backend.athlete.profile import ProfileService
from backend.errors import NOT_FOUND_ERROR, AppError
from backend.http_api.route_table import Access, Route, RouteRequest

SKINFOLDS_PATH = "/api/body/skinfolds"
WEIGHT_PATH = "/api/body/weight"
BODY_FAT_PATH = "/api/body/body-fat"


class AthletePutRoutes:
    """Dispatch athlete writes through their existing domain services.

    The entered weights and body fats are read here too, beside their writes
    (#3252, #3402).
    """

    def __init__(
        self,
        profile_service: Callable[[], ProfileService],
        database_manager: Callable[[], Any],
        skinfold_service: Callable[[], Any] | None = None,
        weight_service: Callable[[], Any] | None = None,
        body_fat_service: Callable[[], Any] | None = None,
    ) -> None:
        self._weight_service = weight_service
        self._body_fat_service = body_fat_service
        self._profile_service = profile_service
        self._database_manager = database_manager
        self._skinfold_service = skinfold_service

    def routes(self) -> list[Route]:
        routes = [
            Route("PUT", "/api/profile", Access.SESSION_CSRF, self._handle_profile)
        ]
        if self._skinfold_service is not None:
            routes += [
                Route(
                    "PUT",
                    SKINFOLDS_PATH,
                    Access.SESSION_CSRF,
                    self._save_skinfolds,
                    replayable=True,
                    # The local save is followed by the Garmin push in this
                    # request; one measurement per day, so a repeat sets the same.
                    replay_with_write=False,
                ),
                Route(
                    "PUT",
                    f"{SKINFOLDS_PATH}/remove",
                    Access.SESSION_CSRF,
                    self._remove_skinfolds,
                ),
            ]
        if self._weight_service is not None:
            routes += [
                Route("GET", WEIGHT_PATH, Access.SESSION, self._weights),
                Route(
                    "PUT",
                    WEIGHT_PATH,
                    Access.SESSION_CSRF,
                    self._save_weight,
                    replayable=True,
                    # The local save is followed by the Garmin push in this
                    # request; one value per day, so a repeat sets the same value.
                    replay_with_write=False,
                ),
                Route(
                    "PUT",
                    f"{WEIGHT_PATH}/remove",
                    Access.SESSION_CSRF,
                    self._remove_weight,
                ),
            ]
        if self._body_fat_service is not None:
            routes += [
                Route("GET", BODY_FAT_PATH, Access.SESSION, self._body_fats),
                Route(
                    "PUT",
                    BODY_FAT_PATH,
                    Access.SESSION_CSRF,
                    self._save_body_fat,
                    replayable=True,
                    # The local save is followed by the Garmin push in this
                    # request; one value per day, so a repeat sets the same value.
                    replay_with_write=False,
                ),
                Route(
                    "PUT",
                    f"{BODY_FAT_PATH}/remove",
                    Access.SESSION_CSRF,
                    self._remove_body_fat,
                ),
            ]
        return routes

    def _body_fats(self, handler: Any, _request: RouteRequest) -> None:
        """The body fats the athlete entered as a percentage, newest first.

        Request: no query, no body.

        Response: 200 with `entries` (every active one, each `date` and `pct`).

        Errors: none beyond the common ones.
        """
        self._send_entry(self._body_fat_service, handler, "read")

    def _save_body_fat(self, handler: Any, _request: RouteRequest) -> None:
        """Save one body fat percentage; one of the same day is replaced.

        Request: JSON body `{"date": "YYYY-MM-DD", "pct": number}`, 2 to 70 %
        (comma decimals allowed). The date must not be in the future. A repeated
        `Idempotency-Key` header (UUID) answers the stored result and writes
        nothing; the same key on another path answers 409.

        Response: 200 as `GET /api/body/body-fat`.

        Errors: 400 "Das Datum fehlt oder ist ungültig."; 400 "Das Datum darf
        nicht in der Zukunft liegen."; 400 "Der Körperfettanteil braucht einen
        Wert in %."; 400 "Der Körperfettanteil muss zwischen 2 und 70 %
        liegen.".
        """
        self._send_entry(self._body_fat_service, handler, "save")

    def _remove_body_fat(self, handler: Any, _request: RouteRequest) -> None:
        """Remove the entered body fat of one day.

        Request: JSON body `{"date": "YYYY-MM-DD", "confirmed": true}`.

        Response: 200 as `GET /api/body/body-fat`.

        Errors: 400 "Das Löschen eines Körperfettwerts muss bestätigt werden."
        unless `confirmed` is `true`; 400 "Das Datum fehlt oder ist ungültig.";
        404 "Für diesen Tag gibt es keinen eingetragenen Körperfettwert.".
        """
        self._send_entry(self._body_fat_service, handler, "remove")

    def _weights(self, handler: Any, _request: RouteRequest) -> None:
        """The weights the athlete entered by hand, newest first.

        Request: no query, no body.

        Response: 200 with `entries` (every active one, each `date` and `kg`).

        Errors: none beyond the common ones.
        """
        self._send_entry(self._weight_service, handler, "read")

    def _save_weight(self, handler: Any, _request: RouteRequest) -> None:
        """Save one weight the athlete entered; one of the same day is replaced.

        Request: JSON body `{"date": "YYYY-MM-DD", "kg": number}`, 30 to 300 kg
        (comma decimals allowed). The date must not be in the future. A repeated
        `Idempotency-Key` header (UUID) answers the stored result and writes
        nothing; the same key on another path answers 409.

        Response: 200 as `GET /api/body/weight`, plus `remote` (the Garmin
        Connect outcome, `running` while its push runs) and `remote_wahoo`
        (`running`, `off` or `pending`); the sync status follows a running push.

        Errors: 400 "Das Datum fehlt oder ist ungültig."; 400 "Das Datum darf
        nicht in der Zukunft liegen."; 400 "Das Gewicht braucht einen Wert in
        kg."; 400 "Das Gewicht muss zwischen 30 und 300 kg liegen.".
        """
        self._send_entry(self._weight_service, handler, "save")

    def _remove_weight(self, handler: Any, _request: RouteRequest) -> None:
        """Remove the entered weight of one day.

        Request: JSON body `{"date": "YYYY-MM-DD", "confirmed": true}`.

        Response: 200 as `GET /api/body/weight`.

        Errors: 400 "Das Löschen eines Gewichts muss bestätigt werden." unless
        `confirmed` is `true`; 400 "Das Datum fehlt oder ist ungültig."; 404
        "Für diesen Tag gibt es kein eingetragenes Gewicht.".
        """
        self._send_entry(self._weight_service, handler, "remove")

    @staticmethod
    def _send_entry(
        service: Callable[[], Any] | None, handler: Any, action: str
    ) -> None:
        if service is None:
            raise AppError(404, NOT_FOUND_ERROR)
        if action == "read":
            handler.send_json(200, service().read())
            return
        payload = handler.read_json()
        handler.send_json(200, getattr(service(), action)(payload))

    def _save_skinfolds(self, handler: Any, _request: RouteRequest) -> None:
        """Save one 3-site skinfold measurement; one of the same day is replaced.

        Request: JSON body `{"date": "YYYY-MM-DD", "folds_mm": {site: number or
        [number, ...]}}` with exactly the sites `chest`, `abdomen`, `thigh` (men)
        or `triceps`, `suprailiac`, `thigh` (women), each one to three readings of
        2 to 80 mm (comma decimals allowed); the site's value is their median
        (#3556).
        The date must not be in the future. A repeated `Idempotency-Key` header
        (UUID) answers the stored result and writes nothing; the same key on
        another path answers 409.

        Response: 200 as `GET /api/body/skinfolds`, plus `remote` (the Garmin
        Connect outcome).

        Errors: 400 "Das Messdatum fehlt oder ist ungültig."; 400 "Das Messdatum
        darf nicht in der Zukunft liegen."; 400 "Bitte genau drei Stellen messen:
        Brust, Bauch, Oberschenkel oder Trizeps, Hüfte, Oberschenkel."; 400 "Jede
        Hautfalte braucht einen Wert in mm."; 400 "Eine Hautfalte muss zwischen 2
        und 80 mm liegen.".
        """
        self._send_skinfolds(handler, "save")

    def _remove_skinfolds(self, handler: Any, _request: RouteRequest) -> None:
        """Remove the skinfold measurement of one day.

        Request: JSON body `{"date": "YYYY-MM-DD", "confirmed": true}`.

        Response: 200 as `GET /api/body/skinfolds`.

        Errors: 400 "Das Löschen einer Messung muss bestätigt werden." unless
        `confirmed` is `true`; 400 "Das Messdatum fehlt oder ist ungültig."; 404
        "Für diesen Tag gibt es keine Hautfaltenmessung.".
        """
        self._send_skinfolds(handler, "remove")

    def _send_skinfolds(self, handler: Any, action: str) -> None:
        if self._skinfold_service is None:
            raise AppError(404, NOT_FOUND_ERROR)
        payload = handler.read_json()
        service = self._skinfold_service()
        handler.send_json(200, getattr(service, action)(payload))

    def _handle_profile(self, handler: Any, _request: RouteRequest) -> None:
        """Patch only the submitted profile fields.

        Request: JSON object of profile fields; fields not sent keep their value,
        unknown keys are ignored, `null` clears a field, values are trimmed to 4000
        characters. Fields: `name`, `goals`, `height_cm` (50 to 250), `sex`
        (`male`, `female` or empty), `birth_year` (a whole year, 1920 to 2010),
        `coaching_style`, `timezone` (IANA name), `sleep_target_hours` (4 to
        12), `energy_goal` (`lose`,
        `hold`, `build` or empty) with `energy_goal_kcal` (whole kcal per day, 0
        to 1500, required for `lose` and `build`, empty for `hold`),
        `meals_training`, `meals_rest` (whole meals per day, 1 to 6) and
        `snacks_training`, `snacks_rest` (0 to 4) for meal plans (#5010; empty
        is not set), `meal_drafts` (`off` turns draft meals off, empty is on;
        the Coach cannot set it, #5085),
        `learned_everyday_checked` (`YYYY-MM-DD` the athlete took the learned
        everyday term over, or empty; the Coach cannot set it, #3577) and
        `preferred_source_body` (`garmin` or empty). `weight_kg` and
        `body_fat_pct` are no profile fields
        (#3640): Körper enters them (`/api/body/weight`, `/api/body/body-fat`,
        skinfolds); a sent value is ignored and the stored one stays as data.

        Response: 200 with the saved profile (every field as a string) and
        `change`, the undo reference of the save (`id`, `entity_type`, `action`,
        `after_hash`, and `detail` when the change has facts to show; #5024),
        null when nothing changed.

        Errors: 400 "Die Zeitzone muss eine gültige IANA-Zeitzone sein."; 400
        "Unbekannte bevorzugte Quelle; erlaubt: garmin oder leer."; 400
        "Unbekanntes Geschlecht; erlaubt: male, female oder leer."; 400 "Das
        Geburtsjahr muss zwischen 1920 und 2010 liegen."; 400 "Die Größe muss
        zwischen 50 und 250 cm liegen.", "Das Schlafziel muss zwischen 4 und 12
        Stunden liegen."; 400 `invalid_meal_count` for a count outside its range.
        """
        payload = handler.read_json()
        profile = self._profile_service()
        with (
            change_history.collect_changes() as changes,
            profile.mutation_coordinator,
            self._database_manager().unit_of_work(),
        ):
            result = profile.patch(payload)
        # The undo reference of the save, so a Körper dialog can offer
        # "Rückgängig" (#5024); none when nothing changed.
        handler.send_json(200, {**result, "change": changes[0] if changes else None})
