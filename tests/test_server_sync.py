"""Server integration tests for sync."""

import json
import signal
import sqlite3
import sys
import tempfile
import unittest
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from unittest.mock import Mock, patch

from garmin_support import read_garmin, save_garmin
from server_test_support import ServerTestCase, server
from support import (
    IntervalsRequestRecorder,
    RecordedIntervalsClient,
)

from backend.errors import AppError, SchemaRefusedError
from backend.http_api import server as http_server_module
from backend.http_api import wiring as http_wiring
from backend.http_api.static_assets import StaticAssetService
from backend.sync import executor as sync_executor
from backend.sync import garmin as garmin_sync
from backend.sync import garmin_service
from backend.sync import queue as sync_queue
from backend.sync import wiring as sync_wiring
from backend.sync import worker as sync_worker_runtime


class ServerSyncTests(ServerTestCase):
    def _prepare_remote_contract_fixture(self, include_competition=False):
        recorder = IntervalsRequestRecorder()
        client = RecordedIntervalsClient(recorder)
        server.PLANNING_DATA.workout_library().create_local_entry(
            {
                "sport": "Ride",
                "name": "Contract fixture",
                "description": "- 30m Z2",
                "duration_minutes": 30,
                "target": "POWER",
                "rationale": "Test",
            }
        )
        if include_competition:
            server.PLANNING_DATA.competition().save(
                {
                    "name": "Contract race",
                    "event_date": (
                        server.ATHLETE_CLOCK.now().date() + timedelta(days=30)
                    ).isoformat(),
                    "sport": "Cycling",
                }
            )
        return recorder, client

    def _prepare_competition_contract_fixture(self):
        recorder = IntervalsRequestRecorder()
        client = RecordedIntervalsClient(recorder)
        server.PLANNING_DATA.competition().save(
            {
                "name": "Competition contract",
                "event_date": (
                    server.ATHLETE_CLOCK.now().date() + timedelta(days=30)
                ).isoformat(),
                "sport": "Cycling",
            }
        )
        return recorder, client

    def test_a_wrong_app_password_stops_startup_with_one_plain_reason(self):
        # A key that does not open the database showed only the driver's
        # traceback (#2912); nothing starts and no secret reaches the log.
        sentinel = "sentinel-app-password-2912"
        config = replace(server.CONFIG_HOLDER.value, app_password=sentinel)
        wrong_key = (
            "Die Datenbank lässt sich mit diesem App-Passwort nicht öffnen: "
            "Das Passwort passt nicht, oder die Datei ist beschädigt. "
            "Die Datenbank wurde nicht verändert."
        )
        unreadable = {"reason": "database_unreadable", "error_class": "DatabaseError"}
        # A refused schema crash-looped as a traceback with nothing counted (#3927).
        schema = "Die Datenbankversion wird von diesem Release nicht unterstützt."
        for error, refused, context, message in (
            (
                sqlite3.DatabaseError("file is not a database"),
                True,
                unreadable,
                wrong_key,
            ),
            (
                sqlite3.DatabaseError("database disk image is malformed"),
                False,
                None,
                None,
            ),
            (
                SchemaRefusedError(schema),
                True,
                {"reason": "schema_unsupported"},
                schema,
            ),
        ):
            with (
                self.subTest(error=repr(error)),
                patch.object(server.observability, "configure_logging"),
                patch.object(server.CONFIG_HOLDER, "value", config),
                patch.object(
                    server.app_config,
                    "security_configuration_error",
                    return_value=None,
                ),
                patch.object(server, "initialise_database", side_effect=error),
                patch.object(http_server_module, "CoachHTTPServer") as http_server,
                self.assertLogs(server.LOGGER, "DEBUG") as logs,
                self.assertRaises(
                    SystemExit if refused else sqlite3.DatabaseError
                ) as raised,
            ):
                server.main()
            http_server.assert_not_called()
            critical = [r for r in logs.records if r.levelname == "CRITICAL"]
            if not refused:
                self.assertEqual([], critical)
                continue
            self.assertEqual(1, len(critical))
            self.assertEqual("secure_startup_refused", critical[0].event)
            self.assertEqual(context, critical[0].context)
            self.assertEqual(message, raised.exception.code)
            for text in (
                *logs.output,
                str(critical[0].__dict__),
                str(raised.exception),
            ):
                self.assertNotIn(sentinel, text)
                self.assertNotIn("file is not a database", text)

    def test_startup_explicitly_recovers_jobs_before_starting_workers(self):
        order = []
        http_server = Mock()
        http_server_factory = Mock(return_value=http_server)
        startup_scheduler = Mock()
        daily_loop_factory = Mock()
        with (
            patch.object(server.observability, "configure_logging"),
            patch.object(
                server.app_config, "security_configuration_error", return_value=None
            ),
            patch.object(
                server,
                "initialise_database",
                side_effect=lambda: order.append("schema"),
            ),
            patch.object(
                sync_queue.SyncJobQueueService,
                "resume_interrupted",
                side_effect=lambda: order.append("sync-recovery"),
            ),
            patch.object(http_server_module, "CoachHTTPServer", http_server_factory),
            patch.object(
                sync_worker_runtime.SyncJobWorker,
                "start",
                side_effect=lambda _worker: order.append("sync-worker"),
                autospec=True,
            ),
            patch.object(sync_worker_runtime.SyncJobWorker, "stop") as sync_stop,
            patch.object(sync_worker_runtime.SyncJobWorker, "join") as sync_join,
            patch.object(
                server,
                "SYNC_SCHEDULERS",
                replace(
                    server.SYNC_SCHEDULERS,
                    startup_scheduler=startup_scheduler,
                    daily_loop=daily_loop_factory,
                ),
            ),
            patch.object(server.threading, "Thread") as thread_factory,
            patch.object(server.signal, "signal") as install_signal_handler,
            patch.object(server.DIAGNOSTIC_CAPTURE, "close") as capture_close,
            patch.object(server.DIAGNOSTIC_CAPTURE, "flush") as capture_flush,
        ):
            startup_scheduler.return_value.schedule.side_effect = lambda: order.append(
                "startup-sync"
            )
            daily_loop = Mock()
            daily_loop_factory.return_value = daily_loop
            shutdown = []
            for name, step in (
                ("server-close", http_server.server_close),
                ("capture-close", capture_close),
                ("daily-join", thread_factory.return_value.join),
                ("sync-join", sync_join),
                ("capture-flush", capture_flush),
            ):
                step.side_effect = lambda *_args, name=name, **_kwargs: shutdown.append(
                    name
                )
            server.main()
        install_signal_handler.assert_called_once_with(
            signal.SIGTERM, signal.default_int_handler
        )
        # Pending diagnostics are written before the workers are joined and once more
        # after them, inside Docker's stop grace period.
        self.assertEqual(
            shutdown,
            [
                "server-close",
                "capture-close",
                "daily-join",
                "sync-join",
                "capture-flush",
            ],
        )
        http_server_factory.assert_called_once()
        address, handler_class = http_server_factory.call_args.args
        self.assertEqual(address, ("0.0.0.0", server.CONFIG_HOLDER.value.port))
        self.assertTrue(issubclass(handler_class, BaseHTTPRequestHandler))
        self.assertIsInstance(handler_class.static_asset_service, StaticAssetService)
        self.assertEqual(
            handler_class.static_asset_service._targets["index.html"],
            server.PUBLIC_DIR / "index.html",
        )
        thread_factory.assert_called_once_with(target=daily_loop.run, daemon=True)
        # The startup jobs are written on this thread before any worker starts (#2287).
        self.assertEqual(
            order, ["schema", "sync-recovery", "startup-sync", "sync-worker"]
        )
        daily_loop.stop.assert_called_once_with()
        http_server.server_close.assert_called_once_with()
        thread_factory.return_value.join.assert_called_once_with(timeout=5)
        sync_stop.assert_called_once_with()
        sync_join.assert_called_once_with(timeout=5)

    def test_persisted_intervals_ingest_jobs_are_retired_unrun(self):
        now = "2026-11-07T10:00:00+00:00"
        ids = []
        with server.database_manager().unit_of_work() as db:
            for index, job_type in enumerate(
                (
                    "refresh",
                    "performance_refresh",
                    "activity_details",
                    "historical_backfill",
                )
            ):
                job_id = f"legacy-{index}"
                ids.append(job_id)
                db.execute(
                    "INSERT INTO sync_jobs(id, provider, type, status, payload, requested_by, "
                    "attempts, progress_total, progress_completed, available_at, created_at, "
                    "updated_at) VALUES (?, 'intervals', ?, ?, '{}', 'scheduler', 0, 1, 0, ?, ?, ?)",
                    (
                        job_id,
                        job_type,
                        "running" if index == 3 else "queued",
                        now,
                        now,
                        now,
                    ),
                )
                db.execute(
                    "INSERT INTO sync_job_items(id, job_id, item_key, operation, payload_hash, "
                    "status, attempts, created_at, updated_at) "
                    "VALUES (?, ?, 'job', 'refresh', 'h', ?, 0, ?, ?)",
                    (
                        f"{job_id}-0",
                        job_id,
                        "running" if index == 3 else "queued",
                        now,
                        now,
                    ),
                )
        # The interrupted one is requeued by the restart recovery, like any other.
        self.assertEqual(server.SYNC_JOB_QUEUE.service().resume_interrupted(), 1)
        executor = server.SYNC_JOB_EXECUTION.executor()
        with patch.object(
            sync_executor.SyncJobExecutor, "execute", side_effect=AssertionError("ran")
        ):
            for _ in ids:
                claimed = server.SYNC_JOB_QUEUE.store().claim()
                self.assertIsNotNone(claimed)
                executor.run(claimed)
        for job_id in ids:
            state = server.SYNC_JOB_QUEUE.service().state(job_id)
            self.assertEqual(state["status"], "completed", job_id)
            self.assertIsNone(state["error_class"])

    def test_persistent_sync_job_claim_resume_retry_and_completion(self):
        job = server.SYNC_JOB_QUEUE.service().enqueue(
            "garmin", "refresh", {"days": 7}, requested_by="user"
        )
        self.assertEqual(job["status"], "queued")
        self.assertEqual(job["progress"], {"completed": 0, "total": 1})
        claimed = server.SYNC_JOB_QUEUE.store().claim()
        self.assertEqual(claimed["id"], job["id"])
        self.assertEqual(
            server.SYNC_JOB_QUEUE.service().state(job["id"])["status"], "running"
        )
        self.assertEqual(server.SYNC_JOB_QUEUE.service().resume_interrupted(), 1)
        self.assertEqual(
            server.SYNC_JOB_QUEUE.service().state(job["id"])["status"], "queued"
        )
        claimed = server.SYNC_JOB_QUEUE.store().claim()
        with patch.object(
            sync_executor.SyncJobExecutor, "execute", return_value={"status": "ok"}
        ):
            server.SYNC_JOB_EXECUTION.executor().run(claimed)
        completed = server.SYNC_JOB_QUEUE.service().state(job["id"])
        self.assertEqual(completed["status"], "completed")
        self.assertEqual(completed["progress"], {"completed": 1, "total": 1})
        self.assertEqual(completed["items"][0]["status"], "completed")

    def test_persistent_sync_job_retries_only_safe_transient_errors(self):
        job = server.SYNC_JOB_QUEUE.service().enqueue("garmin", "refresh", {"days": 1})
        claimed = server.SYNC_JOB_QUEUE.store().claim()
        provider_detail = "https://athlete:secret-pass@example.invalid/private-token-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        with patch.object(
            sync_executor.SyncJobExecutor,
            "execute",
            side_effect=AppError(503, provider_detail, reason="network_error"),
        ):
            server.SYNC_JOB_EXECUTION.executor().run(claimed)
        state = server.SYNC_JOB_QUEUE.service().state(job["id"])
        self.assertEqual(state["status"], "queued")
        self.assertEqual(state["error_class"], "network_error")
        self.assertEqual(state["items"][0]["status"], "queued")
        self.assertIsNotNone(state["available_at"])
        self.assertNotIn("secret-pass", state["items"][0]["error_detail"])
        self.assertNotIn("private-token-aaaaaaaa", state["items"][0]["error_detail"])

    def test_sync_status_is_bounded_and_contains_versions(self):
        server.key_value_service().set("sync_operation_id", "operation-test")
        server.key_value_service().set("sync_operation_status", "running")
        server.key_value_service().set("sync_operation_phase", "fetching")
        server.key_value_service().set("sync_operation_progress", "35")
        server.key_value_service().set(
            "sync_operation_message", "Daten werden gelesen…"
        )
        with patch.object(http_wiring, "StateVersionService") as versions:
            versions.return_value.versions.return_value = {"activities": "v1"}
            status = server.PUBLIC_STATE.sync_public_state_service().state()
        self.assertEqual(status["operation_id"], "operation-test")
        self.assertEqual(status["phase"], "fetching")
        self.assertEqual(status["progress"], 35)
        bootstrap = server.PUBLIC_STATE.bootstrap_service().read()
        self.assertEqual(bootstrap["sync"]["progress"], 35)
        self.assertEqual(bootstrap["sync"]["message"], "Daten werden gelesen…")

    def test_daily_sync_scheduler_uses_local_provider_markers(self):
        import inspect

        from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
        from backend.sync.scheduler import DailySyncScheduler

        self.assertEqual(DailySyncScheduler.__module__, "backend.sync.scheduler")
        source = Path(sys.modules[DailySyncScheduler.__module__].__file__).resolve()
        module_source = source.read_text(encoding="utf-8")
        daily_scheduler = inspect.getsource(DailySyncScheduler)
        # Marker ids come from the descriptor ranks; behaviour is covered by
        # tests/test_daily_sync_scheduler.py.
        self.assertEqual(
            DEFAULT_PROVIDER_REGISTRY.daily_marker_ids(),
            frozenset({"garmin"}),
        )
        self.assertNotIn("import server", module_source)
        self.assertNotIn("from server", module_source)
        self.assertNotIn("[:10]", daily_scheduler)

    def test_garmin_daily_schedule_is_independent_of_intervals(self):
        with (
            patch.object(
                server.CONFIG_HOLDER,
                "value",
                replace(
                    server.CONFIG_HOLDER.value,
                    intervals_api_key="",
                ),
            ),
            patch.object(
                garmin_sync.GarminFixtureLoader, "path", return_value=Path("synthetic")
            ),
            patch.object(sync_wiring, "DailySyncMarkerService") as marker_service,
        ):
            marker_service.return_value.is_due.return_value = True
            server.SYNC_SCHEDULERS.daily_scheduler().schedule()
        with server.database_manager().unit_of_work() as db:
            rows = db.execute(
                "SELECT provider, payload FROM sync_jobs WHERE type='refresh'"
            ).fetchall()
        self.assertEqual([row["provider"] for row in rows], ["garmin"])
        self.assertEqual(json.loads(rows[0]["payload"])["days"], 84)

    def test_garmin_provider_collector_keeps_ranges_bounded_and_errors_redacted(self):
        from backend.providers.garmin import collect_garmin_data

        class FakeGarmin:
            def get_activities_by_date(self, start, end):
                return [{"start": start, "end": end}]

            def get_user_summary(self, current):
                if current == "2026-08-31":
                    raise RuntimeError("secret provider detail")
                return {
                    "totalSteps": 1234,
                    "floorsAscended": 7,
                    "totalKilocalories": 2100,
                }

            def get_weigh_ins(self, start, end):
                return [{"date": end, "weight": 70}]

        calls = []
        statuses = []

        def external_call(service, source, operation, details):
            calls.append((service, source, details))
            return operation()

        result = collect_garmin_data(
            FakeGarmin(),
            [(date(2026, 8, 30), date(2026, 8, 31))],
            start=date(2026, 8, 30),
            today=date(2026, 8, 31),
            synced_at="2026-09-01T00:00:00+00:00",
            external_call=external_call,
            redact=lambda _value: "[redacted]",
            status=statuses.append,
        )

        self.assertEqual(result["start"], "2026-08-30")
        self.assertEqual(result["end"], "2026-08-31")
        self.assertEqual(len(result["activities"]), 1)
        self.assertEqual(
            result["errors"], [{"source": "daily_stats", "message": "[redacted]"}]
        )
        self.assertFalse(
            result["provider_sync"]["pagination"]["daily_stats"]["complete"]
        )
        self.assertEqual(statuses, ["Garmin: Zeitraum 1/1 wird synchronisiert…"])
        self.assertTrue(any(source == "weight" for _service, source, _details in calls))
        self.assertEqual(result["weight"], [{"date": "2026-08-31", "weight": 70}])
        self.assertEqual(len(result["daily_stats"]), 1)
        self.assertEqual(result["daily_stats"][0]["calendarDate"], "2026-08-30")
        self.assertEqual(result["daily_stats"][0]["totalSteps"], 1234)
        self.assertEqual(
            result["provider_sync"]["pagination"]["daily_stats"]["records"], 1
        )

    def test_garmin_recovery_reads_skip_days_the_daily_summaries_cover(self):
        from backend.providers.garmin import collect_garmin_data

        class FakeGarmin:
            def __init__(self):
                self.user_summaries = 0

            def get_activities_by_date(self, start, end):
                return []

            def get_daily_summaries(self, start, end):
                first = date.fromisoformat(start)
                days = (date.fromisoformat(end) - first).days + 1
                return [
                    {
                        "calendarDate": (first + timedelta(days=offset)).isoformat(),
                        "bmrKilocalories": 1700,
                        "totalKilocalories": 2400,
                    }
                    for offset in range(days)
                    if offset % 2 == 0
                ]

            def get_user_summary(self, current):
                self.user_summaries += 1
                return {"calendarDate": current}

        for days in (7, 90):
            with self.subTest(days=days):
                client = FakeGarmin()
                end = date(2026, 8, 31)
                start = end - timedelta(days=days - 1)
                result = collect_garmin_data(
                    client,
                    [(start, end)],
                    start=start,
                    today=end,
                    synced_at="2026-09-01T00:00:00+00:00",
                    external_call=lambda _s, _o, operation, _d: operation(),
                    redact=lambda _value: "[redacted]",
                )
                self.assertEqual(client.user_summaries, days // 2)
                self.assertEqual(
                    sorted(row["calendarDate"] for row in result["daily_stats"]),
                    [
                        (start + timedelta(days=offset)).isoformat()
                        for offset in range(days)
                    ],
                )

    def test_sync_period_supports_all_available_data_marker(self):
        from backend.sync.windows import split_date_windows

        repository = server.SYNC_PERSISTENCE.state_repository()
        self.assertEqual(
            repository.set_sync_period("garmin", -1, server.ALL_SYNC_DAYS),
            -1,
        )
        self.assertEqual(
            repository.sync_period(
                "garmin", server.SYNC_PERIOD_DEFAULTS, server.ALL_SYNC_DAYS
            ),
            -1,
        )
        self.assertEqual(
            repository.set_sync_period("garmin", -1, server.ALL_SYNC_DAYS),
            -1,
        )
        self.assertEqual(
            repository.sync_period(
                "garmin", server.SYNC_PERIOD_DEFAULTS, server.ALL_SYNC_DAYS
            ),
            -1,
        )
        self.assertGreater(
            len(
                split_date_windows(
                    -1,
                    end_date=date(2026, 8, 29),
                    earliest_date=server.SYNC_EARLIEST_DATE,
                    chunk_days=server.SYNC_CHUNK_DAYS,
                    all_days=server.ALL_SYNC_DAYS,
                )
            ),
            1,
        )

    def test_sync_window_helper_is_bounded_and_contiguous_without_app_globals(self):
        from backend.sync.windows import split_date_windows

        windows = split_date_windows(
            5,
            end_date=date(2026, 8, 29),
            earliest_date=date(2020, 1, 1),
            chunk_days=2,
            all_days=-1,
        )

        self.assertEqual(
            windows,
            [
                (date(2026, 8, 25), date(2026, 8, 26)),
                (date(2026, 8, 27), date(2026, 8, 28)),
                (date(2026, 8, 29), date(2026, 8, 29)),
            ],
        )
        with self.assertRaises(ValueError):
            split_date_windows(
                1,
                end_date=date(2026, 8, 29),
                earliest_date=date(2020, 1, 1),
                chunk_days=0,
                all_days=-1,
            )

    def test_full_garmin_resync_keeps_last_snapshot_on_provider_failure(self):
        save_garmin({"old": True})
        config = replace(server.CONFIG_HOLDER.value, garmin_fixture_path="fixture.json")
        with (
            patch.object(server.CONFIG_HOLDER, "value", config),
            patch.object(
                garmin_service.GarminSyncService,
                "sync",
                side_effect=RuntimeError("provider unavailable"),
            ),
            self.assertRaises(RuntimeError),
        ):
            server.PROVIDER_RESYNC.full_resync_service().resync("garmin")
        self.assertIs(read_garmin().get("old"), True)

    def test_full_garmin_resync_replaces_local_snapshot_without_touching_tokens(self):
        save_garmin({"old": True})
        server.key_value_service().set("last_garmin_sync_at", "old")
        with tempfile.TemporaryDirectory() as temp_root:
            fixture = Path(temp_root) / "garmin.json"
            fixture.write_text(
                json.dumps({"activities": [], "errors": []}), encoding="utf-8"
            )
            config = replace(
                server.CONFIG_HOLDER.value, garmin_fixture_path=str(fixture)
            )
            with patch.object(server.CONFIG_HOLDER, "value", config):
                result = server.PROVIDER_RESYNC.full_resync_service().resync("garmin")
        self.assertEqual(result["status"], "ok")
        self.assertEqual(read_garmin().get("source"), "fixture")

    def test_garmin_sync_persists_fatal_error_status(self):
        config = replace(
            server.CONFIG_HOLDER.value,
            garmin_fixture_path="missing-garmin-fixture.json",
        )
        with (
            patch.object(server.CONFIG_HOLDER, "value", config),
            self.assertRaises(AppError),
        ):
            server.GARMIN_ASSEMBLY.sync_service().sync()
        state = server.GARMIN_ASSEMBLY.projection_service().public_state()
        self.assertTrue(state["last_error"])

    def test_one_garmin_change_check_follows_the_personal_key(self):
        # One check per process keeps its cadence and one Personal API client
        # per key, so the 24-hour token is reused across loop passes (#2303).
        check = server.GARMIN_ASSEMBLY.change_check()
        self.assertIs(check, server.GARMIN_ASSEMBLY.change_check())
        policy = server.SYNC_SCHEDULERS.daily_scheduler()._policies["garmin"]
        self.assertIs(check, policy._change_check)
        report = server.DIAGNOSTICS.report_service().report()
        self.assertEqual(
            check.status()["checks"], report["garmin_change_check"]["checks"]
        )
        for key, active in (("", False), ("synthetic-personal-key", True)):
            config = replace(
                server.CONFIG_HOLDER.value,
                garmin_personal_api_key=key,
                garmin_fixture_path="",
            )
            with (
                self.subTest(key=bool(key)),
                patch.object(server.CONFIG_HOLDER, "value", config),
            ):
                self.assertEqual(active, check.active())
                self.assertIs(
                    server.GARMIN_ASSEMBLY.change_personal_client(),
                    server.GARMIN_ASSEMBLY.change_personal_client(),
                )

    def test_daily_sync_markers_are_separate_per_provider(self):
        local_day = datetime(2026, 8, 31, 12, 0, tzinfo=UTC)
        markers = server.SYNC_PERSISTENCE.daily_markers()
        self.assertTrue(markers.is_due("garmin", local_day))
        markers.mark("garmin", local_day)
        self.assertFalse(markers.is_due("garmin", local_day))
        self.assertTrue(markers.is_due("garmin", local_day + timedelta(hours=1)))


if __name__ == "__main__":
    unittest.main()
