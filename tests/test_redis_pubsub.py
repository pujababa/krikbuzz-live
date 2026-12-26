import asyncio
import json
import pytest

import app.services.ws_manager as ws_mod
from app.services.ws_manager import CHANNEL_PREFIX, ConnectionManager


class FakeSocket:
    def __init__(self, fail: bool = False, slow: bool = False) -> None:
        self.fail = fail
        self.slow = slow
        self.sent: list[dict] = []

    async def send_json(self, payload: dict) -> None:
        if self.slow:
            await asyncio.sleep(3.0)
        if self.fail:
            raise RuntimeError("socket closed")
        self.sent.append(payload)


class FakePubSubBus:
    def __init__(self) -> None:
        self.queues: list[asyncio.Queue] = []

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue()
        self.queues.append(q)
        return q

    async def publish(self, channel: str, data: str) -> None:
        for q in self.queues:
            await q.put({"type": "pmessage", "channel": channel, "data": data})


class FakeRedisClient:
    def __init__(self, bus: FakePubSubBus, fail_publish: bool = False) -> None:
        self.bus = bus
        self.fail_publish = fail_publish

    async def ping(self) -> bool:
        return True

    def pubsub(self):
        return FakePubSub(self.bus)

    async def publish(self, channel: str, data: str) -> None:
        if self.fail_publish:
            raise ConnectionError("Redis connection lost")
        await self.bus.publish(channel, data)

    async def aclose(self) -> None:
        return None


class FakePubSub:
    def __init__(self, bus: FakePubSubBus) -> None:
        self.bus = bus
        self.q: asyncio.Queue | None = None

    async def psubscribe(self, _pattern: str) -> None:
        self.q = self.bus.subscribe()

    async def get_message(self, ignore_subscribe_messages: bool = True, timeout: float = 1.0):
        if self.q is None:
            return None
        try:
            return await asyncio.wait_for(self.q.get(), timeout=0.05)
        except asyncio.TimeoutError:
            return None

    async def aclose(self) -> None:
        return None


@pytest.mark.asyncio
async def test_redis_unavailable_fallback_never_crashes():
    # Unreachable Redis port -> should fall back gracefully to local in-memory broadcast
    mgr = ConnectionManager(redis_url="redis://127.0.0.1:6399/0", instance_id="inst-a")
    await mgr.start()
    try:
        assert mgr.redis_connected is False
        ws = FakeSocket()
        await mgr.register("demo", ws, last_seq=0)
        await mgr.broadcast("demo", {"type": "ball", "seq": 1, "runs_off_bat": 4})
        assert len(ws.sent) == 1
        assert ws.sent[0]["seq"] == 1
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_redis_multi_instance_broadcast_and_dedup(monkeypatch):
    bus = FakePubSubBus()

    class FakeAioRedis:
        @staticmethod
        def from_url(_url: str, decode_responses: bool = True):
            return FakeRedisClient(bus)

    monkeypatch.setattr(ws_mod, "aioredis", FakeAioRedis)

    mgr_a = ConnectionManager(redis_url="redis://fake:6379/0", instance_id="inst-a")
    mgr_b = ConnectionManager(redis_url="redis://fake:6379/0", instance_id="inst-b")
    await mgr_a.start()
    await mgr_b.start()

    try:
        assert mgr_a.redis_connected is True
        assert mgr_b.redis_connected is True

        ws_a = FakeSocket()
        ws_b = FakeSocket()
        ws_other = FakeSocket()

        await mgr_a.register("demo", ws_a, last_seq=0)
        await mgr_b.register("demo", ws_b, last_seq=1)  # already has seq 1
        await mgr_b.register("other-match", ws_other, last_seq=0)

        # Broadcast seq 1 -> ws_a receives it, ws_b skips it (dedup), ws_other isolated
        await mgr_a.broadcast("demo", {"type": "ball", "seq": 1, "runs_off_bat": 1})
        await asyncio.sleep(0.15)
        assert [e["seq"] for e in ws_a.sent] == [1]
        assert ws_b.sent == []
        assert ws_other.sent == []

        # Broadcast seq 2 -> both ws_a and ws_b receive it exactly once
        await mgr_a.broadcast("demo", {"type": "ball", "seq": 2, "runs_off_bat": 6})
        await asyncio.sleep(0.15)
        assert [e["seq"] for e in ws_a.sent] == [1, 2]
        assert [e["seq"] for e in ws_b.sent] == [2]
    finally:
        await mgr_a.stop()
        await mgr_b.stop()


