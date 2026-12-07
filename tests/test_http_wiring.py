from __future__ import annotations

import unittest
from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.errors import AppError
from backend.http_api import wiring
from backend.http_api.wiring import build_public_state


class PublicStateWiringTests(unittest.TestCase):
    def make_services(self):
        manager = Mock(name="manager")
        config = SimpleNamespace(calendar_ical_url="https://calendar.invalid/test.ics")
        gate = Mock(name="maintenance_gate")
        ctx = SimpleNamespace(
            database=Mock(name="database", return_value=manager),
            config=Mock(name="config", return_value=config),
            maintenance=gate,
            app_name="Synthetic Coach",
            app_version="test-version",
            key_values=Mock(name="key_values"),
            clock=Mock(name="clock"),
            logger=Mock(name="logger"),
            athlete=Mock(name="athlete"),
            planning=Mock(name="planning"),
            planning_workflows=Mock(name="planning_workflows"),
            sync_persistence=Mock(name="sync_persistence"),
            external_calendar=Mock(name="external_calendar"),
            provider_sync=Mock(name="provider_sync"),
            garmin=Mock(name="garmin"),
            sync_job_queue=Mock(name="sync_job_queue"),
            coach_local=Mock(name="coach_local"),
            workout_library_sync=Mock(name="workout_library_sync"),
            diagnostic_capture=Mock(name="diagnostic_capture"),
            weather=Mock(name="weather"),
        )
        key_value_service = Mock(name="key_value_service")
        services = build_public_state(
            ctx,
            key_value_service=key_value_service,
            provider_credentials=Mock(name="provider_credentials"),
            provider_resync=Mock(name="provider_resync"),
            running_probes={},
            sync_period_defaults=Mock(return_value={"intervals": 30}),
            all_sync_days=3650,
            external_calendar_window_days=Mock(return_value=21),
        )
        return (
            services,
            ctx,
            {
                "manager": manager,
                "config": config,
                "gate": gate,
                "key_value_service": key_value_service,
            },
        )

    def test_bootstrap_keeps_manager_lazy_and_passes_current_configuration(self):
        services, ctx, owners = self.make_services()

        service = services.bootstrap_service()

        self.assertIs(service._dependencies.config, owners["config"])
        self.assertIs(service._dependencies.database_manager, ctx.database)
        ctx.database.assert_not_called()
        self.assertIs(
            service._dependencies.sync_state_repository,
            ctx.sync_persistence.state_repository,
        )
        self.assertIs(
            service._dependencies.planned_unit_service, ctx.planning.planned_unit
        )

    def test_sync_projection_uses_current_maintenance_and_shared_interval_lock(self):
        services, _ctx, owners = self.make_services()

        service = services.sync_public_state_service()

        self.assertIs(service._maintenance_gate, owners["gate"])
        self.assertIs(service._database_manager, owners["manager"])
        self.assertIs(service._config, owners["config"])

    def test_state_version_service_uses_shared_repositories_and_athlete_profile(self):
        services, ctx, owners = self.make_services()
        profile_service = Mock(name="profile_service")
        ctx.athlete.profile.return_value = profile_service

        version_service = services.sync_public_state_service()._state_version_service

        self.assertIs(version_service._database_manager, owners["manager"])
        self.assertIs(
            version_service._state_version_data._key_values,
            owners["key_value_service"].return_value,
        )
        self.assertIs(version_service._profile_service, profile_service)

    def test_race_readiness_reads_through_the_local_read_tools(self):
        competitions = [
            {
                "id": "c1",
                "name": "Halbmarathon",
                "event_date": "2026-09-27",
                "sport": "run",
                "priority": "A",
                "distance": "21097",
            }
        ]
        calls = []

        def execute(name, arguments):
            calls.append(name)
            return {"competitions": competitions} if name == "list_competitions" else {}

        reads = Mock(execute=Mock(side_effect=execute))
        ctx = SimpleNamespace(
            coach_read_tools=SimpleNamespace(read_service=lambda: reads),
            clock=SimpleNamespace(now=lambda: datetime(2026, 9, 9, 12, tzinfo=UTC)),
            briefing_counts=SimpleNamespace(record=lambda _briefing: None),
        )
        with (
            patch.object(wiring, "_race_plan_read", return_value=lambda _id: None),
            patch.object(wiring, "_race_results_read", return_value=lambda rows: rows),
        ):
            readiness = wiring._race_readiness_read(ctx)
            result = readiness("c1")
            # 2026-09-09 to 2026-09-27 are 18 days, 2 whole weeks, the peak phase.
            self.assertEqual(
                ("ok", "requested", "c1", 18, 2, "peak"),
                (
                    result["status"],
                    result["selection"],
                    result["competition"]["id"],
                    result["season"]["days_to_race"],
                    result["season"]["weeks_to_go"],
                    result["season"]["phase"],
                ),
            )
            with self.assertRaises(AppError) as unknown:
                readiness("other")
            self.assertEqual(404, unknown.exception.status)
            reads.execute.side_effect = lambda *_: None
            with self.assertRaises(AppError) as unreadable:
                readiness("c1")
            self.assertEqual(
                (503, "pack_unavailable"),
                (unreadable.exception.status, unreadable.exception.reason),
            )
        self.assertIn("get_training_report", calls)


if __name__ == "__main__":
    unittest.main()
