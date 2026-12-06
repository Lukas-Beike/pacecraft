"""Whether the read in progress may load a session's missing details first (#4755).

Only an MCP access that may write (Schreibend) allows it; every other read, the
Lesend access included, only reports what is missing. The MCP surface sets it for
the one call; it never outlives it.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_ALLOWED: ContextVar[bool] = ContextVar("detail_fetch_allowed", default=False)


def detail_fetch_allowed() -> bool:
    return _ALLOWED.get()


@contextmanager
def detail_fetch_scope(allowed: bool) -> Iterator[None]:
    token = _ALLOWED.set(allowed)
    try:
        yield
    finally:
        _ALLOWED.reset(token)
