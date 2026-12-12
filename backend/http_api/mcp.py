"""The MCP endpoint and the MCP credential routes (#4389).

``/mcp`` implements MCP revision 2026-07-28 over Streamable HTTP with JSON
answers only: one JSON-RPC 2.0 request per POST, stateless (no protocol
session), no event stream, no batches. A client of revision 2025-11-25 or
2025-06-18 that opens with ``initialize`` is served too (a dual-era server).
It answers only resolved client addresses in ``MCP_ALLOWED_NETWORKS`` (empty:
off), only while a credential exists, and only to a valid
``Authorization: Bearer`` token. It ignores the session cookie, sets no
cookie, needs no CSRF token and refuses a request with an ``Origin`` header.
Each request is logged with credential id, method, tool and outcome, never
with arguments, results or headers. Any MCP client may connect; nothing relies
on a client's own approval of a call.
"""

from __future__ import annotations

import base64
import binascii
import ipaddress
import json
import re
import socket
import time
from collections.abc import Callable
from contextlib import AbstractContextManager, nullcontext
from pathlib import Path
from typing import Any

from backend.coach.mcp_credentials import McpCredentialStore, McpWrongPeer
from backend.coach.mcp_surface import (
    INSTRUCTIONS,
    PACK_TOOL,
    PLAYBOOK_TOOL,
    SKILLS_EXTENSION,
    McpCoachSurface,
    prompt,
    prompts,
    read_skill_file,
    skill,
    skill_resources,
    skills,
)
from backend.coach.tool_specs import MCP_READ, MCP_SCOPES
from backend.config import Config, mcp_network_error
from backend.errors import AppError
from backend.http_api.auth import SessionAuthService
from backend.http_api.responses import response_headers
from backend.http_api.route_table import Access, Route, RouteRequest
from backend.observability import McpUsageCounts
from backend.push.service import mcp_action

MCP_PATH = "/mcp"
SETTINGS_PATH = "/api/settings/mcp"
MCP_MAX_BODY_BYTES = 256 * 1024
MODERN_VERSION = "2026-07-28"
LEGACY_VERSIONS = ("2025-11-25", "2025-06-18")
SUPPORTED_VERSIONS = (MODERN_VERSION, *LEGACY_VERSIONS)
_VERSION_KEY = "io.modelcontextprotocol/protocolVersion"
_CAPABILITIES_KEY = "io.modelcontextprotocol/clientCapabilities"
_RESOURCES_READ = "resources/read"
_NAMED_METHODS = frozenset({"tools/call", "prompts/get", _RESOURCES_READ})
_LIST_TTL_MS = 300_000
_REQUESTS_PER_MINUTE = 120
_REJECTED = "rejected"
_RATE_LIMITED = "rate_limited"
_CACHE: dict[str, Any] = {"ttlMs": _LIST_TTL_MS, "cacheScope": "private"}
_CAPABILITIES: dict[str, Any] = {
    "tools": {},
    "prompts": {},
    "resources": {},
    "extensions": {SKILLS_EXTENSION: {}},
}
_FAILED_AUTH = (10, 900)
_NOT_FOUND = "Nicht gefunden."
_LOG_NAME = re.compile(r"[a-z][a-z0-9_/]{0,63}")


