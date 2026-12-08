"""Application-owned service runner with results delivered on the Qt GUI thread."""

from collections import deque
from itertools import count
from threading import Condition, Event, Lock, Thread
from time import perf_counter
from typing import Any, Callable

from PyQt6.QtCore import QObject, Qt, QTimer, pyqtSignal

from wisc.ui import performance


class ServiceRunner(QObject):
    closing = pyqtSignal()
    _delivered = pyqtSignal(int, object, object)

    def __init__(self, parent: QObject | None = None, *, workers: int = 4, name: str = "services",
                 reserve_foreground: bool = False):
        super().__init__(parent)
        self._name = name
        self._ids = count(1)
        self._lock = Lock()
        self._work = Condition(self._lock)
        self._queue: deque[tuple[int, Callable[[], Any], float | None]] = deque()
        self._foreground: deque[tuple[int, Callable[[], Any], float | None]] = deque()
        self._callbacks: dict[int, tuple[Callable, Callable]] = {}
        self._cancelled: set[int] = set()
        self._closed = False
        self._delivered.connect(self._deliver, Qt.ConnectionType.QueuedConnection)
        self._workers = [
            Thread(target=self._worker, args=(reserve_foreground and workers > 1 and index == 1,),
                   name=f"Wisc {name} {index}", daemon=True)
            for index in range(1, workers + 1)
        ]
        for worker in self._workers:
            worker.start()

    def _worker(self, foreground_only: bool) -> None:
        while True:
            with self._work:
                self._work.wait_for(lambda: self._closed or self._foreground or (not foreground_only and self._queue))
                if self._closed:
                    return
                queue = self._foreground or self._queue
                token, operation, queued_at = queue.popleft()
                if token in self._cancelled:
                    self._cancelled.discard(token)
                    del operation
                    continue
            started = perf_counter() if queued_at is not None else None
            if started is not None:
                performance.mark("worker.queue", lane=self._name, duration_ms=round((started - queued_at) * 1000, 2))
            try:
                result = operation()
            except Exception as error:
                with self._lock:
                    emit = not self._closed and token not in self._cancelled
                if emit:
                    self._delivered.emit(token, None, error)
            else:
                with self._lock:
                    emit = not self._closed and token not in self._cancelled
                if emit:
                    self._delivered.emit(token, result, None)
            finally:
                # Idle workers should release decoded images and the last job's captured data.
                operation = result = None
                if started is not None:
                    performance.mark("worker.run", lane=self._name, duration_ms=round((perf_counter() - started) * 1000, 2))

    def submit(self, operation: Callable[[], Any], success: Callable[[Any], None],
               failure: Callable[[Exception], None], *, foreground: bool = False) -> int:
        with self._work:
            if self._closed:
                raise RuntimeError("The launcher is closing.")
            token = next(self._ids)
            self._callbacks[token] = (success, failure)
            queue = self._foreground if foreground else self._queue
            queue.append((token, operation, perf_counter() if performance.current is not None else None))
            self._work.notify_all()
            return token

    @performance.timed("worker.deliver")
    def _deliver(self, token: int, result: Any, error: Exception | None) -> None:
        with self._lock:
            self._cancelled.discard(token)
            callbacks = self._callbacks.pop(token, None)
            closed = self._closed
        if callbacks is not None and not closed:
            success, failure = callbacks
            failure(error) if error is not None else success(result)

    def cancel(self, token: int | None) -> None:
        if token is None:
            return
        with self._lock:
            self._callbacks.pop(token, None)
            self._cancelled.add(token)

    def close(self, *, wait: bool = True) -> None:
        with self._work:
            if self._closed:
                return
            self._closed = True
            self._callbacks.clear()
            self._cancelled.clear()
            self._queue.clear()
            self._foreground.clear()
            self._work.notify_all()
        self.closing.emit()
        if wait:
            for worker in self._workers:
                worker.join(timeout=0.05)


class LatestServiceTask:
    """Coalesce changing requests without piling up uncancelable worker threads.

    One operation runs at a time. Its replacement waits in a single slot, and
    only the latest request can deliver a result. All methods run on the GUI thread.
    """

    def __init__(self, runner: ServiceRunner, *, foreground: bool = False):
        self._runner = runner
        self._foreground = foreground
        self._generation = 0
        self._pending: tuple | None = None
        self._token: int | None = None

    def submit(self, operation: Callable[[], Any], success: Callable[[Any], None],
               failure: Callable[[Exception], None]) -> None:
        self._generation += 1
        self._pending = (self._generation, operation, success, failure)
        self._start_pending()

    def invalidate(self) -> None:
        self._generation += 1
        self._pending = None

    def _start_pending(self) -> None:
        if self._token is not None or self._pending is None:
            return
        generation, operation, success, failure = self._pending
        self._pending = None

        def complete(value: Any, error: Exception | None = None) -> None:
            self._token = None
            try:
                if generation == self._generation:
                    failure(error) if error is not None else success(value)
            finally:
                self._start_pending()

        self._token = self._runner.submit(operation, complete, lambda error: complete(None, error),
                                         foreground=self._foreground)

    def close(self) -> None:
        self.invalidate()
        self._runner.cancel(self._token)
        self._token = None


class OperationCancelled(Exception):
    """A user canceled a service operation before its commit."""


class ServiceProgress(QObject):
    """Poll worker progress at 20 Hz instead of queuing every download chunk."""

    changed = pyqtSignal(str, object, object)

    def __init__(self, message: str, parent: QObject | None = None):
        super().__init__(parent)
        self.cancel_event = Event()
        self._lock = Lock()
        self._committing = False
        self._value = (message, 0, None)
        self._last: tuple | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(50)
        self._timer.timeout.connect(self._flush)
        self._timer.start()

    def check_cancelled(self) -> None:
        if self.cancel_event.is_set():
            raise OperationCancelled("Operation canceled. Your installed files were kept.")

    @property
    def cancelable(self) -> bool:
        with self._lock:
            return not self._committing and not self.cancel_event.is_set()

    def cancel(self) -> bool:
        with self._lock:
            if self._committing:
                return False
            self.cancel_event.set()
            return True

    def seal_commit(self) -> None:
        """Finish a short atomic commit once it has passed its final guard."""
        with self._lock:
            if self.cancel_event.is_set():
                raise OperationCancelled("Operation canceled. Your installed files were kept.")
            self._committing = True
            self._value = ("Finishing installation…", self._value[1], self._value[2])

    def __call__(self, message: str) -> None:
        self.check_cancelled()
        with self._lock:
            self._value = (str(message), self._value[1], self._value[2])

    def on_bytes(self, current: int, total: int | None) -> None:
        self.check_cancelled()
        with self._lock:
            self._value = (self._value[0], current, total)

    def _flush(self) -> None:
        with self._lock:
            value = self._value
        if value != self._last:
            self._last = value
            self.changed.emit(*value)

    def finish(self) -> None:
        self._flush()
        self._timer.stop()
