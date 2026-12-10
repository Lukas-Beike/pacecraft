"""Isolated Garmin synchronization lifecycle tests."""

from __future__ import annotations

import threading
import unittest
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch

from support import garmin_services, make_config

from backend.config import Config
from backend.errors import AppError
from backend.sync import garmin, garmin_wiring
from backend.sync.executor import GarminSyncJobOwner
from backend.sync.garmin_service import (
    GarminRemoteReader,
    GarminSyncCoordination,
    GarminSyncLifecycleState,
    GarminSyncService,
    GarminSyncSource,
    GarminTargetedRefreshService,
)


class _Database:
    @contextmanager
    def unit_of_work(self):
        yield object()


class _KeyValues:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    def get(self, _db, key: str) -> str | None:
        return self.values.get(key)

    def set(self, _db, key: str, value: str) -> None:
        self.values[key] = value


class _Scope:
    operation_id = "observed-operation"
    result = None


class _Observer:
    @contextmanager
    def observe(self, provider, area, reason, operation_id):
        self.arguments = (provider, area, reason, operation_id)
        scope = _Scope()
        yield scope
        self.result = scope.result


class _Gate:
    @contextmanager
    def operation(self):
        self.entered = True
        yield


class _FixtureLoader:
    def __init__(self, path: Path | None, payload: dict | None = None) -> None:
        self._path = path
        self.payload = payload or {}

    def path(self) -> Path | None:
        return self._path

    def load(self, days: int) -> dict:
        self.days = days
        return self.payload


class _PayloadService:
    def __init__(
        self,
        payload: dict | None = None,
        *,
        daily_metrics_due: bool = True,
        known_activity_ids: frozenset[str] = frozenset(),
    ) -> None:
        self.payload = payload or {}
        self._daily_metrics_due = daily_metrics_due
        self._known_activity_ids = known_activity_ids

    def snapshot(self) -> dict:
        return self.payload

    def daily_metrics_due(self) -> bool:
        return self._daily_metrics_due

    def known_activity_ids(self, days: int) -> frozenset[str]:
        return self._known_activity_ids

    def prepare_fixture(self, payload: dict) -> dict:
        self.prepared = ("fixture", payload)
        return payload

    def prepare_remote(self, payload: dict) -> dict:
        self.prepared = ("remote", payload)
        return payload


class _StateService:
    def __init__(self) -> None:
        self.errors = []
        self.held = None

    def rate_limit_until(self, sources=None):
        return self.held

    def persist_payload(self, payload, end_date, fallback_end, **kwargs):
        self.persisted = (payload, end_date, fallback_end, kwargs)
        return {"status": "ok", "synced_at": payload["synced_at"]}

    def persist_error(self, error, source="sync") -> None:
        self.errors.append((error, source))


class _Writer:
    def __init__(self) -> None:
        self.calls = []

    def write(self, *args) -> None:
        self.calls.append(args)


class _RemoteReader:
    def __init__(self, *, available=True, configured=True) -> None:
        self._available = available
        self._configured = configured

    def available(self) -> bool:
        return self._available

    def configured(self) -> bool:
        return self._configured

    def fetch(
        self,
        days,
        end_date,
        *,
        status,
        cancel_event=None,
        include_recovery=None,
        include_daily_metrics=True,
    ):
        self.arguments = (days, end_date, cancel_event, include_recovery)
        self.daily_metrics = include_daily_metrics
        status("Garmin: Zeitraum 1/1 wird synchronisiert…")
        return (
            {"synced_at": "2026-09-20T10:00:00+00:00", "activities": []},
            [(date(2026, 9, 1), date(2026, 9, 20))],
        )


def _config(**changes) -> Config:
    overrides: dict[str, Any] = {
        "intervals_athlete_id": "",
        "data_retention_days": 30,
        "garmin_email": "athlete@example.invalid",
        "garmin_password": "secret",
        "garmin_tokenstore": "missing-tokenstore",
    }
    overrides.update(changes)
    return make_config(**overrides)


