from __future__ import annotations

import asyncio
import json
import logging
import threading
from collections import defaultdict, deque
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

import redis

from app.core.config import get_settings

logger = logging.getLogger(__name__)


def _channel_name(user_id: str, episode_id: str) -> str:
    return f"episode_events:{user_id}:{episode_id}"


class EpisodeEventBus:
    """Real-time event broadcaster supporting Redis Pub/Sub + local in-process fallback."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        SubscriberEntry = tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]
        self._subscribers: dict[str, list[SubscriberEntry]] = defaultdict(list)
        self._recent: dict[str, deque[dict[str, Any]]] = defaultdict(lambda: deque(maxlen=100))
        self._redis_client: redis.Redis | None = None
        self._redis_checked = False

    def _get_redis(self) -> redis.Redis | None:
        if not self._redis_checked:
            self._redis_checked = True
            try:
                client = redis.Redis.from_url(
                    get_settings().redis_url,
                    socket_connect_timeout=0.3,
                    socket_timeout=0.3,
                    decode_responses=True,
                )
                client.ping()
                self._redis_client = client
            except Exception:
                self._redis_client = None
        return self._redis_client

    def publish(
        self,
        *,
        user_id: str,
        episode_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        channel = _channel_name(user_id, episode_id)
        envelope = {
            "event": event_type,
            "episode_id": episode_id,
            "timestamp": datetime.now(UTC).isoformat(),
            "data": payload,
        }

        with self._lock:
            self._recent[channel].append(envelope)
            subs = list(self._subscribers.get(channel, ()))

        for loop, queue in subs:
            if not loop.is_closed():
                loop.call_soon_threadsafe(queue.put_nowait, envelope)

        client = self._get_redis()
        if client is not None:
            try:
                client.publish(channel, json.dumps(envelope, ensure_ascii=False))
            except Exception:
                logger.debug("Redis publish skipped (Redis unavailable).")

        return envelope

    def get_recent_events(self, *, user_id: str, episode_id: str) -> list[dict[str, Any]]:
        channel = _channel_name(user_id, episode_id)
        with self._lock:
            return list(self._recent.get(channel, ()))

    def clear_recent(self) -> None:
        with self._lock:
            self._recent.clear()

    async def subscribe(
        self,
        *,
        user_id: str,
        episode_id: str,
        include_recent: bool = False,
        heartbeat_sec: float = 15.0,
        max_events: int | None = None,
    ) -> AsyncGenerator[dict[str, Any], None]:
        channel = _channel_name(user_id, episode_id)
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

        with self._lock:
            if include_recent:
                for item in self._recent.get(channel, ()):
                    queue.put_nowait(item)
            self._subscribers[channel].append((loop, queue))

        sent = 0
        try:
            while True:
                if max_events is not None and sent >= max_events:
                    break
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=heartbeat_sec)
                    sent += 1
                    yield event
                except TimeoutError:
                    yield {
                        "event": "heartbeat",
                        "episode_id": episode_id,
                        "timestamp": datetime.now(UTC).isoformat(),
                        "data": {"status": "alive"},
                    }
        finally:
            with self._lock:
                entries = self._subscribers.get(channel)
                if entries:
                    self._subscribers[channel] = [e for e in entries if e[1] is not queue]


EVENT_BUS = EpisodeEventBus()
