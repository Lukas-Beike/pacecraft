from __future__ import annotations

import ast
import unittest

try:
    from .architecture_analysis import (
        parse_python as _parse,
    )
    from .architecture_analysis import (
        request_handler_definition as _request_handler_definition,
    )
    from .architecture_registry import (
        BACKEND_ROOT,
        SERVER_COMPOSITION_CONTROL_FLOW,
        SERVER_PATH,
    )
except ImportError:
    from architecture_analysis import (
        parse_python as _parse,
    )
    from architecture_analysis import (
        request_handler_definition as _request_handler_definition,
    )
    from architecture_registry import (
        BACKEND_ROOT,
        SERVER_COMPOSITION_CONTROL_FLOW,
        SERVER_PATH,
    )


class ServerCompositionArchitectureTests(unittest.TestCase):
    def test_request_handler_response_methods_only_delegate_socket_writes(self) -> None:
        _parse(SERVER_PATH)
        handler = _request_handler_definition()
        delegated_methods = {
            "send_sse_headers": "send_sse_headers",
            "send_sse_event": "send_sse_event",
            "send_json": "send_json",
            "send_file_stream": "send_file_stream",
            "send_bytes": "send_bytes",
            "send_static": "send_static",
        }
        for method_name, transport_method in delegated_methods.items():
            with self.subTest(method=method_name):
                method = next(
                    node
                    for node in handler.body
                    if isinstance(node, ast.FunctionDef) and node.name == method_name
                )
                calls = [
                    node
                    for node in ast.walk(method)
                    if isinstance(node, ast.Call)
                    and ast.unparse(node.func)
                    == f"self.dependencies.response_transport.{transport_method}"
                ]
                self.assertEqual(len(calls), 1)

    def test_post_handler_preserves_authentication_csrf_and_maintenance_order(
        self,
    ) -> None:
        _parse(SERVER_PATH)
        handler = _request_handler_definition()
        post = next(
            node
            for node in handler.body
            if isinstance(node, ast.FunctionDef) and node.name == "_post"
        )
        source = ast.unparse(post)
        ordered_calls = (
            "dependencies.route_table.match",
            "self.auth_service.require_auth",
            "self.auth_service.require_csrf",
            "dependencies.maintenance_gate.operation",
            "self.auth_service.authenticated_session",
            "route.handle",
        )
        # The public and ungated branches call route.handle earlier; the last
        # call is the one inside the maintenance gate.
        positions = [source.index(call) for call in ordered_calls[:-1]]
        positions.append(source.rindex(ordered_calls[-1]))
        self.assertEqual(positions, sorted(positions))

    def test_athlete_clock_receives_profile_service_without_server_callback(
        self,
    ) -> None:
        tree = _parse(SERVER_PATH)
        assignment = next(
            node
            for node in tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "ATHLETE_CLOCK"
                for target in node.targets
            )
        )

        self.assertIsInstance(assignment.value, ast.Call)
        self.assertEqual(ast.unparse(assignment.value.func), "AthleteLocalClock")
        self.assertEqual(
            [ast.unparse(argument) for argument in assignment.value.args],
            ["ATHLETE_PROFILE_SERVICE"],
        )
        self.assertEqual(assignment.value.keywords, [])

    def test_session_auth_cache_state_is_owned_by_http_api_auth(self) -> None:
        auth_tree = _parse(BACKEND_ROOT / "http_api" / "auth.py")
        self.assertTrue(
            any(
                isinstance(node, ast.ClassDef)
                and node.name == "SessionAuthServiceCache"
                for node in auth_tree.body
            )
        )
        self.assertTrue(
            any(
                isinstance(node, ast.FunctionDef)
                and node.name == "get_session_auth_service"
                for node in auth_tree.body
            )
        )
        self.assertTrue(
            any(
                isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "RATE_LIMITER"
                    for target in node.targets
                )
                and ast.unparse(node.value) == "RateLimiter()"
                for node in auth_tree.body
            )
        )
        server_tree = _parse(SERVER_PATH)
        server_assignments = {
            target.id
            for node in server_tree.body
            if isinstance(node, (ast.Assign, ast.AnnAssign))
            for target in (
                node.targets if isinstance(node, ast.Assign) else [node.target]
            )
            if isinstance(target, ast.Name)
        }
        self.assertTrue(
            {
                "SESSION_AUTH_SERVICE",
                "SESSION_AUTH_SIGNATURE",
                "RATE_LIMITER",
            }.isdisjoint(server_assignments)
        )
        auth_imports = [
            alias.name
            for node in server_tree.body
            if isinstance(node, ast.ImportFrom)
            and node.module == "backend.http_api.auth"
            for alias in node.names
        ]
        self.assertIn("get_session_auth_service", auth_imports)
        self.assertNotIn("RATE_LIMITER", auth_imports)
        self.assertNotIn("SESSION_AUTH_SERVICE_CACHE", auth_imports)

    def test_provider_refresh_tracker_cache_is_owned_by_sync_refresh(self) -> None:
        refresh_tree = _parse(BACKEND_ROOT / "sync" / "refresh.py")
        self.assertTrue(
            any(
                isinstance(node, ast.ClassDef)
                and node.name == "ProviderRefreshTrackerCache"
                for node in refresh_tree.body
            )
        )
        wiring_tree = _parse(BACKEND_ROOT / "sync" / "wiring.py")
        builder = next(
            node
            for node in wiring_tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "build_provider_sync"
        )
        tracker_factory = next(
            node
            for node in builder.body
            if isinstance(node, ast.FunctionDef) and node.name == "refresh_tracker"
        )
        self.assertIn(
            "refresh.PROVIDER_REFRESH_TRACKER_CACHE.get",
            ast.unparse(tracker_factory),
        )
        server_tree = _parse(SERVER_PATH)
        provider_sync = next(
            node
            for node in server_tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "PROVIDER_SYNC"
                for target in node.targets
            )
        )
        self.assertIn("build_provider_sync", ast.unparse(provider_sync.value))
        self.assertFalse(
            any(
                isinstance(node, ast.FunctionDef)
                and node.name
                in {
                    "provider_refresh_tracker",
                    "sync_operation_observer",
                    "provider_freshness_service",
                }
                for node in server_tree.body
            )
        )

    def test_provider_http_client_cache_is_owned_by_provider_transport(self) -> None:
        transport_tree = _parse(BACKEND_ROOT / "providers" / "transport_wiring.py")
        builder = next(
            node
            for node in transport_tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "build_provider_transport"
        )
        json_client = next(
            node
            for node in builder.body
            if isinstance(node, ast.FunctionDef) and node.name == "json_http_client"
        )
        self.assertIn(
            "provider_http.JSON_HTTP_CLIENT_CACHE.get",
            ast.unparse(json_client),
        )
        transport_module = _parse(BACKEND_ROOT / "providers" / "http.py")
        self.assertTrue(
            any(
                isinstance(node, ast.ClassDef) and node.name == "JsonHttpClientCache"
                for node in transport_module.body
            )
        )
        server_tree = _parse(SERVER_PATH)
        provider_transport = next(
            node
            for node in server_tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "PROVIDER_TRANSPORT"
                for target in node.targets
            )
        )
        self.assertIn(
            "build_provider_transport",
            ast.unparse(provider_transport.value),
        )
        self.assertFalse(
            any(
                isinstance(node, ast.FunctionDef)
                and node.name in {"provider_http_client", "intervals_client"}
                for node in server_tree.body
            )
        )

    def test_athlete_data_takes_no_snapshot_and_intervals_operation_is_explicit(
        self,
    ) -> None:
        server_tree = _parse(SERVER_PATH)
        athlete_data = next(
            node
            for node in server_tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "ATHLETE_DATA"
                for target in node.targets
            )
        )
        # The athlete assembly reads canonical records only; its snapshot reader
        # went with the dead training_snapshot reader (#1416).
        self.assertNotIn("snapshot_reader", ast.unparse(athlete_data.value))

        provider_transport = next(
            node
            for node in server_tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "PROVIDER_TRANSPORT"
                for target in node.targets
            )
        )
        self.assertIn(
            "intervals_operation=INTERVALS_RESYNC_GATE.operation",
            ast.unparse(provider_transport.value),
        )

    def test_the_intervals_client_runs_inside_its_operation_gate(self) -> None:
        transport_tree = _parse(BACKEND_ROOT / "providers" / "transport_wiring.py")
        builder = next(
            node
            for node in transport_tree.body
            if isinstance(node, ast.FunctionDef)
            and node.name == "build_provider_transport"
        )
        client_factory = next(
            node
            for node in builder.body
            if isinstance(node, ast.FunctionDef) and node.name == "intervals_client"
        )
        self.assertIn("operation=intervals_operation", ast.unparse(client_factory))

    def test_sync_persistence_reads_go_through_their_helpers(
        self,
    ) -> None:
        server_tree = _parse(SERVER_PATH)
        helper_names = {"sync_state_repository", "sync_daily_markers"}
        helpers = [
            node
            for node in server_tree.body
            if isinstance(node, ast.FunctionDef) and node.name in helper_names
        ]
        self.assertEqual({helper.name for helper in helpers}, helper_names)
        helper_nodes = {id(node) for helper in helpers for node in ast.walk(helper)}

        raw_access = [
            node.lineno
            for node in ast.walk(server_tree)
            if isinstance(node, ast.Attribute)
            and isinstance(node.value, ast.Name)
            and node.value.id == "SYNC_PERSISTENCE"
            and node.attr in {"state_repository", "daily_markers"}
            and id(node) not in helper_nodes
        ]
        self.assertEqual(
            [],
            raw_access,
            "Sync state and marker reads must use their helpers:\n"
            + "\n".join(f"server.py:{line}" for line in raw_access),
        )

    def test_canonical_read_is_composed_once_in_server(self) -> None:
        server_tree = _parse(SERVER_PATH)
        reads = [
            node
            for node in server_tree.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "CANONICAL_READ"
                for target in node.targets
            )
        ]
        self.assertEqual(1, len(reads))
        composed = reads[0].value
        assert isinstance(composed, ast.Call)
        self.assertEqual("CanonicalTableReader", ast.unparse(composed.func))
        constructed = [
            node.lineno
            for node in ast.walk(server_tree)
            if isinstance(node, ast.Call)
            and ast.unparse(node.func) == "CanonicalTableReader"
        ]
        self.assertEqual([composed.lineno], constructed)

    def test_startup_sweeps_orphaned_staging_files_once_before_workers(self) -> None:
        server_tree = _parse(SERVER_PATH)
        sweeps = [
            ast.unparse(node)
            for node in ast.walk(server_tree)
            if isinstance(node, ast.Call)
            and ast.unparse(node.func).endswith("remove_orphaned_staging_files")
        ]
        self.assertEqual(["remove_orphaned_staging_files(DATA_DIR, LOGGER)"], sweeps)

        main = next(
            node
            for node in server_tree.body
            if isinstance(node, ast.FunctionDef) and node.name == "main"
        )
        statements = [ast.unparse(statement) for statement in main.body]
        sweep = statements.index(sweeps[0])
        # The database opens first; a wrong key stops start-up there (#2912).
        self.assertTrue(
            statements[sweep - 1].startswith("try:\n    initialise_database()\n")
        )
        first_start = min(
            index
            for index, statement in enumerate(main.body)
            if any(
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "start"
                for node in ast.walk(statement)
            )
        )
        self.assertLess(sweep, first_start)

    def test_server_composition_bodies_do_not_own_domain_or_io_logic(self) -> None:
        tree = _parse(SERVER_PATH)
        functions = {
            node.name: node
            for node in tree.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        control_flow = {
            name
            for name, function in functions.items()
            if any(
                isinstance(
                    node,
                    (
                        ast.If,
                        ast.For,
                        ast.AsyncFor,
                        ast.While,
                        ast.Try,
                        ast.With,
                        ast.AsyncWith,
                        ast.Match,
                    ),
                )
                for node in ast.walk(function)
            )
        }
        self.assertEqual(SERVER_COMPOSITION_CONTROL_FLOW, control_flow)

        forbidden_calls = {
            "execute",
            "executemany",
            "fetchone",
            "fetchall",
            "urlopen",
            "send_request",
            "request",
            "post",
            "put",
            "delete",
            "open",
            "read",
            "write",
            "read_bytes",
            "write_bytes",
            "read_text",
            "write_text",
            "connect",
        }
        violations = [
            f"{function.name}:{node.lineno}:{ast.unparse(node.func)}"
            for function in functions.values()
            for node in ast.walk(function)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr in forbidden_calls
        ]
        self.assertEqual([], violations)

    def test_request_handler_does_not_reintroduce_state_event_orchestration(
        self,
    ) -> None:
        request_handler = _request_handler_definition()
        methods = {
            node.name
            for node in request_handler.body
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        }
        self.assertTrue(
            {"send_state_event_batch", "handle_state_events"}.isdisjoint(methods)
        )
