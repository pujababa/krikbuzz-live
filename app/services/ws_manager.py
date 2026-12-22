import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
import json
import logging
import uuid
from fastapi import WebSocket

from app.config import get_settings

try:
    import redis.asyncio as aioredis
except ImportError:  # pragma: no cover
    aioredis = None

logger = logging.getLogger(__name__)
CHANNEL_PREFIX = "krikbuzz:match:"


@dataclass
class _ClientState:
    last_seq: int = 0
    replaying: bool = False
    pending: list[dict] = field(default_factory=list)


class ConnectionManager:
    def __init__(self, redis_url: str | None = None, instance_id: str | None = None) -> None:
        self._connections: dict[str, dict[WebSocket, _ClientState]] = defaultdict(dict)
        self._lock = asyncio.Lock()
        self.instance_id = instance_id or str(uuid.uuid4())
        self._explicit_redis_url = redis_url
        self._redis_client = None
        self._pubsub = None
        self._subscriber_task: asyncio.Task | None = None
        self._redis_connected: bool = False
        self._redis_reconnect_attempts: int = 0
        self._redis_last_error: str | None = None
        self._running: bool = False
        self._total_broadcasts: int = 0
        self._dropped_events: int = 0
        self._latency_samples_ms: list[float] = []
        self._recent_errors: list[str] = []

    def record_error(self, message: str) -> None:
        self._recent_errors.append(message)
        if len(self._recent_errors) > 25:
            self._recent_errors.pop(0)

    def get_recent_errors(self) -> list[str]:
        return list(self._recent_errors)

    def _get_redis_url(self) -> str:
        if self._explicit_redis_url is not None:
            return self._explicit_redis_url.strip()
        return get_settings().redis_url.strip()

    @property
    def redis_enabled(self) -> bool:
        return bool(self._get_redis_url()) and aioredis is not None

    @property
    def redis_connected(self) -> bool:
        return self._redis_connected

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        if not self.redis_enabled:
            return
        await self._connect_redis()
        if self._subscriber_task is None or self._subscriber_task.done():
            self._subscriber_task = asyncio.create_task(self._subscriber_loop())

    async def stop(self) -> None:
        self._running = False
        if self._subscriber_task and not self._subscriber_task.done():
            self._subscriber_task.cancel()
            try:
                await self._subscriber_task
            except asyncio.CancelledError:
                pass
        self._subscriber_task = None
        await self._close_redis()

    async def _connect_redis(self) -> bool:
        url = self._get_redis_url()
        if not url or aioredis is None:
            self._redis_connected = False
            return False
        try:
            client = aioredis.from_url(url, decode_responses=True)
            await client.ping()
            pubsub = client.pubsub()
            await pubsub.psubscribe(f"{CHANNEL_PREFIX}*")
            self._redis_client = client
            self._pubsub = pubsub
            self._redis_connected = True
            self._redis_last_error = None
            logger.info("Connected to Redis Pub/Sub for WebSocket fan-out.")
            return True
        except Exception as exc:
            self._redis_reconnect_attempts += 1
            self._redis_last_error = str(exc)
            self.record_error(f"Redis connect error: {exc}")
            logger.warning("Redis unavailable (%s); falling back to local in-memory WebSocket broadcast.", exc)
            await self._close_redis()
            return False

    async def _close_redis(self) -> None:
        self._redis_connected = False
        if self._pubsub is not None:
            try:
                await self._pubsub.aclose()
            except Exception:
                pass
            self._pubsub = None
        if self._redis_client is not None:
            try:
                await self._redis_client.aclose()
            except Exception:
                pass
            self._redis_client = None

    async def _subscriber_loop(self) -> None:
        while self._running:
            if not self._redis_connected or self._pubsub is None:
                connected = await self._connect_redis()
                if not connected:
                    await asyncio.sleep(5.0)
                    continue
            try:
                message = await self._pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
                if message is None:
                    await asyncio.sleep(0.05)
                    continue
                if message.get("type") not in ("pmessage", "message"):
                    continue
                channel = str(message.get("channel", ""))
                if not channel.startswith(CHANNEL_PREFIX):
                    continue
                match_id = channel[len(CHANNEL_PREFIX):]
                raw_data = message.get("data")
                envelope = json.loads(raw_data) if isinstance(raw_data, str) else raw_data
                if not isinstance(envelope, dict):
                    continue
                if envelope.get("origin_instance_id") == self.instance_id:
                    continue
                payload = envelope.get("payload")
                if isinstance(payload, dict):
                    await self._local_broadcast(match_id, payload)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Redis Pub/Sub listener error (%s); switching to fallback.", exc)
                await self._close_redis()
                await asyncio.sleep(2.0)

    async def register(self, match_id: str, websocket: WebSocket, last_seq: int, replaying: bool = False) -> None:
        async with self._lock:
            self._connections[match_id][websocket] = _ClientState(last_seq=last_seq, replaying=replaying)

    async def finish_replay(self, match_id: str, websocket: WebSocket, last_sent_seq: int) -> None:
        while True:
            async with self._lock:
                state = self._connections.get(match_id, {}).get(websocket)
                if state is None:
                    return
                state.last_seq = max(state.last_seq, last_sent_seq)
                queued = list(state.pending)
                state.pending.clear()
                if not queued:
                    state.replaying = False
                    return

            for payload in queued:
                event_type = payload.get("type")
                event_seq = payload.get("seq")
                if event_type == "ball" and isinstance(event_seq, int):
                    if event_seq <= last_sent_seq:
                        continue
                    last_sent_seq = event_seq
                await asyncio.wait_for(websocket.send_json(payload), timeout=2.0)

    async def unregister(self, match_id: str, websocket: WebSocket) -> None:
        async with self._lock:
            if match_id in self._connections:
                self._connections[match_id].pop(websocket, None)
                if not self._connections[match_id]:
                    del self._connections[match_id]

    def total_connections(self) -> int:
        return sum(len(sockets) for sockets in self._connections.values())

    def performance_metrics(self) -> dict:
        avg_ms = (
            round(sum(self._latency_samples_ms) / len(self._latency_samples_ms), 2)
            if self._latency_samples_ms
            else 0.0
        )
        return {
            "active_connections": self.total_connections(),
            "total_broadcasts": self._total_broadcasts,
            "dropped_events": self._dropped_events,
            "avg_broadcast_ms": avg_ms,
            "redis_reconnect_attempts": self._redis_reconnect_attempts,
            "redis_last_error": self._redis_last_error,
        }

    async def _local_broadcast(self, match_id: str, payload: dict) -> None:
        targets: list[tuple[WebSocket, int]] = []
        async with self._lock:
            conn_map = self._connections.get(match_id, {})
            for ws, state in conn_map.items():
                if state.replaying:
                    state.pending.append(payload)
                else:
                    targets.append((ws, state.last_seq))

        if not targets:
            return

        event_type = payload.get("type")
        event_seq = payload.get("seq")
        stale: list[WebSocket] = []

        async def _send_one(ws: WebSocket, last_seq: int) -> None:
            if event_type == "ball" and isinstance(event_seq, int) and event_seq <= last_seq:
                return
            try:
                await asyncio.wait_for(ws.send_json(payload), timeout=2.0)
                if event_type == "ball" and isinstance(event_seq, int):
                    async with self._lock:
                        state = self._connections.get(match_id, {}).get(ws)
                        if state is not None:
                            state.last_seq = max(state.last_seq, event_seq)
            except Exception:
                self._dropped_events += 1
                stale.append(ws)

        import time as _time
        t0 = _time.perf_counter()
        await asyncio.gather(*(_send_one(ws, last_seq) for ws, last_seq in targets))
        elapsed_ms = (_time.perf_counter() - t0) * 1000.0
        self._total_broadcasts += 1
        self._latency_samples_ms.append(elapsed_ms)
        if len(self._latency_samples_ms) > 100:
            self._latency_samples_ms.pop(0)

        for ws in stale:
            await self.unregister(match_id, ws)

    async def broadcast(self, match_id: str, payload: dict) -> None:
        # Always deliver to local sockets immediately
        await self._local_broadcast(match_id, payload)

        # Publish to Redis for other instances if connected
        if self._redis_connected and self._redis_client is not None:
            envelope = json.dumps(
                {
                    "origin_instance_id": self.instance_id,
                    "payload": payload,
                }
            )
            try:
                await self._redis_client.publish(f"{CHANNEL_PREFIX}{match_id}", envelope)
            except Exception as exc:
                logger.warning("Redis publish failed (%s); continuing in local fallback mode.", exc)
                await self._close_redis()


ws_manager = ConnectionManager()
