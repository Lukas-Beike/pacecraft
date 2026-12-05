"""A route's time splits into waiting and working, and the read caches are counted (#4623)."""

from __future__ import annotations

import threading
import unittest
from typing import Any, cast

from backend.db.manager import kept_read_counts, kept_until_change
from backend.observability import RouteTimings
from backend.runtime import request_wait
from backend.runtime.heavy_reads import HeavyReadGate


class _Manager:
    """The three calls a kept read makes of its manager, at a fixed revision."""

    def __init__(self) -> None:
        self.revision = 1

    def read_revision(self) -> int:
        return self.revision

    def holds_lease(self) -> bool:
        return False

    def may_wait_for_read(self, _leased: bool) -> bool:
        return True


class RequestWaitTests(unittest.TestCase):
    def test_a_request_takes_what_it_waited_and_the_next_starts_at_zero(self) -> None:
        request_wait.start()
        request_wait.add(0.25)
        request_wait.add(0.5)
        request_wait.add(-1)  # never negative
        self.assertEqual(request_wait.take_ms(), 750.0)
        self.assertEqual(request_wait.take_ms(), 0.0)

    def test_a_wait_outside_a_request_is_dropped(self) -> None:
        seen: list[float] = []

        def other() -> None:
            request_wait.add(5)  # a thread that never started a request
            seen.append(request_wait.take_ms())

        thread = threading.Thread(target=other)
        thread.start()
        thread.join(5)
        self.assertEqual(seen, [0.0])

    def test_the_heavy_read_gate_adds_a_real_wait(self) -> None:
        gate = HeavyReadGate(wait_s=0.05)
        inside, release = threading.Event(), threading.Event()

        def holder() -> None:
            with gate.held():
                inside.set()
                release.wait(5)

        thread = threading.Thread(target=holder)
        thread.start()
        inside.wait(5)
        request_wait.start()
        with gate.held():
            pass
        waited = request_wait.take_ms()
        release.set()
        thread.join(5)
        self.assertGreaterEqual(waited, 40.0)


class RouteTimingsWaitTests(unittest.TestCase):
    def test_the_summary_carries_the_queueing_share_of_the_same_samples(self) -> None:
        timings = RouteTimings()
        for index in range(1, 11):
            timings.record("GET /api/performance", index * 100.0, index * 10.0)
        timings.record("GET /api/profile", 50.0)  # no wait given: zero
        rows = {row["route"]: row for row in timings.summary()}
        performance = rows["GET /api/performance"]
        self.assertEqual((performance["p50_ms"], performance["wait_p50_ms"]), (500, 50))
        self.assertEqual(
            (performance["p95_ms"], performance["wait_p95_ms"]), (1000, 100)
        )
        self.assertEqual(rows["GET /api/profile"]["wait_p95_ms"], 0)


class KeptReadCountsTests(unittest.TestCase):
    def test_a_caller_waiting_for_another_callers_read_counts_it_as_queueing(
        self,
    ) -> None:
        manager = _Manager()
        started, release = threading.Event(), threading.Event()

        def slow() -> object:
            started.set()
            release.wait(5)
            return object()

        kept = kept_until_change(lambda: cast(Any, manager), slow, wait_s=5.0)
        leader = threading.Thread(target=kept)
        leader.start()
        started.wait(5)
        waited: list[float] = []

        def follower() -> None:
            request_wait.start()
            kept()
            waited.append(request_wait.take_ms())

        follow = threading.Thread(target=follower)
        follow.start()
        # The follower has found the leader's read running and blocks on it.
        threading.Event().wait(0.1)
        release.set()
        leader.join(5)
        follow.join(5)
        self.assertEqual(len(waited), 1)
        self.assertGreaterEqual(waited[0], 80.0)

    def test_a_kept_read_counts_its_fill_then_its_hits_and_a_new_revision_fills_again(
        self,
    ) -> None:
        manager = _Manager()
        kept = kept_until_change(lambda: cast(Any, manager), lambda: object())
        before = kept_read_counts()
        first = kept()
        self.assertIs(kept(), first)
        self.assertIs(kept(), first)
        manager.revision = 2
        self.assertIsNot(kept(), first)
        after = kept_read_counts()
        self.assertEqual(
            {name: after[name] - before[name] for name in after},
            {"hits": 2, "fills": 2, "waits": 0},
        )


if __name__ == "__main__":
    unittest.main()
