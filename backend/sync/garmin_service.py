"""Complete Garmin read synchronization lifecycle."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Collection, Generator, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any, Protocol, TypeVar

from backend.athlete.profile import timezone_name
from backend.canonical.vocabulary import GARMIN_ID
from backend.config import Config
from backend.db.manager import DatabaseManager
from backend.errors import COACH_ABORTED_ERROR, AppError
from backend.performance import morning_battery as performance_morning_battery
from backend.providers import garmin as garmin_adapter
from backend.providers import garmin_morning
from backend.providers import http as provider_http
from backend.providers.garmin import (
    AFTER_NIGHT,
    GARMIN_DAILY_METRIC_SOURCES,
    HISTORY_READ_DAYS,
    WEIGHT_READ_DAYS,
    ExternalCall,
    GarminClientFactory,
    GarminCollectionOptions,
    collect_garmin_activity_detail,
    collect_garmin_data,
)
from backend.providers.garmin_capability import (
    RATE_LIMITED,
    WELLNESS_BACKFILL_PREFIX,
    capability_failure_class,
)
from backend.providers.garmin_fields import GARMIN_EXTENDED_DATE_ALIASES
from backend.providers.garmin_fit_history import (
    FileSink,
    FitTransportMissing,
    collect_activity_fit_files,
)
from backend.providers.garmin_morning import has_night
from backend.providers.garmin_personal import (
    PERSONAL_KEY_REJECTED_REASON,
    PERSONAL_PACER,
    CallCounter,
    CountedWrites,
    GarminPersonalClient,
    GarminTransportClient,
)
from backend.providers.garmin_rating_history import RatingReadHooks
from backend.providers.garmin_wellness_history import (
    WellnessHistoryHooks,
    collect_wellness_history,
)
from backend.sync.garmin import (
    GARMIN_RECONCILIATION_DAYS,
    TRAINING_REFETCH_DAYS,
    WEIGHT_REFETCH_DAYS,
    merge_training_answer,
)
from backend.sync.garmin_snapshot_writer import (
    ANALYSIS_SOURCES,
    DAYTIME_SOURCES,
    NUTRITION_SOURCES,
    GarminSnapshotWriter,
)
from backend.sync.gates import ProviderResyncGate
from backend.sync.metric_export import STATUS_KEY as METRIC_EXPORT_STATUS_KEY
from backend.sync.metric_export import automatic_export_message
from backend.sync.observation import SyncOperationObserver, operation_context
from backend.sync.provider_table import GARMIN_NOT_CONFIGURED_MESSAGE
from backend.sync.refresh import sync_job_error_class
from backend.sync.state import last_sync_key
from backend.sync.status import SyncOperationStateWriter
from backend.sync.windows import split_date_windows

GARMIN_AUTOMATIC_SYNC_DAYS = 2
# An app start queues the full refresh only when the last success is older (#4765).
STARTUP_REFRESH_AFTER = timedelta(hours=2)
# Refreshes the athlete asks for read everything, SDK included (#4765); the
# observer's trigger classes for the manual button and a Coach request.
EXPLICIT_TRIGGERS = frozenset({"manual", "chat"})
# The day's first SDK read waits for tonight's night until this athlete-local hour.
NIGHT_WAIT_UNTIL_HOUR = 11

GARMIN_SYNC_LOCK = threading.Lock()


_Read = TypeVar("_Read")


def _analysis_sources():
    return garmin_adapter.targeted_analysis_sources()


def shared_garmin_sync_lock() -> threading.Lock:
    """Return the one lock shared by normal and morning Garmin reads."""
    return GARMIN_SYNC_LOCK


class MorningBatteryRefresher(Protocol):
    """Refreshes the optional morning Body Battery, swallowing its failures."""

    def refresh(
        self,
        checkin_date: date | None = None,
        cancel_event: threading.Event | None = None,
    ) -> bool: ...


def refresh_morning_battery_after_sync(
    result: Mapping[str, Any],
    morning_battery: MorningBatteryRefresher,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Refresh the morning Body Battery once a Garmin sync stored new data.

    Queued and inline refreshes share this rule; a busy or failed run leaves
    the morning reading untouched. Returns ``False`` when a due Body Battery
    refresh failed, was busy, or was cancelled.
    """
    if result.get("status") not in {"ok", "partial"}:
        return True
    return morning_battery.refresh(cancel_event=cancel_event)


GARMIN_MFA_REQUIRED_MESSAGE = "Garmin verlangt MFA. Bitte Garmin in der Garmin-Karte unter Anbindungen neu verbinden."


def _garmin_login_argument(config: Config, garmin_tokens: Any | None) -> str:
    """Tokens from the database when stored, else the legacy file rules."""
    if garmin_tokens is not None:
        return garmin_tokens.login_argument()
    return config.garmin_tokenstore


def _garmin_sync_configured(config: Config, garmin_tokens: Any | None) -> bool:
    """Stored tokens, or credentials not blocked by an explicit disconnect.

    After a disconnect or privacy delete a credential login is never persisted,
    so falling back to it would run a full SSO login on every sync.
    """
    if _garmin_tokenstore_present(config, garmin_tokens):
        return True
    if garmin_tokens is not None and garmin_tokens.disconnected():
        return False
    return bool(config.garmin_email)


def _personal_client(
    config: Config,
    key_result: Callable[[bool], None] | None = None,
    on_call: CallCounter | None = None,
) -> GarminPersonalClient | None:
    """The official Personal API client when its key is configured."""
    key = str(getattr(config, "garmin_personal_api_key", "") or "").strip()
    if not key:
        return None
    return GarminPersonalClient(
        key, key_result=key_result, on_call=on_call, pacer=PERSONAL_PACER
    )


def _verify_personal_key(personal: GarminPersonalClient) -> None:
    """Exchange the key as an AppError the provider transport passes through."""
    try:
        personal.verify_key()
    except provider_http.ProviderHTTPError as error:
        if error.status in {401, 403}:
            raise AppError(
                401,
                "Der Garmin-Personal-API-Schlüssel wurde abgelehnt.",
                reason=PERSONAL_KEY_REJECTED_REASON,
            ) from None
        raise AppError(
            502,
            "Garmin Personal API nicht erreichbar.",
            upstream_status=error.status,
        ) from None
    except provider_http.ProviderInvalidResponse, OSError, ValueError:
        # No answer about the key: unreachable, timed out or no token returned.
        raise AppError(502, "Garmin Personal API nicht erreichbar.") from None


def _transient_login_failure(error: BaseException) -> str | None:
    """``RATE_LIMITED`` or ``unavailable`` for a login that failed without a rejection.

    The SDK classifies a failed login since 0.3.21 (#4379). The provider transport
    re-raises it with the SDK error as ``__cause__``, so the chain is searched. The
    SDK's transport raises a 401/403 as a connection error and the login then wraps
    it in an authentication error, so an authentication error ends the search.
    """
    if capability_failure_class(error) == RATE_LIMITED:
        return RATE_LIMITED
    link: BaseException | None = error
    for _ in range(5):
        if link is None:
            return None
        names = {c.__name__ for c in type(link).__mro__}
        if "GarminConnectAuthenticationError" in names:
            return None
        if "GarminConnectConnectionError" in names:
            return "unavailable"
        link = link.__cause__
    return None


def _stored_login_error(error: BaseException) -> AppError:
    """Only a rejected login needs a reconnect; a rate limit or an outage does not."""
    transient = _transient_login_failure(error)
    if transient == RATE_LIMITED:
        return AppError(
            429,
            "Garmin begrenzt die Anfragen. Bitte später erneut versuchen.",
            upstream_status=429,
        )
    if transient:
        return AppError(
            503,
            "Garmin ist derzeit nicht erreichbar. Bitte später erneut versuchen.",
            reason="upstream_unavailable",
        )
    return AppError(
        401, "Garmin-Anmeldung fehlgeschlagen.", reason="reconnect_required"
    )


def _skippable_history_error(error: BaseException) -> bool:
    """Only a client error or an unreadable answer may skip history; others retry."""
    return isinstance(error, (TypeError, ValueError)) or (
        sync_job_error_class(error) == "client_error"
    )


