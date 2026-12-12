"""Server integration tests for database."""

import ast
import dataclasses
import http.client
import json
import os
import sqlite3
import sys
import tempfile
import threading
import unittest
import zipfile
from contextlib import contextmanager
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

# The repository root, for running this file as a script with --write.
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import snapshot_seed
from garmin_support import save_garmin
from server_test_support import ServerTestCase, create_test_session, server
from support import isolated_server

from backend import privacy as privacy_module
from backend.db.repositories import ProfileRepository
from backend.db.schema import (
    CURRENT_DATABASE_INDEXES,
    CURRENT_DATABASE_SCHEMA,
    configure_cipher,
    database_index_names,
    database_schema_is_current,
    database_table_names,
)
from backend.errors import AppError
from backend.http_api import bootstrap_state as bootstrap_state_module
from backend.http_api import server as http_server_module
from backend.http_api.bootstrap_state import (
    PublicBootstrapDependencies,
    PublicBootstrapService,
)
from backend.http_api.export_streams import ExportStreamTransport
from backend.http_api.readiness import ReadinessService
from backend.http_api.response_transport import STREAM_CHUNK_BYTES
from backend.runtime import maintenance as runtime_maintenance
from backend.sync import queue as sync_queue

SERVER_PHRASE = "synthetic server phrase"


BOOTSTRAP_CONTRACT = (
    Path(__file__).resolve().parents[1] / "docs" / "bootstrap-contract.md"
)
CONTRACT_BEGIN = "<!-- BEGIN GENERATED BOOTSTRAP -->\n"
CONTRACT_END = "<!-- END GENERATED BOOTSTRAP -->\n"
WRITE_DOCS = "--write" in sys.argv


def _bootstrap_placeholders() -> set[str]:
    """Keys that ``PublicBootstrapService.read`` always fills with an empty literal."""
    # The module as imported: in the container image it is not under the tests mount.
    source = Path(bootstrap_state_module.__file__)
    return {
        str(key.value)
        for node in ast.walk(ast.parse(source.read_text(encoding="utf-8")))
        if isinstance(node, ast.Dict)
        for key, value in zip(node.keys, node.values, strict=True)
        if isinstance(key, ast.Constant)
        and isinstance(value, ast.List | ast.Dict)
        and not (value.elts if isinstance(value, ast.List) else value.keys)
    }


def _json_type(value) -> str:
    return {
        type(None): "null",
        bool: "boolean",
        int: "number",
        float: "number",
        str: "string",
        list: "list",
        dict: "object",
    }[type(value)]


def bootstrap_contract(state: dict) -> str:
    """The top-level shape of ``GET /api/bootstrap`` on an empty database."""
    placeholders = _bootstrap_placeholders()
    lines = ["| Field | Type | Fields or note |", "| --- | --- | --- |"]
    for key in sorted(state):
        value = state[key]
        if key in placeholders and value in ([], {}):
            note = "always empty here; its area route loads it"
        elif isinstance(value, dict):
            note = ", ".join(f"`{name}`" for name in sorted(value))
        else:
            note = ""
        lines.append(f"| `{key}` | {_json_type(value)} | {note} |")
    lines += [
        "",
        "`state_versions` markers: "
        + ", ".join(f"`{name}`" for name in sorted(state["state_versions"]))
        + ".",
    ]
    return "\n".join(lines) + "\n"


