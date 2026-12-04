"""Schedule arrivals and optionally share a global request budget across session branches."""
import asyncio
import math
from typing import Awaitable, Callable


class RequestLimitReached(Exception):
    pass


class RequestLimiter:
    def __init__(self, qps, limit, max_inflight=0):
        self.qps = qps
        self.limit = limit
        self.sent = 0
        self.completed = 0
        self.next_at = None
        self.lock = asyncio.Lock()
        self.done = asyncio.Event()
        self.slots = asyncio.Semaphore(max_inflight) if max_inflight else None

    async def acquire(self):
        if self.slots:
            await self.slots.acquire()
        try:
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
            raise RequestLimitReached
        except BaseException:
            if self.slots:
                self.slots.release()
            raise

    def finish(self):
        self.completed += 1
        if self.slots:
            self.slots.release()
        if self.completed >= self.limit:
            self.done.set()


async def schedule_requests(
    count: int,
    mode: str,
    qps: float | None,
    concurrency: int,
    send: Callable[[int, float | None], Awaitable[None]],
    stop_event: asyncio.Event | None = None,
    admission_closed: asyncio.Event | None = None,
) -> None:
    """QPS controls arrivals; concurrency=0 adds no in-flight limit."""
    if mode not in {"sync", "async"} or count < 1 or concurrency < 0:
        raise ValueError("无效的测试调度参数")
    if mode == "async" and (qps is None or not math.isfinite(qps) or qps < 0):
        raise ValueError("异步 QPS 必须是非负数")

    def stopped():
        return ((stop_event is not None and stop_event.is_set())
                or (admission_closed is not None and admission_closed.is_set()))

    if mode == "sync":
        for seq in range(1, count + 1):
            if stopped():
                break
            await send(seq, None)
        return
    loop = asyncio.get_running_loop()
    start = loop.time()
    pending: set[asyncio.Task[None]] = set()
    stop_task = asyncio.create_task(stop_event.wait()) if stop_event else None
    try:
        for seq in range(1, count + 1):
            if stopped():
                break
            scheduled_ms = (seq - 1) * 1000 / qps if qps else 0.0
            if qps:
                delay = start + scheduled_ms / 1000 - loop.time()
                if delay > 0:
                    if stop_task:
                        # A small request budget can finish before the next tree is due.
                        done, _ = await asyncio.wait({stop_task}, timeout=delay)
                        if done:
                            break
                    else:
                        await asyncio.sleep(delay)
            elif seq % 128 == 0:
                await asyncio.sleep(0)  # keep control/timer callbacks responsive for bursts
            if concurrency and len(pending) >= concurrency:
                done, _ = await asyncio.wait(pending | ({stop_task} if stop_task else set()),
                                             return_when=asyncio.FIRST_COMPLETED)
                if stop_task in done:
                    break
                for task in done:
                    task.result()
                pending -= done
            if stopped():
                break
            pending.add(asyncio.create_task(send(seq, scheduled_ms)))
        if pending and stop_task:
            # The cap event fires after the last admitted request *finishes*.
            while pending and not stop_event.is_set():
                done, _ = await asyncio.wait(pending | {stop_task}, return_when=asyncio.FIRST_COMPLETED)
                for task in done - {stop_task}:
                    task.result()
                pending -= done
        elif pending:
            await asyncio.gather(*pending)
    finally:
        # Cancellation must also stop sleeping/blocked sessions and their branches.
        remaining = pending | ({stop_task} if stop_task else set())
        for task in remaining:
            task.cancel()
        await asyncio.gather(*remaining, return_exceptions=True)