class GarminSyncServiceTests(unittest.TestCase):
    def make_service(
        self,
        *,
        fixture: _FixtureLoader | None = None,
        remote: _RemoteReader | None = None,
        payload: _PayloadService | None = None,
        state: _StateService | None = None,
        lock: threading.Lock | None = None,
        wait_seconds: float = 0.1,
        local_today: Callable[[], date] | None = None,
        last_success=None,
        now=None,
    ):
        self.database = _Database()
        self.key_values = _KeyValues()
        self.fixture = fixture or _FixtureLoader(None)
        self.remote = remote or _RemoteReader()
        self.payload = payload or _PayloadService()
        self.state = state or _StateService()
        self.writer = _Writer()
        self.observer = _Observer()
        self.gate = _Gate()
        self.lock = lock or threading.Lock()
        self.lifecycle_state = GarminSyncLifecycleState(
            self.database,
            self.key_values,
            lambda: "2026-09-20T12:00:00+00:00",
            Mock(),
        )
        return GarminSyncService(
            GarminSyncSource(
                self.fixture,
                self.remote,
                date(2000, 1, 1),
                local_today or (lambda: date(2026, 9, 20)),
            ),
            self.payload,
            self.state,
            self.writer,
            self.observer,
            GarminSyncCoordination(
                self.lock,
                self.gate,
                wait_seconds=wait_seconds,
            ),
            self.lifecycle_state,
            last_success=last_success,
            now=now,
        )

    def test_an_app_start_refreshes_garmin_only_when_due(self):
        # #4765: a restart 10 minutes after a success asks the cheap change check only.
        now = datetime(2026, 9, 20, 12, 0, tzinfo=UTC)
        state = _StateService()

        def due(last, change=False):
            service = self.make_service(
                state=state, last_success=lambda: last, now=lambda: now
            )
            return service.startup_refresh_due(lambda: change)

        self.assertFalse(due(now - timedelta(minutes=10)))
        self.assertTrue(due(now - timedelta(minutes=10), change=True))
        self.assertTrue(due(now - timedelta(hours=3)))
        self.assertTrue(due(None))
        # A rate limit that holds the activity list wins over everything.
        state.held = now + timedelta(minutes=30)
        self.assertFalse(due(now - timedelta(hours=3), change=True))
        self.assertFalse(due(None))

    def test_fixture_flow_owns_status_persistence_and_cleanup(self):
        fixture_payload = {
            "synced_at": "2026-09-20T10:00:00+00:00",
            "activities": [],
        }
        service = self.make_service(
            fixture=_FixtureLoader(Path("fixture.json"), fixture_payload)
        )

        result = service.sync(days=14, operation_id="explicit", reason="manual")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.fixture.days, 14)
        self.assertEqual(self.payload.prepared, ("fixture", fixture_payload))
        self.assertEqual(
            self.state.persisted[1:],
            (
                None,
                date(2026, 9, 20),
                {"source": "fixture", "historical_cursor": "2000-01-01"},
            ),
        )
        self.assertEqual(self.writer.calls[-1][1:4], ("completed", "complete", 100))
        self.assertEqual(self.key_values.values["garmin_sync_status"], "")
        self.assertFalse(self.lock.locked())
        self.assertEqual(self.observer.result, result)

    def test_remote_flow_preserves_window_and_status_contract(self):
        service = self.make_service()
        end_date = date(2026, 9, 20)

        result = service.sync(days=20, end_date=end_date)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(self.remote.arguments, (20, end_date, None, None))
        self.assertEqual(self.payload.prepared[0], "remote")
        self.assertEqual(
            self.state.persisted[1:],
            (
                end_date,
                date(2026, 9, 20),
                {"source": None, "historical_cursor": "2026-09-01"},
            ),
        )
        self.assertEqual(self.key_values.values["garmin_sync_status"], "")

    def test_current_refresh_reconciles_the_recent_window_once_a_day(self):
        self.make_service(payload=_PayloadService(daily_metrics_due=False)).sync(days=2)
        self.assertEqual(self.remote.arguments[:2], (2, None))
        self.assertTrue(self.remote.daily_metrics)

        # Any caller's first refresh of the day reads the reconciliation window.
        self.make_service(payload=_PayloadService(daily_metrics_due=True)).sync(days=2)
        self.assertEqual(self.remote.arguments[:2], (7, None))

        # A historical window never widens.
        self.make_service(payload=_PayloadService(daily_metrics_due=True)).sync(
            days=20, end_date=date(2026, 9, 1)
        )
        self.assertEqual(self.remote.arguments[:2], (20, date(2026, 9, 1)))

        # An app start is not the day's read and widens no window: the day's own
        # run does that once.
        with patch(
            "backend.sync.garmin_service.operation_context",
            return_value={"trigger": "startup"},
        ):
            self.make_service(payload=_PayloadService(daily_metrics_due=True)).sync(
                days=2
            )
        self.assertFalse(self.remote.daily_metrics)
        self.assertEqual(self.remote.arguments[:2], (2, None))

    def test_fixture_fallback_end_uses_local_today_after_payload_preparation(self):
        for fixture_payload in (
            {
                "synced_at": "2026-08-01T10:00:00+00:00",
                "end": "2026-08-01",
                "activities": [],
            },
            {"synced_at": "2026-08-01T10:00:00+00:00", "activities": []},
        ):
            with self.subTest(fixture_payload=fixture_payload):
                sequence = []

                class TrackingPayload(_PayloadService):
                    def __init__(self, events):
                        super().__init__()
                        self.events = events

                    def prepare_fixture(self, payload):
                        self.events.append("prepare")
                        return payload

                def local_today(events=sequence):
                    events.append("local_today")
                    return date(2026, 9, 20)

                service = self.make_service(
                    fixture=_FixtureLoader(Path("fixture.json"), fixture_payload),
                    payload=TrackingPayload(sequence),
                    local_today=local_today,
                )

                service.sync()

                self.assertEqual(self.state.persisted[2], date(2026, 9, 20))
                self.assertEqual(sequence, ["prepare", "local_today"])

    def test_unavailable_and_unconfigured_remote_persist_configuration_error(self):
        for remote, expected in (
            (_RemoteReader(available=False), "Bibliothek"),
            # A-043: the message names the in-app login and the Personal API key.
            (_RemoteReader(available=True, configured=False), "Garmin Personal API"),
        ):
            with self.subTest(expected=expected):
                service = self.make_service(remote=remote)
                with self.assertRaises(AppError) as raised:
                    service.sync()
                self.assertEqual(raised.exception.status, 503)
                self.assertIn(expected, raised.exception.message)
                self.assertEqual(self.state.errors[0][1], "configuration")
                self.assertFalse(self.lock.locked())

    def test_lock_contention_and_cancellation_do_not_mutate_payload(self):
        held_lock = threading.Lock()
        held_lock.acquire()
        service = self.make_service(lock=held_lock)
        try:
            self.assertEqual(service.sync(), {"status": "already_running"})
        finally:
            held_lock.release()

        cancelled = threading.Event()
        cancelled.set()
        service = self.make_service()
        with self.assertRaises(AppError) as raised:
            service.sync(cancel_event=cancelled)
        self.assertEqual(raised.exception.reason, "chat_cancelled")
        self.assertFalse(hasattr(self.payload, "prepared"))

    def test_wait_for_existing_returns_the_completed_sync_without_refetching(self):
        lock = Mock()
        lock.acquire.side_effect = [False, True]
        service = self.make_service(lock=lock, wait_seconds=1)
        original_get = self.key_values.get
        sync_values = iter(("old", "new"))

        def get_value(db, key):
            return (
                next(sync_values)
                if key == "last_garmin_sync_at"
                else original_get(db, key)
            )

        with patch.object(self.key_values, "get", side_effect=get_value):
            result = service.sync(wait_for_existing=True)

        self.assertEqual(
            result,
            {"status": "ok", "waited_for_existing": True, "synced_at": "new"},
        )
        self.assertFalse(hasattr(self.remote, "arguments"))
        lock.release.assert_called_once_with()

    def test_failure_records_safe_state_and_releases_lock(self):
        class FailingPayload(_PayloadService):
            def prepare_remote(self, payload):
                raise RuntimeError("synthetic failure")

        service = self.make_service(payload=FailingPayload())

        with self.assertRaisesRegex(RuntimeError, "synthetic failure"):
            service.sync(reason="test")

        self.assertEqual(len(self.state.errors), 1)
        self.assertEqual(self.writer.calls[-1][1:4], ("error", "error", 100))
        self.assertEqual(self.key_values.values["garmin_sync_status"], "")
        self.assertFalse(self.lock.locked())

    def test_status_cleanup_failure_still_releases_the_shared_lock(self):
        service = self.make_service()
        set_status = self.lifecycle_state.set_sync_status

        def fail_cleanup(message):
            if message == "":
                raise RuntimeError("synthetic status cleanup failure")
            set_status(message)

        with (
            patch.object(
                self.lifecycle_state, "set_sync_status", side_effect=fail_cleanup
            ),
            self.assertRaisesRegex(RuntimeError, "status cleanup"),
        ):
            service.sync(reason="test")

        self.assertFalse(self.lock.locked())
        self.assertEqual(service.sync(reason="test")["status"], "ok")
        self.assertFalse(self.lock.locked())


