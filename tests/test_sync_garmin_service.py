"""Isolated Garmin synchronization lifecycle tests."""

from __future__ import annotations

import tempfile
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
from backend.providers.garmin import AFTER_NIGHT, HISTORY_READ_DAYS, WEIGHT_READ_DAYS
from backend.sync import garmin
from backend.sync.executor import GarminSyncJobOwner
from backend.sync.garmin import TRAINING_REFETCH_DAYS, WEIGHT_REFETCH_DAYS
from backend.sync.garmin_service import (
    GarminMorningRemoteReader,
    GarminRemoteReader,
    GarminSyncCoordination,
    GarminSyncLifecycleState,
    GarminSyncService,
    GarminSyncSource,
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
        daily_metrics_retry_due: bool = False,
        sdk_read_due: bool = False,
        known_activity_ids: frozenset[str] = frozenset(),
        body_battery_due: bool = False,
        weight_refetch_due: bool = False,
        training_refetch_due: bool = False,
    ) -> None:
        self.payload = payload or {}
        self._sdk_read_due = sdk_read_due
        self._body_battery_due = body_battery_due
        self._weight_refetch_due = weight_refetch_due
        self._training_refetch_due = training_refetch_due
        self._daily_metrics_due = daily_metrics_due
        self._daily_metrics_retry_due = daily_metrics_retry_due
        self._known_activity_ids = known_activity_ids

    def snapshot(self) -> dict:
        return self.payload

    def daily_metrics_due(self) -> bool:
        return self._daily_metrics_due

    def daily_metrics_retry_due(self) -> bool:
        return self._daily_metrics_retry_due

    def sdk_read_due(self) -> bool:
        return self._sdk_read_due

    def body_battery_reconciliation_due(self) -> bool:
        return self._body_battery_due

    def weight_refetch_due(self) -> bool:
        return self._weight_refetch_due

    def training_refetch_due(self) -> bool:
        return self._training_refetch_due

    def daily_training_batch(self) -> tuple[str, ...]:
        return ("2026-09-19", "2026-09-18")

    def known_activity_ids(self, days: int) -> frozenset[str]:
        return self._known_activity_ids

    def rated_activity_ids(self, days: int) -> frozenset[str]:
        return frozenset()

    def daily_families(self) -> dict:
        return {"food_logs": {"empty": 7, "on": "2026-09-19"}}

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
        known_activity_ids=None,
        rated_activity_ids=frozenset(),
        body_battery_reconcile_days=0,
        weight_days=WEIGHT_READ_DAYS,
        history_days=HISTORY_READ_DAYS,
        daily_training_days=(),
        daily_families=None,
    ):
        self.daily_families = daily_families
        self.arguments = (days, end_date, cancel_event, include_recovery)
        self.weight_days = weight_days
        self.history_days = history_days
        self.daily_training_days = daily_training_days
        self.daily_metrics = (include_daily_metrics, known_activity_ids)
        self.body_battery_days = body_battery_reconcile_days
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
        metric_export=None,
        activity_detail_backfill=None,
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
            metric_export=metric_export,
            activity_detail_backfill=activity_detail_backfill,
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

    def test_successful_current_sync_exports_and_reports_metrics(self):
        export = Mock(return_value={"exported": 2, "failed": 0, "conflicts": 1})
        result = self.make_service(metric_export=export).sync()
        export.assert_called_once_with()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["metric_export"]["exported"], 2)
        self.assertIn("2 Werte gesendet", self.writer.calls[-1][4])
        self.assertIn("1 Konflikte", self.writer.calls[-1][4])
        self.assertFalse(self.lock.locked())

    def test_export_failure_preserves_import_and_does_not_expose_error(self):
        export = Mock(side_effect=RuntimeError("PRIVATE-PROVIDER-PAYLOAD"))
        with self.assertLogs("intervals_coach", "WARNING") as logs:
            result = self.make_service(metric_export=export).sync()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["metric_export"]["failed"], 1)
        self.assertNotIn(
            "PRIVATE-PROVIDER-PAYLOAD", str(logs.output) + str(self.writer.calls)
        )
        self.assertFalse(self.lock.locked())

    def test_fixture_historical_and_partial_syncs_do_not_export(self):
        export = Mock()
        service = self.make_service(metric_export=export)
        service.sync(end_date=date(2026, 9, 20))
        export.assert_not_called()
        service = self.make_service(
            metric_export=export,
            fixture=_FixtureLoader(Path("fixture.json"), {"synced_at": "test"}),
        )
        service.sync()
        export.assert_not_called()
        state = _StateService()
        state.persist_payload = Mock(return_value={"status": "partial"})
        self.make_service(metric_export=export, state=state).sync()
        export.assert_not_called()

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
        # The stored skip state of the raw daily families reaches the read (#4800).
        self.assertEqual(
            self.remote.daily_families, {"food_logs": {"empty": 7, "on": "2026-09-19"}}
        )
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

    def test_current_refresh_reads_daily_metrics_only_when_due(self):
        known = frozenset({"101"})
        self.make_service(
            payload=_PayloadService(daily_metrics_due=False, known_activity_ids=known)
        ).sync(days=2)
        self.assertEqual(self.remote.daily_metrics, (False, known))

        self.make_service(payload=_PayloadService(daily_metrics_due=True)).sync(days=2)
        self.assertEqual(self.remote.daily_metrics, (True, None))
        # Any caller's first refresh of the day reads the reconciliation window.
        self.assertEqual(self.remote.arguments[:2], (7, None))

        self.make_service(
            payload=_PayloadService(
                daily_metrics_due=False, daily_metrics_retry_due=True
            )
        ).sync(days=2)
        self.assertEqual(self.remote.daily_metrics, (True, None))
        self.assertEqual(self.remote.arguments[:2], (2, None))

        self.make_service(payload=_PayloadService(daily_metrics_due=False)).sync(
            days=20, end_date=date(2026, 9, 1)
        )
        self.assertEqual(self.remote.daily_metrics, (True, None))

        # The athlete's own refresh (manual, Coach) reads the SDK-only parts too (#4765).
        for trigger, daily in (("manual", True), ("chat", True), ("background", False)):
            with patch(
                "backend.sync.garmin_service.operation_context",
                return_value={"trigger": trigger},
            ):
                self.make_service(
                    payload=_PayloadService(daily_metrics_due=False)
                ).sync(days=2)
            self.assertEqual(self.remote.daily_metrics[0], daily, trigger)

        # An app start never starts the SDK read, not even as the day's first run.
        with patch(
            "backend.sync.garmin_service.operation_context",
            return_value={"trigger": "startup"},
        ):
            self.make_service(payload=_PayloadService(daily_metrics_due=True)).sync(
                days=2
            )
        self.assertFalse(self.remote.daily_metrics[0])
        # ... and widens no window: the day's own run does that once.
        self.assertEqual(self.remote.arguments[:2], (2, None))

    def test_the_days_sdk_read_waits_for_the_night_until_eleven(self):
        # #4765: readiness and training status exist only once the watch synced the
        # night; before 11:00 the read waits for this run's sleep read, then it goes.
        def mode(hour, **due):
            self.make_service(
                payload=_PayloadService(**due),
                now=lambda: datetime(2026, 9, 20, hour, 0, tzinfo=UTC),
            ).sync(days=2)
            return self.remote.daily_metrics[0]

        self.assertEqual(mode(7, daily_metrics_due=True), AFTER_NIGHT)
        self.assertIs(mode(11, daily_metrics_due=True), True)
        # The window was reconciled by an earlier run; the SDK reads are still due.
        self.assertEqual(
            mode(8, daily_metrics_due=False, sdk_read_due=True), AFTER_NIGHT
        )
        self.assertFalse(mode(8, daily_metrics_due=False, sdk_read_due=False))
        # A retry and the athlete's own refresh do not wait.
        self.assertIs(
            mode(7, daily_metrics_due=False, daily_metrics_retry_due=True), True
        )

        # A read before tonight's night does not satisfy the day; from 11:00 it does.
        night = [
            {"dailySleepDTO": {"calendarDate": "2026-09-20", "sleepTimeSeconds": 9}}
        ]
        for hour, sleep, kept in ((7, [], False), (7, night, True), (11, [], True)):
            service = self.make_service(
                now=lambda hour=hour: datetime(2026, 9, 20, hour, 0, tzinfo=UTC)
            )
            payload = {"provider_sync": {"sdk_read_on": "2026-09-20"}, "sleep": sleep}
            service._confirm_sdk_read(payload)
            self.assertEqual("sdk_read_on" in payload["provider_sync"], kept)
        # The schedule queues the still-due read from 11:00.
        for hour, overdue in ((10, False), (11, True)):
            service = self.make_service(
                payload=_PayloadService(sdk_read_due=True),
                now=lambda hour=hour: datetime(2026, 9, 20, hour, 0, tzinfo=UTC),
            )
            self.assertEqual(service.sdk_read_overdue(), overdue)

    def test_body_battery_reconciles_the_recent_week_once_per_local_day(self):
        self.make_service(payload=_PayloadService(body_battery_due=True)).sync(days=2)
        self.assertEqual(self.remote.body_battery_days, 7)

        # Already reconciled on this local day.
        self.make_service(payload=_PayloadService(body_battery_due=False)).sync(days=2)
        self.assertEqual(self.remote.body_battery_days, 0)

        # A historical window is no current day to reconcile.
        self.make_service(payload=_PayloadService(body_battery_due=True)).sync(
            days=20, end_date=date(2026, 9, 1)
        )
        self.assertEqual(self.remote.body_battery_days, 0)

    def test_the_6_month_weigh_in_reread_runs_only_in_a_due_current_run(self):
        # #3718: the first current run reads 6 months of weigh-ins once.
        self.make_service(payload=_PayloadService(weight_refetch_due=True)).sync(days=2)
        self.assertEqual(self.remote.weight_days, WEIGHT_REFETCH_DAYS)

        self.make_service(payload=_PayloadService(weight_refetch_due=False)).sync(
            days=2
        )
        self.assertEqual(self.remote.weight_days, WEIGHT_READ_DAYS)

        # A historical window never re-reads the weigh-ins.
        self.make_service(payload=_PayloadService(weight_refetch_due=True)).sync(
            days=20, end_date=date(2026, 9, 1)
        )
        self.assertEqual(self.remote.weight_days, WEIGHT_READ_DAYS)

    def test_the_daily_training_batch_is_read_only_in_the_days_first_current_run(
        self,
    ):
        # #3729: the day-by-day re-read runs with the daily reconciliation.
        self.make_service(payload=_PayloadService(daily_metrics_due=True)).sync(days=2)
        self.assertEqual(self.remote.daily_training_days, ("2026-09-19", "2026-09-18"))

        self.make_service(payload=_PayloadService(daily_metrics_due=False)).sync(days=2)
        self.assertEqual(self.remote.daily_training_days, ())

        self.make_service(payload=_PayloadService(daily_metrics_due=True)).sync(
            days=20, end_date=date(2026, 9, 1)
        )
        self.assertEqual(self.remote.daily_training_days, ())

    def test_the_6_month_training_reread_runs_only_in_a_due_current_run(self):
        # #3729: the first current run reads 6 months of training history once.
        self.make_service(payload=_PayloadService(training_refetch_due=True)).sync(
            days=2
        )
        self.assertEqual(self.remote.history_days, TRAINING_REFETCH_DAYS)

        self.make_service(payload=_PayloadService(training_refetch_due=False)).sync(
            days=2
        )
        self.assertEqual(self.remote.history_days, HISTORY_READ_DAYS)

        self.make_service(payload=_PayloadService(training_refetch_due=True)).sync(
            days=20, end_date=date(2026, 9, 1)
        )
        self.assertEqual(self.remote.history_days, HISTORY_READ_DAYS)

    def test_backfill_runs_after_a_successful_remote_sync_and_reports_counts(self):
        counts = {"status": "completed", "fetched": 2, "empty": 0, "remaining": 0}
        backfill = Mock(return_value=counts)

        result = self.make_service(activity_detail_backfill=backfill).sync()

        backfill.assert_called_once()
        self.assertIsNone(backfill.call_args.args[0])
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["activity_details"], counts)
        self.assertIn("activity-details", [call[2] for call in self.writer.calls])
        self.assertEqual(self.writer.calls[-1][1:4], ("completed", "complete", 100))
        self.assertFalse(self.lock.locked())

    def test_a_partial_sync_loads_the_details_of_the_activities_it_stored(self):
        # #4755: new activities come with their details in the same run, whatever else
        # of the sync stayed partial; a failed sync stores nothing and loads nothing.
        counts = {"status": "completed", "fetched": 1}
        backfill = Mock(return_value=counts)
        partial = _StateService()
        partial.persist_payload = Mock(return_value={"status": "partial"})

        result = self.make_service(
            activity_detail_backfill=backfill, state=partial
        ).sync()

        backfill.assert_called_once()
        self.assertEqual(result["activity_details"], counts)
        failed = Mock(return_value={"status": "completed"})
        error = _StateService()
        error.persist_payload = Mock(return_value={"status": "error"})
        self.make_service(activity_detail_backfill=failed, state=error).sync()
        failed.assert_not_called()

    def test_details_retry_due_asks_the_detail_service(self):
        service = self.make_service()
        self.assertFalse(service.details_retry_due())
        service = self.make_service()
        service._activity_detail_retry_due = lambda: True
        self.assertTrue(service.details_retry_due())

    def test_backfill_is_skipped_for_fixture_historical_and_cancelled_syncs(
        self,
    ):
        backfill = Mock(return_value={"status": "completed"})
        self.make_service(
            activity_detail_backfill=backfill,
            fixture=_FixtureLoader(Path("fixture.json"), {"synced_at": "test"}),
        ).sync()
        self.make_service(activity_detail_backfill=backfill).sync(
            end_date=date(2026, 9, 20)
        )
        backfill.assert_not_called()

        event = threading.Event()

        class _CancellingRemote(_RemoteReader):
            def fetch(
                self,
                days,
                end_date,
                *,
                status,
                cancel_event=None,
                include_recovery=None,
                **daily_metrics,
            ):
                event.set()
                return super().fetch(
                    days,
                    end_date,
                    status=status,
                    cancel_event=cancel_event,
                    include_recovery=include_recovery,
                    **daily_metrics,
                )

        with self.assertRaises(AppError) as ctx:
            self.make_service(
                activity_detail_backfill=backfill, remote=_CancellingRemote()
            ).sync(cancel_event=event)
        self.assertEqual(ctx.exception.status, 499)
        backfill.assert_not_called()

    def test_cancel_during_the_backfill_ends_the_sync_as_cancelled(self):
        def cancelled_backfill(event):
            event.set()
            return {"status": "cancelled", "fetched": 0, "empty": 0, "remaining": 1}

        def raising_backfill(event):
            event.set()
            raise AppError(499, "synthetic", reason="chat_cancelled")

        for backfill in (cancelled_backfill, raising_backfill):
            with self.subTest(backfill=backfill.__name__):
                service = self.make_service(activity_detail_backfill=backfill)
                with self.assertRaises(AppError) as ctx:
                    service.sync(cancel_event=threading.Event())

                self.assertEqual(ctx.exception.status, 499)
                self.assertEqual(
                    self.writer.calls[-1][1:4], ("cancelled", "cancelled", 100)
                )
                self.assertNotIn("completed", [call[1] for call in self.writer.calls])
                self.assertFalse(self.lock.locked())

    def test_backfill_failure_keeps_the_sync_successful_and_hides_the_error(self):
        backfill = Mock(side_effect=RuntimeError("PRIVATE-PROVIDER-PAYLOAD"))

        with self.assertLogs("intervals_coach", "WARNING") as logs:
            result = self.make_service(activity_detail_backfill=backfill).sync()

        self.assertEqual(result["status"], "ok")
        self.assertNotIn("activity_details", result)
        self.assertIn("RuntimeError", logs.output[0])
        self.assertNotIn(
            "PRIVATE-PROVIDER-PAYLOAD",
            str(logs.output) + str(self.writer.calls) + str(result),
        )
        self.assertEqual(self.writer.calls[-1][1:4], ("completed", "complete", 100))
        self.assertFalse(self.lock.locked())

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
        morning_service = Mock()
        fixture_loader = Mock(path=Mock(return_value=None))
        owner = GarminSyncJobOwner(
            historical_sync=historical_sync,
            garmin_sync_service=garmin_service,
            morning_body_battery_service=morning_service,
            garmin_fixture_loader=fixture_loader,
            all_sync_days=3650,
        )

        owner.execute({"type": "refresh", "id": "refresh"}, {}, "scheduled")
        self.assertTrue(garmin_service.sync.call_args.kwargs["include_recovery"])

        owner.execute(
            {"type": "historical_backfill", "id": "backfill"}, {}, "historical"
        )
        self.assertFalse(garmin_service.sync.call_args.kwargs["include_recovery"])


