"""Global fixed-interval request admission shared by all AgentX branches."""
import asyncio


class RequestLimiter:
    def __init__(self, qps, limit):
        self.qps = qps
        self.limit = limit
        self.sent = 0
        self.completed = 0
        self.next_at = None
        self.lock = asyncio.Lock()
        self.done = asyncio.Event()

    async def acquire(self):
        async with self.lock:
            if self.sent < self.limit:
                loop = asyncio.get_running_loop()
                now = loop.time()
                when = max(now, self.next_at or now)
                if when > now:
                    await asyncio.sleep(when - now)
                self.sent += 1
                self.next_at = loop.time() + (1 / self.qps if self.qps else 0)
                return
        await self.done.wait()
        raise asyncio.CancelledError

    def finish(self):
        self.completed += 1
        if self.completed >= self.limit:
            self.done.set()
