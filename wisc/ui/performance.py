"""Opt-in timings and memory samples for the launcher."""

from __future__ import annotations

from collections import deque
from functools import wraps
import os
from pathlib import Path
from time import perf_counter
from typing import TYPE_CHECKING, Callable

from PyQt6.QtCore import QTimer, Qt
if TYPE_CHECKING:
    from PyQt6.QtWidgets import QApplication


class PerformanceLog:
    def __init__(self, path: Path, started: float | None = None):
        self.path = path
        self.started = started if started is not None else perf_counter()
        self.action = "startup"
        self.records: deque[dict] = deque(maxlen=12_000)
        self.samples: Callable[[], dict[str, int]] | None = None
        self._last_tick = 0.0

    def write(self, event: str, **details) -> None:
        self.records.append({
            "ms": round((perf_counter() - self.started) * 1000, 2),
            "action": self.action,
            "event": event,
            **details,
        })

    def attach(self, app: QApplication) -> None:
        heartbeat = QTimer(app, interval=16, timerType=Qt.TimerType.PreciseTimer)
        heartbeat.timeout.connect(self._tick)
        heartbeat.start()
        memory = QTimer(app, interval=1000)
        memory.timeout.connect(self.sample_memory)
        memory.start()

    def _tick(self) -> None:
        now = perf_counter()
        if not self._last_tick:
            self._last_tick = now
            return
        gap = (now - self._last_tick) * 1000
        self._last_tick = now
        self.write("ui.tick", duration_ms=round(gap, 2))
        if gap >= 50:
            self.write("ui.stall", duration_ms=round(gap, 2))

    def sample_memory(self) -> None:
        process = _private_commit()
        buffers = self.samples() if self.samples is not None else {}
        self.write("memory", private_bytes=process, known_buffers=buffers)

    def save(self) -> None:
        import json

        try:
            with self.path.open("w", encoding="utf-8") as output:
                for record in tuple(self.records):
                    output.write(json.dumps(record) + "\n")
        except OSError:
            # Diagnostics must not prevent the launcher from closing.
            pass


def _private_commit() -> dict[str, int]:
    """Sample launcher and multiprocessing helpers. Minecraft is a separate process."""
    if os.name != "nt":
        return {}

    import ctypes
    from ctypes import wintypes
    from multiprocessing import active_children

    class MemoryCounters(ctypes.Structure):
        _fields_ = [
            ("cb", wintypes.DWORD), ("faults", wintypes.DWORD),
            *[(name, ctypes.c_size_t) for name in (
                "peak_working_set", "working_set", "peak_paged", "paged",
                "peak_nonpaged", "nonpaged", "pagefile", "peak_pagefile", "private",
            )],
        ]

    kernel = ctypes.windll.kernel32
    open_process = kernel.OpenProcess
    open_process.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    open_process.restype = wintypes.HANDLE
    close_handle = kernel.CloseHandle
    close_handle.argtypes = (wintypes.HANDLE,)
    query = ctypes.windll.psapi.GetProcessMemoryInfo
    query.argtypes = (wintypes.HANDLE, ctypes.POINTER(MemoryCounters), wintypes.DWORD)
    results = {}
    for pid in (os.getpid(), *(child.pid for child in active_children())):
        handle = open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if handle:
            try:
                counters = MemoryCounters()
                counters.cb = ctypes.sizeof(counters)
                if query(handle, ctypes.byref(counters), counters.cb):
                    results[str(pid)] = counters.private
            finally:
                close_handle(handle)
    return results


current: PerformanceLog | None = None


def mark(event: str, **details) -> None:
    if current is not None:
        current.write(event, **details)


def action(name: str) -> None:
    if current is not None:
        current.action = name
        current.write("action")


def timed(event: str):
    def decorate(operation):
        @wraps(operation)
        def call(*args, **kwargs):
            recorder = current
            if recorder is None:
                return operation(*args, **kwargs)
            started = perf_counter()
            try:
                return operation(*args, **kwargs)
            finally:
                recorder.write(event, duration_ms=round((perf_counter() - started) * 1000, 2))
        return call
    return decorate
