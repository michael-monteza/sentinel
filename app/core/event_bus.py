"""In-process pub/sub fanning step events out to WebSocket subscribers of one run."""
from __future__ import annotations

import asyncio
import logging
from collections import defaultdict

log = logging.getLogger(__name__)


class EventBus:
    def __init__(self, max_queue: int = 2000):
        self.max_queue = max_queue
        self._subs: dict[str, set[asyncio.Queue]] = defaultdict(set)

    def subscribe(self, run_id: str) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=self.max_queue)
        self._subs[run_id].add(q)
        return q

    def unsubscribe(self, run_id: str, q: asyncio.Queue) -> None:
        subs = self._subs.get(run_id)
        if subs is not None:
            subs.discard(q)
            if not subs:
                self._subs.pop(run_id, None)

    def subscriber_count(self, run_id: str) -> int:
        return len(self._subs.get(run_id, ()))

    def publish(self, run_id: str, event: dict) -> None:
        for q in list(self._subs.get(run_id, ())):
            if q.full():  # slow consumer: drop its oldest event rather than block the run
                try:
                    q.get_nowait()
                except asyncio.QueueEmpty:
                    pass
                log.warning("WebSocket subscriber for %s is lagging; dropped an event", run_id)
            q.put_nowait(event)
