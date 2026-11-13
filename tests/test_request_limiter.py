import asyncio
import unittest
from unittest.mock import patch
from pybench.request_limiter import RequestLimiter, RequestLimitReached
from pybench.runner import schedule_requests, run


class RequestLimiterTest(unittest.IsolatedAsyncioTestCase):
    async def test_global_rate_and_completed_limit(self):
        limiter = RequestLimiter(20, 3)
        times = []
        async def send(_seq, _scheduled):
            try:
                await limiter.acquire()
            except RequestLimitReached:
                return
            times.append(asyncio.get_running_loop().time())
            await asyncio.sleep(.01)
            limiter.finish()
        await asyncio.wait_for(schedule_requests(20, 'async', 0, 8, send, stop_event=limiter.done), 2)
        self.assertEqual(len(times), 3)
        self.assertGreaterEqual(times[1] - times[0], .045)
        self.assertGreaterEqual(times[2] - times[1], .045)
        self.assertEqual(limiter.completed, 3)

    async def test_agentx_runner_caps_requests_across_trees(self):
        times, events = [], []
        async def measure(_session, _config, _item, seq, _start, _scheduled, _progress):
            times.append(asyncio.get_running_loop().time())
            return {'seq': seq, 'status': 'ok', 'completion_tokens': 1, 'ttft_ms': 1, 'e2e_ms': 2}
        units = [{'id': str(i), 'index': i, 'events': [
            {'type': 'request', 'messages': [{'role': 'user', 'content': 'x'}]},
            {'type': 'request', 'messages': [{'role': 'user', 'content': 'y'}]},
        ]} for i in range(4)]
        config = {'target': {'base_url':'http://localhost','model':'m'},
                  'run': {'mode':'async','request_rate':20,'concurrency':4,'request_count':5},
                  'dataset': {'kind':'public:agentx','selected':units}}
        with patch('pybench.runner.measure_request', measure), patch('pybench.runner.emit', events.append):
            await asyncio.wait_for(run(config), 3)
        self.assertEqual(len(times), 5)
        self.assertTrue(all(b-a >= .045 for a,b in zip(times,times[1:])))
        self.assertEqual(len([event for event in events if event['type']=='sample']), 5)
        self.assertEqual(events[-1]['type'], 'done')

    async def test_inflight_requests_respect_cap(self):
        limiter = RequestLimiter(0, 8, max_inflight=2)
        active = 0
        peak = 0
        async def send(_seq, _scheduled):
            nonlocal active, peak
            try:
                await limiter.acquire()
            except RequestLimitReached:
                return
            active += 1
            peak = max(peak, active)
            await asyncio.sleep(.02)
            active -= 1
            limiter.finish()
        await asyncio.wait_for(schedule_requests(20, 'async', 0, 8, send, stop_event=limiter.done), 3)
        self.assertEqual(limiter.completed, 8)
        self.assertEqual(peak, 2)

    async def test_session_qps_paces_trees_not_each_request(self):
        calls = []
        async def measure(_session, _config, item, seq, _start, _scheduled, _progress):
            calls.append((item['source_item_id'], asyncio.get_running_loop().time()))
            return {'seq':seq,'status':'ok','completion_tokens':1,'ttft_ms':1,'e2e_ms':2}
        units = [{'id':str(i),'index':i,'events':[
            {'type':'request','messages':[{'role':'user','content':'a'}]},
            {'type':'request','messages':[{'role':'user','content':'b'}]},
        ]} for i in range(2)]
        config={'target':{'base_url':'http://localhost','model':'m'},
                'run':{'mode':'async','qps_scope':'session','request_rate':20,'concurrency':2,'request_count':4},
                'dataset':{'kind':'public:agentx','selected':units}}
        with patch('pybench.runner.measure_request', measure), patch('pybench.runner.emit'):
            await asyncio.wait_for(run(config), 3)
        self.assertEqual([x[0] for x in calls], ['0','0','1','1'])
        self.assertGreaterEqual(calls[2][1]-calls[0][1], .045)
        self.assertLess(calls[1][1]-calls[0][1], .04)
