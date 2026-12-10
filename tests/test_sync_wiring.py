"""The sync builders read the live owners from the context (#2101)."""

from __future__ import annotations

import unittest
from datetime import UTC, date
from pathlib import Path
from unittest.mock import ANY, Mock, patch

from support import garmin_services

from backend.runtime import clock as runtime_clock
from backend.runtime import events as runtime_events
from backend.sync import freshness, garmin, garmin_wiring, wahoo_wiring, wiring
from backend.sync.gates import resetting_providers
from backend.sync.worker import shared_sync_job_wake_event


class SyncPersistenceBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.services = wiring.build_sync_persistence(self.ctx)

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.ctx.clock.now.assert_not_called()

    def test_services_resolve_the_current_manager_on_each_call(self) -> None:
        ctx = self.ctx
        ctx.database.side_effect = [Mock(name="first"), Mock(name="second")]
        with patch.object(wiring, "SyncStateRepository") as state_factory:
            self.assertIs(self.services.state_repository(), state_factory.return_value)
            self.services.state_repository()
        managers = [call.args[0] for call in state_factory.call_args_list]
        self.assertIsNot(managers[0], managers[1])
        state_factory.assert_called_with(
            managers[1], ctx.key_values, runtime_clock.utc_now
        )

    def test_daily_markers_use_the_athlete_clock(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "DailySyncMarkerService") as marker_factory:
            markers = self.services.daily_markers()

        self.assertIs(markers, marker_factory.return_value)
        marker_factory.assert_called_once_with(
            ctx.database.return_value, ctx.key_values, ctx.clock.now
        )


class ProviderSyncBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.services = wiring.build_provider_sync(self.ctx)

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.ctx.config.assert_not_called()

    def test_the_tracker_comes_from_the_shared_cache(self) -> None:
        ctx = self.ctx
        with patch.object(wiring.refresh, "PROVIDER_REFRESH_TRACKER_CACHE") as cache:
            tracker = self.services.refresh_tracker()

        self.assertIs(tracker, cache.get.return_value)
        cache.get.assert_called_once_with(
            ctx.database.return_value,
            runtime_events.STATE_EVENT_BUFFER,
            ANY,
            ctx.ids,
            retention_days=freshness.PROVIDER_REFRESH_RETENTION_DAYS,
            max_rows=freshness.PROVIDER_REFRESH_MAX_ROWS,
            retry_base_seconds=900,
            retry_max_seconds=21600,
        )
        self.assertEqual(cache.get.call_args.args[2]().tzinfo, UTC)

    def test_the_observer_wraps_the_shared_tracker_and_gate(self) -> None:
        ctx = self.ctx
        with (
            patch.object(wiring.refresh, "PROVIDER_REFRESH_TRACKER_CACHE") as cache,
            patch.object(wiring.observation, "SyncOperationObserver") as observer,
        ):
            result = self.services.operation_observer()

        self.assertIs(result, observer.return_value)
        observer.assert_called_once_with(
            cache.get.return_value, ctx.maintenance, ctx.logger
        )

    def test_freshness_reads_the_live_config_and_manager(self) -> None:
        ctx = self.ctx
        with patch.object(freshness, "ProviderFreshnessService") as service:
            self.services.freshness_service()
            self.services.freshness_service()

        service.assert_called_with(
            ctx.config.return_value, ctx.database.return_value, ctx.key_values, ANY
        )
        self.assertEqual(ctx.config.call_count, 2)


class SyncJobQueueBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.markers = Mock(name="daily_sync_markers")
        self.services = wiring.build_sync_job_queue(
            self.ctx, all_sync_days=-1, daily_sync_markers=self.markers
        )

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.markers.assert_not_called()

    def test_the_store_is_fresh_and_holds_the_resetting_providers(self) -> None:
        ctx = self.ctx
        with patch.object(wiring.jobs, "SyncJobStore") as store:
            self.assertIs(self.services.store(), store.return_value)

        store.assert_called_once_with(
            ctx.database.return_value,
            runtime_clock.utc_now,
            ctx.ids,
            held_providers=resetting_providers,
        )

    def test_the_service_shares_the_event_wake_and_marker_owners(self) -> None:
        ctx = self.ctx
        with (
            patch.object(wiring.jobs, "SyncJobStore") as store,
            patch.object(wiring.queue, "SyncJobQueueService") as service,
        ):
            self.assertIs(self.services.service(), service.return_value)

        service.assert_called_once_with(
            store.return_value,
            runtime_events.STATE_EVENT_BUFFER,
            ctx.maintenance,
            shared_sync_job_wake_event(),
            -1,
            self.markers.return_value,
        )

    def test_the_outcome_service_shares_the_store_events_and_wake(self) -> None:
        ctx = self.ctx
        with (
            patch.object(wiring.jobs, "SyncJobStore") as store,
            patch.object(wiring.job_outcomes, "SyncJobOutcomeService") as service,
        ):
            self.assertIs(self.services.outcome_service(), service.return_value)

        service.assert_called_once_with(
            store.return_value,
            runtime_events.STATE_EVENT_BUFFER,
            shared_sync_job_wake_event(),
            ctx.redactor.redact_text,
            ctx.logger,
            ANY,
            900,
            21600,
        )


