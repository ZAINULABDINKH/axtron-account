import asyncio
import threading

from axtron_scanner.stream import FrameHub


def test_frame_hub_drops_stale_frames_and_increments_id():
    hub = FrameHub()

    async def exercise():
        hub.publish_frame(b"f1")
        hub.publish_frame(b"f2")
        snap = hub.snapshot()
        assert snap == (2, b"f2")

        chunks = []
        async for chunk in hub.iter_mjpeg(max_frames=1):
            chunks.append(chunk)
        assert b"f2" in chunks[0]
        assert b"--axtronframe" in chunks[0]

    asyncio.run(exercise())


def test_frame_hub_event_subscribers_receive_and_drop_slow():
    hub = FrameHub()

    async def exercise():
        q = hub.subscribe_events(maxsize=2)
        hub.publish_event({"type": "status", "ok": True})
        hub.publish_event({"type": "stage", "stage": "capturing"})
        hub.publish_event({"type": "stage", "stage": "done"})
        items = [q.get_nowait(), q.get_nowait()]
        assert items[0]["stage"] == "capturing"
        assert items[1]["stage"] == "done"
        hub.unsubscribe_events(q)

    asyncio.run(exercise())


def test_frame_hub_cross_thread_publish_age_and_idle_timeout():
    hub = FrameHub()
    assert hub.last_frame_age() is None

    async def exercise():
        worker = threading.Thread(target=lambda: hub.publish_frame(b"\xff\xd8worker"))
        worker.start()
        worker.join(timeout=2)
        assert hub.last_frame_age() is not None
        assert hub.last_frame_age() < 2.0

        got = []
        async for chunk in hub.iter_mjpeg(max_frames=2, idle_wait=0.02):
            got.append(chunk)
        assert len(got) == 1
        assert b"worker" in got[0]

    asyncio.run(exercise())
