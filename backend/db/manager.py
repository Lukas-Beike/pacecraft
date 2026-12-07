"""Small SQLCipher-aware connection manager used by the application.

The manager deliberately owns connections, transaction boundaries, and the
restore drain.  Domain code only receives a DB-API connection and therefore
remains usable with both SQLite test doubles and SQLCipher in production.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any

from backend.config import Config
from backend.errors import DatabaseBusyError
from backend.runtime import request_wait

DATABASE_MANAGER_CLOSED_MESSAGE = "database manager is closed"
DATABASE_MANAGER_UNINITIALIZED_MESSAGE = "database manager is not initialized"
# Foreground writers that are granted the writer while a background writer
# waits; after this many the background writer is served next, so a steady
# stream of short foreground writes can delay but never starve background work.
BACKGROUND_WRITER_BYPASS_LIMIT = 8

# Upper bound the WAL file shrinks back to after a checkpoint restarts it, so a
# burst of writes cannot leave a multi-gigabyte journal on a small volume.
JOURNAL_SIZE_LIMIT_BYTES = 64 * 1024 * 1024

_LOGGER = logging.getLogger("intervals_coach")
# Reader connections of the app's database (#2788). Python's sqlite3 releases
# and retakes the GIL around every row step, so threads reading large result
# sets at once thrash the handoff: on the fixture with 900 synthetic sessions,
# seven parallel view requests took 2.7 times their sequential sum with four
# readers, 1.36 times with two and 0.91 times with one (right after a restart
# 1.8-3.9 s, 0.4-1.8 s and 0.1-1.3 s per request). Two readers starved views on
# the production history (2.1.15, #2965): requests holding a snapshot for
# seconds took both slots (193 waits over 1 s, longest 19 s, view caps of 15 s
# at 25 minutes of uptime), so four readers stay until those reads leave the slot.
APP_READER_CONNECTIONS = 4
# A reader-slot wait above this counts in the diagnostics (#2788).
_SLOW_READER_WAIT_S = 1.0
_BACKGROUND_WRITER: ContextVar[bool] = ContextVar(
    "database_background_writer", default=False
)


@contextmanager
def background_writer() -> Iterator[None]:
    """Mark writer acquisitions in this context as deferrable background work."""
    token = _BACKGROUND_WRITER.set(True)
    try:
        yield
    finally:
        _BACKGROUND_WRITER.reset(token)


def _row_values(row: Any) -> tuple[Any, ...]:
    """Return a pragma result row as a tuple for any configured row factory."""
    return tuple(row.values()) if isinstance(row, Mapping) else tuple(row)


@contextmanager
def secure_deletion(db: Any) -> Iterator[None]:
    """Overwrite deleted content with zeros on ``db`` while the block runs.

    Use it inside the unit of work that deletes, then call ``reclaim_space``
    after the commit. The previous setting is restored afterwards, so the cost
    applies only to the deletion that asks for it and not to routine writes.
    """
    previous = int(_row_values(db.execute("PRAGMA secure_delete").fetchone())[0])
    db.execute("PRAGMA secure_delete = ON")
    try:
        yield
    finally:
        db.execute(f"PRAGMA secure_delete = {previous}")


def _truncate_wal(db: Any) -> bool:
    """Fold the WAL into the database file and truncate it; True when complete."""
    busy = _row_values(db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone())[0]
    return not busy


class WriterGate:
    """Re-entrant single-writer gate that serves foreground waiters first.

    A background acquirer waits while any foreground acquirer is waiting, up to
    ``bypass_limit`` foreground grants. The gate only orders acquisitions: a
    held writer is never preempted, so one unit of work stays atomic.
    """

    def __init__(self, bypass_limit: int = BACKGROUND_WRITER_BYPASS_LIMIT) -> None:
        self._condition = threading.Condition(threading.Lock())
        self._bypass_limit = max(1, int(bypass_limit))
        self._owner: int | None = None
        self._depth = 0
        self._foreground_waiting = 0
        self._background_waiting = 0
        self._bypassed = 0

    def _may_take(self, background: bool) -> bool:
        if self._owner is not None:
            return False
        starved = self._bypassed >= self._bypass_limit
        if background:
            return self._foreground_waiting == 0 or starved
        return not (self._background_waiting and starved)

    def _grant(self, background: bool) -> None:
        self._owner = threading.get_ident()
        self._depth = 1
        if background:
            self._bypassed = 0
        elif self._background_waiting:
            self._bypassed += 1

    def acquire(self, timeout: float = -1) -> bool:
        """Take the writer; a negative ``timeout`` waits without limit."""
        background = _BACKGROUND_WRITER.get()
        with self._condition:
            if self._owner == threading.get_ident():
                self._depth += 1
                return True
            if self._may_take(background):
                self._grant(background)
                return True
            if timeout == 0:
                return False
            deadline = None if timeout < 0 else time.monotonic() + timeout
            if background:
                self._background_waiting += 1
            else:
                self._foreground_waiting += 1
            try:
                return self._wait_for_turn(background, deadline)
            finally:
                self._stop_waiting(background)

    def _wait_for_turn(self, background: bool, deadline: float | None) -> bool:
        while True:
            remaining = None if deadline is None else deadline - time.monotonic()
            if remaining is not None and remaining <= 0:
                return False
            self._condition.wait(remaining)
            if self._may_take(background):
                self._grant(background)
                return True

    def _stop_waiting(self, background: bool) -> None:
        if background:
            self._background_waiting -= 1
            if not self._background_waiting:
                # Grants only count against a waiting background writer.
                self._bypassed = 0
        else:
            self._foreground_waiting -= 1
        # A waiter that gave up (or was served) may unblock the others.
        self._condition.notify_all()

    def release(self) -> None:
        with self._condition:
            if self._owner != threading.get_ident():
                raise RuntimeError("cannot release an unowned database writer")
            self._depth -= 1
            if self._depth == 0:
                self._owner = None
                self._condition.notify_all()


_KEPT_COUNTS = {"hits": 0, "fills": 0, "waits": 0}
_KEPT_LOCK = threading.Lock()


def _count_kept(outcome: str) -> None:
    with _KEPT_LOCK:
        _KEPT_COUNTS[outcome] += 1


def kept_read_counts() -> dict[str, int]:
    """Counts only, since start, over every ``kept_until_change`` read: served
    from the kept value (hits), read afresh (fills), and callers that waited
    for another's read (waits). Their ratio says whether a commit-keyed cache
    pays (#4623)."""
    with _KEPT_LOCK:
        return dict(_KEPT_COUNTS)


def kept_until_change[T](
    database_manager: Callable[[], DatabaseManager],
    read: Callable[[], T],
    *,
    wait_s: float = 5.0,
) -> Callable[[], T]:
    """``read``'s value, kept until a commit changes rows or a restore (#3017).

    The value is shared by every caller, which must not change it. A read is
    keyed by the revision it sees at least (``DatabaseManager.read_revision``);
    one inside a unit of work is neither kept nor served, since it may see
    uncommitted rows. Concurrent callers of one revision wait for the first
    one's read, at most ``wait_s``. A caller holding a lease (a snapshot and
    its reader slot) does not wait for a first reader without one while no
    reader slot is free: that read needs a slot the waiters may hold, so it
    reads on its own connection instead (#3043). No lock is held while reading.
    """
    lock = threading.Lock()
    kept: list[Any] = [None, -1, None]
    # Per revision: the first reader's done event and whether it holds a lease.
    running: dict[tuple[int, int], tuple[threading.Event, bool]] = {}

    def fill(manager: DatabaseManager, revision: int | None) -> T:
        value = read()
        with lock:
            # A slower read of an older state never replaces a newer one.
            if revision is not None and (kept[0] is not manager or revision >= kept[1]):
                kept[:] = [manager, revision, value]
        return value

    def served(manager: DatabaseManager, revision: int) -> bool:
        return kept[0] is manager and kept[1] == revision

    def current() -> T:
        manager = database_manager()
        revision = manager.read_revision()
        if revision is None:
            return read()
        key = (id(manager), revision)
        leased = manager.holds_lease()
        with lock:
            if served(manager, revision):
                _count_kept("hits")
                return kept[2]
            leading = key not in running
            done, leader_leased = running.setdefault(key, (threading.Event(), leased))
        if leading:
            _count_kept("fills")
            try:
                return fill(manager, revision)
            finally:
                with lock:
                    running.pop(key, None)
                done.set()
        if manager.may_wait_for_read(leader_leased):
            _count_kept("waits")
            started = time.monotonic()
            done.wait(wait_s)
            request_wait.add(time.monotonic() - started)
        with lock:
            if served(manager, revision):
                return kept[2]
        _count_kept("fills")
        return fill(manager, revision)

    return current


def _total_changes(connection: Any) -> int | None:
    """Rows the connection changed since it opened; None when it cannot say."""
    value = getattr(connection, "total_changes", None)
    return value if isinstance(value, int) else None


class DatabaseManager:
    """One serialized writer plus a bounded pool of read connections."""

    def __init__(
        self,
        path: str | Path,
        backend: Any,
        *,
        password: str = "",
        configure: Callable[[Any, str], None] | None = None,
        row_factory: Callable[[Any, tuple[Any, ...]], Any] | None = None,
        reader_count: int = APP_READER_CONNECTIONS,
        timeout: float = 20.0,
        persist_connections: bool = True,
    ):
        self.path = Path(path)
        self.backend = backend
        self.password = password
        self.configure = configure
        self.row_factory = row_factory
        self.reader_count = max(1, int(reader_count))
        self.timeout = timeout
        self.persist_connections = bool(persist_connections)
        self._writer_lock = WriterGate()
        self._state = threading.Condition(threading.RLock())
        self._readers: queue.LifoQueue[Any] = queue.LifoQueue(maxsize=self.reader_count)
        self._writer: Any | None = None
        self._active = 0
        self._draining = False
        self._closed = False
        self._unit_of_work: ContextVar[Any | None] = ContextVar(
            f"database_manager_uow_{id(self)}", default=None
        )
        self._reader_context: ContextVar[Any | None] = ContextVar(
            f"database_manager_reader_{id(self)}", default=None
        )
        self._snapshot_context: ContextVar[Any | None] = ContextVar(
            f"database_manager_snapshot_{id(self)}", default=None
        )
        # The write revision read just before the snapshot began (#3017).
        self._snapshot_revision: ContextVar[int | None] = ContextVar(
            f"database_manager_snapshot_revision_{id(self)}", default=None
        )
        self._commit_callbacks: ContextVar[list[Callable[[], None]] | None] = (
            ContextVar(f"database_manager_commit_{id(self)}", default=None)
        )
        self._lease_held: ContextVar[bool] = ContextVar(
            f"database_manager_lease_{id(self)}", default=False
        )
        self._reader_slots = threading.BoundedSemaphore(self.reader_count)
        self._slow_reader_waits = 0
        self._reader_timeouts = 0
        self._longest_reader_wait_s = 0.0
        self._write_revision = 0

    @property
    def write_revision(self) -> int:
        """Moves after every committed outer unit of work that changed rows, and every restore.

        A value read from the database stays current while this is unchanged;
        read caches key on it (#3017). The job workers' idle claims change
        nothing, so they leave it as it is.

        Every bump refills the read caches, so a unit of work must not run per
        call or per record of a provider run (the 2.2.67 class of bug): count in
        memory and write on a timer or once per run, like ``GarminCallCounts``
        (#4788; ``test_one_mocked_garmin_sync_bumps_the_write_revision...``).
        """
        return self._write_revision

    def may_wait_for_read(self, reader_leased: bool) -> bool:
        """Whether this context may wait for another thread's read (#3043).

        A reader without a lease needs a reader slot; a context holding one
        waits for it only while another slot is free (a hint; it may be
        taken next), else it would hold the very slot that read needs.
        """
        if reader_leased or not self.holds_lease():
            return True
        if not self._reader_slots.acquire(blocking=False):
            return False
        self._reader_slots.release()
        return True

    def holds_lease(self) -> bool:
        """Whether this context holds a lease (a reader, snapshot or unit of work)."""
        return self._lease_held.get()

    def read_revision(self) -> int | None:
        """The revision a read here sees at least; None inside a unit of work.

        Inside ``read_snapshot`` it is the revision read just before the
        snapshot began, so a value read from an older snapshot is never taken
        for the current state. A unit of work sees its own uncommitted rows.
        """
        if self._unit_of_work.get() is not None:
            return None
        snapshot = self._snapshot_revision.get()
        return self._write_revision if snapshot is None else snapshot

    def _next_revision(self) -> None:
        with self._state:
            self._write_revision += 1

    def _acquire_reader_slot(self) -> None:
        """Take a reader slot, timing only a wait; time out as busy."""
        if self._reader_slots.acquire(blocking=False):
            return
        started = time.monotonic()
        acquired = self._reader_slots.acquire(timeout=self.timeout)
        waited = time.monotonic() - started
        request_wait.add(waited)
        with self._state:
            self._longest_reader_wait_s = max(self._longest_reader_wait_s, waited)
            self._slow_reader_waits += waited > _SLOW_READER_WAIT_S
            self._reader_timeouts += not acquired
        if not acquired:
            raise DatabaseBusyError("reader")

    def reader_slot_waits(self) -> dict[str, Any]:
        """Counts only: slots, slow waits, timed-out waits, longest wait (#2788)."""
        with self._state:
            return {
                "slots": self.reader_count,
                "waits_over_1s": self._slow_reader_waits,
                "timeouts": self._reader_timeouts,
                "longest_wait_s": round(self._longest_reader_wait_s, 3),
            }

    def _connect(self) -> Any:
        connection = self.backend.connect(
            self.path, timeout=self.timeout, check_same_thread=False
        )
        try:
            if self.password and self.configure:
                self.configure(connection, self.password)
            connection.execute("PRAGMA foreign_keys = ON")
            # Keep a 16 MiB decrypted-page working set per pooled connection:
            # large enough for canonical reads on long athlete histories while
            # bounding the pool's resident cache.
            connection.execute("PRAGMA cache_size = -16384")
            connection.execute(
                f"PRAGMA journal_size_limit = {JOURNAL_SIZE_LIMIT_BYTES}"
            )
            if self.row_factory is not None:
                connection.row_factory = self.row_factory
            return connection
        except Exception:
            connection.close()
            raise

    @contextmanager
    def _lease(self) -> Iterator[None]:
        if self._lease_held.get():
            # A nested lease (a write inside a reader) must not wait for a
            # restore drain that is itself waiting for the outer lease.
            yield
            return
        with self._state:
            if self._closed:
                raise RuntimeError(DATABASE_MANAGER_CLOSED_MESSAGE)
            while self._draining:
                self._state.wait()
                if self._closed:
                    raise RuntimeError(DATABASE_MANAGER_CLOSED_MESSAGE)
            self._active += 1
        token = self._lease_held.set(True)
        try:
            yield
        finally:
            self._lease_held.reset(token)
            with self._state:
                self._active -= 1
                self._state.notify_all()

    @contextmanager
    def unit_of_work(self, *, timeout: float | None = None) -> Iterator[Any]:
        """Lease the single writer and commit or roll back atomically.

        ``timeout`` bounds the wait for the writer; it defaults to the manager
        timeout and ``0`` only tries once. Work started under
        ``background_writer()`` yields to waiting foreground writers. Inside
        ``read_snapshot`` the read-only snapshot is reused, so a nested read
        helper keeps the snapshot while a write fails loudly.
        """
        current = self._unit_of_work.get()
        if current is not None:
            yield current
            return
        current = self._snapshot_context.get()
        if current is not None:
            yield current
            return
        callbacks: list[Callable[[], None]] = []
        callbacks_token = self._commit_callbacks.set(callbacks)
        changed = True
        try:
            with self._outer_unit_of_work(timeout) as connection:
                before = _total_changes(connection)
                yield connection
                changed = before is None or _total_changes(connection) != before
        finally:
            self._commit_callbacks.reset(callbacks_token)
        # Reached only after the commit; a rollback raised above.
        if changed:
            self._next_revision()
        for callback in callbacks:
            try:
                callback()
            except Exception:  # the commit is already durable
                _LOGGER.exception("after-commit callback failed")

    def after_commit(self, callback: Callable[[], None]) -> None:
        """Run ``callback`` once the outermost unit of work commits.

        A rollback drops it; outside a unit of work it runs immediately.
        """
        pending = self._commit_callbacks.get()
        if pending is None:
            callback()
        else:
            pending.append(callback)

    @contextmanager
    def _outer_unit_of_work(self, timeout: float | None) -> Iterator[Any]:
        with self._lease():
            wait = self.timeout if timeout is None else timeout
            if not self._writer_lock.acquire(timeout=wait):
                raise DatabaseBusyError("writer")
            try:
                connection = (
                    self._writer if self.persist_connections else self._connect()
                )
                if self.persist_connections and connection is None:
                    connection = self._connect()
                    self._writer = connection
                assert connection is not None
                token = self._unit_of_work.set(connection)
                try:
                    yield connection
                    connection.commit()
                except BaseException:
                    # Also covers KeyboardInterrupt and task cancellation, which
                    # must not leave an open transaction on the persistent writer.
                    connection.rollback()
                    raise
                finally:
                    self._unit_of_work.reset(token)
                    if not self.persist_connections:
                        connection.close()
            finally:
                self._writer_lock.release()

    @contextmanager
    def reader(self) -> Iterator[Any]:
        """Lease a reader, returning it to the pool after the read."""
        current = self._unit_of_work.get()
        if current is not None:
            # A projection inside an active request transaction must observe
            # that transaction and reuse its keyed SQLCipher connection.
            yield current
            return
        current = self._reader_context.get()
        if current is not None:
            yield current
            return
        with self._lease():
            self._acquire_reader_slot()
            try:
                try:
                    connection = self._readers.get_nowait()
                except queue.Empty:
                    connection = self._connect()
                token = self._reader_context.set(connection)
                try:
                    yield connection
                finally:
                    self._reader_context.reset(token)
                    reusable = True
                    if getattr(connection, "in_transaction", False):
                        # A write through a reader handle must not stay open
                        # on a pooled connection and hold SQLite's write lock.
                        try:
                            connection.rollback()
                        except Exception:  # noqa: BLE001 - a connection that cannot roll back is closed, not pooled
                            reusable = False
                    with self._state:
                        draining = self._draining or self._closed
                    if draining or not reusable or not self.persist_connections:
                        connection.close()
                    else:
                        try:
                            self._readers.put_nowait(connection)
                        except queue.Full:
                            connection.close()
            finally:
                self._reader_slots.release()

    @contextmanager
    def read_snapshot(self) -> Iterator[Any]:
        """Lease a reader pinned to one read-only WAL snapshot.

        Every query in the block sees the same committed state, so a handler
        that composes several reads is consistent without the writer lock. The
        connection is ``query_only`` for the block: a nested ``unit_of_work`` or
        ``reader`` reuses it, and any write fails instead of silently racing.
        Inside a plain ``reader`` that reader is reused as is, without a
        pinned snapshot.
        """
        current = self._unit_of_work.get()
        if current is not None:
            yield current
            return
        current = self._snapshot_context.get() or self._reader_context.get()
        if current is not None:
            yield current
            return
        with self._lease():
            self._acquire_reader_slot()
            try:
                try:
                    connection = self._readers.get_nowait()
                except queue.Empty:
                    connection = self._connect()
                reusable = False
                try:
                    connection.execute("PRAGMA query_only = ON")
                    connection.execute("BEGIN")
                    # BEGIN is deferred: the first query fixes the snapshot, so
                    # the revision read here is never newer than its state. Set
                    # after BEGIN, a failed BEGIN leaves no stale pin (#3043).
                    revision_token = self._snapshot_revision.set(self._write_revision)
                    snapshot_token = self._snapshot_context.set(connection)
                    reader_token = self._reader_context.set(connection)
                    try:
                        yield connection
                    finally:
                        self._reader_context.reset(reader_token)
                        self._snapshot_context.reset(snapshot_token)
                        self._snapshot_revision.reset(revision_token)
                        connection.rollback()
                        connection.execute("PRAGMA query_only = OFF")
                        reusable = True
                finally:
                    with self._state:
                        draining = self._draining or self._closed
                    if reusable and self.persist_connections and not draining:
                        try:
                            self._readers.put_nowait(connection)
                        except queue.Full:
                            connection.close()
                    else:
                        connection.close()
            finally:
                self._reader_slots.release()

    def checkpoint_wal(self, *, timeout: float | None = None) -> bool:
        """Truncate the WAL under the writer; False when readers kept it open.

        The checkpoint never waits on readers (busy_timeout 0), so idle
        housekeeping cannot hold the writer while a pinned snapshot is open.
        """
        with self.unit_of_work(timeout=timeout) as db:
            previous = _row_values(db.execute("PRAGMA busy_timeout").fetchone())[0]
            db.execute("PRAGMA busy_timeout = 0")
            try:
                return _truncate_wal(db)
            finally:
                db.execute(f"PRAGMA busy_timeout = {int(previous or 0)}")

    def reclaim_space(self) -> bool:
        """Checkpoint, VACUUM and checkpoint again under the writer.

        Drops deleted content from the main file and the WAL. VACUUM needs the
        writer outside any transaction, so a call inside a unit of work raises.
        An error leaves the committed data unchanged because both statements
        are atomic; False reports a checkpoint that readers kept incomplete.
        """
        with self.unit_of_work() as db:
            if db.in_transaction:
                raise RuntimeError("space reclaim cannot run inside a transaction")
            before = _truncate_wal(db)
            db.execute("VACUUM")
            return _truncate_wal(db) and before

    def _close_connections(self) -> None:
        if self._writer is not None:
            self._writer.close()
            self._writer = None
        while True:
            try:
                self._readers.get_nowait().close()
            except queue.Empty:
                return

    @contextmanager
    def restore_drain(self) -> Iterator[None]:
        """Stop new leases, wait for active work, and close every connection."""
        with self._state:
            if self._closed:
                raise RuntimeError(DATABASE_MANAGER_CLOSED_MESSAGE)
            self._draining = True
            while self._active:
                self._state.wait()
            self._close_connections()
        try:
            yield
        finally:
            # A restored file replaces every value read before it.
            self._next_revision()
            with self._state:
                self._draining = False
                self._state.notify_all()

    def close(self) -> None:
        with self._state:
            self._draining = True
            while self._active:
                self._state.wait()
            self._closed = True
            self._close_connections()
            self._state.notify_all()


class DatabaseHolder:
    """The live database manager for the active path and security configuration.

    Callable: every use reads the data directory, path, configuration and cipher
    availability again and keeps one manager per process. A changed path or key
    closes it (waiting for leased work) and opens the matching one, so none of
    the holder's users caches a manager. The lazy proxies below let a service
    built at import time use the manager once it exists.
    """

    def __init__(
        self,
        *,
        data_dir: Callable[[], Path],
        database_path: Callable[[], Path],
        config: Callable[[], Config],
        sqlcipher_available: Callable[[], bool],
        encrypted_backend: Any,
        plain_backend: Any,
        configure: Callable[[Any, str], None],
        row_factory: Callable[[Any, tuple[Any, ...]], Any],
    ) -> None:
        self._data_dir = data_dir
        self._database_path = database_path
        self._config = config
        self._sqlcipher_available = sqlcipher_available
        self._encrypted_backend = encrypted_backend
        self._plain_backend = plain_backend
        self._configure = configure
        self._row_factory = row_factory
        self.manager: DatabaseManager | None = None
        self._signature: tuple[str, str, bool] | None = None
        self._lock = threading.RLock()

    def __call__(self) -> DatabaseManager:
        self._data_dir().mkdir(parents=True, exist_ok=True)
        path = self._database_path()
        password = self._config().app_password
        available = self._sqlcipher_available()
        if password and not available:
            self.reset()
            raise RuntimeError(
                "SQLCipher ist für eine verschlüsselte Datenbank erforderlich."
            )
        signature = (str(path.resolve()), password, available)
        # Compare and detach under the lock, so a thread never closes a manager
        # another thread has just opened; the close waits for leases outside it.
        with self._lock:
            stale = None
            if self.manager is not None and self._signature != signature:
                stale, self.manager, self._signature = self.manager, None, None
        if stale is not None:
            stale.close()
        with self._lock:
            if self.manager is None:
                self.manager = DatabaseManager(
                    path,
                    self._encrypted_backend if password else self._plain_backend,
                    password=password,
                    configure=self._configure,
                    row_factory=self._row_factory,
                    reader_count=APP_READER_CONNECTIONS,
                    timeout=20,
                    persist_connections=bool(password),
                )
                self._signature = signature
            return self.manager

    def reset(self) -> None:
        """Close the manager, waiting for leased work; the next use opens a new one."""
        with self._lock:
            manager, self.manager, self._signature = self.manager, None, None
        if manager is not None:
            manager.close()

    def _current(self) -> DatabaseManager:
        with self._lock:
            if self.manager is None:
                raise RuntimeError(DATABASE_MANAGER_UNINITIALIZED_MESSAGE)
            return self.manager

    def unit_of_work(self, *, timeout: float | None = None) -> Any:
        return self._current().unit_of_work(timeout=timeout)

    def after_commit(self, callback: Callable[[], None]) -> None:
        self._current().after_commit(callback)

    def reader(self) -> Any:
        return self._current().reader()

    def read_snapshot(self) -> Any:
        return self._current().read_snapshot()