class GarminRemoteReaderTests(unittest.TestCase):
    def make_reader(self, client_factory, state=None, garmin_tokens=None):
        self.state = state or Mock()
        return GarminRemoteReader(
            _config(),
            client_factory,
            self.state,
            Mock(),
            lambda value: value,
            Mock(),
            lambda: "2026-09-20T10:00:00+00:00",
            lambda: date(2026, 9, 20),
            date(2000, 1, 1),
            90,
            -1,
            garmin_tokens=garmin_tokens,
        )

    def test_tokens_are_persisted_with_the_login_argument_even_on_failure(self):
        client = Mock()
        client.login.return_value = (False, None)
        factory = Mock()
        factory.available.return_value = True
        factory.create.return_value = client
        tokens = Mock()
        tokens.login_argument.return_value = '{"di_token": "synthetic"}'
        reader = self.make_reader(factory, garmin_tokens=tokens)
        with (
            patch(
                "backend.sync.garmin_service.provider_http.external_call",
                side_effect=lambda _service, _operation, call, _details, **_kwargs: (
                    call()
                ),
            ),
            patch(
                "backend.sync.garmin_service.collect_garmin_data",
                side_effect=RuntimeError("collection failed"),
            ),
            self.assertRaises(RuntimeError),
        ):
            reader.fetch(1, None, status=Mock())
        client.login.assert_called_once_with('{"di_token": "synthetic"}')
        tokens.write_back.assert_called_once_with(client, '{"di_token": "synthetic"}')

    def _stored_login_reader(self, login, connected=True):
        client = Mock()
        client.login.side_effect = login
        factory = Mock()
        factory.create.return_value = client
        tokens = Mock()
        tokens.connected.return_value = connected
        tokens.login_argument.return_value = '{"di_token": "synthetic"}'
        return self.make_reader(factory, garmin_tokens=tokens), factory, client, tokens

    def _check(self, reader):
        with patch(
            "backend.sync.garmin_service.provider_http.external_call",
            side_effect=lambda _service, _operation, call, _details, **_kwargs: call(),
        ):
            return reader.check_stored_login()

    def test_stored_login_check_never_uses_credentials(self):
        reader, factory, client, tokens = self._stored_login_reader(
            lambda _argument: (False, None)
        )
        self._check(reader)
        factory.create.assert_called_once_with(None, None, return_on_mfa=True)
        client.login.assert_called_once_with('{"di_token": "synthetic"}')
        tokens.write_back.assert_called_once()

    def test_stored_login_check_without_tokens_makes_no_request(self):
        reader, factory, _client, _tokens = self._stored_login_reader(
            lambda _argument: (False, None), connected=False
        )
        with self.assertRaises(AppError) as context:
            self._check(reader)
        self.assertEqual(context.exception.reason, "reconnect_required")
        factory.create.assert_not_called()

    def test_stored_login_check_failure_and_mfa_hide_provider_text(self):
        secret = "synthetic-token-text"
        reader, _factory, _client, tokens = self._stored_login_reader(
            RuntimeError(secret)
        )
        with self.assertRaises(AppError) as context:
            self._check(reader)
        self.assertNotIn(secret, context.exception.message)
        self.assertEqual(context.exception.reason, "reconnect_required")
        tokens.write_back.assert_not_called()
        mfa_reader, *_ = self._stored_login_reader(lambda _argument: (True, None))
        with self.assertRaises(AppError) as context:
            self._check(mfa_reader)
        self.assertEqual(context.exception.reason, "reconnect_required")

    def test_reader_logs_in_and_collects_with_historical_options(self):
        client = Mock()
        client.login.return_value = (False, None)
        factory = Mock()
        factory.available.return_value = True
        factory.create.return_value = client
        reader = self.make_reader(factory)
        collected = {
            "synced_at": "2026-09-20T10:00:00+00:00",
            "provider_sync": {"pagination": {}},
        }

        with (
            patch(
                "backend.sync.garmin_service.provider_http.external_call",
                side_effect=lambda _service, _operation, call, _details, **_kwargs: (
                    call()
                ),
            ),
            patch(
                "backend.sync.garmin_service.collect_garmin_data",
                return_value=collected,
            ) as collect,
        ):
            payload, windows = reader.fetch(30, date(2026, 9, 20), status=Mock())

        self.assertIs(payload, collected)
        self.assertEqual(windows, [(date(2026, 8, 22), date(2026, 9, 20))])
        client.login.assert_called_once_with("missing-tokenstore")
        options = collect.call_args.kwargs["options"]
        self.assertFalse(options.include_recovery)
        self.assertFalse(options.include_current_metrics)

    def test_capped_catchup_can_include_recovery_with_an_explicit_end_date(self):
        client = Mock()
        client.login.return_value = (False, None)
        factory = Mock()
        factory.available.return_value = True
        factory.create.return_value = client
        reader = self.make_reader(factory)

        with (
            patch(
                "backend.sync.garmin_service.provider_http.external_call",
                side_effect=lambda _service, _operation, call, _details, **_kwargs: (
                    call()
                ),
            ),
            patch("backend.sync.garmin_service.collect_garmin_data") as collect,
        ):
            reader.fetch(
                90,
                date(2026, 6, 30),
                status=Mock(),
                include_recovery=True,
            )

        options = collect.call_args.kwargs["options"]
        self.assertTrue(options.include_recovery)
        self.assertFalse(options.include_current_metrics)

    def test_reader_mfa_and_cancellation_keep_collection_from_running(self):
        client = Mock()
        client.login.return_value = (True, None)
        factory = Mock()
        factory.available.return_value = True
        factory.create.return_value = client
        reader = self.make_reader(factory)
        with (
            patch(
                "backend.sync.garmin_service.provider_http.external_call",
                side_effect=lambda _service, _operation, call, _details, **_kwargs: (
                    call()
                ),
            ),
            patch("backend.sync.garmin_service.collect_garmin_data") as collect,
            self.assertRaises(AppError) as raised,
        ):
            reader.fetch(1, None, status=Mock())
        self.assertEqual(raised.exception.status, 401)
        collect.assert_not_called()

        cancelled = threading.Event()
        cancelled.set()
        client.login.return_value = (False, None)
        with (
            patch("backend.sync.garmin_service.provider_http.external_call") as call,
            self.assertRaises(AppError) as raised,
        ):
            reader.fetch(1, None, status=Mock(), cancel_event=cancelled)
        self.assertEqual(raised.exception.reason, "chat_cancelled")
        call.assert_not_called()


