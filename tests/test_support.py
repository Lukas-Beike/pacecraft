import io
import re
import socket
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

from support import (
    VIOLATIONS,
    IntervalsRequestRecorder,
    RealNetworkCall,
    RecordedIntervalsClient,
    parsed_workout_fixture,
)


class SupportFixtureTests(unittest.TestCase):
    def test_workout_fixture_has_the_provider_shape(self):
        workout = parsed_workout_fixture(
            600, sport="Run", kind="hr", units="hr_zone", value=1
        )
        self.assertEqual(workout["type"], "Run")
        self.assertEqual(workout["workout_doc"]["steps"][0]["hr"]["units"], "hr_zone")

    def test_recorded_intervals_client_records_safe_mutation_metadata(self):
        recorder = IntervalsRequestRecorder()
        client = RecordedIntervalsClient(recorder)
        client.create_library_workouts(
            [
                {
                    "name": "Synthetic",
                    "description": "",
                    "type": "Ride",
                    "target": "AUTO",
                }
            ]
        )
        self.assertEqual(recorder.mutations[0]["method"], "POST")
        self.assertEqual(recorder.mutations[0]["path"], "/athlete/0/workouts")
        self.assertEqual(recorder.mutations[0]["payload_count"], 1)

    def test_server_test_support_import_never_reads_the_dotenv_file(self):
        script = """
import os, sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, sys.argv[1])
read = Path.read_text
def deny(path, *args, **kwargs):
    if path.name == '.env':
        raise AssertionError('Environment file access forbidden')
    return read(path, *args, **kwargs)
with patch.object(Path, 'read_text', deny):
    import server_test_support
"""
        result = subprocess.run(
            [sys.executable, "-c", script, str(Path(__file__).parent)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class NetworkGuardTests(unittest.TestCase):
    def setUp(self):
        refused_before = len(VIOLATIONS)
        self.addCleanup(lambda: VIOLATIONS.__delitem__(slice(refused_before, None)))

    def test_a_real_outbound_call_fails_loudly_and_is_recorded(self):
        stream, datagram = socket.SOCK_STREAM, socket.SOCK_DGRAM
        calls = (
            lambda: socket.socket(type=stream).connect(("198.51.100.7", 9)),
            lambda: socket.socket(type=stream).connect_ex(("198.51.100.7", 9)),
            lambda: socket.socket(type=datagram).connect(("198.51.100.7", 9)),
            lambda: socket.socket(type=datagram).sendto(b"x", ("198.51.100.7", 9)),
            lambda: socket.socket(type=datagram).sendmsg(
                [b"x"], [], 0, ("198.51.100.7", 9)
            ),
            lambda: socket.getaddrinfo("provider.example.com", 443),
            lambda: socket.gethostbyname("provider.example.com"),
            lambda: socket.gethostbyaddr("198.51.100.7"),
            lambda: urllib.request.urlopen("https://provider.example.com/", timeout=1),
        )
        self.assertFalse(issubclass(RealNetworkCall, Exception))
        for call in calls:
            before = len(VIOLATIONS)
            with (
                self.subTest(call=call),
                self.assertRaisesRegex(RealNetworkCall, "real network call"),
            ):
                call()
            self.assertEqual(len(VIOLATIONS), before + 1)

    def test_a_refusal_in_a_worker_thread_fails_the_server_test_class(self):
        from server_test_support import ServerTestCase

        class Probe(ServerTestCase):
            def test_a_thread_reaches_for_the_network(self):
                def reach():
                    try:
                        socket.getaddrinfo("provider.example.com", 443)
                    except RealNetworkCall:
                        pass  # the app's own thread would swallow or print it

                thread = threading.Thread(target=reach)
                thread.start()
                thread.join()

        result = unittest.TextTestRunner(stream=io.StringIO()).run(
            unittest.defaultTestLoader.loadTestsFromTestCase(Probe)
        )
        self.assertEqual(len(result.errors), 1)
        self.assertIn("Real network calls were refused", result.errors[0][1])

    def test_a_connected_udp_route_probe_sends_nothing_and_stays_allowed(self):
        for family, probe in (
            (socket.AF_INET, "192.0.2.1"),
            (socket.AF_INET6, "2001:db8::1"),
        ):
            with socket.socket(family, socket.SOCK_DGRAM) as udp:
                try:
                    udp.connect((probe, 9))
                except (
                    OSError
                ):  # no route in a sealed sandbox; the guard did not refuse
                    pass

    def test_loopback_and_unix_fixtures_keep_working(self):
        with socket.create_server(("127.0.0.1", 0)) as listener:
            with socket.create_connection(listener.getsockname(), timeout=2):
                pass
            self.assertTrue(socket.getaddrinfo("localhost", listener.getsockname()[1]))
        with tempfile.TemporaryDirectory() as folder:
            path = str(Path(folder) / "s")
            with socket.socket(socket.AF_UNIX) as server:
                server.bind(path)
                server.listen(1)
                with socket.socket(socket.AF_UNIX) as client:
                    client.connect(path)


# Test modules whose temporary databases use another row factory than the app's,
# with the reason (#3466). Production reads dicts, so code tested against
# sqlite3.Row can pass on a row type it never meets (#3435).
OTHER_ROW_FACTORIES = {
    "test_db_manager.py": "tests the connection manager itself with positional reads",
}


class TempDatabaseRowFactoryTests(unittest.TestCase):
    def test_temporary_databases_read_rows_like_the_app_unless_listed(self):
        overriding = set()
        for path in sorted(Path(__file__).parent.glob("test_*.py")):
            text = path.read_text(encoding="utf-8")
            for match in re.finditer(r"temp_database\(", text):
                depth, end = 1, match.end()
                while depth:
                    depth += {"(": 1, ")": -1}.get(text[end], 0)
                    end += 1
                factory = re.search(
                    r"row_factory\s*=\s*([\w.]+)", text[match.end() : end]
                )
                if factory and factory[1] not in {
                    "row_factory",
                    "production_row_factory",
                }:
                    overriding.add(path.name)
        self.assertEqual(overriding, set(OTHER_ROW_FACTORIES))


if __name__ == "__main__":
    unittest.main()
