"""The athlete's apply of the shown adaptive replan preview (#4020, #4646)."""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from datetime import date
from unittest.mock import Mock

from backend.errors import AppError
from backend.planning import plan_checks
from backend.planning.adaptive_replan_action import AdaptiveReplanActionService
from backend.planning.plan_guard_service import PlanCheckError
from backend.sync.adaptive import IllnessPauseSyncService

ID = "12345678-1234-5678-1234-567812345678"


class _Manager:
    def __init__(self) -> None:
        self.entered = 0
        self.open = False

    @contextmanager
    def unit_of_work(self):
        self.entered += 1
        self.open = True
        try:
            yield
        finally:
            self.open = False


class AdaptiveReplanActionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.manager = _Manager()
        self.previews = Mock()
        self.previews.latest_preview.return_value = {"id": ID, "status": "preview"}
        self.sync = Mock()
        self.sync.apply_local.return_value = {"status": "applied", "id": ID}
        self.sync.complete.return_value = {"status": "ok", "id": ID, "updated": 2}
        self.guard = Mock()
        self.guard.findings.return_value = []
        self.guard.verify.return_value = [{"code": "load_spike"}]
        self.service = AdaptiveReplanActionService(
            self.manager,
            lambda: self.previews,
            lambda: self.sync,
            lambda: self.guard,
        )

    def real_sync_service(self, writer: Mock) -> AdaptiveReplanActionService:
        """The action over the real illness sync, as the MCP apply uses it."""
        applied = {
            "status": "applied",
            "id": ID,
            "stale": [],
            "updated": 3,
            "updated_checkins": 1,
            "illness_pause": {
                "start_date": "2026-12-07",
                "end_date": "2026-12-09",
                "illness": "Grippe",
            },
        }
        self.marked = Mock(latest_preview=Mock(return_value=None))
        self.marked.status.return_value = {}
        real = IllnessPauseSyncService(
            Mock(intervals_api_key="key"),
            writer,
            adaptive_replan_apply_service=Mock(apply=Mock(return_value=applied)),
            competition_service=Mock(list=Mock(return_value=[])),
            adaptive_replan_preview_service=self.marked,
            redactor=Mock(redact_text=lambda text: text),
            today=lambda: date(2026, 12, 5),
        )
        return AdaptiveReplanActionService(
            self.manager, lambda: self.previews, lambda: real, lambda: self.guard
        )

    def test_apply_runs_the_local_apply_under_the_plan_checks_and_never_syncs(
        self,
    ) -> None:
        result = self.service.apply(ID, ["illness_hard"])

        self.sync.apply_local.assert_called_once_with(ID)
        self.guard.verify.assert_called_once_with(
            [], ["illness_hard"], inherited=plan_checks.REQUIRED_CODES
        )
        # Without the athlete's switch nothing is written to Intervals.icu.
        self.sync.complete.assert_called_once_with(
            {"status": "applied", "id": ID}, sync_illness_to_intervals=False
        )
        self.sync.sync.assert_not_called()
        self.assertEqual(
            ("ok", [{"code": "load_spike"}]),
            (result["status"], result["plan_check_notes"]),
        )

    def test_the_switch_sends_the_pause_after_the_local_apply_committed(self) -> None:
        order: list[str] = []

        def apply_local(_id: str) -> dict[str, str]:
            order.append(f"local:{self.manager.entered}")
            return {"status": "applied", "id": ID}

        # The remote write runs only once the local unit of work has closed.
        def complete(*_args: object, **_kwargs: object) -> dict[str, str]:
            order.append(f"complete:{'open' if self.manager.open else 'closed'}")
            return {"status": "ok", "id": ID}

        self.sync.apply_local.side_effect = apply_local
        self.sync.complete.side_effect = complete

        self.service.apply(ID, sync_illness_to_intervals=True)

        self.sync.complete.assert_called_once_with(
            {"status": "applied", "id": ID}, sync_illness_to_intervals=True
        )
        self.assertEqual(["local:1", "complete:closed"], order)

    def test_the_real_sync_writes_the_pause_days_once_and_off_never_calls_the_writer(
        self,
    ) -> None:
        writer = Mock()
        writer.upsert_calendar_events.side_effect = lambda events: events
        service = self.real_sync_service(writer)

        off = service.apply(ID)
        writer.upsert_calendar_events.assert_not_called()
        self.assertIsNone(off["intervals_sync"])

        on = service.apply(ID, sync_illness_to_intervals=True)
        writer.upsert_calendar_events.assert_called_once()
        self.assertEqual(
            ("ok", 3), (on["intervals_sync"]["status"], on["intervals_sync"]["synced"])
        )
        self.marked.mark_pause_synced.assert_called_once_with(ID)

    def test_a_failed_remote_write_keeps_the_apply(self) -> None:
        writer = Mock()
        writer.upsert_calendar_events.side_effect = RuntimeError("remote down")

        result = self.real_sync_service(writer).apply(
            ID, sync_illness_to_intervals=True
        )

        self.assertEqual(
            ("ok", 3, "error"),
            (result["status"], result["updated"], result["intervals_sync"]["status"]),
        )
        self.marked.mark_pause_synced.assert_not_called()

    def test_only_the_latest_shown_preview_can_be_applied(self) -> None:
        for latest in (
            None,
            {"id": "other", "status": "preview"},
            {"id": ID, "status": "applied"},
        ):
            self.previews.latest_preview.return_value = latest
            with self.assertRaises(AppError) as raised:
                self.service.apply(ID)
            self.assertEqual("preview_outdated", raised.exception.reason)
        self.sync.apply_local.assert_not_called()
        self.assertEqual(0, self.manager.entered)

    def test_a_preview_another_device_applied_first_is_outdated_not_an_empty_receipt(
        self,
    ) -> None:
        self.sync.apply_local.return_value = {"status": "already_applied", "id": ID}

        with self.assertRaises(AppError) as raised:
            self.service.apply(ID)

        self.assertEqual(
            (409, "preview_outdated"),
            (raised.exception.status, raised.exception.reason),
        )
        self.sync.complete.assert_not_called()

    def test_a_blocking_plan_check_stops_before_the_illness_sync_result(self) -> None:
        self.guard.verify.side_effect = PlanCheckError(
            [{"code": "illness_hard", "message": "m"}]
        )

        with self.assertRaises(PlanCheckError):
            self.service.apply(ID)

        self.sync.complete.assert_not_called()


if __name__ == "__main__":
    unittest.main()