def _wellness_hooks(
    state: Any, needs_night: Callable[[str], bool]
) -> WellnessHistoryHooks:
    """Hooks of the wellness backfill, with capability state under its own keys."""

    def failure(source: str, error: BaseException) -> None:
        state.record_capability_failure(WELLNESS_BACKFILL_PREFIX + source, error)

    return WellnessHistoryHooks(
        skippable=_skippable_history_error,
        needs_night=needs_night,
        capability_allowed=lambda source: state.capability_allowed(
            WELLNESS_BACKFILL_PREFIX + source
        ),
        capability_failure=failure,
        capability_success=lambda source: state.record_capability_success(
            WELLNESS_BACKFILL_PREFIX + source
        ),
    )


def _trigger() -> str | None:
    """The observer's trigger class of the running operation."""
    return (operation_context() or {}).get("trigger")


def _garmin_tokenstore_present(config: Config, garmin_tokens: Any | None) -> bool:
    if garmin_tokens is not None:
        return garmin_tokens.connected()
    return Path(config.garmin_tokenstore).exists()


def _persist_garmin_tokens(
    garmin_tokens: Any | None, client: Any, login_argument: str
) -> None:
    """Store refreshed or first-imported tokens, even when collection failed."""
    if isinstance(client, GarminTransportClient):
        client = client.sdk
    if garmin_tokens is not None and client is not None:
        garmin_tokens.write_back(client, login_argument)


