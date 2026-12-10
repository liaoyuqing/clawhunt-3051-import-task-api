"""In-process progress tracker used by the background task simulation.

Workers report ``processed/total`` while they run; readers merge that live
value with the persisted counters. The tracker is keyed by batch id and
token so a stale worker cannot overwrite a newer operation on the same
batch (for example a rollback started after a commit).
"""

from __future__ import annotations

import threading
import uuid
from dataclasses import dataclass


@dataclass
class ProgressSnapshot:
    token: uuid.UUID
    phase: str
    processed: int = 0
    total: int = 0
    status: str = ""
    started_at: float = 0.0
    finished_at: float | None = None

    @property
    def percent(self) -> int:
        if self.total <= 0:
            return 100 if self.finished_at is not None else 0
        return max(0, min(100, int(self.processed * 100 / self.total)))


class ProgressTracker:
    """Thread-safe registry of live progress snapshots."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: dict[uuid.UUID, ProgressSnapshot] = {}

    def register(self, batch_id: uuid.UUID, token: uuid.UUID, phase: str, total: int, status: str) -> ProgressSnapshot:
        import time

        snapshot = ProgressSnapshot(
            token=token, phase=phase, processed=0, total=total, status=status, started_at=time.monotonic()
        )
        with self._lock:
            self._items[batch_id] = snapshot
        return snapshot

    def update(self, batch_id: uuid.UUID, token: uuid.UUID, processed: int, total: int | None = None) -> None:
        with self._lock:
            snapshot = self._items.get(batch_id)
            if snapshot is None or snapshot.token != token:
                return
            snapshot.processed = processed
            if total is not None:
                snapshot.total = total

    def finish(self, batch_id: uuid.UUID, token: uuid.UUID, status: str, total: int | None = None) -> None:
        import time

        with self._lock:
            snapshot = self._items.get(batch_id)
            if snapshot is None or snapshot.token != token:
                return
            if total is not None:
                snapshot.total = total
                snapshot.processed = total
            snapshot.status = status
            snapshot.finished_at = time.monotonic()

    def get(self, batch_id: uuid.UUID) -> ProgressSnapshot | None:
        with self._lock:
            return self._items.get(batch_id)

    def drop(self, batch_id: uuid.UUID) -> None:
        with self._lock:
            self._items.pop(batch_id, None)

    def clear(self) -> None:
        with self._lock:
            self._items.clear()
