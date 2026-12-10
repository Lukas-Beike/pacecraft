"""Read-only probes behind the explicit provider connection checks.

Each probe performs one bounded GET (Garmin: a token-only login) and returns
nothing; the caller classifies failures. Probes use no athlete data and never
write remotely. Open Food Facts has no probe: it needs no credentials.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from backend.config import Config
from backend.errors import AppError
from backend.providers.connection_checks import (
    MISCONFIGURED_REASON,
    SCOPE_MISSING_REASON,
    ProviderProbe,
    simple_probe,
)
from backend.providers.garmin_personal import PERSONAL_KEY_REJECTED_REASON


def _identity(*values: object) -> str:
    return "\x1f".join(str(value or "") for value in values)


def _intervals_check(current: Config, intervals_get: Callable[[str], Any]) -> None:
    athlete = quote(str(current.intervals_athlete_id).strip(), safe="")
    try:
        intervals_get(f"/athlete/{athlete}")
    except AppError as error:
        if error.upstream_status == 404:
            raise AppError(
                400, "Ungültige Konfiguration.", reason=MISCONFIGURED_REASON
            ) from error
        raise


def build_probes(
    *,
    config: Callable[[], Config],
    intervals_get: Callable[[str], Any],
    wahoo_status: Callable[[], dict[str, Any]],
    wahoo_user: Callable[[], Any],
    garmin_connected: Callable[[], bool],
    garmin_fingerprint: Callable[[], str],
    garmin_login: Callable[[], None],
) -> dict[str, ProviderProbe]:
    """Return the probes for the providers that support a safe explicit check."""

    def intervals() -> None:
        _intervals_check(config(), intervals_get)

    def wahoo() -> None:
        # The profile read needs user_read; a grant without it is still usable.
        if "user_read" not in str(wahoo_status().get("scope") or "").split():
            raise AppError(502, "Berechtigung fehlt.", reason=SCOPE_MISSING_REASON)
        wahoo_user()

    def personal_key() -> str:
        return str(getattr(config(), "garmin_personal_api_key", "") or "").strip()

    def garmin_identity(connected: bool) -> str:
        return _identity(connected, garmin_fingerprint(), personal_key())

    def garmin_check() -> str:
        # The login may rotate the stored token; report the identity that now holds.
        garmin_login()
        return garmin_identity(garmin_connected())

    def garmin_snapshot() -> tuple[bool, str]:
        # The Personal API key alone is a checkable Garmin connection.
        connected = garmin_connected()
        return connected or bool(personal_key()), garmin_identity(connected)

    def wahoo_snapshot() -> tuple[bool, str]:
        current = config()
        status = wahoo_status()
        return (
            bool(current.wahoo_configured and status.get("connected")),
            _identity(
                current.wahoo_client_id,
                current.wahoo_client_secret,
                status.get("connected_at"),
            ),
        )

    return {
        "intervals": simple_probe(
            configured=lambda: bool(
                str(config().intervals_api_key).strip()
                and str(config().intervals_athlete_id).strip()
            ),
            identity=lambda: _identity(
                config().intervals_api_key, config().intervals_athlete_id
            ),
            check=intervals,
            auth_hint="Anmeldung abgelehnt – API-Schlüssel und Athlete-ID prüfen",
        ),
        "garmin": ProviderProbe(
            snapshot=garmin_snapshot,
            check=garmin_check,
            auth_hint="Anmeldung fehlgeschlagen – später erneut prüfen oder neu anmelden",
            reason_hints={
                PERSONAL_KEY_REJECTED_REASON: (
                    "Personal-API-Schlüssel abgelehnt – in Garmin Connect Web "
                    "erneuern und in der Garmin-Karte unter API-Schlüssel speichern"
                )
            },
        ),
        "wahoo": ProviderProbe(
            snapshot=wahoo_snapshot,
            check=wahoo,
            auth_hint="Zugriff abgelehnt – Wahoo neu verbinden",
        ),
    }