class SyncWorkerBuilderTests(unittest.TestCase):
    def test_the_worker_is_created_on_demand_over_the_queue_store(self) -> None:
        ctx, executor = Mock(name="context"), Mock(name="executor")
        services = wiring.build_sync_worker(ctx, executor=executor)
        ctx.sync_job_queue.store.assert_not_called()
        executor.assert_not_called()

        with patch.object(wiring.sync_worker, "SyncJobWorker") as worker:
            self.assertIs(services.create(), worker.return_value)

        store = ctx.sync_job_queue.store.return_value
        worker.assert_called_once_with(
            store,
            executor.return_value,
            ctx.maintenance,
            1.0,
            wake_event=shared_sync_job_wake_event(),
            requeue_unowned=store.requeue_unowned_running,
        )


class SyncCommandBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.refreshes = Mock(name="synchronous_refreshes")
        self.services = wiring.build_sync_commands(
            self.ctx, synchronous_refreshes=self.refreshes
        )

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.database.assert_not_called()
        self.ctx.sync_job_queue.service.assert_not_called()
        self.refreshes.assert_not_called()

    def test_provider_refresh_resolves_the_queue_and_refreshes_per_call(self) -> None:
        ctx = self.ctx
        with patch.object(wiring, "ProviderRefreshCommandService") as factory:
            self.assertIs(self.services.provider_refresh(), factory.return_value)
            self.services.provider_refresh()

        queue, refreshes, after_refresh = factory.call_args.args
        self.assertIs(queue, ctx.sync_job_queue.service.return_value)
        self.assertIs(refreshes, self.refreshes.return_value)
        self.assertIsNone(after_refresh({"provider": "garmin", "type": "refresh"}))
        self.assertEqual(self.refreshes.call_count, 2)


class GarminBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.tokens = Mock(name="tokens")
        self.services = garmin_services(self.ctx, tokens=self.tokens)

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.config.assert_not_called()
        self.ctx.database.assert_not_called()
        self.ctx.clock.now.assert_not_called()

    def test_services_are_fresh_and_read_the_live_configuration(self) -> None:
        ctx = self.ctx
        ctx.config.side_effect = [Mock(name="first"), Mock(name="second")]
        with patch.object(garmin, "GarminFixtureLoader") as loader:
            self.assertIs(self.services.fixture_loader(), loader.return_value)
            self.services.fixture_loader()

        configs = [call.args[0] for call in loader.call_args_list]
        self.assertIsNot(configs[0], configs[1])
        loader.assert_called_with(
            configs[1],
            Path("."),
            ctx.clock.now,
            garmin_wiring.runtime_clock.utc_now,
            date(2000, 1, 1),
            -1,
        )
        self.assertIsNot(
            self.services.payload_service(), self.services.payload_service()
        )

    def test_the_remote_reader_gets_the_tokens_and_the_live_owners(self) -> None:
        ctx = self.ctx
        with (
            patch.object(garmin_wiring, "GarminRemoteReader") as reader,
            patch.object(garmin, "GarminSyncStateService") as state,
        ):
            self.assertIs(self.services.remote_reader(), reader.return_value)

        args = reader.call_args.args
        self.assertEqual(
            args[:5],
            (
                ctx.config.return_value,
                args[1],
                state.return_value,
                ctx.diagnostic_capture,
                ctx.redactor.redact_text,
            ),
        )
        self.assertIs(args[5], ctx.logger)
        self.assertEqual(args[8:11], (date(2000, 1, 1), 90, -1))
        self.assertIs(reader.call_args.kwargs["garmin_tokens"], self.tokens)

    def test_one_change_check_and_one_reader_per_configuration(self) -> None:
        ctx = self.ctx
        ctx.config.side_effect = None
        with (
            patch.object(garmin_wiring, "GarminChangeCheck") as check,
            patch.object(garmin_wiring, "GarminRemoteReader") as reader,
            patch.object(garmin, "GarminFixtureLoader") as loader,
        ):
            loader.return_value.path.return_value = None
            self.assertIs(self.services.change_check(), check.return_value)
            self.assertIs(self.services.change_check(), check.return_value)
            check.assert_called_once()

            client = self.services.change_personal_client()
            self.assertIs(client, reader.return_value.personal_client.return_value)
            self.services.change_personal_client()
            reader.assert_called_once()

            ctx.config.return_value = Mock(name="saved configuration")
            self.services.change_personal_client()
            self.assertEqual(reader.call_count, 2)

            loader.return_value.path.return_value = "fixture.json"
            self.assertIsNone(self.services.change_personal_client())
            self.assertEqual(reader.call_count, 2)

    def test_the_change_check_reads_the_athlete_clock_and_markers(self) -> None:
        markers = Mock(name="markers")
        services = garmin_services(self.ctx, daily_sync_markers=lambda: markers)
        with patch.object(garmin_wiring, "GarminChangeCheck") as check:
            services.change_check()

        kwargs = check.call_args.kwargs
        self.assertIs(kwargs["local_now"], self.ctx.clock.now)
        self.assertIs(kwargs["logger"], self.ctx.logger)
        kwargs["last_refresh"]()
        markers.last_success.assert_called_once_with("garmin")

    def test_the_projection_is_fresh_over_the_live_owners(self) -> None:
        ctx = self.ctx
        with patch.object(garmin_wiring, "GarminProjectionService") as projection:
            self.assertIs(self.services.projection_service(), projection.return_value)

        args = projection.call_args.args
        self.assertIs(args[0], ctx.config.return_value)
        self.assertIs(args[5], ctx.database.return_value)
        self.assertIs(args[8], ctx.clock.now)


class WahooBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.registry = Mock(name="secret registry")
        self.connection = wahoo_wiring.build_wahoo_connection(
            self.ctx, secret_registry=self.registry
        )
        self.services = wahoo_wiring.build_wahoo_sync(
            self.ctx, connection=self.connection.service
        )

    def test_building_resolves_no_owner(self) -> None:
        self.ctx.config.assert_not_called()
        self.ctx.database.assert_not_called()
        self.ctx.provider_transport.json_http_client.assert_not_called()

    def test_one_connection_service_reads_the_live_owners(self) -> None:
        ctx = self.ctx
        with (
            patch.object(wahoo_wiring, "WahooConnectionService") as service,
            patch.object(wahoo_wiring, "WahooOAuthClient") as oauth,
        ):
            self.assertIs(self.connection.service(), service.return_value)
            self.assertIs(self.connection.service(), service.return_value)
            service.assert_called_once()
            kwargs = service.call_args.kwargs
            self.assertIs(kwargs["secret_registry"], self.registry)
            self.assertIs(kwargs["config"], ctx.config)
            self.assertIs(kwargs["oauth"](), oauth.return_value)

        oauth.assert_called_once_with(
            ctx.config, ctx.provider_transport.json_http_client.return_value.request
        )

    def test_the_client_resolves_the_connection_on_each_call(self) -> None:
        ctx = self.ctx
        with patch.object(wahoo_wiring, "WahooClient") as client_factory:
            self.assertIs(self.services.client(), client_factory.return_value)
            self.services.client()

        # Each call resolves the transport and the connection again.
        self.assertEqual(2, client_factory.call_count)
        self.assertEqual(2, ctx.provider_transport.json_http_client.call_count)
        current = self.connection.service()
        client_factory.assert_called_with(
            request=ctx.provider_transport.json_http_client.return_value.request,
            access_token=current.access_token,
            refresh_access_token=current.refresh_access_token,
            invalidate_access_token=current.invalidate_access_token,
        )

    def test_the_weight_push_is_fresh_per_call_over_the_stored_connection(self) -> None:
        connection = Mock(name="connection")
        services = wahoo_wiring.build_wahoo_sync(
            self.ctx, connection=lambda: connection
        )
        with patch.object(wahoo_wiring, "WahooWeightPushService") as push:
            first = services.weight_push_service()
            second = services.weight_push_service()

        self.assertIs(first, push.return_value)
        self.assertEqual(2, push.call_count)
        database, client, status, now = push.call_args.args
        self.assertIs(database, self.ctx.database)
        self.assertTrue(callable(client))
        self.assertIs(status(), connection.status.return_value)
        self.assertTrue(now())
        self.assertIs(second, push.return_value)


if __name__ == "__main__":
    unittest.main()
