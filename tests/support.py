"""Reusable test setup; deliberately independent of any test case class."""

from __future__ import annotations

import hashlib
import ipaddress
import json
import socket
import sqlite3
import tempfile
import time
import unittest
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlparse

from backend.config import Config
from backend.db import row_factory
from backend.db.manager import DatabaseManager
from backend.db.schema import initialize_schema
from backend.errors import AppError
from backend.http_api.route_table import RouteRequest, RouteTable
from backend.providers.garmin_personal import PERSONAL_PACER
from backend.runtime import clock as runtime_clock
from backend.sync.garmin_wiring import GarminServices, build_garmin

# The mocked Personal API needs no pacing; the one second a request would only slow
# the tests (the pacer has its own test with a fake clock).
PERSONAL_PACER.interval = 0.0

PROVIDER_FIXTURE_ROOT = Path(__file__).resolve().parent / "fixtures" / "providers"
PROVIDER_SYNCED_TEXT = "2026-10-10T06:00:00+00:00"
GARMIN_FIXTURE_SECTIONS = ("activities", "daily_stats", "weight")


def garmin_services(ctx: Any = None, **overrides: Any) -> GarminServices:
    """The Garmin builder over a mock context with inert composition arguments."""
    arguments: dict[str, Any] = {
        "root": Path("."),
        "earliest_date": date(2000, 1, 1),
        "sync_chunk_days": 90,
        "all_sync_days": -1,
        "sync_state_repository": Mock(name="sync_state_repository"),
        "daily_sync_markers": Mock(name="daily_sync_markers"),
        "resync_gate": None,
        "lock_wait_seconds": 0,
        "tokens": None,
    }
    return build_garmin(
        Mock(name="context") if ctx is None else ctx, **{**arguments, **overrides}
    )


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open a plain SQLite connection with rows and foreign keys like the app."""
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    return db


def temp_database(
    test: unittest.TestCase,
    name: str = "test.db",
    *,
    path: str | Path | None = None,
    backend: Any = sqlite3,
    schema: bool = False,
    **options: Any,
) -> DatabaseManager:
    """Build a DatabaseManager on temporary storage, closed at test cleanup.

    Rows come from the app's own row factory (dicts), so code is tested
    against the row type production reads (#3466).
    """
    if path is None:
        path = Path(test.enterContext(tempfile.TemporaryDirectory())) / name
    options.setdefault("row_factory", row_factory)
    manager = DatabaseManager(path, backend, **options)
    test.addCleanup(manager.close)
    if schema:
        with manager.unit_of_work() as db:
            initialize_schema(db)
    return manager


class FakeManager:
    """DatabaseManager stand-in that serves one connection for every lease."""

    def __init__(self, connection: sqlite3.Connection) -> None:
        self.connection = connection

    @contextmanager
    def reader(self) -> Iterator[sqlite3.Connection]:
        yield self.connection

    read_snapshot = reader

    @contextmanager
    def unit_of_work(self) -> Iterator[sqlite3.Connection]:
        try:
            yield self.connection
            self.connection.commit()
        except BaseException:
            self.connection.rollback()
            raise


class IntervalsRequestRecorder:
    """Record only safe request metadata for provider contract tests."""

    def __init__(self):
        self.calls = []

    def record(self, method, path, payload=None):
        metadata = {
            "method": method.upper(),
            "path": str(path).split("?", 1)[0],
            "payload_keys": sorted(payload) if isinstance(payload, dict) else None,
            "payload_count": len(payload) if isinstance(payload, list) else None,
        }
        self.calls.append(metadata)
        return metadata

    @property
    def mutations(self):
        return [
            call for call in self.calls if call["method"] in {"POST", "PUT", "DELETE"}
        ]


def latest_tool_outputs(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The function_call_output items closing a request's input.

    A stateless follow-up resends the whole turn, so the outputs of its latest
    tool round are the trailing items, not the whole input.
    """
    items = payload["input"]
    start = len(items)
    while start and items[start - 1].get("type") == "function_call_output":
        start -= 1
    return items[start:]


def parsed_workout_fixture(
    duration=1800, *, sport="Ride", kind="power", units="%ftp", value=85, distance=None
):
    """One synthetic provider-parsed step using the documented response schema."""
    step = {"duration": duration, kind: {"units": units, "value": value}}
    if distance is not None:
        step["distance"] = distance
    return {
        "type": sport,
        "moving_time": duration,
        "icu_training_load": 20,
        "workout_doc": {"duration": duration, "steps": [step]},
    }


class RecordedIntervalsClient:
    """Small provider fake shared by remote-mutation contract tests."""

    def __init__(self, recorder, snapshot=None, competitions=None, library=None):
        self.recorder = recorder
        self.snapshot = snapshot or {
            "synced_at": "2026-08-31T08:00:00+00:00",
            "athlete": {},
            "recent_activities": [],
            "recent_wellness": [],
            "upcoming_calendar": [],
        }
        self.competitions = list(competitions or [])
        self.library = list(library or [])
        self.saved_events: dict[str, dict[str, Any]] = {}

    def fetch_snapshot(self, activity_days):
        self.recorder.record(
            "GET", "/athlete/0/activities", {"activity_days": activity_days}
        )
        return self.snapshot

    def fetch_competition_events(self):
        self.recorder.record("GET", "/athlete/0/events")
        return list(self.competitions)

    def get_workout_library(self):
        self.recorder.record("GET", "/athlete/0/workouts")
        return list(self.library)

    def upsert_competition_events(self, events):
        if events:
            self.recorder.record("POST", "/athlete/0/events", events)
        saved = [
            {**event, "id": event.get("id") or "remote-event-1"} for event in events
        ]
        self.saved_events.update({str(event["id"]): event for event in saved})
        return saved

    def get_event(self, event_id):
        self.recorder.record("GET", f"/athlete/0/events/{event_id}")
        if event_id not in self.saved_events:
            raise AppError(404, "Event nicht gefunden.")
        return self.saved_events[event_id]

    def bulk_delete_events(self, identifiers):
        if identifiers:
            self.recorder.record("DELETE", "/athlete/0/events", identifiers)
        return len(identifiers)

    def create_library_workouts(self, workouts):
        if workouts:
            self.recorder.record("POST", "/athlete/0/workouts", workouts)
        return [
            {**workout, "id": workout.get("id") or "remote-workout-1"}
            for workout in workouts
        ]

    def update_library_workout(self, workout_id, workout):
        self.recorder.record("PUT", f"/athlete/0/workouts/{workout_id}", workout)
        return {**workout, "id": workout_id}

    def plan_library_workout(self, payload):
        self.recorder.record("POST", "/athlete/0/events", payload)
        return {**payload, "id": "remote-planned-event"}

    def upsert_calendar_events(self, events):
        if events:
            self.recorder.record("POST", "/athlete/0/events/bulk", events)
        return [
            {**event, "id": event.get("id") or "remote-planned-event"}
            for event in events
        ]

    def delete_event(self, event_id):
        self.recorder.record("DELETE", f"/athlete/0/events/{event_id}")

    def delete_activity(self, activity_id):
        self.recorder.record("DELETE", f"/activity/{activity_id}")


@contextmanager
def isolated_server(server, root: Path, *, app_password: str = ""):
    """Run application setup against temporary state and restore globals."""
    patches = (
        patch.object(
            server.CONFIG_HOLDER,
            "value",
            replace(server.CONFIG_HOLDER.value, app_password=app_password),
        ),
        patch.object(server, "DATA_DIR", root),
        patch.object(server, "DB_PATH", root / "test.db"),
        patch.object(server, "LOG_PATH", root / "test.log"),
    )
    for item in patches:
        item.start()
    try:
        server.initialise_database()
        yield
    finally:
        server.database_manager.reset()
        for item in reversed(patches):
            item.stop()


def store_garmin_activities(server, activities: list[dict[str, Any]]) -> None:
    """Ingest Garmin activity rows into the canonical tables, as a Garmin sync
    of those activities writes them with their coverage."""
    from zoneinfo import ZoneInfo

    from backend.athlete.profile import timezone_name
    from backend.sync.garmin_snapshot_writer import GarminSnapshotWriter

    zone = ZoneInfo(timezone_name(server.ATHLETE_DATA.profile().get().get("timezone")))
    payload = {"synced_at": runtime_clock.utc_now(), "activities": activities}
    with server.database_manager().unit_of_work() as db:
        GarminSnapshotWriter(server.KEY_VALUE_REPOSITORY, lambda: zone).write(
            db, payload
        )


def create_test_session(server) -> str:
    """Create one authenticated session without depending on a test case."""
    import uuid

    from backend.http_api.auth import SESSION_TTL_SECONDS

    token = f"session-{uuid.uuid4().hex}"
    now = time.time()
    auth = server.session_auth_service()
    with server.database_manager().unit_of_work() as db:
        db.execute(
            "INSERT INTO sessions(token_hash, csrf_hash, expires_at, created_at, last_seen) VALUES (?, ?, ?, ?, ?)",
            (
                auth.session_token_hash(token),
                auth.session_token_hash("csrf"),
                now + SESSION_TTL_SECONDS,
                runtime_clock.utc_now(),
                runtime_clock.utc_now(),
            ),
        )
    return token


def dispatch_route(
    owner: Any,
    handler: Any,
    path: str,
    *,
    method: str = "GET",
    session: dict[str, Any] | None = None,
) -> bool:
    """Run the owner's route for ``path`` as the request handler does after its access check.

    The query comes from a string ``handler.path``, else from ``path``. Returns
    False when the owner registers no route for the method and path.
    """
    found = RouteTable(owner.routes()).match(method, urlparse(path).path)
    if found is None:
        return False
    route, params = found
    source = getattr(handler, "path", None)
    query = parse_qs(urlparse(source if isinstance(source, str) else path).query)
    route.handle(handler, RouteRequest(path, params, query, session or {}))
    return True


def make_config(**overrides: Any) -> Config:
    """Return a real, inert Config; tests never read a real .env."""
    values: dict[str, Any] = {
        "port": 8090,
        "intervals_api_key": "",
        "intervals_athlete_id": "0",
        "garmin_email": "",
        "garmin_password": "",
        "garmin_tokenstore": "unused",
        "garmin_fixture_path": "",
        "app_password": "",
        "secure_cookies": False,
        "data_retention_days": -1,
    }
    values.update(overrides)
    return Config(**values)


def application_tables(db: Any) -> list[str]:
    """Discover every application table so reset cannot drift from the schema."""
    rows = db.execute(
        "SELECT name FROM sqlite_master "
        "WHERE type = 'table' AND substr(name, 1, 7) <> 'sqlite_' "
        "ORDER BY name"
    ).fetchall()
    return [row["name"] for row in rows]


def reset_application_state(server) -> None:
    """Clear disposable application state without invoking a test case lifecycle.

    All tables are emptied in one transaction with deferred foreign keys, so the
    delete order is irrelevant.
    """
    with server.database_manager().unit_of_work() as db:
        db.execute("PRAGMA defer_foreign_keys = ON")
        for table in application_tables(db):
            db.execute(f'DELETE FROM "{table}"')
    server.ATHLETE_DATA.profile().save({})


def load_provider_fixture(path: str) -> Any:
    """Read one read-only wire fixture under tests/fixtures/providers."""
    return json.loads((PROVIDER_FIXTURE_ROOT / path).read_text(encoding="utf-8"))


def garmin_payload_fixture(synced_at: str = PROVIDER_SYNCED_TEXT) -> dict[str, Any]:
    """Stored Garmin payload with every fixture section and its sync time."""
    payload: dict[str, Any] = {"synced_at": synced_at}
    for name in GARMIN_FIXTURE_SECTIONS:
        payload[name] = load_provider_fixture(f"garmin/{name}.json")
    return payload


# Synthetic 130-day history of the golden M5 and M7 tests; no real data.
GOLDEN_FIRST = date(2026, 1, 1)


def golden_history() -> tuple[list[Any], dict[str, Any], dict[str, float]]:
    """Sessions, feedback by session key and local load by day.

    Rides on all days from offset 4 but each 7th and a break at 126-127; 40, 41
    and 95 are unrated; strength sessions without a load sit on 20, 52 and 90.
    """
    sessions: list[Any] = []
    feedback: dict[str, Any] = {}
    loads: dict[str, float] = {}

    def add(key: str, offset: int, minutes: float, **fields: Any) -> str:
        day = (GOLDEN_FIRST + timedelta(days=offset)).isoformat()
        sessions.append(
            {
                "id": key,
                "started_at": f"{day}T07:00:00+00:00",
                "started_at_local": f"{day}T09:00:00",
                "sport": "ride",
                "name": "Synthetic ride",
                "sources": {},
                "record_ids": {},
                "elapsed_duration_s": minutes * 60,
                **fields,
            }
        )
        return day

    for offset in range(4, 130):
        if offset % 7 == 3 or offset in (126, 127):
            continue
        load = round(35 + (offset * 13) % 50 + 0.37 * (offset % 5), 2)
        day = add(f"s{offset}", offset, 30 + (offset * 17) % 75, training_load=load)
        loads[day] = load
        if offset not in (40, 41, 95):
            feedback[f"s{offset}"] = {"session_rpe": 3 + (offset * 5) % 6}
    for offset in (20, 52, 90):
        add(f"g{offset}", offset, 45, sport="strength")
    feedback["g20"] = {"session_rpe": 6}
    feedback["g52"] = {"session_rpe": 7}
    return sessions, feedback, loads


def golden_window(start_offset: int) -> dict[str, Any]:
    """Window of the golden tests; the last days without a session are open."""
    return {
        "start": GOLDEN_FIRST + timedelta(days=start_offset),
        "end": GOLDEN_FIRST + timedelta(days=129),
        "today": GOLDEN_FIRST + timedelta(days=129),
        "complete_before": GOLDEN_FIRST + timedelta(days=125),
        "timezone": "UTC",
        "computed_at": "2026-05-10T08:00:00+00:00",
    }


def golden_lookup(feedback: dict[str, Any]) -> Any:
    """A session-feedback lookup over the golden feedback."""
    return lambda keys: [
        {"activity_id": key, **feedback[key]} for key in keys if key in feedback
    ]


def flat(row: dict[str, Any]) -> tuple[Any, ...]:
    """A day row's values in key order, the date as an offset from the first day."""
    values = list(row.values())
    values[0] = (date.fromisoformat(values[0]) - GOLDEN_FIRST).days
    return tuple(values)


def golden_rows(text: str) -> list[tuple[Any, ...]]:
    """Rows ``offset,state,value,...`` separated by ``;``; ``-`` is None."""

    def value(cell: str) -> Any:
        return None if cell == "-" else float(cell) if "." in cell else int(cell)

    rows = (cell.strip().split(",") for cell in text.split(";"))
    return [(int(row[0]), row[1], *map(value, row[2:])) for row in rows if row[1:]]


def payload_digest(value: Any) -> str:
    """SHA-256 of a payload as canonical JSON, to pin a whole payload by value."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


class RealNetworkCall(BaseException):
    """A test reached for the network. A BaseException, so the app's own
    `except Exception` cannot swallow it and hide the call (#4877)."""


def _local_host(host: Any) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if host is None or host in ("", "localhost", socket.gethostname()):
        return True
    try:
        return ipaddress.ip_address(str(host).split("%")[0]).is_loopback
    except ValueError:
        return False


# Hosts a guard refused. A refusal in a worker thread only prints there, so the
# server test case checks this list after each test (#4877).
VIOLATIONS: list[str] = []
# Documentation addresses (RFC 5737, RFC 3849): the app probes its own route with
# a connected UDP socket toward them, which sends nothing.
_ROUTE_PROBES = (
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("2001:db8::/32"),
)


def _route_probe(host: Any) -> bool:
    try:
        address = ipaddress.ip_address(str(host).split("%")[0])
    except ValueError:
        return False
    return any(
        address in net for net in _ROUTE_PROBES if net.version == address.version
    )


def _refuse(host: Any) -> None:
    VIOLATIONS.append(repr(host))
    raise RealNetworkCall(
        f"A test made a real network call to {host!r}. Tests use loopback fixtures "
        "or mock the provider; patch the call in the test."
    )


def _guarded_connect(original):
    def connect(self, address, *args):
        # A connected UDP socket sends nothing, so only the route probe is let by.
        host = address[0] if self.family != socket.AF_UNIX else None
        allowed = host is None or _local_host(host)
        if self.type == socket.SOCK_DGRAM:
            allowed = allowed or _route_probe(host)
        if not allowed:
            _refuse(host)
        return original(self, address, *args)

    connect._network_guard = True
    return connect


def _guarded_send(address_at):
    def guard(original):
        def send(self, data, *args):
            address = args[address_at] if len(args) > address_at else None
            outbound = address is not None and self.family != socket.AF_UNIX
            if outbound and not _local_host(address[0]):
                _refuse(address[0])
            return original(self, data, *args)

        return send

    return guard


def _guarded_lookup(original):
    def lookup(host, *args, **kwargs):
        if not _local_host(host):
            _refuse(host)
        return original(host, *args, **kwargs)

    return lookup


def block_real_network() -> None:
    """Fail every socket connection or name lookup that leaves this host. Loopback
    and Unix sockets (the local fixtures) keep working; a test that patches
    `socket` itself replaces these functions for its own duration. Idempotent."""
    if getattr(socket.socket.connect, "_network_guard", False):
        return
    # Started and never stopped: the guard lasts for the whole test process.
    for target, name, guard in (
        (socket.socket, "connect", _guarded_connect),
        (socket.socket, "connect_ex", _guarded_connect),
        (socket.socket, "sendto", _guarded_send(-1)),
        (socket.socket, "sendmsg", _guarded_send(2)),
        (socket, "getaddrinfo", _guarded_lookup),
        (socket, "gethostbyname", _guarded_lookup),
        (socket, "gethostbyname_ex", _guarded_lookup),
        (socket, "gethostbyaddr", _guarded_lookup),
    ):
        patch.object(target, name, guard(getattr(target, name))).start()


block_real_network()
