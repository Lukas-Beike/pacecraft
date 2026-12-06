"""HTTP request adapter composed from explicit application dependencies."""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

from backend.errors import (
    DATABASE_BUSY_MESSAGE,
    NOT_FOUND_ERROR,
    AppError,
    DatabaseBusyError,
    public_error_contract,
    public_error_payload,
)
from backend.http_api.idempotency import IdempotencyStore, valid_key
from backend.http_api.requests import (
    read_body as read_request_body,
)
from backend.http_api.requests import (
    read_body_stream as read_request_body_stream,
)
from backend.http_api.requests import (
    read_json as read_request_json,
)
from backend.http_api.route_table import Access, Route, RouteRequest, RouteTable
from backend.http_api.static_assets import StaticAssetService
from backend.observability import (
    RouteTimings,
    http_access_log_level,
    redact_request_query,
)
from backend.runtime import request_wait
from backend.runtime.heavy_reads import HeavyReadGate
from backend.runtime.socket_deadline import SocketDeadline

# A request body is read in pieces of this size; each piece gets its own
# deadline, so a slow but steady upload is not cut off by one absolute window.
BODY_CHUNK_BYTES = 1024 * 1024


class ClientInputTimeout(TimeoutError):
    """The client stopped sending the request body in time."""


# A busy writer or reader pool clears once the current unit of work commits.
DATABASE_BUSY_RETRY_AFTER_SECONDS = 5


def database_busy_error() -> AppError:
    """Return the retryable public error for a busy local database."""
    return AppError(
        503,
        DATABASE_BUSY_MESSAGE,
        reason=DatabaseBusyError.reason,
        retry_after_seconds=DATABASE_BUSY_RETRY_AFTER_SECONDS,
    )


@dataclass(frozen=True)
class HttpRequestHandlerDependencies:
    app_version: str
    logger: Any
    session_auth_service: Callable[[], Any]
    route_table: RouteTable
    response_transport: Any
    maintenance_gate: Any
    redact_text: Callable[[str], str]
    internal_server_error: str
    max_body_bytes: int
    static_asset_service: StaticAssetService
    route_timings: RouteTimings = field(default_factory=RouteTimings)
    heavy_read_gate: HeavyReadGate = field(default_factory=HeavyReadGate)
    # Answers a repeated ``Idempotency-Key`` of a replayable route (#3761).
    idempotency: IdempotencyStore | None = None


