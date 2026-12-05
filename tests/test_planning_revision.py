"""Regression tests for the planning revision state owner."""

from __future__ import annotations

import sqlite3
import unittest

from support import temp_database

from backend.db import row_factory
from backend.db.repositories import PlanningStateRepository
from backend.errors import AppError
from backend.planning.revision import PlanningRevisionService


class PlanningRevisionServiceTests(unittest.TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.db.row_factory = row_factory
        self.db.execute(
            "CREATE TABLE planning_state (id INTEGER PRIMARY KEY, revision INTEGER NOT NULL, updated_at TEXT NOT NULL)"
        )
        self.db.execute(
            "INSERT INTO planning_state(id, revision, updated_at) VALUES (1, 3, 'old')"
        )
        self.now = "2026-09-20T09:00:00+00:00"
        self.service = PlanningRevisionService(
            PlanningStateRepository(), lambda: self.now
        )

    def tearDown(self):
        self.db.close()

    def state(self):
        return self.db.execute(
            "SELECT revision, updated_at FROM planning_state WHERE id=1"
        ).fetchone()

    def test_bump_updates_revision_and_timestamp(self):
        self.service.bump(self.db, 2)

        self.assertEqual(dict(self.state()), {"revision": 5, "updated_at": self.now})
        self.assertEqual(self.service.read(self.db), 5)

    def test_non_positive_bump_is_a_noop(self):
        self.service.bump(self.db, 0)
        self.service.bump(self.db, -1)

        self.assertEqual(dict(self.state()), {"revision": 3, "updated_at": "old"})

    def test_missing_revision_is_corruption_without_explicit_reset(self):
        self.db.execute("DELETE FROM planning_state")

        with self.assertRaises(AppError) as error:
            self.service.bump(self.db)

        self.assertEqual(error.exception.status, 500)
        self.assertEqual(error.exception.reason, "database_corrupt")
        self.assertIsNone(self.state())

    def test_explicit_privacy_reset_recreates_singleton_once(self):
        self.db.execute("DELETE FROM planning_state")
        self.service.mark_reset_pending()

        self.service.bump(self.db, 2)

        self.assertEqual(dict(self.state()), {"revision": 2, "updated_at": self.now})
        self.db.execute("DELETE FROM planning_state")
        with self.assertRaises(AppError):
            self.service.bump(self.db)

        # #4686: with the unit of work's commit hook the reset is used up only when
        # the first write commits; a rolled-back first write leaves it armed.
        pending: list = []
        service = PlanningRevisionService(
            PlanningStateRepository(), lambda: self.now, pending.append
        )
        service.mark_reset_pending()
        service.bump(self.db)
        self.assertEqual(self.state()["revision"], 1)
        pending.clear()  # rollback: the commit callbacks are dropped
        self.db.execute("DELETE FROM planning_state")
        service.bump(self.db, 2)
        self.assertEqual(self.state()["revision"], 2)
        for callback in pending:  # commit
            callback()
        self.db.execute("DELETE FROM planning_state")
        with self.assertRaises(AppError) as error:
            service.bump(self.db)
        self.assertEqual(error.exception.reason, "database_corrupt")

        # Outside a unit of work the hook runs at once, inside bump, without hanging.
        immediate = PlanningRevisionService(
            PlanningStateRepository(), lambda: self.now, lambda callback: callback()
        )
        immediate.mark_reset_pending()
        immediate.bump(self.db)
        self.db.execute("DELETE FROM planning_state")
        with self.assertRaises(AppError):
            immediate.bump(self.db)


class PlanningRevisionResetCommitTests(unittest.TestCase):
    def test_a_refused_first_write_after_a_purge_leaves_the_next_write_working(self):
        # #4686: the first plan write after the purge is refused and rolls back; the
        # next one still recreates the revision row instead of failing as corrupt.
        manager = temp_database(self, schema=True)
        with manager.unit_of_work() as db:
            db.execute("DELETE FROM planning_state")
        service = PlanningRevisionService(
            PlanningStateRepository(), lambda: "now", manager.after_commit
        )
        service.mark_reset_pending()

        with self.assertRaises(AppError), manager.unit_of_work() as db:
            service.bump(db)
            raise AppError(409, "Plan-Prüfung", reason="plan_check_blocked")
        with manager.unit_of_work() as db:
            service.bump(db)
        with manager.reader() as db:
            self.assertEqual(service.read(db), 1)
        with manager.unit_of_work() as db:
            db.execute("DELETE FROM planning_state")
            with self.assertRaises(AppError) as error:
                service.bump(db)
        self.assertEqual(error.exception.reason, "database_corrupt")


if __name__ == "__main__":
    unittest.main()
