"""Availability regressions using isolated sockets and synthetic inputs only."""

from __future__ import annotations

import logging
import socket
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
from unittest.mock import Mock, patch

from backend.errors import AppError
from backend.http_api.auth import SessionAuthService
from backend.http_api.handler import RequestHandler
from backend.http_api.rate_limit import RateLimiter
from backend.http_api.server import CoachHTTPServer
from backend.runtime.socket_deadline import SocketDeadline


class HttpResourceLimitsTests(unittest.TestCase):
    def test_login_throttles_before_reading_and_counts_malformed_requests(self):
        config = SimpleNamespace(app_password="synthetic-password-123")
        auth = SessionAuthService(Mock(), config, True, RateLimiter())
        handler = Mock(client_address=("127.0.0.1", 1))
        handler.read_json.side_effect = AppError(400, "synthetic malformed JSON")
        for _ in range(5):
            with self.assertRaises(AppError) as caught:
                auth.login_user(handler)
            self.assertEqual(caught.exception.status, 400)
        with self.assertRaises(AppError) as caught:
            auth.login_user(handler)
        self.assertEqual(caught.exception.status, 429)
        self.assertEqual(handler.read_json.call_count, 5)

    def test_login_normal_body_is_admitted_once_and_wrong_password_stays_401(self):
        limiter = Mock()
        limiter.allow.return_value = (True, 0)
        auth = SessionAuthService(
            Mock(),
            SimpleNamespace(app_password="synthetic-password-123"),
            True,
            limiter,
        )
        handler = Mock(client_address=("127.0.0.1", 1))
        handler.read_json.return_value = {"password": "wrong"}
        with self.assertRaises(AppError) as caught:
            auth.login_user(handler)
        self.assertEqual(caught.exception.status, 401)
        limiter.allow.assert_called_once_with("login:127.0.0.1", 5, 900)
        handler.read_json.assert_called_once_with()

    def test_handler_slots_recover_when_thread_start_fails(self):
        class OneSlotServer(CoachHTTPServer):
            max_active_requests = 1

        with OneSlotServer(("127.0.0.1", 0), BaseHTTPRequestHandler) as server:
            with (
                patch.object(
                    ThreadingHTTPServer,
                    "process_request",
                    side_effect=RuntimeError("synthetic"),
                ),
                self.assertRaises(RuntimeError),
            ):
                server.process_request(Mock(), ("127.0.0.1", 1))
            self.assertTrue(server._request_slots.acquire(blocking=False))
            server._request_slots.release()

    def test_saturated_handler_budget_rejects_and_recovers(self):
        entered = threading.Event()
        release = threading.Event()

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                entered.set()
                release.wait(2)
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass

        class OneSlotServer(CoachHTTPServer):
            max_active_requests = 1

        with OneSlotServer(("127.0.0.1", 0), Handler) as server:
            worker = threading.Thread(
                target=server.serve_forever, kwargs={"poll_interval": 0.01}
            )
            worker.start()
            try:
                with socket.create_connection(
                    server.server_address, timeout=2
                ) as first:
                    first.sendall(b"GET / HTTP/1.0\r\n\r\n")
                    self.assertTrue(entered.wait(1))
                    with socket.create_connection(
                        server.server_address, timeout=2
                    ) as rejected:
                        self.assertEqual(rejected.recv(1), b"")
                    release.set()
                    self.assertIn(b"200", first.recv(1024))
                self.assertTrue(server._request_slots.acquire(timeout=1))
                server._request_slots.release()
                with socket.create_connection(
                    server.server_address, timeout=2
                ) as recovered:
                    recovered.sendall(b"GET / HTTP/1.0\r\n\r\n")
                    self.assertIn(b"200", recovered.recv(1024))
            finally:
                release.set()
                server.shutdown()
                worker.join(2)

    def test_input_deadlines_interrupt_drips_but_do_not_limit_response_duration(self):
        completed = threading.Event()

        class Handler(RequestHandler):
            input_timeout_seconds = 0.2
            dependencies = SimpleNamespace(
                max_body_bytes=1024, logger=logging.getLogger("test.resource_limits")
            )

            def do_POST(self):
                try:
                    self.read_json()
                    time.sleep(0.3)
                    self.send_response(200)
                    self.end_headers()
                except TimeoutError, AppError:
                    self.close_connection = True
                finally:
                    completed.set()

            def log_message(self, *args):
                pass

        for initial, suffix in (
            (b"POST / HTTP/1.0\r\nX-Test: ", b"x"),
            (
                b"POST / HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: 1000\r\n\r\n",
                b" ",
            ),
            (
                b"POST / HTTP/1.0\r\nContent-Type: application/json\r\nContent-Length: 2\r\n\r\n{}",
                None,
            ),
        ):
            with self.subTest(suffix=suffix):
                reader, writer = socket.socketpair()
                writer.settimeout(2)
                worker = threading.Thread(
                    target=Handler, args=(reader, ("127.0.0.1", 1), Mock())
                )
                worker.start()
                try:
                    writer.sendall(initial)
                    if suffix:
                        for _ in range(50):
                            time.sleep(0.01)
                            try:
                                writer.sendall(suffix)
                            except OSError:
                                break
                        try:
                            data = writer.recv(1024)
                        except ConnectionError:
                            data = b""
                        self.assertEqual(data, b"")
                    else:
                        self.assertIn(b"200", writer.recv(1024))
                    worker.join(1)
                    self.assertFalse(worker.is_alive())
                finally:
                    writer.close()
                    reader.close()
                    worker.join(2)

    def test_cancelled_deadline_cannot_interrupt_later_socket_use(self):
        reader, writer = socket.socketpair()
        try:
            with SocketDeadline(reader, 0.05) as deadline:
                deadline.cancel()
                time.sleep(0.08)
                writer.sendall(b"ok")
                self.assertEqual(reader.recv(2), b"ok")
        finally:
            reader.close()
            writer.close()


if __name__ == "__main__":
    unittest.main()
