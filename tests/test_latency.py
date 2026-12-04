"""Separate engine timing, client output, and protocol completion."""
import asyncio
import json
import sqlite3
import unittest

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from pybench.engine_latency import engine_tpot, snapshot
from pybench.latency_migration import migrate
from pybench.measurement import measure_request


class LatencyTests(unittest.IsolatedAsyncioTestCase):
    async def test_tail_does_not_count_as_output(self):
        async def stream(request):
            r = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await r.prepare(request)
            for s in ('hello', ' world'):
                await r.write(('data: '+json.dumps({'choices':[{'delta':{'content':s}}]})+'\n\n').encode())
                await asyncio.sleep(.02)
            await asyncio.sleep(.10)
            await r.write(b'data: {"usage":{"completion_tokens":3}}\n\ndata: [DONE]\n\n')
            return r
        app = web.Application()
        app.router.add_post('/v1/chat/completions',stream)
        async with TestServer(app) as srv, aiohttp.ClientSession() as client:
            row = await measure_request(client, {'target':{'model':'m','base_url':str(srv.make_url('/v1'))},
                    'run':{'max_tokens':3}}, {'index':0,'messages':[]}, 1, asyncio.get_running_loop().time(),0)
        self.assertEqual(row['status'], 'ok')
        self.assertGreater(row['stream_tail_ms'], 90)
        self.assertAlmostEqual(row['tpot_ms'] * 2, sum(json.loads(row['itl_gaps_json'])), delta=.02)
        self.assertAlmostEqual(row['ttft_ms'] + row['tpot_ms'] * 2 + row['stream_tail_ms'], row['e2e_ms'], delta=.04)

    def test_migrate_missing_single_and_batched_events(self):
        db = sqlite3.connect(':memory:', isolation_level=None)
        db.execute('create table samples(status,completion_tokens,ttft_ms,e2e_ms,itl_count,itl_gaps_json,tpot_ms)')
        db.executemany('insert into samples values (?,?,?,?,?,?,99)', [
            ('ok',3,100,360,2,'[0,60]'),('ok',3,100,360,2,'[0,0]'),
            ('ok',3,100,360,0,None),('ok',3,100,360,None,None),('error',3,100,360,1,'[5]')])
        migrate(db)
        migrate(db)
        self.assertEqual(db.execute('select tpot_ms,stream_tail_ms from samples').fetchall(),
                         [(30,200),(0,260),(None,260),(None,None),(None,None)])
        db.close()

    def test_engine_mean_requires_matching_population_and_series(self):
        for engine in ['vllm','sglang']:
            def counters(k):
                series={'request_time_per_output_token_seconds_sum':k*.04,
                        'request_time_per_output_token_seconds_count':k*2,
                        'prompt_tokens_total':100*k,'generation_tokens_total':50*k}
                return snapshot('\n'.join(f'{engine}:{s}{{model_name="m"}} {v}' for s,v in series.items()),'m')
            self.assertEqual(engine_tpot(counters(1),counters(2),(2,100,50)),(20,2))
            self.assertIsNone(engine_tpot(counters(1),counters(2),(2,99,50)))
            self.assertIsNone(engine_tpot(counters(1),counters(0),(2,100,50)))
            self.assertIsNone(engine_tpot({},counters(2),(2,100,50)))
