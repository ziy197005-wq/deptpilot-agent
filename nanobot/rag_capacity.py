"""Single-event-loop admission control. Keep model/MCP access serial and writes exclusive."""
import asyncio
from contextlib import asynccontextmanager
from time import perf_counter

from fastapi import HTTPException


class Capacity:
    def __init__(self, max_waiting=4, wait_seconds=15):
        self.model = asyncio.Semaphore(1)
        self.readers = asyncio.Semaphore(2)
        self.max_waiting = max_waiting
        self.wait_seconds = wait_seconds
        self.active = self.waiting = self.rejected = 0
        self.model_waiting = 0
        self.writing = False

    def reject(self):
        self.rejected += 1
        raise HTTPException(429, "服务繁忙，请稍后重试", headers={"Retry-After":"2"})

    @asynccontextmanager
    async def enter(self, request):
        # Match the routed endpoint, not an untrusted user-supplied path.
        endpoint = request.scope["endpoint"].__name__
        lane = None
        if endpoint in {"chat", "search", "directory", "recall"}:
            lane = self.model
        elif endpoint in {"keywords", "inbox"}:
            lane = self.readers
        if self.writing or (lane is None and (self.active or self.waiting)):
            self.reject()
        if lane is None:
            self.writing = True
        else:
            if lane.locked() and self.waiting >= self.max_waiting:
                self.reject()
            started = perf_counter()
            request.state.queued = lane.locked()
            self.waiting += 1
            if lane is self.model:
                self.model_waiting += 1
            try:
                async with asyncio.timeout(self.wait_seconds):
                    await lane.acquire()
            except TimeoutError:
                self.reject()
            finally:
                request.state.queue_ms = round((perf_counter()-started)*1000)
                self.waiting -= 1
                if lane is self.model:
                    self.model_waiting -= 1
        self.active += 1
        try:
            yield
        finally:
            self.active -= 1
            if lane is None:
                self.writing = False
            else:
                lane.release()