class GarminSyncJobOwnerTests(unittest.TestCase):
    def test_refresh_catchup_includes_recovery_but_historical_backfill_does_not(self):
        historical_sync = Mock()
        historical_sync.window.return_value = (90, date(2026, 6, 30))
        historical_sync.below_floor.return_value = None
        garmin_service = Mock(sync=Mock(return_value={"status": "partial"}))
        fixture_loader = Mock(path=Mock(return_value=None))
        owner = GarminSyncJobOwner(
            historical_sync=historical_sync,
            garmin_sync_service=garmin_service,
            garmin_fixture_loader=fixture_loader,
            all_sync_days=3650,
        )

        owner.execute({"type": "refresh", "id": "refresh"}, {}, "scheduled")
        self.assertTrue(garmin_service.sync.call_args.kwargs["include_recovery"])

        owner.execute(
            {"type": "historical_backfill", "id": "backfill"}, {}, "historical"
        )
        self.assertFalse(garmin_service.sync.call_args.kwargs["include_recovery"])


class GarminCheckFixtureTests(unittest.TestCase):
    def test_fixture_mode_never_reaches_the_sdk(self):
        loader = Mock()
        loader.path.return_value = "/synthetic/fixture.json"
        with (
            patch.object(garmin, "GarminFixtureLoader", return_value=loader),
            self.assertRaises(AppError) as context,
        ):
            garmin_services().check_stored_login()
        self.assertEqual(context.exception.reason, "check_unsupported")

    def test_assembly_factory_wires_targeted_service_and_disables_fixtures(
        self,
    ) -> None:
        fixture_loader = Mock()
        fixture_loader.path.return_value = "fixture.json"
        reader = Mock()
        reader.configured.return_value = True
        payloads = Mock()
        database = Mock()
        context = Mock()
        context.database.return_value = database
        with (
            patch.object(garmin, "GarminFixtureLoader", return_value=fixture_loader),
            patch.object(garmin_wiring, "GarminRemoteReader", return_value=reader),
            patch.object(garmin, "GarminPayloadService", return_value=payloads),
        ):
            service = garmin_services(context).targeted_refresh_service()

        self.assertIsInstance(service, GarminTargetedRefreshService)
        self.assertIs(service._database_manager, database)
        self.assertIs(service._reader, reader)
        self.assertIs(service._payload_service, payloads)
        self.assertFalse(service._configured())


if __name__ == "__main__":
    unittest.main()
