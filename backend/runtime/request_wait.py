"""The time one API request spent queued for a shared resource (#4623).

A request waits for the heavy-read gate and for a reader slot before its own
work starts. Both add what they waited to the request's thread; the access log
takes the sum when the request ends, so a route's time splits into waiting and
working. Seconds in, milliseconds out; counts only, no request data.
"""

from __future__ import annotations

import threading

_request = threading.local()


def start() -> None:
    """Begin a request on this thread with nothing waited yet."""
    _request.waited_s = 0.0


def add(seconds: float) -> None:
    """Add a wait to the running request; a wait outside a request is dropped."""
    if hasattr(_request, "waited_s"):
        _request.waited_s += max(0.0, seconds)


def take_ms() -> float:
    """The milliseconds this request waited so far; the next request starts again."""
    waited = getattr(_request, "waited_s", 0.0)
    _request.waited_s = 0.0
    return round(waited * 1000, 1)