class GarminRemoteReader:
    """Authenticate and collect one bounded Garmin SDK snapshot."""

    def __init__(
        self,
        config: Config,
        client_factory: GarminClientFactory,
        state_service: Any,
        diagnostic_capture: Any,
        redactor: Callable[[str], str],
        logger: logging.Logger,
        utc_now: Callable[[], str],
        local_today: Callable[[], date],
        earliest_date: date,
        chunk_days: int,
        all_sync_days: int,
        garmin_tokens: Any | None = None,
        sleep_keys: Callable[[str, Any], None] | None = None,
    ) -> None:
        self._on_call: CallCounter | None = None
        self._sleep_keys = sleep_keys
        self._config = config
        self._client_factory = client_factory
        self._state_service = state_service
        self._diagnostic_capture = diagnostic_capture
        self._redactor = redactor
        self._logger = logger
        self._utc_now = utc_now
        self._local_today = local_today
        self._earliest_date = earliest_date
        self._chunk_days = chunk_days
        self._all_sync_days = all_sync_days
        self._garmin_tokens = garmin_tokens
        # One Personal API client per configured key, so its token (valid 24 h)
        # is exchanged once and reused by every run until it expires.
        self._personal_lock = threading.Lock()
        self._personal_cache: tuple[str, GarminPersonalClient] | None = None

    def counting(self, on_call: CallCounter) -> None:
        """Report each Garmin call of this reader's clients to ``on_call`` (#4765)."""
        self._on_call = on_call

    def counted_writes(self, sdk: Any) -> Any:
        """``sdk`` for a write session: each method call counts as a write (#4787)."""
        return CountedWrites(sdk, self._on_call)

    def available(self) -> bool:
        return self._client_factory.available() or self._personal_configured()

    def personal_client(self) -> GarminPersonalClient | None:
        """The cached Personal API client; a changed key builds a new one."""
        key = str(getattr(self._config, "garmin_personal_api_key", "") or "").strip()
        with self._personal_lock:
            cached = self._personal_cache
            if not key:
                self._personal_cache = None
                return None
            if cached is not None and cached[0] == key:
                return cached[1]
            client = _personal_client(
                self._config, self._record_key_result, self._on_call
            )
            self._personal_cache = None if client is None else (key, client)
            return client

    def configured(self) -> bool:
        return self._personal_configured() or self._sdk_configured()

    def _personal_configured(self) -> bool:
        return bool(str(self._config.garmin_personal_api_key or "").strip())

    def sdk_threshold_failure(self) -> dict[str, str] | None:
        """The failure freezing the Garmin thresholds; None without an SDK setup."""
        if not self._sdk_configured():
            return None
        return self._state_service.sdk_threshold_failure()

    def _sdk_configured(self) -> bool:
        return self._client_factory.available() and _garmin_sync_configured(
            self._config, self._garmin_tokens
        )

    def fetch(
        self,
        days: int,
        end_date: date | None,
        *,
        status: Callable[[str], None],
        cancel_event: threading.Event | None = None,
        include_recovery: bool | None = None,
        include_daily_metrics: bool | str = True,
        known_activity_ids: frozenset[str] | None = None,
        rated_activity_ids: frozenset[str] = frozenset(),
        body_battery_reconcile_days: int = 0,
        weight_days: int = WEIGHT_READ_DAYS,
        history_days: int = HISTORY_READ_DAYS,
        daily_training_days: tuple[str, ...] = (),
        daily_families: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], list[tuple[date, date]]]:
        today = end_date or self._local_today()
        windows = split_date_windows(
            days,
            end_date=today,
            earliest_date=self._earliest_date,
            chunk_days=self._chunk_days,
            all_days=self._all_sync_days,
        )
        call_external = self._external_call(cancel_event)
        # The SDK logs in when the run reads the SDK-only sources, not at each refresh.
        client, login_argument = self._authenticated_client(call_external, lazy=True)

        try:
            payload = collect_garmin_data(
                client,
                windows,
                start=windows[0][0],
                today=today,
                synced_at=self._utc_now(),
                external_call=call_external,
                redact=self._redactor,
                warn=self._warn,
                status=status,
                capability_allowed=self._state_service.capability_allowed,
                capability_failure=self._state_service.record_capability_failure,
                capability_success=self._state_service.record_capability_success,
                options=GarminCollectionOptions(
                    include_recovery=(
                        end_date is None and days != self._all_sync_days
                        if include_recovery is None
                        else include_recovery
                    ),
                    include_current_metrics=(
                        end_date is None and days != self._all_sync_days
                    ),
                    include_daily_metrics=include_daily_metrics,
                    known_activity_ids=known_activity_ids,
                    rated_activity_ids=rated_activity_ids,
                    body_battery_reconcile_days=body_battery_reconcile_days,
                    weight_days=weight_days,
                    history_days=history_days,
                    daily_training_days=daily_training_days,
                    daily_families=daily_families or {},
                    rate_limit_until=self._state_service.rate_limit_until,
                ),
            )
        finally:
            # The login may already have refreshed the tokens; keep them even
            # when a later request fails.
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)
        self._raise_if_cancelled(cancel_event)
        if "sdk_read_on" in payload["provider_sync"] and self._sdk_unavailable(client):
            # The SDK login failed or needs MFA: the SDK-only reads did not happen.
            # They are retried like a failed source, hourly at most three times a day;
            # the Personal API's daily reads stay done (#4765).
            payload["provider_sync"].update(
                daily_metrics_retry=list(GARMIN_DAILY_METRIC_SOURCES[:5]),
                daily_metrics_retry_other=True,
            )
        return payload, windows

    def _sdk_unavailable(self, client: Any) -> bool:
        """Whether an SDK login is set up but its attempt left this run's client
        without an SDK (a login no read asked for is no failed login)."""
        return (
            isinstance(client, GarminTransportClient)
            and client.sdk is None
            and not client.sdk_login_pending
            and self._sdk_configured()
        )

    def fetch_activity_details(
        self,
        provider_activity_ids: Sequence[str],
        *,
        strength_ids: Collection[str] = (),
        workout_ids: Collection[str] = (),
        sdk_parts: Mapping[str, Collection[str]] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> Generator[tuple[str, dict[str, Any]]]:
        """Collect the bounded detail sets of several Garmin activities.

        Activities in ``strength_ids`` also get their exercise sets, those in
        ``workout_ids`` the workouts they ran (#4797), and each key of ``sdk_parts``
        its raw SDK-only parts (#4801).

        One client is authenticated for the whole batch, and the Garmin tokens are
        persisted when the generator finishes or is closed early. A payload gets
        ``rate_limited: True`` when one of its parts hit a Garmin rate limit; the
        remaining parts of that activity are then skipped without a call. The
        generator returns without a payload once the cancel event is set.
        """
        call_external = self._external_call(cancel_event)
        client, login_argument = self._authenticated_client(call_external)
        rate_limit_hits: list[str] = []

        def record_failure(capability: str, error: BaseException) -> None:
            if sync_job_error_class(error) == "rate_limited":
                rate_limit_hits.append(capability)
            self._state_service.record_capability_failure(capability, error)

        def allowed(capability: str) -> bool:
            # After a 429, no further detail request is sent for this activity.
            return not rate_limit_hits and bool(
                self._state_service.capability_allowed(capability)
            )

        try:
            for provider_activity_id in provider_activity_ids:
                if cancel_event is not None and cancel_event.is_set():
                    return
                rate_limit_hits.clear()
                detail = collect_garmin_activity_detail(
                    client,
                    provider_activity_id,
                    external_call=call_external,
                    redact=self._redactor,
                    warn=self._warn,
                    capability_allowed=allowed,
                    capability_failure=record_failure,
                    capability_success=self._state_service.record_capability_success,
                    exercise_sets=provider_activity_id in strength_ids,
                    workouts=provider_activity_id in workout_ids,
                    sdk_parts=(sdk_parts or {}).get(provider_activity_id, ()),
                )
                if rate_limit_hits:
                    detail["rate_limited"] = True
                yield provider_activity_id, detail
        finally:
            # Keep refreshed tokens even when a detail request fails or the consumer stops early.
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)

    def fetch_activity_detail(
        self,
        provider_activity_id: str,
        *,
        strength: bool = False,
        workouts: bool = False,
        sdk_parts: Collection[str] = (),
        cancel_event: threading.Event | None = None,
    ) -> dict[str, Any]:
        """Collect the bounded detail sets of one Garmin activity."""
        details = self.fetch_activity_details(
            [provider_activity_id],
            strength_ids=(provider_activity_id,) if strength else (),
            workout_ids=(provider_activity_id,) if workouts else (),
            sdk_parts={provider_activity_id: sdk_parts},
            cancel_event=cancel_event,
        )
        try:
            item = next(details, None)
        finally:
            details.close()
        self._raise_if_cancelled(cancel_event)
        if item is None:
            raise RuntimeError("Garmin activity detail batch produced no payload.")
        return item[1]

    def rate_limit_until(self, sources: Sequence[str] | None = None) -> datetime | None:
        """Until when a Garmin rate limit keeps the reads (of ``sources``) waiting,
        or None (#4735)."""
        return self._state_service.rate_limit_until(sources)

    def fetch_nutrition_data(
        self, source: str, start: date, end: date
    ) -> tuple[list[dict[str, Any]], bool]:
        """Read only daily energy or body weight for a bounded nutrition range."""
        if source not in {"daily_stats", "weight"}:
            raise ValueError("Unsupported Garmin nutrition source")
        if not self.configured():
            raise AppError(503, GARMIN_NOT_CONFIGURED_MESSAGE, reason="not_configured")
        call_external = self._external_call(None)
        # Both sources are Personal API families: with a key, no SDK login (#4787).
        client, login_argument = self._authenticated_client(
            call_external, personal_only=True
        )
        try:
            try:
                return garmin_adapter.fetch_targeted_nutrition(
                    client, source, start, end, external_call=call_external
                )
            except NotImplementedError as exc:
                raise AppError(
                    503,
                    "Garmin-Daten für den Zeitraum sind nicht verfügbar.",
                    reason="not_supported",
                ) from exc
        finally:
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)

    def fetch_wellness_history(
        self, start: date, end: date, *, needs_night: Callable[[str], bool]
    ) -> dict[str, Any]:
        """Read one wellness history window for the one-off backfill (#1730).

        Paused sources and their failures use their own capability state
        (``WELLNESS_BACKFILL_PREFIX``), so this walk cannot pause the hourly sync.
        """
        if not self.configured():
            raise AppError(503, GARMIN_NOT_CONFIGURED_MESSAGE, reason="not_configured")
        call_external = self._external_call(None)
        client, login_argument = self._authenticated_client(
            call_external, personal_only=True
        )
        try:
            return collect_wellness_history(
                client,
                start,
                end,
                external_call=call_external,
                hooks=_wellness_hooks(self._state_service, needs_night),
            )
        finally:
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)

    def fetch_activity_files(
        self,
        activity_ids: Sequence[str],
        on_file: FileSink,
        on_skip: Callable[[str], None],
        guard: Callable[[], AbstractContextManager[Any]],
    ) -> None:
        """Download the FIT files of past activities for the stream backfill (#1763).

        The batch reads through the Personal API alone, with no SDK login. Raises
        ``FitTransportMissing`` without a Personal API key.
        """
        if not self.configured():
            raise AppError(503, GARMIN_NOT_CONFIGURED_MESSAGE, reason="not_configured")
        if not self._personal_configured():
            # The SDK has no file download: do not log in for nothing.
            raise FitTransportMissing
        call_external = self._external_call(None)
        client, login_argument = self._authenticated_client(
            call_external, personal_only=True
        )
        try:
            collect_activity_fit_files(
                client,
                activity_ids,
                on_file,
                on_skip,
                external_call=call_external,
                hooks=RatingReadHooks(
                    error_class=sync_job_error_class,
                    skippable=_skippable_history_error,
                    key_rejected=self._state_service.personal_key_rejected,
                    guard=guard,
                ),
            )
        finally:
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)

    def fetch_analysis_data(
        self, area: str, start: date, end: date
    ) -> tuple[dict[str, Any], dict[str, bool]]:
        """Read only the Garmin sources used by one Analyse subarea."""
        sources = _analysis_sources()
        if area not in sources or start > end or (end - start).days > 89:
            raise AppError(400, "Ungültiger Analyse-Aktualisierungsbereich.")
        if not self.configured():
            raise AppError(503, GARMIN_NOT_CONFIGURED_MESSAGE, reason="not_configured")
        call_external = self._external_call(None)
        client, login_argument = self._authenticated_client(call_external)
        try:
            return garmin_adapter.fetch_targeted_analysis(
                client,
                area,
                start,
                end,
                external_call=call_external,
                capability_allowed=self._state_service.capability_allowed,
                capability_failure=self._state_service.record_capability_failure,
                capability_success=self._state_service.record_capability_success,
                warn=self._warn,
            )
        finally:
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)

    def check_stored_login(self) -> None:
        """Verify the Personal API key, then the stored SDK tokens when connected.

        With a Personal API key, one fresh token exchange proves the key; the SDK
        login is checked only when SDK tokens are stored. The SDK never falls back
        to a credential login. It reports every rejection as one generic failure,
        so an SDK failure is raised as ``reconnect_required`` without claiming the
        exact cause.
        """
        tokens = self._garmin_tokens
        personal = self.personal_client()
        if personal is not None:
            self._check_personal_key(personal)
            # The accepted key starts without a pause from the rejected one.
            self._state_service.clear_capability_state()
            if tokens is None or not tokens.connected():
                return
        if tokens is None or not tokens.connected():
            raise AppError(
                401, "Garmin ist nicht angemeldet.", reason="reconnect_required"
            )
        if not self._client_factory.available():
            raise AppError(
                503, "Der Garmin-Client ist nicht verfügbar.", reason="check_unreadable"
            )
        login_argument = tokens.login_argument()
        try:
            client, mfa_status = garmin_adapter.authenticate_client(
                self._client_factory,
                None,
                None,
                login_argument,
                external_call=self._external_call(None),
                tokenstore_exists=True,
            )
        except Exception as exc:
            raise _stored_login_error(exc) from exc
        _persist_garmin_tokens(tokens, client, login_argument)
        if mfa_status:
            raise AppError(
                401, GARMIN_MFA_REQUIRED_MESSAGE, reason="reconnect_required"
            )
        self._state_service.clear_sdk_skipped()
        self._state_service.clear_capability_state()

    def _check_personal_key(self, personal: GarminPersonalClient) -> None:
        """Exchange the Personal API key once; a rejection names the key."""
        self._external_call(None)(
            GARMIN_ID,
            "personal_api_token",
            lambda: _verify_personal_key(personal),
            None,
        )

    def _external_call(self, cancel_event: threading.Event | None) -> ExternalCall:
        """Wrap SDK calls with the provider transport and cancellation checks."""

        def call_external(
            service: str,
            operation: str,
            call: Callable[[], Any],
            details: dict[str, Any] | None,
        ) -> Any:
            self._raise_if_cancelled(cancel_event)
            result = provider_http.external_call(
                service,
                operation,
                call,
                details,
                logger=self._logger,
                diagnostic_capture=self._diagnostic_capture,
                operation_context=operation_context(),
            )
            self._raise_if_cancelled(cancel_event)
            if self._sleep_keys is not None:
                self._sleep_keys(operation, result)
            return result

        return call_external

    def _authenticated_client(
        self,
        call_external: ExternalCall,
        *,
        personal_only: bool = False,
        lazy: bool = False,
    ) -> tuple[GarminTransportClient, str]:
        """Route Garmin reads through the Personal API and, if connected, the SDK.

        Without a Personal API key the SDK login is required and MFA stops before
        any collection. With a key, a failed SDK login or pending MFA only drops
        the SDK-only families; the Personal API families still sync.
        ``personal_only`` is for batches whose every family the Personal API
        serves: with a key they never log the SDK in, so they cannot record a
        skipped SDK either. ``lazy`` logs the SDK in only when a read needs it:
        the login reads the profile and the settings from Garmin (#4787).
        """
        personal = self.personal_client()
        login_argument = _garmin_login_argument(self._config, self._garmin_tokens)
        if personal is not None and (personal_only or not self._sdk_configured()):
            return (
                GarminTransportClient(personal, None, self._on_call),
                login_argument,
            )
        if lazy and personal is not None:
            return (
                GarminTransportClient(
                    personal,
                    None,
                    self._on_call,
                    sdk_login=lambda: self._login_sdk(
                        call_external, personal, login_argument
                    ),
                ),
                login_argument,
            )
        return (
            GarminTransportClient(
                personal,
                self._login_sdk(call_external, personal, login_argument),
                self._on_call,
            ),
            login_argument,
        )

    def _login_sdk(
        self,
        call_external: ExternalCall,
        personal: GarminPersonalClient | None,
        login_argument: str,
    ) -> Any | None:
        """The logged-in SDK, or None when only the Personal API serves the run (a
        failed login or a pending MFA); without a Personal API key those raise.
        ``login_argument`` is the token blob the run's write-back compares."""
        try:
            sdk, mfa_status = garmin_adapter.authenticate_client(
                self._client_factory,
                self._config.garmin_email or None,
                self._config.garmin_password or None,
                login_argument,
                external_call=call_external,
                tokenstore_exists=_garmin_tokenstore_present(
                    self._config, self._garmin_tokens
                ),
            )
        except Exception as error:
            # A cancelled run stops; only a failed login falls back to Personal.
            if personal is None or getattr(error, "reason", None) == "chat_cancelled":
                raise
            # An outage or a rate limit is no rejection: no card asks for a new login.
            transient = _transient_login_failure(error)
            if transient is None:
                self._log_sdk_skipped("login_failed")
            else:
                self._logger.warning(
                    "Garmin SDK login unavailable; reading Personal API families only",
                    extra={
                        "event": "garmin_sdk_login_transient",
                        "context": {"service": GARMIN_ID, "reason": transient},
                    },
                )
            return None
        if mfa_status:
            self._logger.warning(
                "Garmin login requires MFA",
                extra={
                    "event": "garmin_mfa_required",
                    "context": {"service": GARMIN_ID, "operation": "login"},
                },
            )
            if personal is None:
                raise AppError(401, GARMIN_MFA_REQUIRED_MESSAGE)
            self._log_sdk_skipped("mfa_required")
            return None
        self._state_service.clear_sdk_skipped()
        return sdk

    def _record_key_result(self, accepted: bool) -> None:
        """Keep whether Garmin accepted the Personal API key for the card."""
        try:
            self._state_service.record_personal_key_result(accepted)
        except Exception as error:  # noqa: BLE001 - a status write never fails a read
            self._logger.warning(
                "Garmin Personal API key state not stored",
                extra={
                    "event": "garmin_personal_key_state_failed",
                    "context": {"error_type": type(error).__name__},
                },
            )

    def _log_sdk_skipped(self, reason: str) -> None:
        self._logger.warning(
            "Garmin SDK unavailable; reading Personal API families only",
            extra={
                "event": "garmin_sdk_skipped",
                "context": {"service": GARMIN_ID, "reason": reason},
            },
        )
        self._state_service.record_sdk_skipped(reason)

    def _warn(self, source: str, _message: str, error: BaseException) -> None:
        self._logger.warning(
            "Garmin data request failed",
            extra={
                "event": "garmin_request_failed",
                "context": {"source": source},
            },
            exc_info=(type(error), error, error.__traceback__),
        )

    @staticmethod
    def _raise_if_cancelled(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise AppError(499, COACH_ABORTED_ERROR, reason="chat_cancelled")


class GarminTargetedRefreshService:
    """Refresh only the Garmin sources one nutrition or Analyse view uses."""

    def __init__(
        self,
        reader: GarminRemoteReader,
        database_manager: DatabaseManager,
        snapshot_writer: GarminSnapshotWriter,
        payload_service: Any,
        coordination: GarminSyncCoordination,
        utc_now: Callable[[], str],
        configured: Callable[[], bool],
    ) -> None:
        self._reader = reader
        self._database_manager = database_manager
        self._snapshot_writer = snapshot_writer
        self._payload_service = payload_service
        self._coordination = coordination
        self._utc_now = utc_now
        self._configured = configured

    def refresh_nutrition(self, source: str, start: date, end: date) -> dict[str, Any]:
        """Refresh daily energy or body measurements for nutrition views."""
        if source not in {"daily_stats", "weight"} or start > end:
            raise AppError(400, "Ungültiger Ernährungs-Aktualisierungsbereich.")

        def store(read: tuple[list[dict[str, Any]], bool]) -> dict[str, Any]:
            records, complete = read
            fetched_at = self._utc_now()
            if source == "weight" and not records:
                complete = False
            snapshot = self._payload_service.view(
                [source], start=start.isoformat(), end=end.isoformat()
            )
            self._apply_nutrition_refresh(
                snapshot, source, start, end, records, complete, fetched_at
            )
            return {
                "status": "ok" if complete else "partial",
                "source": "Garmin Connect",
                "data_source": source,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "records": len(records),
                "synced_at": fetched_at,
            }

        return self._gated_refresh(
            lambda: self._reader.fetch_nutrition_data(source, start, end), store, {}
        )

    def refresh_analysis(self, area: str, start: date, end: date) -> dict[str, Any]:
        """Refresh the Garmin endpoints used by one Analyse subarea."""
        if (
            area not in {"sessions", "load", "performance", "recovery"}
            or start > end
            or (end - start).days > 89
        ):
            raise AppError(400, "Ungültiger Analyse-Aktualisierungsbereich.")

        def store(read: tuple[dict[str, Any], dict[str, bool]]) -> dict[str, Any]:
            fetched, sources_complete = read
            fetched_at = self._utc_now()
            snapshot = self._payload_service.view(
                [source for source in fetched if source != "activities"],
                start=start.isoformat(),
                end=end.isoformat(),
            )
            complete = self._apply_analysis_refresh(
                snapshot, area, start, end, fetched, sources_complete, fetched_at
            )
            return {
                "status": "ok" if complete else "partial",
                "source": "Garmin Connect",
                "area": area,
                "start": start.isoformat(),
                "end": end.isoformat(),
                "sources": dict(sources_complete),
                "records": sum(
                    len(value) if isinstance(value, list) else 1
                    for value in fetched.values()
                ),
                "synced_at": fetched_at,
            }

        return self._gated_refresh(
            lambda: self._reader.fetch_analysis_data(area, start, end),
            store,
            {"area": area},
        )

    def _gated_refresh(
        self,
        read: Callable[[], _Read],
        store: Callable[[_Read], dict[str, Any]],
        partial: dict[str, Any],
    ) -> dict[str, Any]:
        """Read and store one bounded window under Garmin's shared gate.

        Busy answers 503; a missing setup or a failed read is a partial result
        with its reason, never the provider's error text. Store errors raise.
        """
        if not self._configured():
            return {"status": "partial", "reason": "not_configured", **partial}
        with self._coordination.operation():
            if not self._coordination.acquire():
                raise AppError(
                    503, "Garmin wird bereits aktualisiert.", reason="provider_busy"
                )
            try:
                try:
                    fetched = read()
                except AppError as exc:
                    if exc.reason in {
                        "not_configured",
                        "not_supported",
                        "library_unavailable",
                    }:
                        return {"status": "partial", "reason": exc.reason, **partial}
                    raise
                except Exception:  # noqa: BLE001 - provider errors stay out of HTTP responses
                    return self._with_rate_limit(
                        {
                            "status": "partial",
                            "reason": "provider_unavailable",
                            **partial,
                        }
                    )
                return self._with_rate_limit(store(fetched))
            finally:
                self._coordination.release()

    def _with_rate_limit(self, result: dict[str, Any]) -> dict[str, Any]:
        """A refresh that did not complete names the Garmin rate limit that holds
        the reads, with its end, so the view says why and when (#4735)."""
        if result.get("status") == "ok":
            return result
        # Only the sources that stayed incomplete count; a read that failed outright
        # names none, so the account-wide limit stands for it.
        incomplete = [
            name for name, done in (result.get("sources") or {}).items() if not done
        ]
        until = self._reader.rate_limit_until(incomplete or None)
        if until is None:
            return result
        return {**result, "rate_limited_until": until.isoformat()}

    def store_daytime(
        self, day: date, values: Mapping[str, list[dict[str, Any]]]
    ) -> list[str] | None:
        """Store the day's values that differ from the stored ones (#2303).

        Skipped while another Garmin read holds the coordination, then None
        (#4471); an unchanged answer writes nothing. Returns the stored sections.
        """
        with self._coordination.operation():
            if not self._coordination.acquire():
                return None
            try:
                snapshot = self._payload_service.view(
                    list(values), start=day.isoformat(), end=day.isoformat()
                )
                changed = {
                    source: rows
                    for source, rows in values.items()
                    if rows and rows != _day_rows(snapshot.get(source), day)
                }
                if not changed:
                    return []
                fetched_at = self._utc_now()
                for source, rows in changed.items():
                    snapshot[source] = garmin_morning.merge_garmin_records(
                        rows,
                        [
                            row
                            for row in snapshot.get(source) or []
                            if not _record_date_in_range(row, day, day)
                        ],
                    )
                if "daily_stats" in changed:
                    self._mark_nutrition_freshness(
                        snapshot, "daily_stats", day, day, True, fetched_at
                    )
                with self._database_manager.unit_of_work() as db:
                    self._snapshot_writer.write_refresh(
                        db,
                        fetched_at=fetched_at,
                        sections={source: snapshot[source] for source in changed},
                        view=snapshot,
                        windows=dict.fromkeys(changed, (day, day)),
                        allowed=DAYTIME_SOURCES,
                    )
                return sorted(changed)
            finally:
                self._coordination.release()

    def _apply_nutrition_refresh(
        self,
        snapshot: dict[str, Any],
        source: str,
        start: date,
        end: date,
        records: list[dict[str, Any]],
        complete: bool,
        fetched_at: str,
    ) -> None:
        existing = snapshot.get(source)
        if complete and source == "daily_stats":
            existing = [
                row
                for row in (existing if isinstance(existing, list) else [])
                if not _record_date_in_range(row, start, end)
            ]
        if source == "weight":
            snapshot[source] = garmin_adapter.merge_weight_snapshots(
                records, existing, window=(start, end) if complete else None
            )
        else:
            snapshot[source] = garmin_morning.merge_garmin_records(records, existing)
        self._mark_nutrition_freshness(
            snapshot, source, start, end, complete, fetched_at
        )
        snapshot.setdefault("provider_sync", {}).setdefault("nutrition", {})[source] = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "complete": complete,
        }
        with self._database_manager.unit_of_work() as db:
            self._snapshot_writer.write_refresh(
                db,
                fetched_at=fetched_at,
                sections={source: snapshot[source]},
                view=snapshot,
                windows={source: (start, end)} if complete else {},
                allowed=NUTRITION_SOURCES,
            )

    @staticmethod
    def _mark_nutrition_freshness(
        snapshot: dict[str, Any],
        source: str,
        start: date,
        end: date,
        complete: bool,
        fetched_at: str,
    ) -> None:
        freshness = "current" if complete else "partial"
        snapshot.setdefault("nutrition_refresh", {}).setdefault(source, {}).update(
            {
                (start + timedelta(days=offset)).isoformat(): {
                    "freshness": freshness,
                    "fetched_at": fetched_at,
                }
                for offset in range((end - start).days + 1)
            }
        )

    def _apply_analysis_refresh(
        self,
        snapshot: dict[str, Any],
        area: str,
        start: date,
        end: date,
        fetched: dict[str, Any],
        sources_complete: dict[str, bool],
        fetched_at: str,
    ) -> bool:
        """Merge and store the read; return whether every source was complete."""
        freshness = snapshot.setdefault("source_freshness", {})
        pagination = snapshot.setdefault("provider_sync", {}).setdefault(
            "pagination", {}
        )
        for source, is_complete in sources_complete.items():
            incoming = fetched.get(source)
            self._merge_analysis_source(
                snapshot, source, incoming, is_complete, start, end
            )
            self._record_analysis_source_status(
                freshness,
                pagination,
                source,
                incoming,
                is_complete,
                start,
                end,
                fetched_at,
            )
        complete = bool(sources_complete) and all(sources_complete.values())
        snapshot.setdefault("provider_sync", {}).setdefault("analysis", {})[area] = {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "complete": complete,
            "sources": dict(sources_complete),
            "fetched_at": fetched_at,
        }
        sections = {
            source: snapshot[source] if source != "activities" else incoming
            for source, incoming in fetched.items()
            if incoming is not None
        }
        windows = {
            source: (start, end)
            for source, complete in sources_complete.items()
            if complete and isinstance(fetched.get(source), list)
        }
        with self._database_manager.unit_of_work() as db:
            self._snapshot_writer.write_refresh(
                db,
                fetched_at=fetched_at,
                sections=sections,
                view=snapshot,
                windows=windows,
                allowed=ANALYSIS_SOURCES,
            )
        return complete

    @staticmethod
    def _merge_analysis_source(
        snapshot: dict[str, Any],
        source: str,
        incoming: Any,
        is_complete: bool,
        start: date,
        end: date,
    ) -> None:
        if incoming is None:
            return
        old = snapshot.get(source)
        if isinstance(incoming, list):
            previous = old if isinstance(old, list) else []
            if source == "weight":
                snapshot[source] = garmin_adapter.merge_weight_snapshots(
                    incoming, previous, window=(start, end) if is_complete else None
                )
                return
            retained = (
                [row for row in previous if not _record_date_in_range(row, start, end)]
                if is_complete
                else previous
            )
            snapshot[source] = garmin_morning.merge_garmin_records(incoming, retained)
        else:
            # A training history answer keeps the 6-month re-read's days
            # outside this read's span (#3756).
            merged = merge_training_answer(source, incoming, old)
            snapshot[source] = (
                merged
                if is_complete or not isinstance(old, dict)
                else {**old, **merged}
            )

    @staticmethod
    def _record_analysis_source_status(
        freshness: dict[str, Any],
        pagination: dict[str, Any],
        source: str,
        incoming: Any,
        is_complete: bool,
        start: date,
        end: date,
        fetched_at: str,
    ) -> None:
        previous = freshness.get(source, {})
        if incoming is None:
            freshness[source] = {**previous, "freshness": "stale"}
        else:
            freshness[source] = {
                **previous,
                "freshness": "current" if is_complete else "partial",
                "fetched_at": fetched_at,
                "window_start": start.isoformat(),
                "window_end": end.isoformat(),
            }
        pagination[source] = {
            **pagination.get(source, {}),
            "complete": is_complete,
            "records": len(incoming)
            if isinstance(incoming, list)
            else int(incoming is not None),
            "window_start": start.isoformat(),
            "window_end": end.isoformat(),
        }


