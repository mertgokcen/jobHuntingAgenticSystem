"""One lock for all read-modify-write cycles on the files in the data folder.

The CLI, the Flask API and the Celery workers can all change jobs.json, the Excel tracker, the decision log and
the follow-up lists. Without a lock, two writers read the same old list and the later write silently drops the
other one's change.

The lock is reentrant (storage.update_job -> load_jobs -> _write_jobs takes it twice) and works across threads
and processes on the same machine. It does NOT reach across the Docker Desktop VM boundary: a process on your Mac
and one in a container don't see each other's lock. Run the CLI in the container (`docker compose run --rm cli`)
while the worker is running.
"""

from __future__ import annotations

import functools
from collections.abc import Callable
from typing import ParamSpec, TypeVar

from filelock import FileLock

from .config import DATA_DIR, LOCK_FILE

P = ParamSpec("P")
R = TypeVar("R")

LOCK_TIMEOUT = 60  # seconds; every critical section is a few file reads/writes, so this only trips on a hang

_lock: FileLock | None = None


def data_lock() -> FileLock:
    global _lock
    if _lock is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        _lock = FileLock(str(LOCK_FILE), timeout=LOCK_TIMEOUT)
    return _lock


def locked(fn: Callable[P, R]) -> Callable[P, R]:
    """Run `fn` while holding the data lock."""

    @functools.wraps(fn)
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        with data_lock():
            return fn(*args, **kwargs)

    return wrapper
