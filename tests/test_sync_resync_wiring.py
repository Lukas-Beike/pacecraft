"""The provider resync builder reads the live owners (#2101)."""

import unittest
from unittest.mock import Mock, patch

from backend.canonical.vocabulary import GARMIN_ID
from backend.errors import AppError
from backend.sync import resync_wiring as resync_module
from backend.sync.gates import ProviderResyncGate
from backend.sync.provider_registry import DEFAULT_PROVIDER_REGISTRY
from backend.sync.resync_wiring import (
    GarminFullResync,
    build_provider_resync,
    full_resync_handlers,
)


class FullResyncHandlerWiringTests(unittest.TestCase):
    def test_garmin_handler_runs_full_window_with_resync_label(self):
        garmin = Mock()
        garmin.configured.return_value = True
        garmin.sync.return_value = {"records": 4}
        handlers = full_resync_handlers(garmin_service=garmin, all_sync_days=-1)

        self.assertEqual({GARMIN_ID}, set(handlers))
        self.assertEqual(handlers[GARMIN_ID].run("op-1", Mock()), {"records": 4})
        garmin.sync.assert_called_once_with(
            days=-1, operation_id="op-1", reason="Vollständiger Resync"
        )

    def test_every_handler_has_its_registered_state_keys(self):
        # Replaces the former build-time check of the runtime bindings (#2070).
        handlers = full_resync_handlers(garmin_service=Mock(), all_sync_days=-1)
        self.assertEqual({GARMIN_ID}, set(handlers))
        self.assertEqual(
            {
                provider
                for _, provider in DEFAULT_PROVIDER_REGISTRY.full_resync_routes()
            },
            set(handlers),
        )


class ProviderResyncBuilderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.ctx = Mock(name="context")
        self.gate = ProviderResyncGate("Garmin")
        self.services = build_provider_resync(
            self.ctx, garmin_resync_gate=self.gate, all_sync_days=-1
        )

    def test_building_resolves_no_owner(self):
        self.ctx.config.assert_not_called()
        self.ctx.database.assert_not_called()
        self.ctx.garmin.sync_service.assert_not_called()

    def test_the_full_resync_reads_the_live_garmin_owner(self):
        ctx = self.ctx
        with patch.object(resync_module, "full_resync_handlers") as handlers:
            service = self.services.full_resync_service()

        handlers.assert_called_once_with(
            garmin_service=ctx.garmin.sync_service.return_value, all_sync_days=-1
        )
        self.assertIs(service._handlers, handlers.return_value)
        self.assertEqual({GARMIN_ID: self.gate}, service._gates)

    def test_every_service_of_one_builder_shares_one_run_registry(self):
        first = self.services.full_resync_service()
        second = self.services.full_resync_service()

        self.assertIsNot(first, second)
        self.assertIs(first._runs, second._runs)


class GarminFullResyncTests(unittest.TestCase):
    def _resync(self, status: str) -> GarminFullResync:
        service = Mock()
        service.sync.return_value = {"status": status, "records": 3}
        return GarminFullResync(garmin_service=service, all_sync_days=-1)

    def test_a_complete_run_returns_the_sync_result(self):
        self.assertEqual(
            self._resync("ok").run("op-1", Mock()), {"status": "ok", "records": 3}
        )

    def test_a_partial_run_is_returned_so_the_service_does_not_record_it_complete(
        self,
    ):
        self.assertEqual(
            self._resync("partial").run("op-1", Mock())["status"], "partial"
        )

    def test_a_contended_or_unconfigured_run_is_a_failure(self):
        for status, http_status in (("already_running", 409), ("not_configured", 503)):
            with self.subTest(status=status), self.assertRaises(AppError) as caught:
                self._resync(status).run("op-1", Mock())

            self.assertEqual(http_status, caught.exception.status)
            self.assertEqual(status, caught.exception.reason)


if __name__ == "__main__":
    unittest.main()
