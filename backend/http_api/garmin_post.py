"""Garmin login routes: credentials, MFA code and disconnect (session and CSRF checked)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from backend.http_api.route_table import Access, Route, RouteRequest
from backend.sync.garmin_login import GarminLoginService

LOGIN_PATH = "/api/garmin/login"
MFA_PATH = "/api/garmin/login/mfa"
DISCONNECT_PATH = "/api/garmin/disconnect"


class GarminPostRoutes:
    """Authenticated Garmin commands. Request bodies are never echoed back."""

    def __init__(self, garmin_login: Callable[[], GarminLoginService]) -> None:
        self._garmin_login = garmin_login

    def routes(self) -> list[Route]:
        return [
            Route("POST", path, Access.SESSION_CSRF, self._handle)
            for path in (LOGIN_PATH, MFA_PATH, DISCONNECT_PATH)
        ]

    def _handle(self, handler: Any, request: RouteRequest) -> None:
        """Connect Garmin with credentials or an MFA code, or disconnect it.

        Request: `POST /api/garmin/login` takes `{"email": string, "password":
        string}`, each non-blank and at most 512 characters; the password is used
        once, never stored. `POST /api/garmin/login/mfa` takes `{"code": string}`
        of 4 to 10 digits. `POST /api/garmin/disconnect` reads no field (an empty
        object).

        Response: 200 `{"status", "connected", "source", "mfa_pending"}`. `status`
        is `connected` or `mfa_required` (login, the challenge stays pending for 10
        minutes until a code is submitted or a new login starts), `connected` (MFA)
        or `disconnected`. Disconnect deletes the stored Garmin tokens and discards
        a pending login; stored Garmin data is kept.

        Errors: 400 "Ungültige Garmin-Eingabe." for a missing, non-string, blank
        or too long `email`, `password` or `code`; 400 "Der MFA-Code ist ungültig.
        Bitte erneut eingeben." for a `code` that is not 4 to 10 digits. Login: 422
        "Garmin-Anmeldung fehlgeschlagen. Bitte E-Mail und Passwort prüfen." for
        rejected credentials, 502 "Garmin ist derzeit nicht erreichbar. Bitte
        später erneut versuchen." for any other Garmin failure, 502
        "Garmin-Tokens konnten nicht übernommen werden." when the tokens cannot be
        taken from the Garmin session. Login and MFA: 409 "Die Garmin-Anmeldung wurde
        inzwischen getrennt oder neu gestartet." when a disconnect or newer login
        superseded this one. MFA: 409 "Keine Garmin-Anmeldung mit MFA aktiv. Bitte erneut
        anmelden." without a pending login, 409 "Die MFA-Anmeldung ist abgelaufen.
        Bitte erneut anmelden." after expiry, 422 "Der MFA-Code ist ungültig.
        Bitte erneut eingeben." for a wrong code (the login stays pending), 409
        "Zu viele falsche MFA-Codes. Bitte die Garmin-Anmeldung neu starten." on
        the fifth wrong code, which discards it.
        """
        body = handler.read_json()
        service = self._garmin_login()
        if request.path == LOGIN_PATH:
            result = service.login(body)
        elif request.path == MFA_PATH:
            result = service.submit_mfa(body)
        else:
            result = service.disconnect()
        handler.send_json(200, result)


OWN_WORKOUTS_PATH = "/api/garmin/own-workouts"
OWN_WORKOUTS_CHECK_PATH = "/api/garmin/own-workouts/check"
OWN_WORKOUTS_CLEANUP_PATH = "/api/garmin/own-workouts/cleanup"
OWN_WORKOUTS_CANCEL_PATH = "/api/garmin/own-workouts/cancel"


class GarminOwnWorkoutRoutes:
    """The Garmin card's check and one-time clean-up of the app's own workouts
    (#4456): counts only, never workout ids or names."""

    def __init__(
        self,
        cleanup: Callable[[], Any],
        enqueue_refresh: Callable[[], dict[str, Any]],
        configured: Callable[[], bool],
    ) -> None:
        self._cleanup = cleanup
        self._enqueue_refresh = enqueue_refresh
        self._configured = configured

    def routes(self) -> list[Route]:
        return [
            Route("GET", OWN_WORKOUTS_PATH, Access.SESSION, self._view),
            Route("POST", OWN_WORKOUTS_CHECK_PATH, Access.SESSION_CSRF, self._check),
            Route(
                "POST", OWN_WORKOUTS_CLEANUP_PATH, Access.SESSION_CSRF, self._confirm
            ),
            Route("POST", OWN_WORKOUTS_CANCEL_PATH, Access.SESSION_CSRF, self._cancel),
        ]

    def _cancel(self, handler: Any, _request: RouteRequest) -> None:
        """Stop a running clean-up of the app's own Garmin workouts.

        Request: `POST /api/garmin/own-workouts/cancel`, no body.

        Response: 200 with the view of `GET /api/garmin/own-workouts`; the
        workouts not handled yet stay at Garmin and nothing is queued.

        Errors: none beyond the session and CSRF checks.
        """
        handler.send_json(200, self._cleanup().cancel())

    def _view(self, handler: Any, _request: RouteRequest) -> None:
        """The state of the app's own Garmin workouts for the Garmin card.

        Request: `GET /api/garmin/own-workouts`, no query.

        Response: 200 `{"status", "planned", "horizon_days", "check_id",
        "surplus", "counts", "intervals_copies", "done", "removed", "total"}`.
        `status` is `idle`, `checking` (a check waits for the next Garmin
        refresh), `preview` (a check younger than 24 hours found `surplus`
        workouts; `check_id` names it), `running` (`done` of `total` confirmed
        workouts handled) or `clean`. `counts` splits the surplus into
        `vergangen`, `doppelt` and `ohne_einheit`; `intervals_copies` counts
        workouts that look like Intervals.icu uploads of the same units.
        Without Garmin set up it answers only `{"status": "unconfigured"}` and
        the card hides the section (a refusal would log a browser error).

        Errors: none beyond the session check; it reads local state only.
        """
        if not self._configured():
            handler.send_json(200, {"status": "unconfigured"})
            return
        handler.send_json(200, self._cleanup().view())

    def _check(self, handler: Any, _request: RouteRequest) -> None:
        """Ask for a check of the app's own Garmin workouts.

        Request: `POST /api/garmin/own-workouts/check`, no body. It queues a
        Garmin refresh, after which the check reads Garmin; while a confirmed
        clean-up runs, the check follows it and never adds to it.

        Response: 202 with the view of `GET /api/garmin/own-workouts`.

        Errors: 409 `not_configured` when Garmin is not set up.
        """
        # An unconfigured Garmin refuses before the request is stored.
        self._enqueue_refresh()
        handler.send_json(202, self._cleanup().request_check())

    def _confirm(self, handler: Any, _request: RouteRequest) -> None:
        """Remove exactly the surplus workouts one check found.

        Request: `POST /api/garmin/own-workouts/cleanup` with `{"check_id":
        string}` from the view's `preview`.

        Response: 202 with the view (`running`); a Garmin refresh is queued and
        each refresh removes at most 20 until all are handled.

        Errors: 409 `garmin_cleanup_stale` "Diese Prüfung ist nicht mehr gültig;
        bitte neu prüfen." for another, older than 24 hours or empty check; 409
        `garmin_cleanup_running` "Die Bereinigung läuft noch." while one runs
        (one without progress for 24 hours gives way to a newer check); 409
        `not_configured` when Garmin is not set up.
        """
        body = handler.read_json()
        view = self._cleanup().confirm(
            body.get("check_id") if isinstance(body, dict) else None
        )
        self._enqueue_refresh()
        handler.send_json(202, view)