@pytest.mark.asyncio
async def test_redis_publish_failure_falls_back_cleanly(monkeypatch):
    bus = FakePubSubBus()

    class FailingPublishAioRedis:
        @staticmethod
        def from_url(_url: str, decode_responses: bool = True):
            return FakeRedisClient(bus, fail_publish=True)

    monkeypatch.setattr(ws_mod, "aioredis", FailingPublishAioRedis)
    mgr = ConnectionManager(redis_url="redis://fake:6379/0", instance_id="inst-fail")
    await mgr.start()
    try:
        ws_ok = FakeSocket()
        ws_dead = FakeSocket(fail=True)
        await mgr.register("demo", ws_ok, last_seq=0)
        await mgr.register("demo", ws_dead, last_seq=0)

        await mgr.broadcast("demo", {"type": "ball", "seq": 1, "runs_off_bat": 4})
        assert len(ws_ok.sent) == 1
        assert mgr.redis_connected is False
        # Dead socket was cleaned up
        assert mgr.total_connections() == 1
    finally:
        await mgr.stop()


@pytest.mark.asyncio
async def test_redis_multi_instance_ordered_replay_and_disconnect_safety(monkeypatch):
    """Verify mocked two-instance Pub/Sub preserves strict seq order & reconnect dedup."""
    bus = FakePubSubBus()

    class FakeAioRedis:
        @staticmethod
        def from_url(_url: str, decode_responses: bool = True):
            return FakeRedisClient(bus)

    monkeypatch.setattr(ws_mod, "aioredis", FakeAioRedis)

    mgr_a = ConnectionManager(redis_url="redis://fake:6379/0", instance_id="inst-1")
    mgr_b = ConnectionManager(redis_url="redis://fake:6379/0", instance_id="inst-2")
    await mgr_a.start()
    await mgr_b.start()
    try:
        ws_reconn = FakeSocket()
        # Simulate client that already replayed seq 1..2 from DB
        await mgr_b.register("demo", ws_reconn, last_seq=2, replaying=True)
        await mgr_a.broadcast("demo", {"type": "ball", "seq": 2, "runs_off_bat": 0})
        await mgr_a.broadcast("demo", {"type": "ball", "seq": 3, "runs_off_bat": 4})
        await mgr_a.broadcast("demo", {"type": "ball", "seq": 4, "runs_off_bat": 6})
        await asyncio.sleep(0.15)

        await mgr_b.finish_replay("demo", ws_reconn, last_sent_seq=2)
        assert [e["seq"] for e in ws_reconn.sent] == [3, 4]
    finally:
        await mgr_a.stop()
        await mgr_b.stop()


@pytest.mark.asyncio
async def test_real_redis_multi_instance_integration():
    """Opt-in integration test against a real Redis server via TEST_REDIS_URL."""
    import os
    import uuid

    redis_url = os.environ.get("TEST_REDIS_URL", "").strip()
    if not redis_url:
        pytest.skip("TEST_REDIS_URL not configured; mocked tests do not prove real Redis Pub/Sub.")

    match_id = f"redis-it-{uuid.uuid4().hex[:8]}"
    mgr_a = ConnectionManager(redis_url=redis_url, instance_id=f"it-a-{uuid.uuid4().hex[:6]}")
    mgr_b = ConnectionManager(redis_url=redis_url, instance_id=f"it-b-{uuid.uuid4().hex[:6]}")
    await mgr_a.start()
    await mgr_b.start()
    try:
        assert mgr_a.redis_connected is True
        assert mgr_b.redis_connected is True

        ws_a = FakeSocket()
        ws_b = FakeSocket()
        await mgr_a.register(match_id, ws_a, last_seq=0)
        await mgr_b.register(match_id, ws_b, last_seq=0)
        await asyncio.sleep(0.1)

        for seq in (1, 2, 3):
            await mgr_a.broadcast(match_id, {"type": "ball", "seq": seq, "runs_off_bat": seq})
        await asyncio.sleep(0.3)

        assert [e["seq"] for e in ws_a.sent] == [1, 2, 3]
        assert [e["seq"] for e in ws_b.sent] == [1, 2, 3]
    finally:
        await mgr_a.stop()
        await mgr_b.stop()
