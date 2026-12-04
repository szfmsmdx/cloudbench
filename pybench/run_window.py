"""The worker closes admission at a model-request boundary, not at a session boundary."""
import asyncio


class RunWindow:
    def __init__(self, started, duration, grace, manual_stop, clock, emit):
        self.loop = asyncio.get_running_loop()
        self.started = started
        self.deadline = started + duration if duration is not None else None
        self.grace = grace
        self.manual_stop = manual_stop
        self.clock = clock
        self.emit = emit
        self.closed = asyncio.Event()
        self.idle = asyncio.Event()
        self.idle.set()
        self.active = 0
        self.abandoned = 0
        self.last_admission = None
        self.cutoff_time = None
        self.cutoff = {}

    def close(self, reason):
        if self.closed.is_set():
            return
        # A finite workload completes naturally only after its responses return.
        # Report its actual last admission, not when the scheduler finished waiting.
        if reason == "workload_exhausted" and self.last_admission is not None:
            self.cutoff_time, stopped_at, inflight = self.last_admission
        else:
            self.cutoff_time, stopped_at, inflight = self.loop.time(), self.clock(), self.active
        self.cutoff = dict(stop_reason=reason, admission_stopped_at=stopped_at,
                           measurement_duration_s=round(self.cutoff_time - self.started, 6),
                           inflight_at_stop=inflight)
        self.closed.set()
        self.emit({"type": "admission_stopped", **self.cutoff})

    def enter(self):
        # Check the deadline here too: a backlog of ready tasks can delay a timer.
        if self.manual_stop is not None and self.manual_stop.is_set():
            self.close("user_stop")
        elif self.deadline is not None and self.loop.time() >= self.deadline:
            self.close("duration_elapsed")
        if self.closed.is_set():
            return False
        self.active += 1
        self.last_admission = self.loop.time(), self.clock(), self.active
        self.idle.clear()
        return True

    def leave(self):
        self.active -= 1
        if not self.active:
            self.idle.set()

    async def wait_manual_stop(self):
        await self.manual_stop.wait()
        self.close("user_stop")

    async def supervise(self, schedule):
        worker = asyncio.create_task(schedule)
        stopped = asyncio.create_task(self.closed.wait())
        manual = asyncio.create_task(self.wait_manual_stop()) if self.manual_stop is not None else None
        timer = (self.loop.call_at(self.deadline, self.close, "duration_elapsed")
                 if self.deadline is not None else None)
        try:
            await asyncio.wait({worker, stopped}, return_when=asyncio.FIRST_COMPLETED)
            if worker.done():
                await worker
            if not self.closed.is_set():
                self.close("workload_exhausted")
            # Only measured requests count as in flight; sleepers, tree joins,
            # and waiters for a QPS/concurrency credit are discarded after drain.
            if self.active:
                try:
                    remaining = max(0, self.cutoff_time + self.grace - self.loop.time())
                    await asyncio.wait_for(self.idle.wait(), remaining)
                except asyncio.TimeoutError:
                    self.abandoned = self.active
            if worker.done():
                await worker
        finally:
            if timer:
                timer.cancel()
            tasks = [worker, stopped] + ([manual] if manual else [])
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)

    def result(self):
        return {**self.cutoff, "drain_duration_s": round(self.loop.time() - self.cutoff_time, 6),
                "drain_timed_out": bool(self.abandoned), "abandoned_requests": self.abandoned}
