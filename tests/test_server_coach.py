"""Server integration tests for coach."""

import unittest

from server_test_support import ServerTestCase

from backend.http_api import server as http_server_module


class ServerCoachTests(ServerTestCase):
    def test_coach_http_server_retains_threading_contract(self):
        from http.server import ThreadingHTTPServer

        self.assertTrue(
            issubclass(http_server_module.CoachHTTPServer, ThreadingHTTPServer)
        )
        self.assertTrue(http_server_module.CoachHTTPServer.daemon_threads)
        self.assertEqual(http_server_module.CoachHTTPServer.request_queue_size, 32)


if __name__ == "__main__":
    unittest.main()
