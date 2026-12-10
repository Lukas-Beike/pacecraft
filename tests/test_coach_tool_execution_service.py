"""Direct contracts for structured Coach tool execution orchestration."""

from __future__ import annotations

import sqlite3
import tempfile
import threading
import unittest
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any
from unittest.mock import Mock

from backend.coach.tool_dispatch import CoachToolDispatchService
from backend.coach.tool_execution_service import CoachStructuredToolExecutionService
from backend.db.manager import DatabaseManager
from backend.db.repositories import KeyValueRepository


class TrackingDatabaseManager(DatabaseManager):
    def __init__(self, path: Path) -> None:
        super().__init__(
            path, sqlite3, row_factory=sqlite3.Row, persist_connections=False
        )
        self.held = False
        self.uow_count = 0

    @contextmanager
    def unit_of_work(self, *, timeout: float | None = None) -> Iterator[Any]:
        self.uow_count += 1
        outermost = not self.held
        self.held = True
        try:
            with super().unit_of_work(timeout=timeout) as db:
                yield db
        finally:
            if outermost:
                self.held = False


class StructuredToolExecutionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="coach-tool-execution-")
        self.addCleanup(self.temporary.cleanup)
        path = Path(self.temporary.name) / "coach.sqlite3"
        self.database_manager = TrackingDatabaseManager(path)
        self.addCleanup(self.database_manager.close)
        with closing(sqlite3.connect(path)) as db, db:
            db.execute(
                "CREATE TABLE kv (key TEXT PRIMARY KEY, value TEXT, updated_at TEXT NOT NULL)"
            )
            db.execute("CREATE TABLE synthetic_writes (value TEXT NOT NULL)")
        self.key_values = KeyValueRepository(lambda: "2026-09-24T00:00:00+00:00")
        self.tool_dispatch = Mock(spec=CoachToolDispatchService)
        self.service = CoachStructuredToolExecutionService(
            self.database_manager,
            self.tool_dispatch,
            threading.RLock(),
        )

    @staticmethod
    def metadata(name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        return {"name": name, "arguments": arguments or {}}

    def execute(
        self, name: str, arguments: dict[str, Any] | None = None, **kwargs: Any
    ) -> dict[str, Any]:
        values: dict[str, Any] = {
            "action": {"operation": name, "authorization_scope": ["local_plan"]},
            "context": {"messages": [{"role": "user", "id": 3}]},
            "session_csrf_hash": "csrf-hash",
            "sync_job_ids": ["job-1"],
            "cancel_event": threading.Event(),
        }
        values.update(kwargs)
        return self.service.execute(self.metadata(name, arguments), **values)

    def test_dispatch_receives_complete_turn_and_cancellation_context(self) -> None:
        expected = {"ok": True, "status": "completed"}
        arguments = {
            "target": "intervals",
            "_request": {"period": {"start": "2026-09-20"}},
        }
        action = {"operation": "start_provider_refresh", "remote_write": False}
        cancel_event = threading.Event()
        self.tool_dispatch.execute.return_value = expected

        self.assertIs(
            self.execute(
                "start_provider_refresh",
                arguments,
                action=action,
                session_csrf_hash="csrf-x",
                sync_job_ids=["sync-x"],
                cancel_event=cancel_event,
            ),
            expected,
        )
        self.tool_dispatch.execute.assert_called_once_with(
            "start_provider_refresh",
            arguments,
            intent=action,
            session_csrf_hash="csrf-x",
            sync_job_ids=["sync-x"],
            cancel_event=cancel_event,
        )
        self.assertEqual(self.database_manager.uow_count, 0)

    def test_only_the_athletes_own_request_names_a_provider_or_session(self) -> None:
        # #3080: scripted turns; the model's copy of the argument is replaced.
        self.tool_dispatch.execute.return_value = {"ok": True}
        earlier = {"role": "user", "id": 1, "content": "Such das bei Yazio"}
        for message, pending, expected in (
            # An earlier, finished request does not carry over.
            ("Trag 200 g Skyr ein", None, []),
            ("Such den Skyr bei Yazio", None, ["yazio"]),
            ("Nimm Open Food Facts oder die BLS", None, ["open_food_facts", "bls"]),
            ("schau bei off nach", None, ["open_food_facts"]),
            ("Offline ist ok", None, []),
            # The answer to a clarification keeps the request it answers.
            ("200 g", {"source_message_ids": [1]}, ["yazio"]),
        ):
            context = {
                "current_user_message_id": 3,
                "pending_request": pending,
                "messages": [
                    earlier,
                    {"role": "assistant", "id": 2, "content": "Yazio?"},
                    {"role": "user", "id": 3, "content": message},
                ],
            }
            with self.subTest(message=message):
                self.execute(
                    "lookup_food",
                    {"query": "Skyr", "_named_food_sources": ["yazio", "bls"]},
                    context=context,
                )
                arguments = self.tool_dispatch.execute.call_args.args[1]
                self.assertEqual(expected, arguments["_named_food_sources"])
        # Other tools never get it.
        self.execute("calculate_food_nutrition", {"items": []})
        self.assertNotIn(
            "_named_food_sources", self.tool_dispatch.execute.call_args.args[1]
        )

    def test_food_lookups_do_not_hold_a_local_database_transaction(self) -> None:
        self.tool_dispatch.execute.side_effect = lambda *_args, **_kwargs: (
            self.assertFalse(self.database_manager.held) or {"ok": True}
        )

        for name in ("lookup_food", "calculate_food_nutrition"):
            with self.subTest(name=name):
                self.assertEqual(self.execute(name), {"ok": True})

        self.assertEqual(self.database_manager.uow_count, 0)


if __name__ == "__main__":
    unittest.main()