class ServerDatabaseTests(ServerTestCase):
    def test_bootstrap_contract_is_current(self):
        # A Personal API key adds fields to the Garmin state; render without one.
        with patch.object(
            server.CONFIG_HOLDER,
            "value",
            replace(server.CONFIG_HOLDER.value, garmin_personal_api_key=""),
        ):
            state = server.PUBLIC_STATE.bootstrap_service().read()
        rendered = bootstrap_contract(state)
        document = BOOTSTRAP_CONTRACT.read_text(encoding="utf-8")
        before, rest = document.split(CONTRACT_BEGIN, 1)
        if WRITE_DOCS:
            document = (
                before
                + CONTRACT_BEGIN
                + rendered
                + CONTRACT_END
                + rest.split(CONTRACT_END, 1)[1]
            )
            BOOTSTRAP_CONTRACT.write_text(document, encoding="utf-8", newline="\n")
        self.assertEqual(
            document.split(CONTRACT_BEGIN, 1)[1].split(CONTRACT_END, 1)[0],
            rendered,
            "Regenerate with: python tests/test_server_database.py --write "
            "ServerDatabaseTests.test_bootstrap_contract_is_current",
        )

    def test_shared_database_resources_have_one_backend_owner(self):
        self.assertIs(server.database_manager(), server.database_manager.manager)

    def test_unavailable_sqlcipher_closes_manager_for_changed_secure_configuration(
        self,
    ):
        manager = server.database_manager()
        configured = replace(server.CONFIG_HOLDER.value, app_password=SERVER_PHRASE)
        with (
            patch.object(server.CONFIG_HOLDER, "value", configured),
            patch.object(server, "SQLCIPHER_AVAILABLE", False),
            self.assertRaisesRegex(RuntimeError, "SQLCipher"),
        ):
            server.database_manager()

        with (
            self.assertRaisesRegex(RuntimeError, "database manager is closed"),
            manager.unit_of_work(),
        ):
            pass

    def test_database_uses_exact_current_schema(self):
        server.initialise_database()
        with server.database_manager().unit_of_work() as db:
            self.assertEqual(
                db.execute("PRAGMA foreign_keys").fetchone()["foreign_keys"], 1
            )
            self.assertTrue(database_schema_is_current(db))
            self.assertEqual(database_table_names(db), set(CURRENT_DATABASE_SCHEMA))
            self.assertEqual(database_index_names(db), CURRENT_DATABASE_INDEXES)

    def test_provider_services_are_recreated_with_database_manager(self):
        first_http_client = server.PROVIDER_TRANSPORT.json_http_client()
        self.assertIs(server.PROVIDER_TRANSPORT.json_http_client(), first_http_client)
        first_refresh_tracker = server.PROVIDER_SYNC.refresh_tracker()
        server.database_manager.reset()

        second_refresh_tracker = server.PROVIDER_SYNC.refresh_tracker()

        self.assertIsNot(second_refresh_tracker, first_refresh_tracker)
        # The shared transport holds no database state and outlives the manager.
        self.assertIs(server.PROVIDER_TRANSPORT.json_http_client(), first_http_client)

    def test_initialise_database_rejects_a_non_current_schema_without_modifying_it(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            database_path = Path(temporary) / "partial.db"
            connection = sqlite3.connect(database_path)
            try:
                connection.execute(
                    "CREATE TABLE unexpected_records (id TEXT PRIMARY KEY)"
                )
                connection.commit()
            finally:
                connection.close()

            config = replace(server.CONFIG_HOLDER.value, app_password="")
            try:
                with (
                    patch.object(server.CONFIG_HOLDER, "value", config),
                    patch.object(server, "DATA_DIR", Path(temporary)),
                    patch.object(server, "DB_PATH", database_path),
                    self.assertRaises(RuntimeError),
                ):
                    server.initialise_database()
            finally:
                server.database_manager.reset()

            connection = sqlite3.connect(database_path)
            try:
                tables = {
                    row[0]
                    for row in connection.execute(
                        "SELECT name FROM sqlite_master WHERE type='table'"
                    ).fetchall()
                    if not str(row[0]).startswith("sqlite_")
                }
            finally:
                connection.close()
            self.assertEqual(tables, {"unexpected_records"})

    def test_database_initialization_does_not_recover_jobs(self):
        with patch.object(
            sync_queue.SyncJobQueueService, "resume_interrupted"
        ) as sync_recovery:
            server.initialise_database()
        sync_recovery.assert_not_called()

    def test_startup_ends_the_open_in_app_turns_an_earlier_release_left(self):
        # #4404: no worker runs them; an MCP turn is stored completed and stays.
        receipt = json.dumps({"change_summary": ["kept"], "pending_tool_calls": [1]})
        rows = (
            ("open-queued", "queued", receipt),
            ("open-running", "running", "not json"),
            ("done", "completed", receipt),
            ("mcp:a1", "completed", receipt),
            ("mcp:a2", "running", receipt),
        )
        with server.database_manager().unit_of_work() as db:
            for turn_id, status, stored in rows:
                db.execute(
                    "INSERT INTO coach_commands(id, client_turn_id, intent, "
                    "target_system, status, receipt, created_at, updated_at) "
                    "VALUES (?, ?, '{}', 'local', ?, ?, 't0', 't0')",
                    (turn_id, turn_id, status, stored),
                )

        server.initialise_database()

        with server.database_manager().unit_of_work() as db:
            stored = {
                row["client_turn_id"]: row
                for row in db.execute(
                    "SELECT client_turn_id, status, receipt FROM coach_commands"
                ).fetchall()
            }
        for turn_id in ("open-queued", "open-running"):
            self.assertEqual(stored[turn_id]["status"], "completed")
            ended = json.loads(stored[turn_id]["receipt"])
            self.assertEqual(ended["status"], "failed")
            self.assertFalse(ended["awaiting_clarification"])
            self.assertTrue(ended["error"])
            self.assertNotIn("pending_tool_calls", ended)
        self.assertEqual(
            json.loads(stored["open-queued"]["receipt"])["change_summary"], ["kept"]
        )
        self.assertEqual(stored["done"]["receipt"], receipt)
        self.assertEqual(stored["mcp:a1"]["receipt"], receipt)
        self.assertEqual(stored["mcp:a2"]["status"], "running")

    def test_key_value_repository_preserves_get_and_upsert_contract(self):
        repository = server.KeyValueRepository(lambda: "2026-09-01T00:00:00+00:00")
        with server.database_manager().unit_of_work() as db:
            self.assertIsNone(repository.get(db, "repository-test"))
            repository.set(db, "repository-test", "first")
            self.assertEqual(repository.get(db, "repository-test"), "first")
            repository.set(db, "repository-test", "second")
            self.assertEqual(repository.get(db, "repository-test"), "second")

    def test_profile_repository_preserves_serialized_profile_contract(self):
        repository = ProfileRepository(
            server.KeyValueRepository(lambda: "2026-09-01T00:00:00+00:00")
        )
        payload = json.dumps(
            {"name": "Ada", "timezone": "Europe/Berlin"}, ensure_ascii=False
        )
        with server.database_manager().unit_of_work() as db:
            self.assertIsInstance(repository.get(db), str)
            repository.set(db, payload)
            self.assertEqual(repository.get(db), payload)

    def test_local_public_state_reuses_request_database_connections(self):
        backend = (
            server.sqlite_backend
            if server.CONFIG_HOLDER.value.app_password
            else server.sqlite3
        )
        real_connect = backend.connect
        with patch.object(backend, "connect", wraps=real_connect) as connect:
            server.PUBLIC_STATE.bootstrap_service().read()
        self.assertEqual(connect.call_count, 1)

    def test_public_bootstrap_resolves_active_manager_after_restore(self):
        class Manager:
            def __init__(self):
                self.closed = False
                self.unit_of_work_calls = 0

            @contextmanager
            def unit_of_work(self):
                self.unit_of_work_calls += 1
                if self.closed:
                    raise RuntimeError("database manager is closed")
                yield object()

            read_snapshot = unit_of_work

        old_manager = Manager()
        new_manager = Manager()
        active_manager = [old_manager]

        def manager_factory():
            return active_manager[0]

        key_values = Mock()
        key_values.get_in_transaction.return_value = ""
        owners = {
            field.name: Mock()
            for field in dataclasses.fields(PublicBootstrapDependencies)
            if field.name.endswith(("_service", "_reader", "_repository"))
        }
        service = PublicBootstrapService(
            PublicBootstrapDependencies(
                **owners,
                database_manager=manager_factory,
                config=SimpleNamespace(
                    garmin_tokenstore=str(Path("missing-garmin-tokenstore")),
                    intervals_api_key="",
                    wahoo_configured=False,
                ),
                app_name="Pacecraft",
                app_version="test",
                key_values=key_values,
                diagnostic_capture=Mock(),
                sync_period_defaults={"garmin": 30},
                all_sync_days=3650,
            )
        )
        # A restore swaps the manager after the service was built.
        old_manager.closed = True
        active_manager[0] = new_manager

        result = service.read()

        self.assertIn("configured", result)
        self.assertEqual(old_manager.unit_of_work_calls, 0)
        self.assertGreater(new_manager.unit_of_work_calls, 0)

    def test_composed_handler_resolves_current_auth_service_after_database_manager_change(
        self,
    ):
        handler_class = server.HTTP_API.request_handler_class()
        handler_class.protocol_version = "HTTP/1.1"
        httpd = http_server_module.CoachHTTPServer(("127.0.0.1", 0), handler_class)
        worker = threading.Thread(target=httpd.serve_forever, daemon=True)
        worker.start()
        connection = http.client.HTTPConnection(
            "127.0.0.1", httpd.server_port, timeout=5
        )

        def library_status(token):
            connection.request(
                "GET",
                "/api/profile",
                headers={"Cookie": f"ic_session={token}"},
            )
            response = connection.getresponse()
            return response.status, json.loads(response.read())

        try:
            with patch.object(
                server.app_config, "security_configuration_error", return_value=None
            ):
                original_manager = server.database_manager()
                original_token = create_test_session(server)
                status, _payload = library_status(original_token)
                self.assertEqual(status, 200)
                original_auth = server.session_auth_service()
                keep_alive_socket = connection.sock
                self.assertIsNotNone(keep_alive_socket)

                with tempfile.TemporaryDirectory(
                    prefix="session-auth-manager-switch-"
                ) as directory:
                    switched_db = Path(directory) / "switched.db"
                    with patch.object(server, "DB_PATH", switched_db):
                        switched_manager = server.database_manager()
                        try:
                            self.assertIsNot(switched_manager, original_manager)
                            server.initialise_database()
                            barrier = threading.Barrier(8)
                            auth_services = []
                            errors = []

                            def resolve_auth_service():
                                try:
                                    barrier.wait(timeout=5)
                                    auth_services.append(server.session_auth_service())
                                except Exception as error:  # noqa: BLE001 - Collect every worker-thread failure for the main-thread assertion.
                                    errors.append(error)

                            resolvers = [
                                threading.Thread(target=resolve_auth_service)
                                for _ in range(8)
                            ]
                            for resolver in resolvers:
                                resolver.start()
                            for resolver in resolvers:
                                resolver.join(5)
                            self.assertEqual(errors, [])
                            self.assertEqual(len(auth_services), 8)
                            switched_auth = auth_services[0]
                            self.assertTrue(
                                all(auth is switched_auth for auth in auth_services)
                            )
                            self.assertIsNot(switched_auth, original_auth)
                            switched_token = create_test_session(server)

                            status, payload = library_status(switched_token)
                            self.assertEqual(status, 200)
                            self.assertIn("profile", payload)
                            self.assertIs(connection.sock, keep_alive_socket)
                        finally:
                            server.database_manager.reset()
        finally:
            connection.close()
            httpd.shutdown()
            worker.join(5)
            httpd.server_close()

    def privacy_archive(self):
        path = server.PRIVACY.archive_export_service().create_file()
        self.addCleanup(path.unlink, missing_ok=True)
        return zipfile.ZipFile(path)

    @staticmethod
    def archive_lines(archive, name):
        return [json.loads(line) for line in archive.read(name).splitlines() if line]

    def test_privacy_export_contains_provider_state_without_sessions_or_credentials(
        self,
    ):
        save_garmin({"source": "Garmin", "days": []})
        server.key_value_service().set(
            "calendar_display", json.dumps({"past_weeks": 2, "future_weeks": 6})
        )
        server.key_value_service().set("openai_conversation_id", "conv-test")
        with self.privacy_archive() as archive:
            names = set(archive.namelist())
            garmin = json.loads(archive.read("garmin_snapshot.json"))
            state = json.loads(archive.read("application_state.json"))
            export_text = b"".join(archive.read(name) for name in names).decode("utf-8")
        self.assertEqual(garmin["source"], "Garmin")
        self.assertEqual(state["calendar_display"]["future_weeks"], 6)
        # Pacecraft plans no training and reads no weather (#4866).
        self.assertNotIn("planning.json", names)
        self.assertNotIn("weather_cache.json", names)
        self.assertNotIn("sessions.jsonl", names)
        self.assertNotIn("test-openai-key", export_text)
        self.assertNotIn("test-intervals-key", export_text)
        self.assertNotIn("test-password-123", export_text)

    def test_privacy_json_projection_filters_runtime_keys_and_preserves_malformed_json_fallbacks(
        self,
    ):
        server.key_value_service().set(
            "profile", json.dumps({"name": "Private profile"})
        )
        server.key_value_service().set("garmin_snapshot", "{")
        server.key_value_service().set("weather_cache", "{")
        server.key_value_service().set("ordinary_state", "{")
        server.key_value_service().set("job_running", "true")
        server.key_value_service().set("job_status", "done")

        with self.privacy_archive() as archive:
            state = json.loads(archive.read("application_state.json"))
            garmin = json.loads(archive.read("garmin_snapshot.json"))

        self.assertNotIn("profile", state)
        self.assertNotIn("garmin_snapshot", state)
        # The retired weather cache stays out (#4866).
        self.assertNotIn("weather_cache", state)
        self.assertNotIn("job_running", state)
        self.assertNotIn("job_status", state)
        self.assertEqual(state["ordinary_state"], "{")
        # Activities are in garmin_activities.jsonl, not the snapshot (#4866).
        self.assertEqual(garmin, {})

    def test_privacy_export_zip_streams_collections_and_contains_complete_manifest(
        self,
    ):
        snapshot_seed.save_snapshot(
            server.SYNC_PERSISTENCE.state_repository(),
            {
                "export-test": True,
                "synced_at": "2026-09-01",
                "athlete": {},
                "recent_activities": [],
                "recent_wellness": [],
                "upcoming_calendar": [],
            },
        )
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO remote_links(entity_kind, local_id, provider, remote_id, "
                "sync_state) VALUES ('body_composition', '2026-09-01', 'garmin', "
                "'weight-1', 'synced')"
            )
        temporary = server.PRIVACY.archive_export_service().create_file()
        try:
            with zipfile.ZipFile(temporary) as archive:
                names = set(archive.namelist())
                manifest = json.loads(archive.read("manifest.json"))
                self.assertEqual(manifest["format"], "intervals-coach-privacy-export")
                self.assertEqual(manifest["format_version"], 27)
                self.assertEqual(manifest["status"], "complete")
                self.assertIn("snapshots.jsonl", names)
                self.assertIn("remote_links.jsonl", names)
                links = [
                    json.loads(line)
                    for line in archive.read("remote_links.jsonl").splitlines()
                ]
                self.assertEqual(len(links), 1)
                self.assertEqual(links[0]["remote_id"], "weight-1")
                self.assertEqual(links[0]["provider"], "garmin")
                self.assertIn("profile.json", names)
                self.assertNotIn("sessions.jsonl", names)
                self.assertEqual(
                    manifest["categories"],
                    sorted(
                        name.rsplit(".", 1)[0]
                        for name in names
                        if name != "manifest.json"
                    ),
                )
                self.assertEqual(
                    manifest["jsonl_files"],
                    sorted(name for name in names if name.endswith(".jsonl")),
                )
                state = json.loads(archive.read("application_state.json"))
                self.assertTrue(
                    {"profile", "garmin_snapshot", "weather_cache"}.isdisjoint(state)
                )
                snapshots = [
                    json.loads(line)
                    for line in archive.read("snapshots.jsonl").splitlines()
                ]
                self.assertTrue(
                    any(item["payload"].get("export-test") for item in snapshots)
                )
        finally:
            temporary.unlink(missing_ok=True)

        class ExportHandler:
            def __init__(self):
                self.payload = b""
                self.path = None

            def send_file_stream(self, path, _content_type, _filename, **kwargs):
                self.path = path
                self.payload = path.read_bytes()
                if kwargs.get("cleanup"):
                    path.unlink()

        handler = ExportHandler()
        server.HTTP_API.export_stream_transport().stream_privacy_export(handler)
        self.assertTrue(handler.payload.startswith(b"PK"))
        self.assertFalse(handler.path.exists())

    def test_privacy_export_compression_does_not_block_a_consistent_snapshot_writer(
        self,
    ):
        service = server.PRIVACY.archive_export_service()
        profile_service = server.ATHLETE_DATA.profile()
        before = {**profile_service.get(), "name": "Before export"}
        profile_service.save(before)
        compression_started = threading.Event()
        release_compression = threading.Event()
        original_write_jsonl = service._write_jsonl

        def pause_compression(archive, name, rows, deadline):
            if not compression_started.is_set():
                compression_started.set()
                if not release_compression.wait(5):
                    raise TimeoutError("synthetic compression barrier timed out")
            original_write_jsonl(archive, name, rows, deadline)

        service._write_jsonl = pause_compression
        exported_files = []
        export_errors = []

        def create_export():
            try:
                exported_files.append(service.create_file())
            except Exception as exc:  # noqa: BLE001 - Collect every worker-thread failure for the main-thread assertion.
                export_errors.append(exc)

        exporter = threading.Thread(target=create_export)
        exporter.start()
        self.assertTrue(compression_started.wait(2))

        write_completed = threading.Event()

        def update_profile():
            with server.database_manager().unit_of_work() as db:
                server.ATHLETE_DATA.profile().save_in_transaction(
                    {**before, "name": "During export"}, db
                )
            write_completed.set()

        writer = threading.Thread(target=update_profile)
        writer.start()
        try:
            self.assertTrue(write_completed.wait(2))
        finally:
            release_compression.set()
            exporter.join(5)
            writer.join(5)

        self.assertFalse(exporter.is_alive())
        self.assertFalse(writer.is_alive())
        self.assertEqual(export_errors, [])
        self.assertEqual(server.ATHLETE_DATA.profile().get()["name"], "During export")
        try:
            with zipfile.ZipFile(exported_files[0]) as archive:
                snapshot_profile = json.loads(archive.read("profile.json"))
                self.assertEqual(snapshot_profile["name"], "Before export")
        finally:
            exported_files[0].unlink(missing_ok=True)

    def test_privacy_download_routes_stream_through_the_transport(self):
        from support import dispatch_route

        from backend.http_api.privacy_get import PrivacyGetRoutes

        routes = {
            "/api/privacy/export": "stream_privacy_export",
            "/api/privacy/backup": "stream_database_backup",
        }
        for path, stream_method in routes.items():
            with self.subTest(path=path):
                handler = object.__new__(server.HTTP_API.request_handler_class())
                handler.path = path
                transport = Mock()
                transport_factory = Mock(return_value=transport)
                route = PrivacyGetRoutes(transport_factory, Mock())
                self.assertTrue(dispatch_route(route, handler, path))
                getattr(transport, stream_method).assert_called_once_with(handler)
                transport_factory.assert_called_once_with()

    def test_privacy_archive_export_enforces_free_space_size_timeout_and_cleanup(self):
        service = server.PRIVACY.archive_export_service()
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            no_space_config = replace(
                service._config,
                data_dir=data_dir,
                minimum_free_bytes=10**12,
                disk_usage=lambda _path: Mock(free=0),
            )
            with (
                patch.object(service, "_config", no_space_config),
                self.assertRaises(AppError) as no_space,
            ):
                service.create_file()
            self.assertEqual(no_space.exception.status, 507)
            self.assertEqual(list(data_dir.iterdir()), [])

            too_large_config = replace(
                service._config,
                data_dir=data_dir,
                maximum_bytes=1,
                minimum_free_bytes=1,
                disk_usage=lambda _path: Mock(free=10**12),
            )
            with (
                patch.object(service, "_config", too_large_config),
                self.assertRaises(AppError) as too_large,
            ):
                service.create_file()
            self.assertEqual(too_large.exception.status, 413)
            self.assertEqual(list(data_dir.iterdir()), [])

            clock = Mock(side_effect=[0, 1])
            timeout_config = replace(
                service._config,
                data_dir=data_dir,
                minimum_free_bytes=1,
                time_limit_seconds=0,
                monotonic=clock,
                disk_usage=lambda _path: Mock(free=10**12),
            )
            with (
                patch.object(service, "_config", timeout_config),
                self.assertRaises(AppError) as timeout,
            ):
                service.create_file()
            self.assertEqual(timeout.exception.status, 408)
            self.assertEqual(list(data_dir.iterdir()), [])

            # The failed export left no writer behind.
            with server.database_manager().unit_of_work(timeout=1):
                pass

    def privacy_export_in(self, data_dir):
        service = server.PRIVACY.archive_export_service()
        config = replace(
            service._config,
            data_dir=data_dir,
            minimum_free_bytes=1,
            disk_usage=lambda _path: Mock(free=10**12),
        )
        return service, patch.object(service, "_config", config)

    def test_interrupted_privacy_export_leaves_no_plaintext_archive(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            service, configured = self.privacy_export_in(data_dir)
            with (
                configured,
                patch.object(
                    service, "_application_state", side_effect=KeyboardInterrupt
                ),
                self.assertRaises(KeyboardInterrupt),
            ):
                service.create_file()
            self.assertEqual(list(data_dir.iterdir()), [])

    def test_streamed_privacy_export_leaves_no_archive_after_the_response(self):
        with tempfile.TemporaryDirectory() as temporary:
            data_dir = Path(temporary)
            service, configured = self.privacy_export_in(data_dir)
            handler = object.__new__(server.HTTP_API.request_handler_class())
            handler.send_response = Mock()
            handler.send_header = Mock()
            handler.end_headers = Mock()
            handler.wfile = BytesIO()
            transport = ExportStreamTransport(
                Mock(side_effect=RuntimeError("unused database backup")),
                lambda: service,
            )
            with configured:
                transport.stream_privacy_export(handler)
            self.assertTrue(zipfile.is_zipfile(BytesIO(handler.wfile.getvalue())))
            self.assertEqual(list(data_dir.iterdir()), [])

    def test_file_stream_uses_bounded_chunks_and_cleans_up_after_disconnect(self):
        class RecordingWriter:
            def __init__(self):
                self.writes = []

            def write(self, data):
                self.writes.append(data)
                return len(data)

        class FailingWriter:
            def write(self, _data):
                raise BrokenPipeError()

        with tempfile.TemporaryDirectory() as temp_root:
            path = Path(temp_root) / "export.zip"
            path.write_bytes(b"x" * (STREAM_CHUNK_BYTES * 2 + 1))
            handler = object.__new__(server.HTTP_API.request_handler_class())
            handler.send_response = Mock()
            handler.send_header = Mock()
            handler.end_headers = Mock()
            writer = RecordingWriter()
            handler.wfile = writer
            handler.client_disconnect_errors = (BrokenPipeError,)
            handler.log_client_disconnect = Mock()
            handler.send_file_stream(path, "application/octet-stream", "export.zip")
            self.assertEqual(
                sum(len(data) for data in writer.writes), STREAM_CHUNK_BYTES * 2 + 1
            )
            self.assertTrue(
                all(len(data) <= STREAM_CHUNK_BYTES for data in writer.writes)
            )

            path.write_bytes(b"x")
            handler.wfile = FailingWriter()
            handler.send_file_stream(
                path, "application/octet-stream", "export.zip", cleanup=True
            )
            handler.log_client_disconnect.assert_called_once()
            self.assertFalse(path.exists())

    def test_privacy_delete_leaves_a_stored_openai_conversation_at_the_provider(self):
        # The athlete decided the remote copy stays; no request is made (#4404).
        server.key_value_service().set("openai_conversation_id", "conv-test")
        preview = server.PRIVACY.delete_service().preview()
        self.assertNotIn("openai_conversation", preview)
        self.assertTrue(any("OpenAI" in line for line in preview["remote_untouched"]))
        result = server.PRIVACY.delete_service().delete(
            privacy_module.PRIVACY_DELETE_CONFIRMATION_TEXT
        )
        self.assertTrue(result["local_data_deleted"])
        self.assertNotIn("remote_delete_attempted", result)
        self.assertNotIn("remote_conversation_deleted", result)
        self.assertIn("remote_untouched", result)

    def test_privacy_delete_preview_covers_every_durable_table_and_reports_counts(self):
        expected_tables = set(CURRENT_DATABASE_SCHEMA)
        scoped_tables = {
            table
            for _category, _label, tables in privacy_module.PRIVACY_DELETE_SCOPE
            for table in tables
        }
        self.assertEqual(scoped_tables, expected_tables)
        server.key_value_service().set("openai_conversation_id", "conv-test")
        preview = server.PRIVACY.delete_service().preview()
        self.assertEqual(
            {item["id"] for item in preview["categories"]},
            {item[0] for item in privacy_module.PRIVACY_DELETE_SCOPE}
            | {
                privacy_module.RECOVERY_COPIES_CATEGORY,
                privacy_module.AUTOMATIC_BACKUPS_CATEGORY,
                privacy_module.LOG_FILES_CATEGORY,
            },
        )
        self.assertEqual(preview["confirmation_text"], "LOKALE DATEN LÖSCHEN")
        self.assertTrue(preview["remote_untouched"])
        result = server.PRIVACY.delete_service().delete(
            privacy_module.PRIVACY_DELETE_CONFIRMATION_TEXT
        )
        self.assertTrue(result["local_data_deleted"])
        self.assertEqual(
            set(result["deleted_categories"]),
            {item[0] for item in privacy_module.PRIVACY_DELETE_SCOPE}
            | {
                privacy_module.RECOVERY_COPIES_CATEGORY,
                privacy_module.AUTOMATIC_BACKUPS_CATEGORY,
                privacy_module.LOG_FILES_CATEGORY,
            },
        )
        with server.database_manager().unit_of_work() as db:
            for table in expected_tables - {"kv"}:
                self.assertEqual(
                    db.execute(f"SELECT COUNT(*) AS count FROM {table}").fetchone()[
                        "count"
                    ],
                    0,
                )

    def test_privacy_delete_rolls_back_earlier_table_deletes_on_sql_failure(self):
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "INSERT INTO nutrition_logs(id, meal_date, logged_at, meal_type, "
                "description, kcal, created_at, updated_at) VALUES ('meal-1', "
                "'2026-09-01', '2026-09-01T08:00:00Z', 'breakfast', "
                "'Synthetic private meal', 400, '2026-09-01T00:00:00Z', "
                "'2026-09-01T00:00:00Z')"
            )
        snapshot_seed.save_snapshot(
            server.SYNC_PERSISTENCE.state_repository(),
            {
                "synced_at": "synthetic",
                "recent_activities": [],
                "recent_wellness": [],
                "upcoming_calendar": [],
            },
        )
        with server.database_manager().unit_of_work() as db:
            db.execute(
                "CREATE TRIGGER synthetic_privacy_abort BEFORE DELETE ON snapshots "
                "BEGIN SELECT RAISE(ABORT, 'synthetic rollback'); END"
            )
        try:
            with self.assertRaises(sqlite3.DatabaseError):
                server.PRIVACY.delete_service().delete(
                    privacy_module.PRIVACY_DELETE_CONFIRMATION_TEXT
                )
        finally:
            with server.database_manager().unit_of_work() as db:
                db.execute("DROP TRIGGER synthetic_privacy_abort")
        with server.database_manager().unit_of_work() as db:
            self.assertGreater(
                db.execute("SELECT COUNT(*) AS count FROM nutrition_logs").fetchone()[
                    "count"
                ],
                0,
            )
            self.assertGreater(
                db.execute("SELECT COUNT(*) AS count FROM snapshots").fetchone()[
                    "count"
                ],
                0,
            )

    def test_bootstrap_reuses_one_database_connection_for_local_reads(self):
        with patch.object(server.sqlite3, "connect", wraps=sqlite3.connect) as connect:
            server.PUBLIC_STATE.bootstrap_service().read()
        self.assertEqual(connect.call_count, 1)

    def test_bootstrap_opens_its_snapshot_through_the_context(self):
        real_manager = server.database_manager

        def manager_factory():
            return real_manager()

        # The bootstrap opens its snapshot through the context; the provider state
        # and key values still look the server global up.
        with (
            patch.object(server, "database_manager", side_effect=manager_factory),
            patch.object(server.APP, "database", side_effect=manager_factory) as app,
        ):
            server.PUBLIC_STATE.bootstrap_service().read()

        app.assert_called()

    def test_backup_export_helpers_are_dependency_light_and_preserve_bounds(self):
        from backend.backup import export as backup_export
        from backend.backup.export import application_state, manifest, write_jsonl_rows

        source = Path(backup_export.__file__).read_text(encoding="utf-8")
        self.assertNotIn("import server", source)
        self.assertIn("class PrivacyArchiveExportService", source)
        self.assertIn("def create_file(self)", source)
        server_source = Path(server.__file__).read_text(encoding="utf-8")
        self.assertNotIn("def _privacy_export_file", server_source)
        self.assertIn(
            "def build_privacy",
            Path(privacy_module.__file__).read_text(encoding="utf-8"),
        )

        class Rows:
            def execute(self, query):
                if query.startswith("SELECT key, value FROM kv"):
                    return [
                        {"key": "visible", "value": '{"enabled":true}'},
                        {"key": "raw", "value": "not-json"},
                        {"key": "job_status", "value": "running"},
                    ]
                raise AssertionError(query)

        db = Rows()
        self.assertEqual(
            application_state(db, excluded_keys={"profile"}),
            {"raw": "not-json", "visible": {"enabled": True}},
        )

        archive_buffer = BytesIO()
        with zipfile.ZipFile(archive_buffer, "w") as archive:
            write_jsonl_rows(
                archive,
                "rows.jsonl",
                [{"id": "one"}],
                10,
                now=lambda: 1,
                timeout_error=lambda: RuntimeError("timeout"),
            )
            self.assertEqual(
                manifest(
                    ["rows.jsonl", "profile.json"],
                    exported_at="now",
                    format_version=1,
                    jsonl_files={"rows.jsonl"},
                )["categories"],
                ["profile", "rows"],
            )
        with (
            self.assertRaises(RuntimeError),
            zipfile.ZipFile(BytesIO(), "w") as archive,
        ):
            write_jsonl_rows(
                archive,
                "rows.jsonl",
                [{"id": "one"}],
                0,
                now=lambda: 1,
                timeout_error=lambda: RuntimeError("timeout"),
            )
        with (
            self.assertRaisesRegex(OverflowError, "too large"),
            zipfile.ZipFile(BytesIO(), "w") as archive,
        ):
            archive.writestr("profile.json", "x" * 64)
            write_jsonl_rows(
                archive,
                "rows.jsonl",
                ({"id": index} for index in range(1000)),
                10,
                now=lambda: 1,
                timeout_error=lambda: RuntimeError("timeout"),
                max_bytes=32,
                size_error=lambda: OverflowError("too large"),
            )

    def test_maintenance_gate_clears_after_restore_exception(self):
        gate = runtime_maintenance.MaintenanceGate()
        with self.assertRaises(RuntimeError), gate.restore():
            raise RuntimeError("restore failed")
        self.assertEqual(gate.state(), {"active": False, "running_operations": 0})

    @unittest.skipUnless(
        server.SQLCIPHER_AVAILABLE,
        "SQLCipher ist in dieser Testumgebung nicht verfügbar.",
    )
    def test_sqlcipher_database_returns_mapping_rows(self):
        with tempfile.TemporaryDirectory() as temp_root:
            data_dir = Path(temp_root) / "data"
            config = replace(
                server.CONFIG_HOLDER.value, app_password="test-password-123"
            )
            with (
                patch.object(server, "DATA_DIR", data_dir),
                patch.object(server, "DB_PATH", data_dir / "intervals-coach.db"),
                patch.object(server.CONFIG_HOLDER, "value", config),
            ):
                server.initialise_database()
                with server.database_manager().unit_of_work() as db:
                    row = db.execute(
                        "SELECT value FROM kv WHERE key = 'profile'"
                    ).fetchone()
                    self.assertIsInstance(row, dict)
                    self.assertIn("value", row)

    @unittest.skipUnless(
        server.SQLCIPHER_AVAILABLE,
        "SQLCipher ist in dieser Testumgebung nicht verfügbar.",
    )
    def test_session_is_persisted_and_restored_from_database(self):
        class Handler:
            client_address = ("127.0.0.1", 8090)

            def __init__(self, cookies="", csrf=""):
                self.headers = {"Cookie": cookies, "X-CSRF-Token": csrf}

        with tempfile.TemporaryDirectory() as temp_root:
            data_dir = Path(temp_root) / "data"
            config = replace(
                server.CONFIG_HOLDER.value, app_password="test-password-123"
            )
            with (
                patch.object(server, "DATA_DIR", data_dir),
                patch.object(server, "DB_PATH", data_dir / "intervals-coach.db"),
                patch.object(server.CONFIG_HOLDER, "value", config),
            ):
                server.initialise_database()
                auth = server.session_auth_service()
                login = auth.login_user(Handler(), "test-password-123")
                token = login["session_token"]
                csrf = login["csrf"]
                restored = auth.authenticated_session(
                    Handler(f"ic_session={token}", csrf)
                )
                self.assertIsNotNone(restored)
                auth.require_csrf(Handler(f"ic_session={token}", csrf), restored)
                with server.database_manager().unit_of_work() as db:
                    row = db.execute(
                        "SELECT token_hash, csrf_hash FROM sessions"
                    ).fetchone()
                    self.assertNotEqual(row["token_hash"], token)
                    self.assertNotEqual(row["csrf_hash"], csrf)

    @unittest.skipUnless(
        server.SQLCIPHER_AVAILABLE,
        "SQLCipher ist in dieser Testumgebung nicht verfügbar.",
    )
    def test_restore_accepts_only_exact_schema_and_invalidates_sessions(self):
        password = "test-password-123"
        with tempfile.TemporaryDirectory() as temp_root:
            data_dir = Path(temp_root) / "data"
            with isolated_server(server, data_dir, app_password=password):
                server.key_value_service().set("restore-marker", "preserved")
                with server.database_manager().unit_of_work() as db:
                    db.execute(
                        "INSERT INTO sessions(token_hash, csrf_hash, expires_at, created_at, last_seen) VALUES (?, ?, ?, ?, ?)",
                        ("token", "csrf", 9999999999, "now", "now"),
                    )
                valid_backup = server.BACKUP.backup_service().read_bytes()
                restored = server.BACKUP.restore_service().restore(valid_backup)
                self.assertEqual(restored["status"], "ok")
                self.assertEqual(
                    server.key_value_service().get("restore-marker"), "preserved"
                )
                with server.database_manager().unit_of_work() as db:
                    self.assertEqual(
                        db.execute("SELECT COUNT(*) AS count FROM sessions").fetchone()[
                            "count"
                        ],
                        0,
                    )

                incomplete_path = data_dir / "incomplete.db"
                incomplete_path.write_bytes(valid_backup)
                connection = server.sqlite_backend.connect(incomplete_path, timeout=20)
                try:
                    configure_cipher(connection, password)
                    connection.execute("DROP TABLE snapshots")
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaises(AppError) as error:
                    server.BACKUP.restore_service().restore(
                        incomplete_path.read_bytes()
                    )
                self.assertEqual(error.exception.status, 400)
                self.assertEqual(
                    server.key_value_service().get("restore-marker"), "preserved"
                )
                self.assertEqual(
                    list(data_dir.glob(".intervals-coach-restore-*.db")), []
                )

                unexpected_path = data_dir / "unexpected.db"
                unexpected_path.write_bytes(valid_backup)
                connection = server.sqlite_backend.connect(unexpected_path, timeout=20)
                try:
                    configure_cipher(connection, password)
                    connection.execute(
                        "CREATE TABLE unexpected_records (id TEXT PRIMARY KEY)"
                    )
                    connection.commit()
                finally:
                    connection.close()
                with self.assertRaises(AppError) as error:
                    server.BACKUP.restore_service().restore(
                        unexpected_path.read_bytes()
                    )
                self.assertEqual(error.exception.status, 400)
                self.assertEqual(
                    server.key_value_service().get("restore-marker"), "preserved"
                )
                self.assertEqual(
                    list(data_dir.glob(".intervals-coach-restore-*.db")), []
                )

    @unittest.skipUnless(
        server.SQLCIPHER_AVAILABLE,
        "SQLCipher ist in dieser Testumgebung nicht verfügbar.",
    )
    def test_restore_makes_interrupted_sync_job_claimable(self):
        with (
            tempfile.TemporaryDirectory(prefix="audit-encrypted-") as directory,
            isolated_server(
                server, Path(directory), app_password="synthetic-password-123"
            ),
        ):
            job = server.SYNC_JOB_QUEUE.service().enqueue(
                "garmin", "refresh", {"days": 1}
            )
            server.SYNC_JOB_QUEUE.store().claim()
            backup = server.BACKUP.backup_service().read_bytes()
            server.SYNC_JOB_QUEUE.outcome_service().update(job["id"], "completed")
            self.assertTrue(server.BACKUP.restore_service().restore(backup)["restored"])
            self.assertEqual(
                server.SYNC_JOB_QUEUE.service().state(job["id"])["status"], "queued"
            )
            self.assertEqual(server.SYNC_JOB_QUEUE.store().claim()["id"], job["id"])

    def test_readiness_fails_when_database_is_unavailable(self):
        manager = server.database_manager()
        with patch.object(
            manager, "read_snapshot", side_effect=OSError("database unavailable")
        ):
            readiness = ReadinessService(
                lambda: manager,
                Path(os.environ["DATA_DIR"]),
                runtime_maintenance.MAINTENANCE_GATE,
            ).state()
        self.assertEqual(readiness["status"], "not_ready")
        self.assertFalse(readiness["ready"])
        self.assertFalse(readiness["checks"]["database"])
        self.assertFalse(readiness["checks"]["schema"])

    def test_readiness_fails_during_database_maintenance(self):
        maintenance_gate = runtime_maintenance.MaintenanceGate()
        with tempfile.TemporaryDirectory() as data_dir, maintenance_gate.restore():
            readiness = ReadinessService(
                server.database_manager,
                Path(data_dir),
                maintenance_gate,
            ).state()
        self.assertEqual(readiness["status"], "not_ready")
        self.assertFalse(readiness["ready"])
        self.assertFalse(readiness["checks"]["maintenance"])
        self.assertTrue(readiness["maintenance"]["active"])

    def test_privacy_delete_removes_change_history(self):
        server.ATHLETE_DATA.profile().save({"name": "Ada"})
        self.assertTrue(server.HISTORY.change_history_service().list())
        server.PRIVACY.delete_service().delete(
            privacy_module.PRIVACY_DELETE_CONFIRMATION_TEXT
        )
        self.assertEqual(server.HISTORY.change_history_service().list(), [])


if __name__ == "__main__":
    if WRITE_DOCS:
        sys.argv.remove("--write")
    unittest.main()