def _day_rows(rows: Any, day: date) -> list[Any]:
    """The stored rows of one day, to compare with a fresh answer."""
    if not isinstance(rows, list):
        return []
    return [row for row in rows if _record_date_in_range(row, day, day)]


def _record_date_in_range(record: Any, start: date, end: date) -> bool:
    if not isinstance(record, dict):
        return False
    raw = next(
        (record.get(key) for key in GARMIN_EXTENDED_DATE_ALIASES if record.get(key)),
        None,
    )
    try:
        observed = date.fromisoformat(str(raw)[:10])
    except ValueError:
        return False
    return start <= observed <= end


class GarminMorningRemoteReader:
    """Read the current sleep window and Body Battery through Garmin."""

    def __init__(
        self,
        config: Config,
        client_factory: GarminClientFactory,
        profile_service: Any,
        athlete_clock: Any,
        diagnostic_capture: Any,
        logger: logging.Logger,
        garmin_tokens: Any | None = None,
        sleep_keys: Callable[[str, Any], None] | None = None,
        on_call: CallCounter | None = None,
    ) -> None:
        self._on_call = on_call
        self._sleep_keys = sleep_keys
        self._config = config
        self._client_factory = client_factory
        self._profile_service = profile_service
        self._athlete_clock = athlete_clock
        self._diagnostic_capture = diagnostic_capture
        self._logger = logger
        self._garmin_tokens = garmin_tokens

    def configured(self) -> bool:
        return _personal_client(self._config) is not None or (
            self._client_factory.available()
            and _garmin_sync_configured(self._config, self._garmin_tokens)
        )

    def fetch(self, checkin_date: date) -> tuple[Any, Any]:
        # Sleep and Body Battery are Personal API families; the SDK (and its
        # login) is used only without a Personal API key.
        personal = _personal_client(self._config, on_call=self._on_call)
        client: Any = (
            GarminTransportClient(personal, None, self._on_call)
            if personal is not None
            else self._client_factory.create(
                self._config.garmin_email or None,
                self._config.garmin_password or None,
                return_on_mfa=True,
            )
        )
        profile_timezone = timezone_name(self._profile_service.get().get("timezone"))
        fallback_zone = self._athlete_clock.now().tzinfo or UTC
        login_argument = _garmin_login_argument(self._config, self._garmin_tokens)
        try:
            return garmin_morning.fetch_morning_body_battery(
                client,
                checkin_date,
                tokenstore=login_argument,
                email_configured=bool(self._config.garmin_email),
                tokenstore_exists=_garmin_tokenstore_present(
                    self._config, self._garmin_tokens
                ),
                profile_timezone=profile_timezone,
                fallback_zone=fallback_zone,
                external_call=self._external_call,
                sleep_bounds=performance_morning_battery.sleep_bounds,
            )
        finally:
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)

    def _external_call(
        self,
        service: str,
        operation: str,
        callback: Callable[[], Any],
        details: dict[str, Any] | None,
    ) -> Any:
        result = provider_http.external_call(
            service,
            operation,
            callback,
            details,
            logger=self._logger,
            diagnostic_capture=self._diagnostic_capture,
            operation_context=operation_context(),
        )
        if self._sleep_keys is not None:
            self._sleep_keys(operation, result)
        return result


