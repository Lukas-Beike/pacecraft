"""Heavy view reads run one at a time, with a bounded wait (#3029)."""

from __future__ import annotations

import ast
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

from backend.http_api.handler import RequestHandler
from backend.http_api.route_table import (
    HEAVY_READ_ROUTES,
    Access,
    Route,
    RouteTable,
)
from backend.runtime.heavy_reads import HeavyReadGate

ROOT = Path(__file__).resolve().parents[1]


class HeavyReadGateTests(unittest.TestCase):
    def test_a_second_read_waits_for_the_first(self) -> None:
        gate = HeavyReadGate(wait_s=5.0)
        events: list[str] = []
        first_inside, release = threading.Event(), threading.Event()

        def first() -> None:
            with gate.held():
                events.append("first in")
                first_inside.set()
                release.wait(5)
                events.append("first out")

        def second() -> None:
            with gate.held():
                events.append("second in")

        threads = [threading.Thread(target=first), threading.Thread(target=second)]
        threads[0].start()
        first_inside.wait(5)
        threads[1].start()
        threads[1].join(0.2)
        self.assertEqual(events, ["first in"], "the second read waits")
        release.set()
        for thread in threads:
            thread.join(5)
        self.assertEqual(events, ["first in", "first out", "second in"])
        self.assertEqual(gate.summary()["timeouts"], 0)

    def test_the_wait_is_bounded_and_counted(self) -> None:
        gate = HeavyReadGate(wait_s=0.05)
        inside, release = threading.Event(), threading.Event()

        def stuck() -> None:
            with gate.held():
                inside.set()
                release.wait(5)

        thread = threading.Thread(target=stuck)
        thread.start()
        inside.wait(5)
        ran = []
        with gate.held():  # a stuck read never blocks the next one for long
            ran.append(True)
        release.set()
        thread.join(5)
        self.assertEqual(ran, [True])
        summary = gate.summary()
        self.assertEqual(summary["timeouts"], 1)
        self.assertGreaterEqual(summary["longest_wait_s"], 0.04)
        self.assertEqual(
            set(summary), {"waits", "waits_over_1s", "timeouts", "longest_wait_s"}
        )
        self.assertEqual(summary["waits"], 1)

    def test_a_failing_read_releases_the_gate(self) -> None:
        gate = HeavyReadGate(wait_s=0.05)
        with self.assertRaises(RuntimeError), gate.held():
            raise RuntimeError("read failed")
        with gate.held():
            pass
        self.assertEqual(gate.summary()["timeouts"], 0)

    def test_the_response_is_sent_after_the_gate_is_released(self) -> None:
        # A slow client must not hold the gate while its response is written
        # (#3125): the read ends at send_json, and the release happens once.
        gate = HeavyReadGate(wait_s=5.0)
        handler: Any = RequestHandler.__new__(RequestHandler)
        handler.path = "/api/body/history"
        free_while_sending: list[bool] = []

        def sending(*_: Any) -> None:
            free_while_sending.append(gate._slot.acquire(blocking=False))
            gate._slot.release()

        handler.dependencies = SimpleNamespace(
            session_auth_service=lambda: Mock(require_auth=Mock(return_value={})),
            route_table=RouteTable(
                [
                    Route(
                        "GET",
                        "/api/body/history",
                        Access.SESSION,
                        lambda request_handler, _request: request_handler.send_json(
                            200, {}
                        ),
                        heavy=True,
                    )
                ]
            ),
            heavy_read_gate=gate,
            response_transport=SimpleNamespace(send_json=sending),
        )
        handler._get("/api/body/history")
        self.assertEqual(free_while_sending, [True])
        self.assertIsNone(handler._release_heavy_read)
        with gate.held() as release:  # a release inside the read frees it at once
            release()
            self.assertTrue(gate._slot.acquire(blocking=False))
            gate._slot.release()
        self.assertEqual(gate.summary()["waits"], 0)

    def test_a_client_disconnect_while_sending_releases_the_gate(self) -> None:
        # A client that hangs up while its response is sent must not keep the
        # gate from the next read.
        for error in (BrokenPipeError, ConnectionResetError):
            with self.subTest(error=error.__name__):
                gate = HeavyReadGate(wait_s=5.0)
                handler: Any = RequestHandler.__new__(RequestHandler)
                handler.path = "/api/body/history"
                auth = Mock(require_auth=Mock(return_value={}))

                def send(*_: Any, error: type[OSError] = error) -> None:
                    raise error("client gone")

                handler.dependencies = SimpleNamespace(
                    session_auth_service=lambda auth=auth: auth,
                    route_table=RouteTable(
                        [
                            Route(
                                "GET",
                                "/api/body/history",
                                Access.SESSION,
                                send,
                                heavy=True,
                            )
                        ]
                    ),
                    heavy_read_gate=gate,
                )
                # A client that hung up while the read waited fails on sending.
                inside, release = threading.Event(), threading.Event()

                def holder(
                    gate: HeavyReadGate = gate,
                    inside: threading.Event = inside,
                    release: threading.Event = release,
                ) -> None:
                    with gate.held():
                        inside.set()
                        release.wait(5)

                first = threading.Thread(target=holder)
                first.start()
                inside.wait(5)
                threading.Timer(0.2, release.set).start()
                with self.assertRaises(error):
                    handler._get("/api/body/history")
                first.join(5)
                with gate.held():
                    pass
                summary = gate.summary()
                self.assertEqual((summary["waits"], summary["timeouts"]), (1, 0))

    def test_the_heavy_routes_are_the_history_view_reads(self) -> None:
        heavy = set()
        for path in sorted((ROOT / "backend" / "http_api").glob("*.py")):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if (
                    isinstance(node, ast.Call)
                    and getattr(node.func, "id", "") == "Route"
                    and any(
                        keyword.arg == "heavy"
                        and getattr(keyword.value, "value", False) is True
                        for keyword in node.keywords
                    )
                ):
                    method, route = (ast.literal_eval(arg) for arg in node.args[:2])
                    self.assertEqual(method, "GET", path.name)
                    heavy.add(route)
        self.assertEqual(heavy, HEAVY_READ_ROUTES)
        # Joining or leaving the list is a decision: any mismatch is refused.
        for method, route, flag in (
            ("POST", "/api/body/history", True),
            ("GET", "/api/unlisted", True),
            ("GET", "/api/body/history", False),
        ):
            with (
                self.subTest(method=method, route=route),
                self.assertRaises(ValueError),
            ):
                Route(method, route, Access.SESSION, lambda *_: None, heavy=flag)


if __name__ == "__main__":
    unittest.main()
