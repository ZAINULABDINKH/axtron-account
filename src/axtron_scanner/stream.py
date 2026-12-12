"""Zero-polling frame broadcaster & WebSocket event hub for millisecond camera preview."""
from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import AsyncIterator
from typing import Any

BOUNDARY = b"axtronframe"


class FrameHub:
    """Thread-safe latest-frame & event pub/sub dropping stale preview frames cleanly."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._frame: bytes = b""
        self._frame_id: int = 0
        self._last_frame_at: float = 0.0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._cond: asyncio.Condition | None = None
        self._tasks: set[asyncio.Task[None]] = set()
        self._subs: set[tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]] = set()

    def _ensure_cond(self) -> tuple[asyncio.AbstractEventLoop, asyncio.Condition]:
        loop = asyncio.get_running_loop()
        with self._lock:
            if self._loop is not loop or self._cond is None:
                self._loop = loop
                self._cond = asyncio.Condition()
            return self._loop, self._cond

    def _wake_frame_waiters(self) -> None:
        with self._lock:
            loop, cond = self._loop, self._cond
        if loop is None or cond is None or loop.is_closed():
            return

        async def _notify() -> None:
            async with cond:
                cond.notify_all()

        def _spawn() -> None:
            task = loop.create_task(_notify())
            self._tasks.add(task)
            task.add_done_callback(self._tasks.discard)

        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if running is loop:
            _spawn()
        else:
            try:
                loop.call_soon_threadsafe(_spawn)
            except RuntimeError:
                pass

    def publish_frame(self, data: bytes) -> int:
        """Store latest frame bytes, increment frame ID, and wake streaming listeners."""
        with self._lock:
            self._frame = data
            self._frame_id += 1
            self._last_frame_at = time.monotonic()
            fid = self._frame_id
        self._wake_frame_waiters()
        return fid

    def snapshot(self) -> tuple[int, bytes]:
        """Return `(frame_id, frame_bytes)` snapshot."""
        with self._lock:
            return self._frame_id, self._frame

    def last_frame_age(self) -> float | None:
        """Return seconds since last frame arrived, or `None` if no frames received."""
        with self._lock:
            if self._last_frame_at <= 0:
                return None
            return time.monotonic() - self._last_frame_at

    def subscribe_events(self, maxsize: int = 32) -> asyncio.Queue[dict[str, Any]]:
        """Register event queue bound to current running loop."""
        loop = asyncio.get_running_loop()
        q: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=maxsize)
        with self._lock:
            self._subs.add((loop, q))
        return q

    def unsubscribe_events(self, q: asyncio.Queue[dict[str, Any]]) -> None:
        """Remove subscriber queue cleanly."""
        with self._lock:
            self._subs = {(lp, sq) for (lp, sq) in self._subs if sq is not q}

    def publish_event(self, event: dict[str, Any]) -> None:
        """Push event to subscribers across threads, dropping oldest event on overflow."""
        with self._lock:
            subs = list(self._subs)
        for loop, q in subs:
            if loop.is_closed():
                continue

            def _put(queue: asyncio.Queue[dict[str, Any]] = q) -> None:
                if queue.full():
                    try:
                        queue.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                try:
                    queue.put_nowait(event)
                except asyncio.QueueFull:
                    pass

            try:
                running = asyncio.get_running_loop()
            except RuntimeError:
                running = None
            if running is loop:
                _put()
            else:
                try:
                    loop.call_soon_threadsafe(_put)
                except RuntimeError:
                    pass

    async def iter_mjpeg(
        self, *, max_frames: int | None = None, idle_wait: float = 5.0
    ) -> AsyncIterator[bytes]:
        """Yield MJPEG multipart chunks immediately as frames arrive."""
        _, cond = self._ensure_cond()
        last_sent = 0
        sent = 0
        while max_frames is None or sent < max_frames:
            fid, frame = self.snapshot()
            if fid > last_sent and frame:
                last_sent = fid
                sent += 1
                header = (
                    b"--" + BOUNDARY + b"\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    b"Content-Length: " + str(len(frame)).encode("ascii") + b"\r\n\r\n"
                )
                yield header + frame + b"\r\n"
                continue
            async with cond:
                if self.snapshot()[0] > last_sent:
                    continue
                try:
                    await asyncio.wait_for(cond.wait(), timeout=idle_wait)
                except asyncio.TimeoutError:
                    if max_frames is not None:
                        break
                    continue
