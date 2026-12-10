"""Concrete freshness sources for the built-in providers.

The sources reproduce the fallbacks the freshness projection used before it was
registry-driven: stored last-sync settings and provider signals that are not
key-value settings. ``backend.sync.freshness`` consumes them by provider id and
freshness area. Provider ids are the descriptor constants, so this module names
no provider as a string literal. Garmin is the one provider Pacecraft reads
(#4866).
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import Any

from backend.canonical.vocabulary import GARMIN_ID
from backend.sync.state import last_sync_key


@dataclass(frozen=True, slots=True)
class FreshnessInputs:
    """Inputs the freshness fallbacks read.

    ``signals`` carries provider-specific observations that are not stored as
    key-value settings, such as whether a provider's core error is present.
    """

    config: Any
    get_value: Callable[[str], Any]
    profile: Mapping[str, Any]
    signals: Mapping[str, Any]


@dataclass(frozen=True, slots=True)
class FreshnessSource:
    """Fallback timestamp, fallback error and configured predicate for one area."""

    fallback_at: Callable[[FreshnessInputs], Any]
    fallback_error: Callable[[FreshnessInputs], Any]
    configured: Callable[[FreshnessInputs], bool]


GARMIN_CORE_ERROR_SIGNAL = "garmin_has_core_error"
GARMIN_TOKENSTORE_SIGNAL = "garmin_tokenstore_exists"


def _garmin_configured(inputs: FreshnessInputs) -> bool:
    config = inputs.config
    return bool(
        config.garmin_fixture_path
        or config.garmin_email
        or config.garmin_personal_api_key
        or inputs.signals.get(GARMIN_TOKENSTORE_SIGNAL, False)
    )


_GARMIN_SOURCES: Mapping[str, FreshnessSource] = MappingProxyType(
    {
        "data": FreshnessSource(
            fallback_at=lambda inputs: inputs.get_value(last_sync_key(GARMIN_ID)),
            fallback_error=lambda inputs: inputs.signals.get(
                GARMIN_CORE_ERROR_SIGNAL, False
            ),
            configured=_garmin_configured,
        ),
    }
)

DEFAULT_FRESHNESS_SOURCES: Mapping[str, Mapping[str, FreshnessSource]] = (
    MappingProxyType({GARMIN_ID: _GARMIN_SOURCES})
)
