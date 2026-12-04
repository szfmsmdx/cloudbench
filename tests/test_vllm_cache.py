"""Exercise the vLLM counter path without a real model or GPU."""
import asyncio
import csv
import io
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from pybench.vllm_cache import CacheMeter, decode
from server import CloudBench

MODEL = 'mock-vllm'


def snapshot(ranks, *, missing_host=None):
    out = []
    for engine, (gpu, queries, host, ext) in enumerate(ranks):
        labels = f'model_name="{MODEL}",engine="{engine}"'
        out += [f'vllm:prefix_cache_hits_total{{{labels}}} {gpu}',
                f'vllm:prefix_cache_queries_total{{{labels}}} {queries}',
                f'vllm:external_prefix_cache_queries_total{{{labels}}} {ext}',
                f'vllm:external_prefix_cache_hits_total{{{labels}}} {host + 9}',
                f'vllm:prompt_tokens_cached_by_source_total{{{labels},source="device"}} {gpu}',
                f'vllm:prompt_tokens_cached_by_source_total{{{labels},source="p2p"}} 9']
        if engine != missing_host:
            out.append(f'vllm:prompt_tokens_cached_by_source_total{{{labels},source="host"}} {host}')
    return '\n'.join(out)


class CacheMeterTests(unittest.IsolatedAsyncioTestCase):
    async def run_meter(self, texts, *, final=False):
        d = sqlite3.connect(':memory:')
        self.addCleanup(d.close)
        d.execute('CREATE TABLE runs (id TEXT,engine_cache_hits INT,engine_cache_queries INT,'
                  'engine_cache_host_hits INT,engine_cache_external_queries INT)')
        d.execute('INSERT INTO runs(id) VALUES (?)', ('run',))
        meter = CacheMeter(d, {'id':'run'}, {})
        meter.read = AsyncMock(side_effect=[decode(x, MODEL, 2) if x else None for x in texts])
        await meter.start()
        seen = []
        for i in range(1, len(texts)):
            await meter.sample(final=final and i == len(texts)-1)
            seen.append(d.execute('SELECT engine_cache_hits,engine_cache_queries,engine_cache_host_hits,'
                                  'engine_cache_external_queries FROM runs').fetchone())
        return seen

    async def test_true_zero_and_incomplete_layer_are_different(self):
        a = [(40,100,12,50),(65,150,19,80)]
        b = [(70,200,12,120),(75,200,19,120)]
        self.assertEqual(await self.run_meter([snapshot(a),snapshot(b)]), [(40,150,0,110)])
        self.assertEqual(await self.run_meter([snapshot(a),snapshot(b,missing_host=1)]), [(40,150,None,110)])
        self.assertEqual(await self.run_meter([snapshot(a,missing_host=1),snapshot(b)]), [(40,150,None,110)])

    async def test_gpu_reset_invalidates_run_and_final_failure_is_not_full_window(self):
        a = [(40,100,12,50),(65,150,19,80)]
        b = [(70,200,17,120),(75,200,31,120)]
        reset = [(0,0,0,0),(75,200,31,120)]
        self.assertEqual(await self.run_meter([snapshot(a),snapshot(b),snapshot(reset),snapshot(b)]),
                         [(40,150,17,110),(None,None,None,None),(None,None,None,None)])
        self.assertEqual(await self.run_meter([snapshot(a),snapshot(b),None],final=True),
                         [(40,150,17,110),(None,None,None,None)])

    async def test_host_reset_does_not_discard_gpu(self):
        a = [(40,100,12,50),(65,150,19,80)]
        b = [(70,200,0,120),(75,200,31,120)]
        self.assertEqual(await self.run_meter([snapshot(a),snapshot(b)]), [(40,150,None,110)])


class CacheIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_mock_http_to_sqlite_api_and_csv(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        public = root / 'public'
        public.mkdir()
        data = root / 'data'
        data.mkdir()
        host_delta = 15
        with_host = True
        expose_metrics = True
        requests = 0

        async def metrics(request):
            if not expose_metrics:
                return web.Response(text='')
            latency = {'request_time_per_output_token_seconds_sum': .025 * requests,
                       'request_time_per_output_token_seconds_count': requests,
                       'prompt_tokens_total': 100 * requests, 'generation_tokens_total': 2 * requests}
            return web.Response(text=snapshot(
                [(40+25*requests,100+100*requests,12+host_delta*requests,50+75*requests),(65,150,19,80)],
                missing_host=None if with_host else 1) + '\n' + '\n'.join(
                f'vllm:{k}{{model_name="{MODEL}"}} {v}' for k,v in latency.items()))

        async def response(request):
            nonlocal requests
            requests += 1
            response = web.StreamResponse(headers={'Content-Type':'text/event-stream'})
            await response.prepare(request)
            for event in ({'choices':[{'delta':{'content':'a'}}]}, {'choices':[{'delta':{'content':'b'}}]},
                          {'usage':{'prompt_tokens':100,'completion_tokens':2,'prompt_cache_hit_tokens':25}}):
                await response.write(f'data: {json.dumps(event)}\n\n'.encode())
            await response.write(b'data: [DONE]\n\n')
            return response

        mock = web.Application()
        mock.router.add_get('/metrics', metrics)
        mock.router.add_post('/v1/chat/completions', response)
        upstream = TestServer(mock)
        await upstream.start_server()
        self.addAsyncCleanup(upstream.close)
        cb = CloudBench(data, root)
        server = TestClient(TestServer(cb.app))
        await server.start_server()
        self.addAsyncCleanup(server.close)
        resp = await server.post('/api/targets',json={'name':'Mock','model':MODEL,'base_url':str(upstream.make_url('/v1'))})
        target = await resp.json()
        self.assertEqual(resp.status,201,target)
        config = data / 'dedicated-vllm-metrics.json'
        metrics_url = str(upstream.make_url('/metrics'))
        config.write_text(json.dumps({target['id']:{'url':metrics_url,'ranks':2}}))
        dataset = {'id':'public:mock','kind':'public:mock','name':'Mock data'}
        item = {'id':'fixture','index':0,'events':[{'type':'request','messages':[{'role':'user','content':'test'}]}]}

        async def run_once(**extra):
            with patch('pybench.web.app.dataset_entry',return_value=dataset), patch('pybench.web.admission.select_for_run',return_value=[item]):
                resp = await server.post('/api/runs',json={'target_id':target['id'],'dataset_id':dataset['id'],
                                          'mode':'sync','max_tokens':2,'request_count':1,**extra})
            run = await resp.json()
            self.assertEqual(resp.status,202,run)
            if active := cb.active.get(run['id']):
                await asyncio.wait_for(active.task, 10)
            path = '/api/runs/' + run['id']
            return path, await (await server.get(path)).json()

        for host_delta, with_host, cpu, source, rate in [(15,True,15,'engine_gpu_cpu',40),
                                                       (0,True,0,'engine_gpu_cpu',25),
                                                       (0,False,None,'usage',25)]:
            with self.subTest(cpu=cpu):
                path, details = await run_once()
                self.assertEqual(details['run']['status'],'completed',details)
                receipt = details['run']['cache_baseline']
                self.assertEqual(receipt['status'], 'ready' if with_host else 'partial')
                self.assertEqual((receipt['observed_ranks'], receipt['complete_ranks']), (2, 2 if with_host else 1))
                s = details['summary']
                self.assertEqual(s['cache_hit_rate'],rate)
                self.assertEqual(s['cache_source'],source)
                self.assertEqual(s['engine_cache_query_tokens'],100)
                self.assertAlmostEqual(s['engine_tpot_mean_ms'],25)
                self.assertEqual(s['engine_tpot_n'],1)
                self.assertEqual(s['engine_cache_gpu_hit_tokens'],25)
                self.assertEqual(s['engine_cache_cpu_hit_tokens'],cpu)
                self.assertEqual(s['engine_cache_external_query_tokens'],75)
                self.assertEqual(details['samples'][0]['cached_tokens'],25)
                data_out = await (await server.get(path+'/summary.csv')).read()
                exported = next(csv.DictReader(io.StringIO(data_out.decode('utf-8-sig'))))
                self.assertEqual(exported['engine_cache_cpu_hit_tokens'],'' if cpu is None else str(cpu))
                self.assertEqual(exported['cache_source'],source)

        sent_before = requests
        # A strict run cannot send even the first workload request on a partial baseline.
        _, rejected = await run_once(require_full_baseline=True)
        self.assertEqual(rejected['run']['status'], 'error')
        self.assertEqual(rejected['run']['cache_baseline']['status'], 'partial')
        self.assertTrue(rejected['run']['cache_baseline']['required'])
        self.assertEqual(requests, sent_before)
        self.assertEqual(rejected['samples'], [])

        expose_metrics = False
        for fields, strict in [({}, False), ({'ranks': 0}, True)]:
            with self.subTest(invalid_config=fields, strict=strict):
                config.write_text(json.dumps({target['id']: {'url': metrics_url, **fields}}))
                before = requests
                _, details = await run_once(require_full_baseline=strict)
                receipt = details['run']['cache_baseline']
                self.assertEqual((receipt['status'], receipt['reason'], receipt['required']),
                                 ('unavailable', 'invalid_ranks', strict))
                self.assertIsNone(receipt['complete_ranks'])
                self.assertEqual(details['run']['status'], 'error' if strict else 'completed')
                self.assertEqual(requests - before, 0 if strict else 1)
                self.assertEqual(len(details['samples']), 0 if strict else 1)
                if not strict:
                    self.assertEqual(details['summary']['cache_source'], 'usage')