class GarminSyncSource:
    """Choose and read the configured fixture or authenticated Garmin source."""

    def __init__(
        self,
        fixture_loader: Any,
        remote_reader: GarminRemoteReader,
        earliest_date: date,
        local_today: Callable[[], date],
    ) -> None:
        self._fixture_loader = fixture_loader
        self._remote_reader = remote_reader
        self._earliest_date = earliest_date
        self._local_today = local_today

    def available(self) -> bool:
        return (
            self._fixture_loader.path() is not None or self._remote_reader.available()
        )

    def sdk_threshold_failure(self) -> dict[str, str] | None:
        """The SDK failure freezing Garmin thresholds; None in fixture mode."""
        if self._fixture_loader.path() is not None:
            return None
        return self._remote_reader.sdk_threshold_failure()

    def configured(self) -> bool:
        return (
            self._fixture_loader.path() is not None or self._remote_reader.configured()
        )

    def fixture_enabled(self) -> bool:
        return self._fixture_loader.path() is not None

    def read(
        self,
        days: int,
        end_date: date | None,
        *,
        status: Callable[[str], None],
        cancel_event: threading.Event | None,
        include_recovery: bool | None = None,
        include_daily_metrics: bool | str = True,
        known_activity_ids: frozenset[str] | None = None,
        rated_activity_ids: frozenset[str] = frozenset(),
        body_battery_reconcile_days: int = 0,
        weight_days: int = WEIGHT_READ_DAYS,
        history_days: int = HISTORY_READ_DAYS,
        daily_training_days: tuple[str, ...] = (),
        daily_families: Mapping[str, Any] | None = None,
    ) -> tuple[dict[str, Any], list[tuple[date, date]] | None, str | None, str]:
        if self.fixture_enabled():
            payload = self._fixture_loader.load(days)
            return payload, None, "fixture", self._earliest_date.isoformat()
        payload, windows = self._remote_reader.fetch(
            days,
            end_date,
            status=status,
            cancel_event=cancel_event,
            include_recovery=include_recovery,
            include_daily_metrics=include_daily_metrics,
            known_activity_ids=known_activity_ids,
            rated_activity_ids=rated_activity_ids,
            body_battery_reconcile_days=body_battery_reconcile_days,
            weight_days=weight_days,
            history_days=history_days,
            daily_training_days=daily_training_days,
            daily_families=daily_families,
        )
        return payload, windows, None, windows[0][0].isoformat()

    def fallback_end(
        self, source: str | None, windows: list[tuple[date, date]] | None
    ) -> date:
        if source == "fixture":
            return self._local_today()
        if windows is None:
            raise ValueError("Remote Garmin sync is missing its date windows.")
        return windows[-1][1]


