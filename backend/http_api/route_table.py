"""One HTTP route table: method, path pattern, access level and handler.

The request handler checks the declared access level of every route before its
handler runs; a route cannot be registered without one, and a public API route
must be listed in ``PUBLIC_API_ROUTES``. Anything not in the table is rejected:
an unknown GET path outside ``/api/`` is served as a static asset, an unknown
API GET answers 404, and an unknown POST or PUT path answers 404 only after the
session and CSRF checks a registered route would get.
"""

from __future__ import annotations

import dataclasses
import inspect
import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class Access(StrEnum):
    PUBLIC = "public"
    SESSION = "session"
    SESSION_CSRF = "session+csrf"
    # The MCP endpoint (#4389): its own network and bearer checks, never a
    # session cookie or CSRF token.
    MCP_BEARER = "mcp-bearer"


# The reviewed list of API routes that answer without a session: health,
# readiness, login state, login and the Wahoo OAuth redirect, whose single-use
# server-stored state is its credential. Static assets, the manifest and the
# service worker are the non-API GET fallback.
# The view reads over the history that run one at a time before they take a
# reader (#3029). A route joins only by a decision here: ``Route(heavy=True)``
# outside this list, or a listed route without it, is refused. Writes,
# auth, sync status, health and static files never take the gate. The trends
# and the week review scan the history too; the activity list is a bounded
# page (at most 250 sessions) and does not wait behind them (#3125). The energy
# view prices 13 weeks of sessions from their streams (#3099). Kraft reads
# the session summaries like the week review (#3764). A longer trend period
# reads up to two years of recovery values (#3765). The Rückblick reads up to
# twelve weeks of sessions with the plan, as the Coach's block review (#4608).
# The threshold estimates read the session curves and the performance state of
# 12 weeks (#4518). The briefing reads the week review, the energy view and the
# change history (#4585).
HEAVY_READ_ROUTES = frozenset(
    {
        "/api/analysis/block-review",
        "/api/analysis/power-profiles",
        "/api/analysis/strength",
        "/api/analysis/training-records",
        "/api/analysis/trend-history",
        "/api/analysis/trends",
        "/api/analysis/week-review",
        "/api/body/energy",
        "/api/briefing",
        "/api/context-preview",
        "/api/performance",
        "/api/thresholds/estimates",
    }
)
# The athlete's own entries that an offline outbox may send again with an
# ``Idempotency-Key`` header (#3761); the server answers a repeated key from its
# stored result. A route joins only by a decision here.
REPLAYABLE_ROUTES = frozenset(
    {
        ("POST", "/api/nutrition/entry"),
        ("PUT", "/api/body/weight"),
        ("PUT", "/api/body/body-fat"),
        ("POST", "/api/activities/{id}/feedback"),
    }
)
PUBLIC_API_ROUTES = frozenset(
    {
        ("GET", "/api/health"),
        ("GET", "/api/readiness"),
        ("GET", "/api/auth/status"),
        ("GET", "/api/wahoo/callback"),
        ("POST", "/api/login"),
    }
)

# The reviewed MCP routes; no other route may take the MCP bearer access.
MCP_ROUTES = frozenset({("GET", "/mcp"), ("POST", "/mcp")})

_METHOD_ACCESS = {
    "GET": {Access.PUBLIC, Access.SESSION, Access.MCP_BEARER},
    "POST": {Access.PUBLIC, Access.SESSION_CSRF, Access.MCP_BEARER},
    "PUT": {Access.SESSION_CSRF},
}
# "{name}" matches one path segment; "{name:regex}" matches the regex.
_PARAMETER = re.compile(r"\{(\w+)(?::([^}]+))?\}")


@dataclass(frozen=True, slots=True)
class RouteRequest:
    """A matched request: path parameters, query and the checked session.

    ``session`` is empty for a public route.
    """

    path: str
    params: dict[str, str]
    query: dict[str, list[str]]
    session: dict[str, Any]


@dataclass(frozen=True, slots=True)
class Route:
    method: str
    path: str
    access: Access
    handle: Callable[[Any, RouteRequest], None]
    # POST only: run inside the maintenance operation gate after re-checking the
    # session. Login, logout, restore and chat cancellation run outside it.
    gated: bool = True
    # GET only: a view read over the history that runs one at a time
    # (``HeavyReadGate``, #3029).
    heavy: bool = False
    # Replayable only: keep the answer in the write's own transaction (#3761). A
    # write followed by a remote push in the same request keeps it after commit.
    replay_with_write: bool = True
    # POST and PUT only: answers a repeated ``Idempotency-Key`` from its stored
    # result (``IdempotencyStore``, #3761).
    replayable: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.access, Access):
            raise TypeError(f"{self.method} {self.path} has no access level")
        if self.access not in _METHOD_ACCESS.get(self.method, ()):
            raise ValueError(f"{self.method} {self.path} cannot be {self.access}")
        if (self.access is Access.PUBLIC) != (
            (self.method, self.path) in PUBLIC_API_ROUTES
        ):
            raise ValueError(f"{self.method} {self.path} public status is not reviewed")
        if (self.access is Access.MCP_BEARER) != (
            (self.method, self.path) in MCP_ROUTES
        ):
            raise ValueError(f"{self.method} {self.path} MCP status is not reviewed")
        if self.heavy != (self.method == "GET" and self.path in HEAVY_READ_ROUTES):
            raise ValueError(f"{self.method} {self.path} heavy status is not decided")
        if self.replayable != ((self.method, self.path) in REPLAYABLE_ROUTES):
            raise ValueError(
                f"{self.method} {self.path} replayable status is not decided"
            )


