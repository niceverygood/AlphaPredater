"""
Redis Pub/Sub 이벤트 버스.
컴포넌트 간 비동기 이벤트 통신을 담당합니다.

Events:
- sentinel:signal      → 새 시그널 발생
- brain:analysis       → Brain 분석 완료
- brain:recommendation → 트레이드 추천 발생
- executor:order       → 주문 실행 결과
- executor:position    → 포지션 상태 변경
- risk:alert          → 리스크 알림
- risk:circuit_break  → 서킷 브레이커 발동
- system:status       → 시스템 상태 변경
"""

from __future__ import annotations

import asyncio
from collections import defaultdict
from datetime import datetime, timezone
from typing import Any, Callable, Coroutine

import orjson
import redis.asyncio as aioredis

from core.logger import get_logger

logger = get_logger("core.event_bus")

# Type alias for event handlers
EventHandler = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


class Event:
    """Structured event with metadata."""

    def __init__(
        self,
        channel: str,
        data: dict[str, Any],
        source: str = "",
        event_id: str = "",
    ):
        self.channel = channel
        self.data = data
        self.source = source
        self.event_id = event_id or f"{channel}:{datetime.now(timezone.utc).timestamp()}"
        self.timestamp = datetime.now(timezone.utc)

    def serialize(self) -> bytes:
        """Serialize event to JSON bytes."""
        payload = {
            "event_id": self.event_id,
            "channel": self.channel,
            "source": self.source,
            "timestamp": self.timestamp.isoformat(),
            "data": self.data,
        }
        return orjson.dumps(payload)

    @classmethod
    def deserialize(cls, raw: bytes) -> Event:
        """Deserialize event from JSON bytes."""
        payload = orjson.loads(raw)
        event = cls(
            channel=payload["channel"],
            data=payload["data"],
            source=payload.get("source", ""),
            event_id=payload.get("event_id", ""),
        )
        event.timestamp = datetime.fromisoformat(payload["timestamp"])
        return event


class EventBus:
    """
    Redis Pub/Sub event bus for inter-component communication.

    Usage:
        bus = EventBus(redis_url="redis://localhost:6379/0")
        await bus.connect()

        # Subscribe to events
        async def on_signal(data):
            print(f"New signal: {data}")

        bus.subscribe("sentinel:signal", on_signal)

        # Start listening (run in background)
        asyncio.create_task(bus.listen())

        # Publish events
        await bus.publish("sentinel:signal", {"symbol": "BTC/USDT", "score": 85})

        # Cleanup
        await bus.disconnect()
    """

    def __init__(self, redis_url: str):
        self._redis_url = redis_url
        self._redis: aioredis.Redis | None = None
        self._pubsub: aioredis.client.PubSub | None = None
        self._handlers: dict[str, list[EventHandler]] = defaultdict(list)
        self._running = False
        self._listen_task: asyncio.Task | None = None

    async def connect(self) -> None:
        """Connect to Redis and set up Pub/Sub."""
        self._redis = aioredis.from_url(
            self._redis_url,
            decode_responses=False,
            max_connections=20,
        )
        self._pubsub = self._redis.pubsub()
        logger.info("EventBus connected to Redis")

    async def disconnect(self) -> None:
        """Clean up connections."""
        self._running = False
        if self._listen_task and not self._listen_task.done():
            self._listen_task.cancel()
            try:
                await self._listen_task
            except asyncio.CancelledError:
                pass
        if self._pubsub:
            await self._pubsub.unsubscribe()
            await self._pubsub.close()
        if self._redis:
            await self._redis.close()
        logger.info("EventBus disconnected")

    def subscribe(self, channel: str, handler: EventHandler) -> None:
        """Register an event handler for a channel."""
        self._handlers[channel].append(handler)
        logger.info(f"Subscribed to channel: {channel}")

    def unsubscribe(self, channel: str, handler: EventHandler) -> None:
        """Remove an event handler from a channel."""
        if channel in self._handlers:
            self._handlers[channel] = [
                h for h in self._handlers[channel] if h != handler
            ]

    async def publish(self, channel: str, data: dict[str, Any], source: str = "") -> None:
        """Publish an event to a channel."""
        if not self._redis:
            logger.error("EventBus not connected, cannot publish")
            return

        event = Event(channel=channel, data=data, source=source)
        await self._redis.publish(channel, event.serialize())

        logger.event(
            "event_published",
            {"channel": channel, "event_id": event.event_id, "source": source},
        )

    async def listen(self) -> None:
        """Start listening for events. Run this as a background task."""
        if not self._pubsub:
            logger.error("EventBus not connected, cannot listen")
            return

        # Subscribe to all registered channels
        channels = list(self._handlers.keys())
        if channels:
            await self._pubsub.subscribe(*channels)

        self._running = True
        logger.info(f"EventBus listening on channels: {channels}")

        while self._running:
            try:
                message = await self._pubsub.get_message(
                    ignore_subscribe_messages=True,
                    timeout=1.0,
                )
                if message and message["type"] == "message":
                    channel = message["channel"]
                    if isinstance(channel, bytes):
                        channel = channel.decode("utf-8")

                    event = Event.deserialize(message["data"])
                    await self._dispatch(channel, event.data)

            except asyncio.CancelledError:
                break
            except Exception as e:
                logger.error(f"EventBus listen error: {e}", exc_info=True)
                await asyncio.sleep(1)

    async def _dispatch(self, channel: str, data: dict[str, Any]) -> None:
        """Dispatch event to all registered handlers."""
        handlers = self._handlers.get(channel, [])
        for handler in handlers:
            try:
                await handler(data)
            except Exception as e:
                logger.error(
                    f"Handler error on channel {channel}: {e}",
                    exc_info=True,
                )

    async def start_listening(self) -> None:
        """Start the listener as a background task."""
        self._listen_task = asyncio.create_task(self.listen())

    @property
    def is_connected(self) -> bool:
        return self._redis is not None and self._running