class GarminMorningRemoteReaderTests(unittest.TestCase):
    def make_reader(self, config=None, factory=None, garmin_tokens=None):
        self.config = config or _config()
        self.factory = factory or Mock()
        self.client = Mock()
        self.factory.create.return_value = self.client
        self.profile = Mock()
        self.profile.get.return_value = {"timezone": "Europe/Berlin"}
        self.clock = Mock()
        self.clock.now.return_value = datetime(2026, 9, 4, 6, 0, tzinfo=UTC)
        self.diagnostic_capture = object()
        self.logger = Mock()
        return GarminMorningRemoteReader(
            self.config,
            self.factory,
            self.profile,
            self.clock,
            self.diagnostic_capture,
            self.logger,
            garmin_tokens=garmin_tokens,
        )

    def test_fetch_persists_tokens_even_when_the_read_fails(self):
        tokens = Mock()
        tokens.login_argument.return_value = '{"di_token": "synthetic"}'
        reader = self.make_reader(garmin_tokens=tokens)
        with (
            patch(
                "backend.sync.garmin_service.garmin_morning.fetch_morning_body_battery",
                side_effect=RuntimeError("read failed"),
            ) as fetch,
            self.assertRaises(RuntimeError),
        ):
            reader.fetch(date(2026, 9, 4))
        self.assertEqual(
            fetch.call_args.kwargs["tokenstore"], '{"di_token": "synthetic"}'
        )
        tokens.write_back.assert_called_once_with(
            self.client, '{"di_token": "synthetic"}'
        )

    def test_configuration_requires_available_client_and_email_or_tokenstore(self):
        factory = Mock()
        factory.available.return_value = True
        reader = self.make_reader(factory=factory)
        self.assertTrue(reader.configured())

        # An explicit disconnect stops credential logins until a new PWA login.
        tokens = Mock()
        tokens.connected.return_value = False
        tokens.disconnected.return_value = True
        self.assertFalse(
            self.make_reader(factory=factory, garmin_tokens=tokens).configured()
        )
        tokens.disconnected.return_value = False
        self.assertTrue(
            self.make_reader(factory=factory, garmin_tokens=tokens).configured()
        )

        with tempfile.TemporaryDirectory() as directory:
            missing_tokenstore = Path(directory) / "missing"
            factory.available.return_value = False
            reader = self.make_reader(
                config=_config(
                    garmin_email="", garmin_tokenstore=str(missing_tokenstore)
                ),
                factory=factory,
            )
            self.assertFalse(reader.configured())

            tokenstore = Path(directory) / "tokens"
            tokenstore.touch()
            factory.available.return_value = True
            reader = self.make_reader(
                config=_config(garmin_email="", garmin_tokenstore=str(tokenstore)),
                factory=factory,
            )
            self.assertTrue(reader.configured())

    def test_fetch_uses_current_profile_zone_and_redacted_operation_transport(self):
        reader = self.make_reader()
        expected = ({"sleep": True}, [{"value": 70}])
        with (
            patch(
                "backend.sync.garmin_service.garmin_morning.fetch_morning_body_battery",
                return_value=expected,
            ) as fetch,
            patch(
                "backend.sync.garmin_service.provider_http.external_call",
                return_value="safe-result",
            ) as external_call,
            patch(
                "backend.sync.garmin_service.operation_context",
                return_value={"operation_id": "op-1", "trigger": "manual"},
            ),
        ):
            result = reader.fetch(date(2026, 9, 4))
            self.assertEqual(result, expected)
            self.assertEqual(
                fetch.call_args.args[:2],
                (self.client, date(2026, 9, 4)),
            )
            self.assertEqual(
                fetch.call_args.kwargs["profile_timezone"], "Europe/Berlin"
            )
            self.assertEqual(fetch.call_args.kwargs["fallback_zone"], UTC)
            self.assertIs(fetch.call_args.kwargs["external_call"].__self__, reader)
            self.assertEqual(
                fetch.call_args.kwargs["sleep_bounds"].__module__,
                "backend.performance.morning_battery",
            )
            self.assertEqual(
                fetch.call_args.kwargs["external_call"](
                    "garmin", "morning_sleep", lambda: None, {"date": "2026-09-04"}
                ),
                "safe-result",
            )

        self.factory.create.assert_called_once_with(
            "athlete@example.invalid", "secret", return_on_mfa=True
        )
        self.profile.get.assert_called_once_with()
        external_call.assert_called_once()
        self.assertIs(
            external_call.call_args.kwargs["diagnostic_capture"],
            self.diagnostic_capture,
        )
        self.assertEqual(
            external_call.call_args.kwargs["operation_context"],
            {"operation_id": "op-1", "trigger": "manual"},
        )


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


if __name__ == "__main__":
    unittest.main()