class _RpcError(Exception):
    """A protocol error answered as a JSON-RPC error with an HTTP status."""

    def __init__(
        self,
        status: int,
        request_id: Any,
        code: int,
        text: str,
        data: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(text)
        self.status, self.request_id, self.code = status, request_id, code
        self.text, self.data = text, data


def _header_value(raw: Any) -> str | None:
    """A standard MCP header, unwrapping the ``=?base64?…?=`` form."""
    if raw is None:
        return None
    text = str(raw)
    if text.startswith("=?base64?") and text.endswith("?="):
        try:
            return base64.b64decode(text[9:-2], validate=True).decode("utf-8")
        except binascii.Error, UnicodeDecodeError:
            return None
    return text


def _ipv6_gateways(route_file: Path) -> list[Any]:
    """IPv6 default routes (destination ::/0) with a next hop."""
    try:
        lines = route_file.read_text(encoding="ascii").splitlines()
    except OSError:
        return []
    gateways = []
    for line in lines:
        fields = line.split()
        if len(fields) > 4 and fields[0] == "0" * 32 and fields[1] == "00":
            try:
                hop = ipaddress.IPv6Address(bytes.fromhex(fields[4]))
            except ValueError:
                continue
            if not hop.is_unspecified:
                gateways.append(hop)
    return gateways


# Documentation addresses (RFC 5737, RFC 3849): a connected UDP socket
# toward them names the outgoing interface's address; no packet is sent.
_ROUTE_PROBES = (
    (socket.AF_INET, str(ipaddress.IPv4Address(0xC0000201))),
    (socket.AF_INET6, str(ipaddress.IPv6Address(0x20010DB8 << 96 | 1))),
)


def local_addresses() -> set[str]:
    """This host's own addresses, never a full credential's client (#4402):
    the host name's addresses and each family's outgoing interface address."""
    found: set[str] = set()
    try:
        infos = socket.getaddrinfo(socket.gethostname(), None)
    except OSError:
        infos = []
    found.update(str(info[4][0]).split("%")[0] for info in infos)
    for family, probe in _ROUTE_PROBES:
        try:
            with socket.socket(family, socket.SOCK_DGRAM) as udp:
                udp.connect((probe, 9))
                found.add(str(udp.getsockname()[0]).split("%")[0])
        except OSError:
            continue
    return found


def default_gateways(
    route_file: Path = Path("/proc/net/route"),
    ipv6_route_file: Path = Path("/proc/net/ipv6_route"),
) -> tuple[Any, ...]:
    """The host's default gateways, through which NAT clients appear."""
    gateways: list[Any] = _ipv6_gateways(ipv6_route_file)
    try:
        lines = route_file.read_text(encoding="ascii").splitlines()[1:]
    except OSError:
        return tuple(gateways)
    for line in lines:
        fields = line.split()
        if len(fields) > 2 and fields[1] == "00000000":
            try:
                raw = bytes.fromhex(fields[2])[::-1]
                gateways.append(ipaddress.IPv4Address(raw))
            except ValueError:
                continue
    return tuple(gateways)


def _peer(handler: Any) -> Any:
    """The socket peer's address, IPv4-mapped IPv6 unwrapped; None if unknown."""
    try:
        address = ipaddress.ip_address(str(handler.client_address[0]))
    except IndexError, TypeError, ValueError:
        return None
    return getattr(address, "ipv4_mapped", None) or address


def _log_name(value: Any) -> str | None:
    """A method or tool name for the log; anything else is not logged as sent."""
    if value is None:
        return None
    text = str(value) if isinstance(value, str) else ""
    return text if _LOG_NAME.fullmatch(text) else "other"


def _rpc_result(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _rpc_error(
    request_id: Any, code: int, message: str, data: dict[str, Any] | None = None
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def _tool_result(payload: dict[str, Any], *, error: bool) -> dict[str, Any]:
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return {
        "resultType": "complete",
        "content": [{"type": "text", "text": text}],
        "structuredContent": payload,
        "isError": error,
    }


class McpRoutes:
    """Serve ``/mcp`` and the credential settings routes."""

    def __init__(
        self,
        config: Callable[[], Config],
        session_auth_service: Callable[[], SessionAuthService],
        credentials: McpCredentialStore,
        surface: McpCoachSurface,
        maintenance_gate: Any,
        logger: Any,
        app_version: str,
        gateways: tuple[Any, ...] = (),
        read_gate: Callable[[], AbstractContextManager[Any]] = nullcontext,
        writes: Callable[[], Any] | None = None,
        usage: McpUsageCounts | None = None,
        own_addresses: Callable[[], set[str]] = local_addresses,
        push: Callable[[], Any] = lambda: None,
    ) -> None:
        # The Web Push service: the mcp_action push and the card's warning (#4402).
        self._push = push
        # This server's own addresses, never a full credential's client.
        self._own_addresses = own_addresses
        # Counts for the diagnostics (#4401).
        self._usage = usage or McpUsageCounts()
        # The MCP write path: its newest turns with their receipts for the
        # MCP card (#4389), and a revoke's cancel of queued jobs (#4402).
        self._writes = writes
        # Tool reads run one at a time with the app's heavy view reads (#3029).
        self._read_gate = read_gate
        reason = mcp_network_error(config(), gateways)
        if reason is not None:
            # Once at startup; the reason is static text without addresses.
            logger.warning(
                "MCP stays off",
                extra={"event": "mcp_config_refused", "context": {"reason": reason}},
            )
        self._config = config
        self._auth = session_auth_service
        self._credentials = credentials
        self._surface = surface
        self._maintenance_gate = maintenance_gate
        self._logger = logger
        self._app_version = app_version
        self._gateways = gateways

    def routes(self) -> list[Route]:
        return [
            Route("GET", MCP_PATH, Access.MCP_BEARER, self._stream),
            # The handler enters the maintenance gate itself, after its network
            # check and before it reads the credential.
            Route("POST", MCP_PATH, Access.MCP_BEARER, self._post, gated=False),
            Route("GET", SETTINGS_PATH, Access.SESSION, self._list),
            Route("POST", SETTINGS_PATH, Access.SESSION_CSRF, self._create),
            Route(
                "POST",
                SETTINGS_PATH + "/{id:[0-9a-f]+}/revoke",
                Access.SESSION_CSRF,
                self._revoke,
            ),
        ]

    def disabled_reason(self) -> str | None:
        config = self._config()
        if not config.mcp_allowed_networks and not config.invalid_mcp_networks:
            return "Keine Client-Adressen freigegeben."
        return mcp_network_error(config, self._gateways)

    def _log(self, outcome: str, **context: Any) -> None:
        level = self._logger.info if outcome == "ok" else self._logger.warning
        level(
            "MCP request",
            extra={"event": "mcp_request", "context": {"outcome": outcome, **context}},
        )

    def _admit(self, handler: Any) -> None:
        """Network checks before any credential or body is read."""
        if self.disabled_reason() is not None:
            raise AppError(404, _NOT_FOUND)
        address = _peer(handler)
        if address is not None and any(
            address.version == proxy.version and address in proxy
            for proxy in self._config().trusted_proxies
        ):
            # MCP clients connect directly; a proxy's forwarded address is no
            # access proof, so a request through a trusted proxy finds nothing.
            self._log(_REJECTED, reason="proxy")
            raise AppError(404, _NOT_FOUND)
        if address is None or not any(
            address.version == network.version and address in network
            for network in self._config().mcp_allowed_networks
        ):
            self._log(_REJECTED, reason="network")
            raise AppError(403, "Nicht erlaubt.", reason="mcp_network")
        if handler.headers.get("Origin") is not None:
            self._log(_REJECTED, reason="origin")
            raise AppError(403, "Nicht erlaubt.", reason="mcp_origin")

    def _stream(self, handler: Any, _request: RouteRequest) -> None:
        """Refuse the MCP event stream; this server answers in JSON only.

        Request: none.

        Response: 405 with `Allow: POST`.

        Errors: 404 while MCP is off, no credential exists or the peer is a
        trusted proxy; 403 for an address outside `MCP_ALLOWED_NETWORKS` or a
        request with an `Origin` header; 503 `maintenance` during a restore.
        """
        self._admit(handler)
        with self._maintenance_gate.operation():
            if not self._credentials.any_active():
                raise AppError(404, _NOT_FOUND)
        handler.send_json(405, {"error": "Nur POST."}, {"Allow": "POST"})

    def _credential(self, handler: Any) -> dict[str, Any]:
        auth = self._auth()
        # The socket peer, never a forwarded header (#4391 review).
        key = f"mcp-auth:{_peer(handler)}"
        allowed, retry_after = auth.rate_limiter.allow(key, *_FAILED_AUTH)
        if not allowed:
            self._log(_REJECTED, reason="auth_rate_limited")
            raise AppError(
                429,
                "Zu viele Versuche.",
                reason=_RATE_LIMITED,
                retry_after_seconds=retry_after,
            )
        header = str(handler.headers.get("Authorization") or "")
        scheme, _, token = header.partition(" ")
        peer = _peer(handler)
        try:
            credential = self._credentials.verify(
                token.strip() if scheme.casefold() == "bearer" else "",
                str(peer) if peer is not None else None,
            )
        except McpWrongPeer:
            # A valid full token from another machine (#4402): the same
            # answer and failed-auth bucket as a bad token, counted and told.
            self._usage.wrong_peer()
            self._notify(
                f"wrong_peer:{time.strftime('%Y-%m-%dT%H', time.gmtime())}",
                "Schreibender MCP-Zugang von fremder Adresse abgelehnt",
            )
            credential = None
        if credential is None:
            self._log(_REJECTED, reason="credential")
            raise AppError(401, "Anmeldung erforderlich.", reason="mcp_credential")
        auth.rate_limiter.refund(key)
        allowed, retry_after = auth.rate_limiter.allow(
            f"mcp:{credential['id']}", _REQUESTS_PER_MINUTE, 60
        )
        if not allowed:
            self._log(_REJECTED, reason=_RATE_LIMITED, credential=credential["id"])
            raise AppError(
                429,
                "Zu viele Anfragen.",
                reason=_RATE_LIMITED,
                retry_after_seconds=retry_after,
            )
        return credential

    def _notify(self, event: str, body: str) -> None:
        """The informational mcp_action push; a failure never changes the answer."""
        push = self._push()
        if push is None:
            return
        try:
            push.notify(mcp_action(event, body))
        except Exception:  # noqa: BLE001 - informational only
            self._logger.warning(
                "MCP push failed", extra={"event": "mcp_push_failed", "context": {}}
            )

    def _message(self, handler: Any) -> Any:
        if "application/json" not in str(handler.headers.get("Content-Type", "")):
            raise AppError(415, "Content-Type muss application/json sein.")
        try:
            size = int(handler.headers.get("Content-Length", ""))
        except ValueError as exc:
            raise AppError(411, "Content-Length fehlt.") from exc
        if size > MCP_MAX_BODY_BYTES:
            raise AppError(413, "Anfrage zu groß.")
        try:
            return json.loads(handler.read_body(MCP_MAX_BODY_BYTES))
        except (ValueError, RecursionError) as exc:
            raise _RpcError(400, None, -32700, "Parse error") from exc

    def _post(self, handler: Any, _request: RouteRequest) -> None:
        """Answer one MCP JSON-RPC request from an allowed client.

        Request: one JSON-RPC 2.0 object (`Content-Type: application/json`,
        `Content-Length` at most 256 KiB) with `Authorization: Bearer <token>`.
        MCP revision 2026-07-28: `params._meta` names the protocol version and
        the client capabilities, matched by the `MCP-Protocol-Version`,
        `Mcp-Method` and (for `tools/call`, `prompts/get`, `resources/read`)
        `Mcp-Name` headers. Methods: `server/discover`, `tools/list`,
        `tools/call`, `prompts/list`, `prompts/get`, `resources/list`,
        `resources/read`, `skills/list`, `skills/get`. A client of revision
        2025-11-25 or 2025-06-18 opens with `initialize` instead.

        Response: 200 with the JSON-RPC response; 202 without a body for a
        notification. A tool's denial or failure is a result with `isError`.

        Errors: 404 while MCP is off or no credential exists; 403 for an address
        outside `MCP_ALLOWED_NETWORKS` or an `Origin` header; 401 for a missing
        or invalid credential; 429 when rate limited; 415, 411 or 413 for the
        body; 400 with JSON-RPC `-32022` for an unsupported version, `-32020`
        for a missing or mismatched header, `-32602` for missing `_meta` fields;
        404 with `-32601` for an unknown method; 503 `maintenance` during a
        restore. The client is the socket peer; `X-Forwarded-For` is never read,
        and a peer in `TRUSTED_PROXY_IPS` gets 404.
        """
        self._admit(handler)
        started = time.perf_counter()
        with self._maintenance_gate.operation():
            if not self._credentials.any_active():
                raise AppError(404, _NOT_FOUND)
            try:
                credential = self._credential(handler)
            except AppError as exc:
                if exc.reason != "mcp_credential":
                    raise
                # A bearer challenge, not the login session's (MCP clients read it).
                handler.send_json(
                    401,
                    {"error": exc.message, "reason": exc.reason},
                    {"WWW-Authenticate": 'Bearer realm="pacecraft"'},
                )
                return
            message: Any = None
            try:
                message = self._message(handler)
                status, answer, tool = self._dispatch(handler, credential, message)
                outcome = "ok"
            except _RpcError as error:
                status, tool, outcome = error.status, None, "invalid"
                answer = _rpc_error(
                    error.request_id, error.code, error.text, error.data
                )
        self._log(
            outcome,
            credential=credential["id"],
            method=_log_name(
                message.get("method") if isinstance(message, dict) else None
            ),
            tool=_log_name(tool),
            duration_ms=round((time.perf_counter() - started) * 1000, 1),
        )
        if answer is None:
            handler.send_response(202)
            for name, value in response_headers("application/json", 0):
                handler.send_header(name, value)
            handler.end_headers()
            return
        handler.send_json(status, answer)

    def _modern(
        self, handler: Any, message: dict[str, Any], params: dict[str, Any]
    ) -> bool:
        """Check a 2026-07-28 request; False for a legacy (pre-2026) client."""
        meta = params.get("_meta")
        meta = meta if isinstance(meta, dict) else {}
        version = meta.get(_VERSION_KEY)
        request_id = message.get("id")
        if version is None:
            return False
        if version != MODERN_VERSION:
            raise _RpcError(
                400,
                request_id,
                -32022,
                "Unsupported protocol version",
                {"supported": list(SUPPORTED_VERSIONS), "requested": version},
            )
        if not isinstance(meta.get(_CAPABILITIES_KEY), dict):
            raise _RpcError(400, request_id, -32602, "Missing client capabilities")
        method = message.get("method")
        expected = {"MCP-Protocol-Version": version, "Mcp-Method": method}
        if method in _NAMED_METHODS:
            expected["Mcp-Name"] = params.get(
                "uri" if method == _RESOURCES_READ else "name"
            )
        for header, value in expected.items():
            if _header_value(handler.headers.get(header)) != value:
                raise _RpcError(400, request_id, -32020, f"Header mismatch: {header}")
        return True

    def _dispatch(
        self, handler: Any, credential: dict[str, Any], message: Any
    ) -> tuple[int, dict[str, Any] | None, str | None]:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
            raise _RpcError(400, None, -32600, "Invalid Request")
        method, request_id = message.get("method"), message.get("id")
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        modern = self._modern(handler, message, params)
        self._usage.revision(MODERN_VERSION if modern else "legacy")
        if "id" not in message:
            return 202, None, None
        meta = {"io.modelcontextprotocol/serverInfo": self._server_info()}
        if method == "tools/call":
            name = str(params.get("name") or "")
            peer = _peer(handler)
            called = self._call(
                credential, name, params, str(peer) if peer is not None else None
            )
            return 200, _rpc_result(request_id, {**called, "_meta": meta}), name
        result = self._result(credential, str(method), params, modern, request_id)
        if result is None:
            raise _RpcError(
                404 if modern else 200, request_id, -32601, "Method not found"
            )
        return (
            200,
            _rpc_result(
                request_id, {"resultType": "complete", **result, "_meta": meta}
            ),
            None,
        )

    def _server_info(self) -> dict[str, str]:
        return {
            "name": "pacecraft",
            "title": "Fuelcraft",
            "version": self._app_version,
        }

    def _result(
        self,
        credential: dict[str, Any],
        method: str,
        params: dict[str, Any],
        modern: bool,
        request_id: Any,
    ) -> dict[str, Any] | None:
        if method == "initialize" and not modern:
            requested = params.get("protocolVersion")
            version = requested if requested in LEGACY_VERSIONS else LEGACY_VERSIONS[0]
            return {
                "protocolVersion": version,
                "capabilities": _CAPABILITIES,
                "serverInfo": self._server_info(),
                "instructions": INSTRUCTIONS,
            }
        handlers: dict[str, Callable[[], dict[str, Any]]] = {
            "server/discover": lambda: {
                "supportedVersions": list(SUPPORTED_VERSIONS),
                "capabilities": _CAPABILITIES,
                "instructions": INSTRUCTIONS,
            },
            "tools/list": lambda: {"tools": self._surface.tools(credential["scope"])},
            "prompts/list": lambda: {"prompts": prompts()},
            "resources/list": lambda: {"resources": skill_resources()},
            _RESOURCES_READ: lambda: {"contents": [read_skill_file(params.get("uri"))]},
            "skills/list": lambda: {"skills": skills()},
            "skills/get": lambda: {"skill": skill(params.get("uri"))},
        }
        try:
            if method == "ping":
                return {}
            if method == "prompts/get":
                return prompt(str(params.get("name")))
            handler = handlers.get(method)
            return {**handler(), **_CACHE} if handler else None
        except AppError as exc:
            raise _RpcError(
                200,
                request_id,
                -32602,
                str(exc.message),
                {"uri": params.get("uri")} if "uri" in params else None,
            ) from exc

    def _call(
        self,
        credential: dict[str, Any],
        name: str,
        params: dict[str, Any],
        peer: str | None = None,
    ) -> dict[str, Any]:
        try:
            # Only reads share the heavy view gate; a write or an outside
            # lookup must not hold the app's heavy views (#3029).
            reads = MCP_SCOPES.get(name) == MCP_READ or name in {
                PLAYBOOK_TOOL,
                PACK_TOOL,
            }
            with self._read_gate() if reads else nullcontext():
                result = self._surface.call(
                    credential["scope"],
                    name,
                    params.get("arguments") or {},
                    credential["id"],
                    peer,
                    credential["label"],
                )
        except AppError as exc:
            reason = getattr(exc, "reason", None) or "tool_failed"
            return self._counted(
                name,
                {"ok": False, "reason": reason, "error": str(exc.message)},
                error=True,
            )
        except Exception:  # no tool failure may leak details
            self._logger.exception(
                "MCP tool failed",
                extra={"event": "mcp_tool_failed", "context": {"tool": name}},
            )
            return self._counted(
                name, {"ok": False, "reason": "internal_error"}, error=True
            )
        return self._counted(name, result, error=False)

    def _counted(
        self, name: str, payload: dict[str, Any], *, error: bool
    ) -> dict[str, Any]:
        """The tool result, counted by known tool, size and denial reason."""
        result = _tool_result(payload, error=error)
        known = name in MCP_SCOPES or name in {PLAYBOOK_TOOL, PACK_TOOL}
        reason = None
        if payload.get("ok") is False:
            reason = str(
                payload.get("gate_reason") or payload.get("reason") or "failed"
            )
        self._usage.call(
            name if known else "unknown", len(result["content"][0]["text"]), reason
        )
        return result

    def _list(self, handler: Any, _request: RouteRequest) -> None:
        """List the MCP credentials and whether MCP is enabled.

        Request: none.

        Response: 200 `{credentials: [{id, label, scope, created_at,
        last_used_at, narrowed?}], enabled, disabled_reason, push_subscribed, turns:
        [{client_turn_id, started_at, changed_at, labels, undoable, undone_at,
        credentials, credential_labels, full_access}], undoable_total, unlisted}`:
        `credential_labels` maps each writing credential to its label when it
        wrote (#4533); the newest ten MCP
        turns and the newest 50 older undoable ones, with the count of all
        undoable turns and of those not listed; never a token or digest.
        `push_subscribed` is whether any device receives Web Push. A credential
        of the former middle level (`read_write`, #4519) is listed as `read`
        with `narrowed: true` and only reads.

        Errors: 401 without a session.
        """
        push = self._push()
        handler.send_json(
            200,
            {
                "credentials": self._credentials.list(),
                "enabled": self.disabled_reason() is None,
                "disabled_reason": self.disabled_reason(),
                "push_subscribed": bool(push and push.state()["subscribed"]),
                **(
                    self._writes().recent_turns()
                    if self._writes
                    else {"turns": [], "undoable_total": 0, "unlisted": 0}
                ),
            },
        )

    def _create(self, handler: Any, _request: RouteRequest) -> None:
        """Create an MCP credential and show its token once.

        Request: JSON `{label, scope, app_password}`: label 1 to 60 characters,
        scope `read` ("Lesend") or `full` ("Schreibend", #4519), and the
        APP_PASSWORD entered again (checked in constant time, 10 attempts per 15
        minutes and client address). `full` (#4402) also needs `confirm_full: true`
        and `client_address`: one address inside `MCP_ALLOWED_NETWORKS` that is
        no default gateway, trusted proxy, loopback or address of this server.

        Response: 201 `{token, credential}` with `Cache-Control: no-store`; the
        token is never shown again. A full credential names its
        `client_address`; its token works only from that socket peer.

        Errors: 403 for a missing or wrong APP_PASSWORD; 400 for the label,
        scope, a missing confirmation or a refused client address; 409 when 5
        credentials or one with the same label already exist (several full
        credentials may, #4533); 429 when rate limited.
        """
        body = handler.read_json()
        self._auth().require_password(handler, body.get("app_password"))
        client = None
        if body.get("scope") == "full":
            client = self._client_address(body.get("client_address"))
        created = self._credentials.create(
            body.get("label"),
            body.get("scope"),
            confirm_full=body.get("confirm_full"),
            client_address=client,
        )
        self._logger.info(
            "MCP credential created",
            extra={
                "event": "mcp_credential_created",
                "context": {"credential": created["credential"]["id"]},
            },
        )
        handler.send_json(201, created)

    def _client_address(self, value: Any) -> str:
        """The one client a full credential is bound to (#4402): an address in
        MCP_ALLOWED_NETWORKS that is no gateway, trusted proxy, loopback or
        address of this server."""
        try:
            address = ipaddress.ip_address(str(value or "").strip())
        except ValueError:
            raise AppError(
                400, "Die Client-Adresse ist ungültig.", reason="mcp_client_address"
            ) from None
        address = getattr(address, "ipv4_mapped", None) or address
        config = self._config()
        own = self._own_addresses()
        if not own:
            # Unknown own addresses could hide this server: fail closed.
            raise AppError(
                503,
                "Die eigenen Adressen des Servers sind nicht bestimmbar.",
                reason="mcp_own_addresses",
            )
        refused = (
            address.is_loopback
            or address in self._gateways
            or str(address) in own
            or any(
                address.version == proxy.version and address in proxy
                for proxy in config.trusted_proxies
            )
            or not any(
                address.version == network.version and address in network
                for network in config.mcp_allowed_networks
            )
        )
        if refused:
            raise AppError(
                400,
                "Diese Adresse ist kein erlaubter MCP-Client.",
                reason="mcp_client_address",
            )
        return str(address)

    def _revoke(self, handler: Any, request: RouteRequest) -> None:
        """Revoke an MCP credential; its next request is refused, and the sync
        and refresh jobs its calls queued that have not started are cancelled.

        Request: none; the path names the credential id.

        Response: 200 `{status: "revoked"}`.

        Errors: 404 for an unknown id.
        """
        self._credentials.revoke(request.params["id"])
        cancelled = (
            self._writes().cancel_jobs(request.params["id"]) if self._writes else 0
        )
        self._logger.info(
            "MCP credential revoked",
            extra={
                "event": "mcp_credential_revoked",
                "context": {
                    "credential": request.params["id"],
                    "cancelled_jobs": cancelled,
                },
            },
        )
        handler.send_json(200, {"status": "revoked"})
