"""Background execution backends for dry-run, commit and rollback.

Production wiring uses a thread pool (``IMPORT_BACKGROUND_MODE=threadpool``),
which needs no extra infrastructure and behaves like the eventual worker
queue for the API contract: the request returns 202 immediately and progress
is polled through ``GET /api/imports/{id}/progress``. Set
``IMPORT_BACKGROUND_MODE=inline`` to run the job before the response is
returned (used by the synchronous test suite so assertions are deterministic).
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Protocol


class TaskRunner(Protocol):
    def submit(self, func: Callable[[], None], *, name: str) -> None:
        """Schedule ``func`` to run after the current request transaction commits."""

    def on_request_end(self) -> None:
        """Hook invoked once the response for the submitting request is finished."""

    def shutdown(self) -> None:
        """Release worker resources."""


class ThreadPoolRunner:
    """Runs jobs on a bounded thread pool, after the request transaction commits.

    Starting the job inside the request would race the transaction that still
    holds ``SELECT ... FOR UPDATE`` on the batch row, so tasks are queued and
    released from a Starlette background callback that fires once the
    response (and therefore the dependency teardown commit) is complete.
    """

    def __init__(self, max_workers: int = 4) -> None:
        self._executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="import-job")
        self._pending: list[tuple[Callable[[], None], str]] = []

    def submit(self, func: Callable[[], None], *, name: str) -> None:
        self._pending.append((func, name))

    def on_request_end(self) -> None:
        pending, self._pending = self._pending, []
        for func, name in pending:
            self._executor.submit(self._run, func, name)

    @staticmethod
    def _run(func: Callable[[], None], name: str) -> None:
        func()

    def shutdown(self) -> None:
        self._executor.shutdown(wait=True, cancel_futures=False)


class InlineRunner:
    """Runs jobs synchronously at the end of the request (deterministic tests)."""

    def submit(self, func: Callable[[], None], *, name: str) -> None:
        self._pending.append((func, name))

    def __init__(self) -> None:
        self._pending: list[tuple[Callable[[], None], str]] = []

    def on_request_end(self) -> None:
        pending, self._pending = self._pending, []
        for func, _name in pending:
            func()

    def shutdown(self) -> None:
        return None


def build_runner(mode: str) -> TaskRunner:
    if mode == "inline":
        return InlineRunner()
    return ThreadPoolRunner()
