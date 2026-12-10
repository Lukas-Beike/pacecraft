"""Operating state of the Garmin Personal API key and the SDK login for the writes.

The Personal API key is renewed by hand in Garmin Connect Web, and Garmin does
not report its expiry, so the athlete enters the date with the key. The card
warns ahead of that date. No projection here carries the key, a token or an
error text.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from typing import Any, Final

from backend.provider_credentials import (
    GARMIN_TOKENSTORE_DISCONNECTED,
    GARMIN_TOKENSTORE_STATE_KEY,
    garmin_tokens_connected,
)

# Days before the entered expiry date from which the card warns.
PERSONAL_KEY_WARNING_DAYS: Final = 14
SDK_REQUIRED_MESSAGE: Final = (
    "Garmin-Körperwerte brauchen die Garmin-Anmeldung (SDK); "
    "die Personal API kann nicht schreiben."
)

KEY_VALID: Final = "valid"
KEY_EXPIRING: Final = "expiring"
KEY_EXPIRED: Final = "expired"
KEY_EXPIRY_MISSING: Final = "expiry_missing"
# Garmin refused the last key exchange; wins over every expiry state.
KEY_REJECTED: Final = "rejected"


def _expiry_date(value: object) -> date | None:
    try:
        return date.fromisoformat(str(value or "").strip())
    except ValueError:
        return None


def personal_key_state(
    config: Any, today: date, *, rejected: bool = False
) -> dict[str, Any]:
    """Project the key's configured flag and expiry without the key itself."""
    if not str(getattr(config, "garmin_personal_api_key", "") or "").strip():
        return {"configured": False}
    expires = _expiry_date(getattr(config, "garmin_personal_api_key_expires", ""))
    if expires is None:
        return {
            "configured": True,
            "state": KEY_REJECTED if rejected else KEY_EXPIRY_MISSING,
            "expires_on": None,
            "days_left": None,
        }
    days_left = (expires - today).days
    if rejected:
        state = KEY_REJECTED
    elif days_left < 0:
        state = KEY_EXPIRED
    elif days_left <= PERSONAL_KEY_WARNING_DAYS:
        state = KEY_EXPIRING
    else:
        state = KEY_VALID
    return {
        "configured": True,
        "state": state,
        "expires_on": expires.isoformat(),
        "days_left": days_left,
    }


def sdk_write_ready(config: Any, read_value: Callable[[str], str | None]) -> bool:
    """Whether the SDK login can write the body values to Garmin; the Personal
    API key cannot.

    True with stored tokens or credentials (not after a disconnect). A Garmin
    test file never writes.
    """
    if config.garmin_fixture_path:
        return False
    return garmin_tokens_connected(read_value, config.garmin_tokenstore) or (
        bool(config.garmin_email)
        and read_value(GARMIN_TOKENSTORE_STATE_KEY) != GARMIN_TOKENSTORE_DISCONNECTED
    )