class RequestHandler(BaseHTTPRequestHandler):
    input_timeout_seconds = 20
    body_chunk_bytes = BODY_CHUNK_BYTES
    dependencies: HttpRequestHandlerDependencies
    # When the current request reached the dispatch; read once by log_request.
    _dispatch_started_at: float | None = None
    # Ends the current heavy read before its response is sent (#3125).
    _release_heavy_read: Callable[[], None] | None = None
    # The store, key and path of the keyed request whose 2xx answer is stored when sent.
    _idempotent_request: tuple[IdempotencyStore, str, str] | None = None
    # Answers held until the keyed request's transaction commits (#3761).
    _held_answers: list[tuple[int, Any, Any]] | None = None
    # The keyed request's body, read before its transaction takes the writer.
    _read_body_json: dict[str, Any] | None = None
    server_version: str
    client_disconnect_errors = (
        BrokenPipeError,
        ConnectionResetError,
        ConnectionAbortedError,
        TimeoutError,
    )
    static_asset_service: StaticAssetService

    @property
    def auth_service(self) -> Any:
        return self.dependencies.session_auth_service()

    def log_request(self, code: Any = "-", size: Any = "-") -> None:
        # The response status is known only here, so the routine-poll DEBUG
        # policy is applied per request and never to inherited error messages.
        if isinstance(code, HTTPStatus):
            code = code.value
        level = http_access_log_level(self.command, urlparse(self.path).path, code)
        started = getattr(self, "_dispatch_started_at", None)
        # Read once: a later request on this keep-alive connection that never
        # reaches the dispatch (a 501, a malformed request) must not reuse it.
        self._dispatch_started_at = None
        # Time from the request's dispatch to its response status (#3017).
        duration_ms = (
            None
            if started is None
            else round((time.perf_counter() - started) * 1000, 1)
        )
        key = self._route_key()
        # Taken for every request, so a wait never carries over to the next one on this thread.
        waited_ms = request_wait.take_ms()
        if key is not None and duration_ms is not None:
            self.dependencies.route_timings.record(key, duration_ms, waited_ms)
        self._write_access_log(
            level,
            '"%s" %s %s',
            self.requestline,
            str(code),
            str(size),
            status=code,
            duration_ms=duration_ms,
        )

    def _route_key(self) -> str | None:
        """The route pattern of an API request, without ids or query; None otherwise."""
        path = urlparse(self.path).path
        if not path.startswith("/api/") or not self.command:
            return None
        found = self.dependencies.route_table.match(self.command, path)
        key = f"{self.command} {found[0].path if found else '/api/(unknown)'}"
        # A read that builds the session report is a route of its own in the timings: the report is most of its time (#4623).
        if "session_report" in parse_qs(urlparse(self.path).query).get("include", []):
            key += "?include=session_report"
        return key

    def log_message(self, fmt: str, *args: Any) -> None:
        # log_error() and other inherited message paths always stay at INFO.
        self._write_access_log(logging.INFO, fmt, *args)

    def _write_access_log(
        self, level: int, fmt: str, *args: Any, **response: Any
    ) -> None:
        path = urlparse(self.path).path
        self.dependencies.logger.log(
            level,
            redact_request_query(fmt % args),
            extra={
                "event": "http_access",
                "context": {
                    "method": self.command,
                    "path": path,
                    "request_id": getattr(self, "request_id", None),
                    **{
                        key: value
                        for key, value in response.items()
                        if value is not None
                    },
                },
            },
        )

    def setup(self) -> None:
        super().setup()
        self.connection.settimeout(20)

    def handle_one_request(self) -> None:
        try:
            with SocketDeadline(
                self.connection, self.input_timeout_seconds
            ) as deadline:
                self._header_deadline = deadline
                super().handle_one_request()
        except TimeoutError:
            self.close_connection = True

    def parse_request(self) -> bool:
        try:
            return super().parse_request()
        finally:
            self._header_deadline.cancel()

    def _read_input(self, size: int) -> bytes:
        """Read up to ``size`` body bytes, with one deadline per chunk."""
        body = bytearray()
        try:
            while len(body) < size:
                wanted = min(self.body_chunk_bytes, size - len(body))
                with SocketDeadline(self.connection, self.input_timeout_seconds):
                    chunk = self.rfile.read(wanted)
                body += chunk
                if len(chunk) < wanted:
                    break
        except TimeoutError as exc:
            raise ClientInputTimeout from exc
        return bytes(body)

    def _end_after_input_timeout(self, method: str) -> None:
        # The deadline already shut the socket down, so no response can follow.
        self.close_connection = True
        self.dependencies.logger.info(
            "HTTP client timed out sending the request body",
            extra={
                "event": "http_client_timeout",
                "context": {
                    "method": method,
                    "path": redact_request_query(self.path),
                    "request_id": self.request_id,
                },
            },
        )

    def log_client_disconnect(self) -> None:
        context = {
            "method": self.command,
            "path": urlparse(self.path).path,
            "request_id": getattr(self, "request_id", None),
        }
        for attribute, key in (
            ("_response_status", "response_status"),
            ("_response_bytes", "response_bytes"),
            ("_response_error_type", "error_type"),
        ):
            value = getattr(self, attribute, None)
            if value is not None:
                context[key] = value
        started = getattr(self, "_response_started_at", None)
        if started is not None:
            context["response_duration_ms"] = round(
                (time.perf_counter() - started) * 1000, 1
            )
        route_key = self._route_key()
        if route_key is not None:
            self.dependencies.route_timings.disconnect(route_key)
        self.dependencies.logger.info(
            "HTTP client disconnected before response completed",
            extra={
                "event": "http_client_disconnected",
                "context": context,
            },
        )

    def do_GET(self) -> None:
        self._dispatch("GET", self._get)

    def do_POST(self) -> None:
        self._dispatch("POST", self._post)

    def do_PUT(self) -> None:
        self._dispatch("PUT", self._put)

    def _dispatch(self, method: str, route: Callable[[str], None]) -> None:
        self.request_id = uuid.uuid4().hex[:12]
        self._dispatch_started_at = time.perf_counter()
        request_wait.start()
        try:
            route(urlparse(self.path).path)
        except AppError as exc:
            self._send_app_error(exc, method)
        except DatabaseBusyError:
            self._send_app_error(database_busy_error(), method)
        except ClientInputTimeout:
            self._end_after_input_timeout(method)
        except Exception:
            self.dependencies.logger.exception(
                f"Unhandled {method} error",
                extra={
                    "event": "http_unhandled_error",
                    "context": {
                        "method": method,
                        "path": redact_request_query(self.path),
                        "request_id": self.request_id,
                    },
                },
            )
            self.send_json(500, {"error": self.dependencies.internal_server_error})

    def _request(
        self, path: str, params: dict[str, str], session: dict[str, Any]
    ) -> RouteRequest:
        return RouteRequest(path, params, parse_qs(urlparse(self.path).query), session)

    def _get(self, path: str) -> None:
        found = self.dependencies.route_table.match("GET", path)
        if found is None:
            if path.startswith("/api/"):
                raise AppError(404, NOT_FOUND_ERROR)
            self.send_static(path)
            return
        route, params = found
        session: dict[str, Any] = {}
        if route.access is Access.MCP_BEARER:
            # Its own network and bearer checks; never the session (#4389).
            route.handle(self, self._request(path, params, {}))
            return
        if route.access is not Access.PUBLIC:
            session = self.auth_service.require_auth(self)
        gate = self.dependencies.heavy_read_gate.held() if route.heavy else None
        with gate or nullcontext() as release:
            self._release_heavy_read = release
            try:
                route.handle(self, self._request(path, params, session))
            finally:
                self._release_heavy_read = None

    def _post(self, path: str) -> None:
        route, params = self.dependencies.route_table.match("POST", path) or (None, {})
        if route is not None and route.access in {Access.PUBLIC, Access.MCP_BEARER}:
            # MCP runs its own network and bearer checks, never a session or
            # CSRF token, and enters the maintenance gate for tools/call (#4389).
            route.handle(self, self._request(path, params, {}))
            return
        # An unknown path gets the same checks as a registered one before its 404.
        session = self.auth_service.require_auth(self)
        self.auth_service.require_csrf(self, session)
        if route is not None and not route.gated:
            route.handle(self, self._request(path, params, session))
            return
        with self.dependencies.maintenance_gate.operation():
            # A restore may complete between the first check and entering
            # the gate and delete the session. Re-validate the session here
            # without repeating require_auth, which would spend a second
            # rate-limit slot for the same request.
            current = self.auth_service.authenticated_session(self)
            if not current:
                raise AppError(401, "Anmeldung erforderlich.")
            self.auth_service.require_csrf(self, current)
            if route is None:
                raise AppError(404, NOT_FOUND_ERROR)
            request = self._request(path, params, current)
            with self._replayable(route, request) as answered:
                if not answered:
                    route.handle(self, request)

    def _put(self, path: str) -> None:
        # The maintenance gate answers before authentication.
        with self.dependencies.maintenance_gate.operation():
            session = self.auth_service.require_auth(self)
            self.auth_service.require_csrf(self, session)
            found = self.dependencies.route_table.match("PUT", path)
            if found is None:
                raise AppError(404, NOT_FOUND_ERROR)
            route, params = found
            request = self._request(path, params, session)
            with self._replayable(route, request) as answered:
                if not answered:
                    route.handle(self, request)

    @contextmanager
    def _replayable(self, route: Route, request: RouteRequest) -> Iterator[bool]:
        """Around a route's handler: True when a kept answer was already sent.

        For a replayable route with a valid ``Idempotency-Key`` a stored result is
        answered and the caller skips the handler (#3761). Otherwise the handler
        runs inside one transaction that also keeps its 2xx answer, so a crash
        leaves both the write and its key or neither; the answer is sent once that
        transaction committed. A route whose write is followed by a remote push
        (``replay_with_write=False``: weight and body fat, one value per day) keeps
        its answer after its own commit instead. An absent or invalid key is
        today's behaviour. The handler stays in the caller, after the
        authentication, CSRF and maintenance checks.
        """
        store = self.dependencies.idempotency if route.replayable else None
        key = valid_key(self.headers.get("Idempotency-Key")) if store else None
        if store is None or key is None:
            yield False
            return
        with store.lock:
            stored = store.lookup(key, request.path)
            if stored is not None:
                self.send_json(*stored)
                yield True
                return
            self._idempotent_request = (store, key, request.path)
            if not route.replay_with_write:
                try:
                    yield False
                finally:
                    self._idempotent_request = None
                return
            # Read the body first, so a slow client never holds the writer (Gitar on #3816).
            self._read_body_json = self.read_json()
            self._held_answers = []
            try:
                with store.transaction():
                    yield False
                held = self._held_answers
            finally:
                self._idempotent_request = None
                self._held_answers = None
                self._read_body_json = None
            for answer in held:
                self.dependencies.response_transport.send_json(self, *answer)

    def send_sse_headers(self, *, persistent: bool = True) -> None:
        self.dependencies.response_transport.send_sse_headers(
            self, persistent=persistent
        )

    def send_sse_event(
        self, event: str, payload: Any, event_id: int | None = None
    ) -> None:
        self.dependencies.response_transport.send_sse_event(
            self, event, payload, event_id
        )

    def read_body(self, max_bytes: int | None = None) -> bytes:
        if max_bytes is None:
            max_bytes = self.dependencies.max_body_bytes
        return read_request_body(
            self.headers,
            self._read_input,
            max_bytes,
            error=AppError,
            too_large_status_threshold=self.dependencies.max_body_bytes,
        )

    def read_body_stream(self, max_bytes: int | None = None) -> Iterator[bytes]:
        """Validate a bounded body now and return its chunks for incremental reading."""
        if max_bytes is None:
            max_bytes = self.dependencies.max_body_bytes
        return read_request_body_stream(
            self.headers,
            self._read_input,
            max_bytes,
            error=AppError,
            too_large_status_threshold=self.dependencies.max_body_bytes,
        )

    def read_json(self, max_bytes: int | None = None) -> dict[str, Any]:
        if self._read_body_json is not None:
            body, self._read_body_json = self._read_body_json, None
            return body
        if max_bytes is None:
            max_bytes = self.dependencies.max_body_bytes
        return read_request_json(
            self.headers,
            self._read_input,
            max_bytes,
            error=AppError,
            too_large_status_threshold=self.dependencies.max_body_bytes,
        )

    def send_json(
        self,
        status: int,
        payload: Any,
        headers: dict[str, str | list[str]] | None = None,
    ) -> None:
        if self._release_heavy_read:  # the read is done; the send runs outside
            self._release_heavy_read()
        if self._held_answers is not None:
            # Inside the keyed request's transaction: keep a 2xx answer with the
            # write; a failure rolls both back. Sent after the commit.
            if self._idempotent_request and 200 <= status < 300:
                store, key, path = self._idempotent_request
                self._idempotent_request = None
                store.store(key, path, status, payload)
            self._held_answers.append((status, payload, headers))
            return
        if self._idempotent_request and 200 <= status < 300:
            store, key, path = self._idempotent_request
            self._idempotent_request = None
            try:
                store.store(key, path, status, payload)
            except Exception:
                self.dependencies.logger.exception(
                    "Idempotency result not stored",
                    extra={"event": "idempotency_store_failed"},
                )
        self.dependencies.response_transport.send_json(self, status, payload, headers)

    def _send_app_error(self, error: AppError, method: str) -> None:
        status, _ = public_error_contract(error)
        context: dict[str, Any] = {
            "method": method,
            "status": status,
        }
        request_id = getattr(self, "request_id", None)
        if request_id is not None:
            context["request_id"] = request_id
        if status >= 500:
            self.dependencies.logger.error(
                "HTTP application error",
                extra={"event": "http_app_error", "context": context},
            )
        headers: dict[str, str | list[str]] | None = None
        if status == 401 and error.upstream_status is None:
            headers = {"WWW-Authenticate": "Session"}
        elif status in {429, 503} and type(error.retry_after_seconds) is int:
            headers = {"Retry-After": str(max(0, error.retry_after_seconds))}
        self.send_json(
            status,
            public_error_payload(
                error,
                self.dependencies.redact_text,
                request_id=request_id,
            ),
            headers,
        )

    def send_file_stream(
        self,
        path: Path,
        content_type: str,
        filename: str,
        *,
        cleanup: bool = False,
    ) -> bool:
        return self.dependencies.response_transport.send_file_stream(
            self,
            path,
            content_type,
            filename,
            cleanup=cleanup,
        )

    def send_bytes(
        self,
        status: int,
        data: bytes,
        content_type: str,
        headers: dict[str, str | list[str]] | None = None,
    ) -> None:
        self.dependencies.response_transport.send_bytes(
            self, status, data, content_type, headers
        )

    def send_static(self, path: str) -> None:
        self.dependencies.response_transport.send_static(self, path)


def create_request_handler(
    dependencies: HttpRequestHandlerDependencies,
) -> type[BaseHTTPRequestHandler]:
    return type(
        "ComposedRequestHandler",
        (RequestHandler,),
        {
            "dependencies": dependencies,
            "server_version": f"Pacecraft/{dependencies.app_version}",
            "static_asset_service": dependencies.static_asset_service,
        },
    )
