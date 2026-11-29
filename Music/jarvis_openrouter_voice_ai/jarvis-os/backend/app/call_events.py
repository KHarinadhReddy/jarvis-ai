from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

log = logging.getLogger("jarvis.calls.events")


class CallEventBroker:
    """Fan-out for live call events. No persistence; logs live in CallStore."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def subscribe(self) -> asyncio.Queue[dict[str, Any]]:
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[dict[str, Any]]) -> None:
        self._subscribers.discard(queue)

    async def publish(self, event: dict[str, Any]) -> None:
        payload = dict(event)
        payload.setdefault("at", int(time.time()))
        for queue in tuple(self._subscribers):
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                # A stuck control panel must never break a phone call.
                self.unsubscribe(queue)


call_events = CallEventBroker()