def _compile(path: str) -> re.Pattern[str]:
    pattern, position = "", 0
    for match in _PARAMETER.finditer(path):
        pattern += re.escape(path[position : match.start()])
        pattern += f"(?P<{match[1]}>{match[2] or '[^/]+'})"
        position = match.end()
    return re.compile(pattern + re.escape(path[position:]))


class RouteTable:
    """Find the one route registered for a method and request path."""

    def __init__(self, routes: Iterable[Route]) -> None:
        self.routes = tuple(routes)
        self._exact: dict[tuple[str, str], Route] = {}
        self._patterns: list[tuple[Route, re.Pattern[str]]] = []
        for route in self.routes:
            key = (route.method, route.path)
            if key in self._exact or any(
                (other.method, other.path) == key for other, _ in self._patterns
            ):
                raise ValueError(f"{route.method} {route.path} is registered twice")
            if _PARAMETER.search(route.path):
                self._patterns.append((route, _compile(route.path)))
            else:
                self._exact[key] = route

    def match(self, method: str, path: str) -> tuple[Route, dict[str, str]] | None:
        route = self._exact.get((method, path))
        if route is not None:
            return route, {}
        for route, pattern in self._patterns:
            if route.method == method and (found := pattern.fullmatch(path)):
                return route, found.groupdict()
        return None


_ACCESS_LABELS = {
    Access.PUBLIC: "Public",
    Access.SESSION: "Session",
    Access.SESSION_CSRF: "Session + CSRF",
    Access.MCP_BEARER: "MCP bearer",
}
# Where the request handler enters the maintenance operation gate.
_GATE_LABELS = {"GET": "no", "PUT": "before access"}
# The contract paragraphs every route handler's docstring carries.
CONTRACT_LABELS = ("Request:", "Response:", "Errors:")


def _handler(route: Route) -> Any:
    return getattr(route.handle, "__func__", route.handle)


def _gate(route: Route) -> str:
    if route.method in _GATE_LABELS:
        return _GATE_LABELS[route.method]
    if route.access is Access.MCP_BEARER:
        return "inside, after the network check"
    return "after access" if route.gated and route.access is not Access.PUBLIC else "no"


def guard_routes(
    routes: Iterable[Route],
    paths: frozenset[str],
    check: Callable[[], None],
    errors_note: str,
) -> list[Route]:
    """The routes with ``check`` run first in every handler whose path is in
    ``paths``, after the access checks; ``errors_note`` ends their contract.

    Routes sharing a handler share one guarded handler, so the route reference
    still shows their contract once.
    """
    guarded: dict[tuple[int, Any], Callable[[Any, RouteRequest], None]] = {}

    def guard(handle: Callable[[Any, RouteRequest], None]) -> Any:
        key = (id(getattr(handle, "__self__", None)), _handler_of(handle))
        if key not in guarded:

            def checked(handler: Any, request: RouteRequest) -> None:
                check()
                handle(handler, request)

            checked.__doc__ = f"{inspect.getdoc(handle) or ''} {errors_note}"
            guarded[key] = checked
        return guarded[key]

    return [
        dataclasses.replace(route, handle=guard(route.handle))
        if route.path in paths
        else route
        for route in routes
    ]


def _handler_of(handle: Any) -> Any:
    return getattr(handle, "__func__", handle)


def route_reference(routes: Iterable[Route]) -> str:
    """The route table and route contracts that ``docs/api-routes.md`` carries.

    The purpose is the first paragraph of each handler's docstring; the
    contract is the rest of it, shown once for the routes sharing a handler.
    """
    order = {"GET": 0, "POST": 1, "PUT": 2}
    ordered = sorted(routes, key=lambda item: (item.path, order[item.method]))
    lines = [
        "| Method | Path | Access | Maintenance gate | Purpose |",
        "| --- | --- | --- | --- | --- |",
    ]
    shared: dict[Any, list[str]] = {}
    for route in ordered:
        path = _PARAMETER.sub(r"{\1}", route.path)
        summary = (inspect.getdoc(route.handle) or "").split("\n\n")[0]
        lines.append(
            f"| {route.method} | `{path}` | {_ACCESS_LABELS[route.access]} "
            f"| {_gate(route)} | {' '.join(summary.split())} |"
        )
        shared.setdefault(_handler(route), []).append(f"`{route.method} {path}`")
    lines += ["", "## Route contracts"]
    for handle, names in shared.items():
        contract = (inspect.getdoc(handle) or "").partition("\n\n")[2]
        lines += ["", f"### {', '.join(names)}", "", contract]
    return "\n".join(lines) + "\n"
