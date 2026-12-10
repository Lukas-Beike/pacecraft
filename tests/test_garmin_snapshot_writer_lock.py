"""Garmin snapshot writers must share the one process-wide Garmin lock.

The Garmin sync service and the Morning Body Battery refresh both write Garmin
snapshots. They coordinate through ``shared_garmin_sync_lock()``; if either
side is wired to a different lock, the two writers can interleave. The sync
service is built through the production ``build_garmin``; the Morning gate is
built directly because its server.py wiring is not importable here. Collaborators
are inert mocks, and no Garmin, OpenAI or database access happens.
"""

import unittest
from collections.abc import Iterator
from contextlib import contextmanager

from support import garmin_services

from backend.sync import garmin_service
from backend.sync.garmin_service import GarminSyncCoordination, shared_garmin_sync_lock

WAIT_SECONDS = 5


class _NoopGate:
    @contextmanager
    def operation(self) -> Iterator[None]:
        yield


class GarminSnapshotWriterLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self.lock = shared_garmin_sync_lock()
        self.assertFalse(self.lock.locked(), "Garmin lock leaked from another test")

    def test_shared_lock_is_the_module_level_garmin_lock(self) -> None:
        self.assertIs(shared_garmin_sync_lock(), garmin_service.GARMIN_SYNC_LOCK)
        self.assertIs(shared_garmin_sync_lock(), shared_garmin_sync_lock())

    def test_production_garmin_sync_service_uses_the_global_lock(self) -> None:
        sync_service = garmin_services().sync_service()

        self.assertFalse(sync_service.running())
        self.assertTrue(self.lock.acquire(timeout=WAIT_SECONDS))
        try:
            self.assertTrue(sync_service.running())
        finally:
            self.lock.release()
        self.assertFalse(sync_service.running())

    def test_sync_coordination_reports_running_while_the_lock_is_held(self) -> None:
        coordination = GarminSyncCoordination()

        self.assertFalse(coordination.running())
        self.assertTrue(self.lock.acquire(timeout=WAIT_SECONDS))
        try:
            self.assertTrue(coordination.running())
        finally:
            self.lock.release()
        self.assertFalse(coordination.running())

    def test_sync_coordination_refuses_a_held_lock_without_blocking(self) -> None:
        coordination = GarminSyncCoordination()

        self.assertTrue(self.lock.acquire(timeout=WAIT_SECONDS))
        try:
            self.assertFalse(coordination.acquire())
            self.assertFalse(coordination.acquire(timeout=0))
        finally:
            self.lock.release()

        self.assertTrue(coordination.acquire(timeout=0))
        coordination.release()
        self.assertFalse(self.lock.locked())


if __name__ == "__main__":
    unittest.main()