class GarminSyncCoordination:
    """Own Garmin's shared operation gate, Morning lock, and wait policy."""

    def __init__(
        self,
        lock: Any = GARMIN_SYNC_LOCK,
        gate: ProviderResyncGate | None = None,
        *,
        monotonic: Callable[[], float] = time.monotonic,
        wait_seconds: float = 120.0,
    ) -> None:
        self._lock = lock
        self._gate = gate
        self._monotonic = monotonic
        self._wait_seconds = wait_seconds

    def running(self) -> bool:
        return self._lock.locked()

    def operation(self) -> AbstractContextManager[None]:
        return self._gate.operation() if self._gate is not None else nullcontext()

    def acquire(self, *, timeout: float | None = None) -> bool:
        if timeout is None:
            return self._lock.acquire(blocking=False)
        return self._lock.acquire(timeout=timeout)

    def release(self) -> None:
        self._lock.release()

    def wait_deadline(self) -> float:
        return self._monotonic() + self._wait_seconds

    def monotonic(self) -> float:
        return self._monotonic()


class GarminSyncLifecycleState:
    """Own durable lifecycle timestamps, visible status, and lifecycle logs."""

    def __init__(
        self,
        database_manager: Any,
        key_value_repository: Any,
        utc_now: Callable[[], str],
        logger: logging.Logger,
    ) -> None:
        self._database_manager = database_manager
        self._key_value_repository = key_value_repository
        self._utc_now = utc_now
        self._logger = logger

    def last_sync_at(self) -> str | None:
        return self._get(last_sync_key(GARMIN_ID))

    def set_sync_status(self, message: str) -> None:
        self._set("garmin_sync_status", message)

    def record_sync_started(self) -> None:
        self._set("sync_operation_started_at", self._utc_now())

    def record_sync_finished(self) -> None:
        self._set("sync_operation_finished_at", self._utc_now())

    def record_metric_export_status(self, message: str) -> None:
        self._set(METRIC_EXPORT_STATUS_KEY, f"{self._utc_now()}: {message}")

    def log_configuration_skip(self, reason: str) -> None:
        self._logger.warning(
            "External Garmin call skipped",
            extra={
                "event": "external_call_skipped",
                "context": {
                    "service": GARMIN_ID,
                    "operation": "sync",
                    "reason": reason,
                },
            },
        )

    def log_failure(self, reason: str, error: Exception) -> None:
        self._logger.error(
            "Garmin synchronization failed",
            extra={"event": "garmin_sync_failed", "context": {"reason": reason}},
            exc_info=(type(error), error, error.__traceback__),
        )

    def _get(self, key: str) -> str | None:
        with self._database_manager.unit_of_work() as db:
            return self._key_value_repository.get(db, key)

    def _set(self, key: str, value: str) -> None:
        with self._database_manager.unit_of_work() as db:
            self._key_value_repository.set(db, key, value)


