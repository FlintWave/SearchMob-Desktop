"""Count searches the local server is serving right now.

The updater restarts SearchMob only when nothing would be interrupted, and a browser search running
through the served page counts. The security middleware brackets every query route (`/search`,
`/api/search`, `/suggest`, `/img`) with `begin()` / `end()`. Only a number is kept: no path, query,
or client.
"""

from __future__ import annotations

import threading

__all__ = ["begin", "end", "in_flight"]

_lock = threading.Lock()
_count = 0


def begin() -> None:
    global _count
    with _lock:
        _count += 1


def end() -> None:
    global _count
    with _lock:
        _count = max(0, _count - 1)


def in_flight() -> int:
    with _lock:
        return _count
