"""Bounded background writer for usage-ledger upserts (issue #2833)."""

from __future__ import annotations

import queue
import threading
from typing import Any


class LedgerWriteQueue:
    """Queue records off the serving path; persist in batches on a daemon thread."""

    def _init_write_queue(self, *, enabled: bool, queue_max: int) -> None:
        self._queue_max = max(1, int(queue_max))
        self._write_q: queue.Queue[dict[str, Any]] = queue.Queue(maxsize=self._queue_max)
        self._drain_hold = threading.Event()
        self._drain_hold.set()
        self._writer_stop = threading.Event()
        self._unfinished_lock = threading.Lock()
        self._unfinished = 0
        self._idle = threading.Event()
        self._idle.set()
        self._writer: threading.Thread | None = None
        self._writer_enabled = bool(enabled)
        self._writer_start_lock = threading.Lock()

    def _ensure_writer(self) -> None:
        if not getattr(self, "_writer_enabled", False):
            return
        writer = getattr(self, "_writer", None)
        if writer is not None and writer.is_alive():
            return
        with self._writer_start_lock:
            writer = getattr(self, "_writer", None)
            if writer is not None and writer.is_alive():
                return
            self._writer_stop.clear()
            self._writer = threading.Thread(
                target=self._drain_loop,
                name="daari-ledger-writer",
                daemon=True,
            )
            self._writer.start()

    def hold_drain(self) -> None:
        hold = getattr(self, "_drain_hold", None)
        if hold is not None:
            hold.clear()

    def release_drain(self) -> None:
        hold = getattr(self, "_drain_hold", None)
        if hold is not None:
            hold.set()

    def flush(self, timeout: float = 5.0) -> None:
        if getattr(self, "_write_q", None) is None:
            return
        self._drain_available()
        self._idle.wait(timeout=timeout)
        self._drain_available()

    def close(self, timeout: float = 5.0) -> None:
        self.release_drain()
        self.flush(timeout=timeout)
        stop = getattr(self, "_writer_stop", None)
        if stop is not None:
            stop.set()
        writer = getattr(self, "_writer", None)
        if writer is not None and writer.is_alive():
            writer.join(timeout=timeout)
        self._writer = None

    def _enqueue_or_write(self, payload: dict[str, Any]) -> None:
        write_q = getattr(self, "_write_q", None)
        if write_q is None:
            self._persist_records([payload])
            return
        self._ensure_writer()
        self._idle.clear()
        with self._unfinished_lock:
            self._unfinished += 1
        try:
            write_q.put_nowait(payload)
        except queue.Full:
            try:
                self._persist_records([payload])
            finally:
                self._mark_done(1)

    def _mark_done(self, n: int) -> None:
        with self._unfinished_lock:
            self._unfinished = max(0, self._unfinished - n)
            if self._unfinished == 0:
                self._idle.set()

    def _drain_available(self) -> None:
        write_q = getattr(self, "_write_q", None)
        if write_q is None:
            return
        batch: list[dict[str, Any]] = []
        while True:
            try:
                batch.append(write_q.get_nowait())
            except queue.Empty:
                break
            if len(batch) >= 64:
                self._commit_batch(batch)
                batch = []
        if batch:
            self._commit_batch(batch)

    def _commit_batch(self, batch: list[dict[str, Any]]) -> None:
        try:
            self._persist_records(batch)
        finally:
            self._mark_done(len(batch))

    def _drain_loop(self) -> None:
        while not self._writer_stop.is_set():
            if not self._drain_hold.wait(timeout=0.05):
                continue
            try:
                item = self._write_q.get(timeout=0.05)
            except queue.Empty:
                continue
            batch = [item]
            while len(batch) < 64:
                try:
                    batch.append(self._write_q.get_nowait())
                except queue.Empty:
                    break
            self._commit_batch(batch)

    def _persist_records(self, records: list[dict[str, Any]]) -> None:
        raise NotImplementedError
