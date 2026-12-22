"""Complete Garmin read synchronization lifecycle."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import AbstractContextManager, nullcontext
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, TypeVar

from backend.canonical.section_items import merge_records
from backend.canonical.vocabulary import GARMIN_ID
from backend.config import Config
from backend.db.manager import DatabaseManager
from backend.errors import COACH_ABORTED_ERROR, AppError
from backend.providers import garmin as garmin_adapter
from backend.providers import http as provider_http
from backend.providers.garmin import (
    ExternalCall,
    GarminClientFactory,
    GarminCollectionOptions,
    collect_garmin_data,
)
from backend.providers.garmin_capability import (
    RATE_LIMITED,
    WELLNESS_BACKFILL_PREFIX,
    capability_failure_class,
)
from backend.providers.garmin_fields import GARMIN_EXTENDED_DATE_ALIASES
from backend.providers.garmin_personal import (
    PERSONAL_KEY_REJECTED_REASON,
    PERSONAL_PACER,
    CallCounter,
    CountedWrites,
    GarminPersonalClient,
    GarminTransportClient,
)
from backend.providers.garmin_wellness_history import (
    WellnessHistoryHooks,
    collect_wellness_history,
)
from backend.sync.garmin import (
    GARMIN_RECONCILIATION_DAYS,
)
from backend.sync.garmin_snapshot_writer import (
    DAYTIME_SOURCES,
    NUTRITION_SOURCES,
    GarminSnapshotWriter,
)
from backend.sync.gates import ProviderResyncGate
from backend.sync.observation import SyncOperationObserver, operation_context
from backend.sync.provider_table import GARMIN_NOT_CONFIGURED_MESSAGE
from backend.sync.refresh import sync_job_error_class
from backend.sync.state import last_sync_key
from backend.sync.status import SyncOperationStateWriter
from backend.sync.windows import split_date_windows

GARMIN_AUTOMATIC_SYNC_DAYS = 2
# An app start queues the full refresh only when the last success is older (#4765).
STARTUP_REFRESH_AFTER = timedelta(hours=2)

GARMIN_SYNC_LOCK = threading.Lock()


_Read = TypeVar("_Read")


def shared_garmin_sync_lock() -> threading.Lock:
    """Return the one lock shared by normal and morning Garmin reads."""
    return GARMIN_SYNC_LOCK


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


def _wellness_hooks(state: Any) -> WellnessHistoryHooks:
    """Hooks of the wellness backfill, with capability state under its own keys."""

    def failure(source: str, error: BaseException) -> None:
        state.record_capability_failure(WELLNESS_BACKFILL_PREFIX + source, error)

    return WellnessHistoryHooks(
        skippable=_skippable_history_error,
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
    ) -> None:
        self._on_call: CallCounter | None = None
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
        include_daily_metrics: bool = True,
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
        # Every read is a Personal API family: with a key, no SDK login (#4787).
        client, login_argument = self._authenticated_client(call_external)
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
                    rate_limit_until=self._state_service.rate_limit_until,
                ),
            )
        finally:
            # The login may already have refreshed the tokens; keep them even
            # when a later request fails.
            _persist_garmin_tokens(self._garmin_tokens, client, login_argument)
        self._raise_if_cancelled(cancel_event)
        return payload, windows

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
        client, login_argument = self._authenticated_client(call_external)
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

    def fetch_wellness_history(self, start: date, end: date) -> dict[str, Any]:
        """Read one wellness history window for the one-off backfill (#1730).

        Paused sources and their failures use their own capability state
        (``WELLNESS_BACKFILL_PREFIX``), so this walk cannot pause the hourly sync.
        """
        if not self.configured():
            raise AppError(503, GARMIN_NOT_CONFIGURED_MESSAGE, reason="not_configured")
        call_external = self._external_call(None)
        client, login_argument = self._authenticated_client(call_external)
        try:
            return collect_wellness_history(
                client,
                start,
                end,
                external_call=call_external,
                hooks=_wellness_hooks(self._state_service),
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
            return result

        return call_external

    def _authenticated_client(
        self,
        call_external: ExternalCall,
        *,
        for_write: bool = False,
        resume_only: bool = False,
    ) -> tuple[GarminTransportClient, str]:
        """Read through the Personal API; without a key through the logged-in SDK.

        Every read of a refresh is a Personal API family, so a key never logs the
        SDK in; the SDK serves the reads only when no key is set, and a failed
        login or a pending MFA then stops the run. A write (``for_write``) always
        logs the SDK in, key or not, because the Personal API cannot write (#4900).
        ``resume_only`` resumes the stored tokens and never logs in with the
        configured e-mail and password (the Intervals.icu mirror's reads, #5132).
        """
        personal = self.personal_client()
        login_argument = _garmin_login_argument(self._config, self._garmin_tokens)
        if personal is not None and not for_write:
            return GarminTransportClient(personal, None, self._on_call), login_argument
        sdk, mfa_status = garmin_adapter.authenticate_client(
            self._client_factory,
            None if resume_only else self._config.garmin_email or None,
            None if resume_only else self._config.garmin_password or None,
            login_argument,
            external_call=call_external,
            tokenstore_exists=_garmin_tokenstore_present(
                self._config, self._garmin_tokens
            ),
        )
        if mfa_status:
            self._logger.warning(
                "Garmin login requires MFA",
                extra={
                    "event": "garmin_mfa_required",
                    "context": {"service": GARMIN_ID, "operation": "login"},
                },
            )
            raise AppError(401, GARMIN_MFA_REQUIRED_MESSAGE)
        return GarminTransportClient(None, sdk, self._on_call), login_argument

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
                    snapshot[source] = merge_records(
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
            snapshot[source] = merge_records(records, existing)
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
        include_daily_metrics: bool = True,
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

    def running(self) -> bool:
        return self._coordination.running()

    def available(self) -> bool:
        return self._source.available()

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
        # the recent window. An app start neither widens the window nor counts as
        # the day's read: it would do the day's work twice (Gitar on #4772).
        startup = _trigger() == "startup"
        reconcile = (
            end_date is None
            and not startup
            and self._payload_service.daily_metrics_due()
        )
        if reconcile:
            days = max(days, GARMIN_RECONCILIATION_DAYS)
        payload, windows, source, historical_cursor = self._source.read(
            days,
            end_date,
            status=self._lifecycle_state.set_sync_status,
            cancel_event=cancel_event,
            include_recovery=include_recovery,
            include_daily_metrics=not startup,
        )
        self._raise_if_cancelled(cancel_event)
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
        self._operation_state_writer.write(
            operation_id,
            "completed",
            "complete",
            100,
            message,
        )
        self._lifecycle_state.record_sync_finished()
        return result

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