def _log_backfill_failure(error: Exception) -> None:
    logging.getLogger("intervals_coach").warning(
        "Automatic Garmin activity detail backfill failed (%s)",
        type(error).__name__,
    )


class GarminSyncService:
    """Own fixture and remote Garmin synchronization from gate to cleanup."""

    def __init__(
        self,
        source: GarminSyncSource,
        payload_service: Any,
        state_service: Any,
        operation_state_writer: SyncOperationStateWriter,
        observer: SyncOperationObserver,
        coordination: GarminSyncCoordination,
        lifecycle_state: GarminSyncLifecycleState,
        metric_export: Callable[[], dict[str, Any] | None] | None = None,
        activity_detail_backfill: Callable[
            [threading.Event | None], dict[str, Any] | None
        ]
        | None = None,
        activity_detail_retry_due: Callable[[], bool] | None = None,
        last_success: Callable[[], datetime | None] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._source = source
        self._payload_service = payload_service
        self._state_service = state_service
        self._operation_state_writer = operation_state_writer
        self._observer = observer
        self._coordination = coordination
        self._lifecycle_state = lifecycle_state
        self._metric_export = metric_export
        self._activity_detail_backfill = activity_detail_backfill
        self._activity_detail_retry_due = activity_detail_retry_due
        self._last_success = last_success
        self._now = now

    def startup_refresh_due(self, change_due: Callable[[], bool]) -> bool:
        """Whether an app start queues the full Garmin refresh (#4765).

        Never while a rate limit holds the account. Otherwise when no refresh
        succeeded or the last one is over two hours old; within that window only
        when the cheap change check (``change_due``) finds something new.
        """
        if self._state_service.rate_limit_until() is not None:
            return False
        last = self._last_success() if self._last_success else None
        if last is None or self._now is None:
            return True
        now = self._now()
        if last.tzinfo is None:
            last = last.replace(tzinfo=now.tzinfo)
        if now - last > STARTUP_REFRESH_AFTER:
            return True
        return change_due()

    def details_retry_due(self) -> bool:
        """Whether new activities a rate limit left without details are due again (#4755)."""
        return bool(
            self._activity_detail_retry_due and self._activity_detail_retry_due()
        )

    def daily_metrics_retry_due(self) -> bool:
        """Whether a daily source that failed is read again now (#4765)."""
        return bool(self._payload_service.daily_metrics_retry_due())

    def running(self) -> bool:
        return self._coordination.running()

    def available(self) -> bool:
        return self._source.available()

    def sdk_threshold_failure(self) -> dict[str, str] | None:
        """The failure that freezes the Garmin thresholds, or None (#1768)."""
        return self._source.sdk_threshold_failure()

    def configured(self) -> bool:
        return self._source.configured()

    def state(self) -> dict[str, Any]:
        return self._payload_service.state()

    def view(
        self,
        sources: Iterable[str],
        *,
        start: str | None = None,
        end: str | None = None,
    ) -> dict[str, Any]:
        return self._payload_service.view(sources, start=start, end=end)

    def automatic_sync_days(self, minimum_days: int) -> int:
        return self._payload_service.automatic_sync_days(minimum_days)

    def automatic_sync_window(self, minimum_days: int) -> tuple[int, date | None]:
        return self._payload_service.automatic_sync_window(minimum_days)

    def awaited_run_status(
        self, days: int, end_date: date | None, synced_at: str | None
    ) -> str | None:
        return self._payload_service.awaited_run_status(days, end_date, synced_at)

    def sync(
        self,
        days: int = 30,
        operation_id: str | None = None,
        reason: str = "background",
        end_date: date | None = None,
        wait_for_existing: bool = False,
        cancel_event: threading.Event | None = None,
        include_recovery: bool | None = None,
    ) -> dict[str, Any]:
        with (
            self._observer.observe(GARMIN_ID, "data", reason, operation_id) as scope,
            self._coordination.operation(),
        ):
            result = self._sync_inner(
                days,
                operation_id or scope.operation_id,
                reason,
                end_date,
                wait_for_existing,
                cancel_event,
                include_recovery,
            )
            scope.result = result
            return result

    def _sync_inner(
        self,
        days: int,
        operation_id: str,
        reason: str,
        end_date: date | None,
        wait_for_existing: bool,
        cancel_event: threading.Event | None,
        include_recovery: bool | None,
    ) -> dict[str, Any]:
        fixture = self._source.fixture_enabled()
        if not self._source.available():
            self._configuration_error(
                "library_unavailable",
                "Die optionale Garmin-Bibliothek ist nicht installiert.",
                "Die optionale Garmin-Bibliothek ist nicht installiert. Für lokale "
                "Tests kann GARMIN_FIXTURE_PATH gesetzt werden.",
            )
        if not fixture and not self._source.configured():
            self._configuration_error(
                "not_configured",
                GARMIN_NOT_CONFIGURED_MESSAGE,
                GARMIN_NOT_CONFIGURED_MESSAGE,
                reason="not_configured",
            )

        self._raise_if_cancelled(cancel_event)
        if not self._coordination.acquire():
            if fixture or not wait_for_existing:
                return {"status": "already_running"}
            return self._wait_for_existing(cancel_event)
        try:
            return self._execute(
                days, operation_id, end_date, cancel_event, include_recovery
            )
        except Exception as error:
            self._record_failure(operation_id, reason, error)
            raise
        finally:
            try:
                self._lifecycle_state.set_sync_status("")
            finally:
                self._coordination.release()

    def _weight_days(self, end_date: date | None) -> int:
        """The weigh-in span of a run: 6 months once in a current run (#3718)."""
        if end_date is None and self._payload_service.weight_refetch_due():
            return WEIGHT_REFETCH_DAYS
        return WEIGHT_READ_DAYS

    def _history_days(self, end_date: date | None) -> int:
        """The training history span: 6 months once in a current run (#3729)."""
        if end_date is None and self._payload_service.training_refetch_due():
            return TRAINING_REFETCH_DAYS
        return HISTORY_READ_DAYS

    def _daily_training_days(self, reconcile: bool) -> tuple[str, ...]:
        """Once a day: up to 14 earlier days of the daily training values (#3729)."""
        return self._payload_service.daily_training_batch() if reconcile else ()

    def _body_battery_reconcile_days(self, end_date: date | None) -> int:
        """The Body Battery span of a current run: once per local day, else none."""
        if end_date is None and self._payload_service.body_battery_reconciliation_due():
            return GARMIN_RECONCILIATION_DAYS
        return 0

    def _confirm_sdk_read(self, payload: Any) -> None:
        """A SDK read before tonight's night (a manual refresh at dawn, a new activity)
        does not satisfy the day: it stays due until one sees the night, or from 11:00
        local (#4765)."""
        sync = payload.get("provider_sync") if isinstance(payload, dict) else None
        if not isinstance(sync, dict) or self._now is None:
            return
        now = self._now()
        if now.hour < NIGHT_WAIT_UNTIL_HOUR and not has_night(
            payload.get("sleep"), now.date()
        ):
            sync.pop("sdk_read_on", None)

    def sdk_read_overdue(self) -> bool:
        """Whether the day's SDK read is still due at or after 11:00 local, when it no
        longer waits for the night: the schedule queues the refresh (#4765)."""
        return (
            self._now is not None
            and self._now().hour >= NIGHT_WAIT_UNTIL_HOUR
            and self._payload_service.sdk_read_due()
        )

    def _daily_read_mode(self, end_date: date | None, reconcile: bool) -> bool | str:
        """Whether this refresh reads the daily metrics and the SDK-only reads (#4765).

        Always for a historical chunk (it reads no current metrics), the athlete's own
        refresh (manual or Coach) and a retry; never at an app start. The day's first
        read waits until this run's sleep read shows tonight's night (``AFTER_NIGHT``),
        and from 11:00 local does not wait any longer.
        """
        if end_date is not None:
            return True
        trigger = _trigger()
        if trigger == "startup":
            return False
        payload = self._payload_service
        if trigger in EXPLICIT_TRIGGERS or payload.daily_metrics_retry_due():
            return True
        if not (reconcile or payload.sdk_read_due()):
            return False
        late = self._now is None or self._now().hour >= NIGHT_WAIT_UNTIL_HOUR
        return True if late else AFTER_NIGHT

    def _execute(
        self,
        days: int,
        operation_id: str,
        end_date: date | None,
        cancel_event: threading.Event | None,
        include_recovery: bool | None,
    ) -> dict[str, Any]:
        self._lifecycle_state.record_sync_started()
        self._set_status(operation_id, "fetching", 10, "Garmin-Daten werden gelesen…")
        # The first current refresh of a local day, whoever starts it, reconciles
        # the recent window and reads the slowly changing metrics. Later runs read
        # them after a new activity or a failed source; historical windows never.
        # The SDK-only reads follow the same rule, and the athlete's own refresh
        # (manual or Coach) reads them too (#4765).
        # An app start neither widens the window nor reads the daily metrics: it would
        # do the day's work twice (Gitar on #4772).
        reconcile = (
            end_date is None
            and _trigger() != "startup"
            and self._payload_service.daily_metrics_due()
        )
        if reconcile:
            days = max(days, GARMIN_RECONCILIATION_DAYS)
        daily_metrics = self._daily_read_mode(end_date, reconcile)
        payload, windows, source, historical_cursor = self._source.read(
            days,
            end_date,
            status=self._lifecycle_state.set_sync_status,
            cancel_event=cancel_event,
            include_recovery=include_recovery,
            include_daily_metrics=daily_metrics,
            known_activity_ids=(
                None
                if daily_metrics is True
                else self._payload_service.known_activity_ids(days)
            ),
            rated_activity_ids=self._payload_service.rated_activity_ids(days),
            # Body Battery is read once per local day over the reconciliation span,
            # so a missed morning or a partial day total is replaced by the full one.
            body_battery_reconcile_days=self._body_battery_reconcile_days(end_date),
            weight_days=self._weight_days(end_date),
            history_days=self._history_days(end_date),
            daily_training_days=self._daily_training_days(reconcile),
            daily_families=self._payload_service.daily_families(),
        )
        self._raise_if_cancelled(cancel_event)
        self._confirm_sdk_read(payload)
        payload = (
            self._payload_service.prepare_fixture(payload)
            if source == "fixture"
            else self._payload_service.prepare_remote(payload)
        )
        fallback_end = self._source.fallback_end(source, windows)
        self._raise_if_cancelled(cancel_event)
        self._set_status(
            operation_id, "storing", 75, "Lokale Garmin-Daten werden aktualisiert…"
        )
        result = self._state_service.persist_payload(
            payload,
            end_date,
            fallback_end,
            source=source,
            historical_cursor=historical_cursor,
        )
        message = "Garmin-Synchronisierung abgeschlossen."
        if (
            self._metric_export is not None
            and source != "fixture"
            and end_date is None
            and result.get("status") == "ok"
            and not (cancel_event is not None and cancel_event.is_set())
        ):
            self._set_status(
                operation_id,
                "metric-export",
                90,
                "Werte werden mit Intervals.icu abgeglichen…",
            )
            try:
                receipt = self._metric_export()
                if receipt is not None:
                    result["metric_export"] = receipt
                    export_message = automatic_export_message(receipt)
                    self._lifecycle_state.record_metric_export_status(export_message)
                    message += f" {export_message}"
            except Exception as error:  # noqa: BLE001 - import remains successful; never expose provider errors
                logging.getLogger("intervals_coach").warning(
                    "Automatic metric export failed (%s)", type(error).__name__
                )
                result["metric_export"] = {"exported": 0, "conflicts": 0, "failed": 1}
                export_message = "Automatischer Messwert-Abgleich mit Intervals.icu fehlgeschlagen; erneuter Versuch beim nächsten Garmin-Sync."
                self._lifecycle_state.record_metric_export_status(export_message)
                message += f" {export_message}"
        if (
            self._activity_detail_backfill is not None
            and source != "fixture"
            and end_date is None
            # A partial sync stored the activities it read; their details come now too (#4755).
            and result.get("status") in {"ok", "partial"}
            and not (cancel_event is not None and cancel_event.is_set())
        ):
            self._backfill_activity_details(
                self._activity_detail_backfill, operation_id, cancel_event, result
            )
        self._operation_state_writer.write(
            operation_id,
            "completed",
            "complete",
            100,
            message,
        )
        self._lifecycle_state.record_sync_finished()
        return result

    def _backfill_activity_details(
        self,
        backfill: Callable[[threading.Event | None], dict[str, Any] | None],
        operation_id: str,
        cancel_event: threading.Event | None,
        result: dict[str, Any],
    ) -> None:
        self._set_status(
            operation_id,
            "activity-details",
            95,
            "Garmin-Aktivitätsdetails werden geladen…",
        )
        try:
            # Runs under the sync lock and gate held by this sync.
            counts = backfill(cancel_event)
            if counts is not None:
                result["activity_details"] = counts
        except AppError as error:
            if error.reason == "chat_cancelled":
                raise
            _log_backfill_failure(error)
        except Exception as error:  # noqa: BLE001 - the sync stays successful; never expose provider errors
            _log_backfill_failure(error)
        # A cancel during the backfill ends the sync as cancelled, not completed.
        self._raise_if_cancelled(cancel_event)

    def _set_status(
        self, operation_id: str, phase: str, progress: int, message: str
    ) -> None:
        self._lifecycle_state.set_sync_status(message)
        self._operation_state_writer.write(
            operation_id, "running", phase, progress, message
        )

    def _wait_for_existing(
        self, cancel_event: threading.Event | None
    ) -> dict[str, Any]:
        previous_sync_at = self._lifecycle_state.last_sync_at()
        deadline = self._coordination.wait_deadline()
        while self._coordination.monotonic() < deadline:
            self._raise_if_cancelled(cancel_event)
            remaining = max(0.05, min(1.0, deadline - self._coordination.monotonic()))
            if not self._coordination.acquire(timeout=remaining):
                continue
            try:
                current_sync_at = self._lifecycle_state.last_sync_at()
                if current_sync_at and current_sync_at != previous_sync_at:
                    return {
                        "status": "ok",
                        "waited_for_existing": True,
                        "synced_at": current_sync_at,
                    }
            finally:
                self._coordination.release()
            break
        raise AppError(
            503,
            "Die laufende Garmin-Synchronisierung konnte nicht abgeschlossen werden.",
            reason="provider_busy",
        )

    def _configuration_error(
        self,
        log_reason: str,
        stored_message: str,
        public_message: str,
        *,
        reason: str | None = None,
    ) -> None:
        self._lifecycle_state.log_configuration_skip(log_reason)
        self._state_service.persist_error(stored_message, "configuration")
        raise AppError(503, public_message, reason=reason)

    def _record_failure(self, operation_id: str, reason: str, error: Exception) -> None:
        if isinstance(error, AppError) and error.reason == "chat_cancelled":
            self._operation_state_writer.write(
                operation_id,
                "cancelled",
                "cancelled",
                100,
                "Garmin-Synchronisierung abgebrochen.",
            )
        else:
            self._state_service.persist_error(error)
            self._operation_state_writer.write(
                operation_id,
                "error",
                "error",
                100,
                "Garmin-Synchronisierung fehlgeschlagen.",
                str(error),
            )
            self._lifecycle_state.log_failure(reason, error)
        self._lifecycle_state.record_sync_finished()

    @staticmethod
    def _raise_if_cancelled(cancel_event: threading.Event | None) -> None:
        if cancel_event is not None and cancel_event.is_set():
            raise AppError(499, COACH_ABORTED_ERROR, reason="chat_cancelled")
