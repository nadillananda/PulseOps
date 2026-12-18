"""Metric collectors. Each sampler returns {metric name: value} when asked."""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Dict, Optional, Protocol

from pulseops.store import Store

log = logging.getLogger("pulseops.collectors")


class Sampler(Protocol):
    def sample(self, ts: Optional[float] = None) -> Dict[str, float]: ...


async def collector_loop(store: Store, sampler: Sampler, interval: float) -> None:
    """Sample forever. Sampling runs in a thread so slow I/O never blocks the web server."""
    while True:
        try:
            values = await asyncio.to_thread(sampler.sample)
            if values:
                store.insert_metrics(time.time(), values)
        except Exception:
            log.exception("%s failed", type(sampler).__name__)
        await asyncio.sleep(interval)
