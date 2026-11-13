import asyncio
import unittest
from pybench.request_limiter import RequestLimiter
from pybench.runner import schedule_requests


class RequestLimiterTest(unittest.IsolatedAsyncioTestCase):
    async def test_global_rate_and_completed_limit(self):
        limiter = RequestLimiter(20, 3)
        times = []
        async def send(_seq, _scheduled):
            await limiter.acquire()
            times.append(asyncio.get_running_loop().time())
            await asyncio.sleep(.01)
            limiter.finish()
        await asyncio.wait_for(schedule_requests(20, 'async', 0, 8, send, stop_event=limiter.done), 2)
        self.assertEqual(len(times), 3)
        self.assertGreaterEqual(times[1] - times[0], .045)
        self.assertGreaterEqual(times[2] - times[1], .045)
        self.assertEqual(limiter.completed, 3)
