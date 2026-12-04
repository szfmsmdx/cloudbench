"""Control-plane tests use a real worker and a held local HTTP response, not a GPU."""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from server import CloudBench
from pybench.workloads import write_snapshot


def make_agentx(root):
    directory = root / 'datasets/prepared/agentx'
    directory.mkdir(parents=True)
    offsets, counts = {}, {}
    with (directory / 'dataset.dat').open('wb') as f:
        for name in ('tree-A', 'tree-B'):
            def turn(label, **extra):
                return dict(raw_messages=[dict(role='user', content=f'{name}/{label}')],
                            max_tokens=1, **extra)
            child = name + '::child'
            trees = {
                name: dict(branches=[dict(branch_id='fork', dispatch_timing='pre',
                                          child_conversation_ids=[child])],
                           turns=[turn('root', branch_ids=['fork']), turn('late')]),
                child: dict(turns=[turn('child')])
            }
            for ident, tree in trees.items():
                payload = json.dumps(tree).encode()
                offsets[ident] = dict(offset=f.tell(), size=len(payload))
                f.write(payload)
            counts[name] = 3
    (directory / 'index.dat').write_text(json.dumps(dict(conversation_ids=list(offsets), offsets=offsets)))
    (directory / 'counts.json').write_text(json.dumps(counts))
    (directory / 'dependencies.json').write_text('{}')


class RunControlAPI(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.temp = tempfile.TemporaryDirectory()
        root = Path(self.temp.name)
        (root / 'public').mkdir()
        make_agentx(root)
        self.release = asyncio.Event()
        self.arrivals = asyncio.Queue()
        self.requests = []
        self.active = self.peak = 0
        upstream = web.Application()
        upstream.router.add_post('/v1/chat/completions', self.respond)
        self.upstream = TestServer(upstream)
        await self.upstream.start_server()
        self.cloud = CloudBench(root / 'results', root)
        self.cloud.insert('targets', dict(id='mock', name='local fixture', model='mock',
            base_url=str(self.upstream.make_url('/v1')),
            endpoint_url=str(self.upstream.make_url('/v1/chat/completions')),
            protocol='openai', created_at='2026-01-01T00:00:00Z'))
        self.client = TestClient(TestServer(self.cloud.app))
        await self.client.start_server()
        self.payload = dict(target_id='mock', dataset_id='public:agentx', max_input_tokens=262144,
                            max_tokens=1, ignore_eos=True, mode='async', request_rate=0)

    async def asyncTearDown(self):
        self.release.set()
        await self.client.close()
        await self.upstream.close()
        self.temp.cleanup()

    async def respond(self, request):
        body = await request.json()
        prompt = body['messages'][-1]['content']
        self.requests.append(prompt)
        self.arrivals.put_nowait(prompt)
        self.active += 1
        self.peak = max(self.peak, self.active)
        try:
            await self.release.wait()
            return web.json_response(dict(choices=[dict(message=dict(content='ok'), finish_reason='length')],
                                          usage=dict(prompt_tokens=3, completion_tokens=1)))
        finally:
            self.active -= 1

    async def launch(self, **overrides):
        r = await self.client.post('/api/runs', json={**self.payload, **overrides})
        body = await r.json()
        self.assertEqual(r.status, 202, body)
        return '/api/runs/' + body['id']

    async def wait_done(self, path):
        async with asyncio.timeout(12):
            while True:
                value = await (await self.client.get(path)).json()
                if value['run']['status'] != 'running':
                    return value
                await asyncio.sleep(.02)

    async def arrived(self):
        return await asyncio.wait_for(self.arrivals.get(), 10)

    async def test_selected_workload_runs_with_unrelated_corrupt_metadata(self):
        root = Path(self.temp.name)
        write_snapshot(root, 'open-swe', [
            dict(index=0, id='selected', turns=[
                dict(messages=[dict(role='user', content='selected prompt')], input_tokens=3)])
        ], {'complete': True})
        prepared = root / 'datasets/prepared'
        (prepared / 'hotpotqa.jsonl').write_text('{}\n', encoding='utf-8')
        (prepared / 'hotpotqa.meta.json').write_text('{broken', encoding='utf-8')

        self.release.set()
        path = await self.launch(dataset_id='public:open-swe', mode='sync', request_count=1)
        result = await self.wait_done(path)
        self.assertEqual((result['run']['status'], result['summary']['success']), ('completed', 1))
        self.assertEqual(self.requests, ['selected prompt'])

    async def test_http_stop_preserves_inflight_and_closes_root_and_child_admission(self):
        path = await self.launch(session_count=2, max_active_sessions=1, max_inflight_requests=2)
        first, peer = await self.arrived(), await self.arrived()
        self.assertEqual(first.split('/')[0], peer.split('/')[0])
        self.assertEqual({first.split('/')[1], peer.split('/')[1]}, {'root','child'})
        async with asyncio.timeout(6):
            stop = await self.client.post(path + '/stop')
        self.assertEqual((await stop.json())['stop_reason'], 'user_stop')
        live = (await (await self.client.get(path)).json())['run']
        self.assertEqual((live['status'], live['inflight_at_stop']), ('running', 2))
        self.assertEqual((live['session_count'], live['planned_requests'], live['request_count']), (2,6,6))
        self.release.set()
        result = await self.wait_done(path)
        self.assertEqual(self.requests, [first, peer])
        self.assertEqual((result['run']['status'], result['run']['abandoned_requests']), ('completed',0))
        self.assertEqual((result['summary']['success'], result['timeline'][-1]['inflight']), (2,0))
        self.assertTrue(result['timeline'][-1]['final'])
        self.assertIsNotNone(result['run']['drain_duration_s'])
        self.assertEqual((await self.client.post(path+'/stop')).status, 200)

    async def test_duration_timeout_records_outstanding_not_failed_requests(self):
        path = await self.launch(session_count=2, max_active_sessions=2, max_inflight_requests=1,
                                 duration_s=.4, drain_timeout_s=.1)
        await self.arrived()
        result = await self.wait_done(path)
        run, final = result['run'], result['timeline'][-1]
        self.assertEqual((run['status'], run['stop_reason'], run['drain_timed_out']),
                         ('error','duration_elapsed',1))
        self.assertEqual((run['abandoned_requests'], run['inflight_at_stop']), (1,1))
        self.assertEqual((len(self.requests), final['sent'], final['completed'], final['inflight']), (1,1,0,0))
        self.assertTrue(final['final'])
        self.assertGreaterEqual(run['measurement_duration_s'], .39)
        self.assertGreaterEqual(run['drain_duration_s'], .09)

    async def test_stop_sequential_turns_and_single_turn_scheduler(self):
        # A finished first turn must not admit its follow-up or the next item.
        root = Path(self.temp.name)
        write_snapshot(root, 'open-swe', [
            dict(index=0, id='agent', turns=[
                dict(messages=[dict(role='user',content=x)],input_tokens=2) for x in ('first','second')])
        ], {'complete': True})
        raw = root / 'datasets/raw/longbench/extracted/data'
        raw.mkdir(parents=True)
        (raw / 'multi_news.jsonl').write_text('{"input":"single one"}\n{"input":"single two"}\n')
        (root / 'datasets/longbench-token-counts.json').write_text('{"counts":[2,2]}')
        for dataset in ('public:open-swe','local:longbench'):
            with self.subTest(dataset=dataset):
                self.release.clear()
                self.requests.clear()
                path = await self.launch(dataset_id=dataset, mode='sync')
                await self.arrived()
                stop = await asyncio.wait_for(self.client.post(path + '/stop'), 5)
                self.assertEqual(stop.status, 200)
                self.release.set()
                result = await self.wait_done(path)
                self.assertEqual(len(self.requests), 1)
                self.assertEqual((result['run']['planned_requests'], result['summary']['completed']), (2,1))
                self.assertEqual(result['run']['stop_reason'], 'user_stop')

    async def test_request_budget_does_not_wait_for_next_scheduled_tree(self):
        self.release.set()
        path = await self.launch(session_count=2, request_rate=.001, agentx_qps_scope='session',
                                 max_active_sessions=2, max_inflight_requests=1, agentx_request_limit=1)
        result = await self.wait_done(path)
        self.assertEqual((result['run']['status'], len(self.requests)), ('completed',1))

    async def test_natural_completion_times_last_admission_without_cutting_off_response(self):
        path = await self.launch(session_count=1, agentx_request_limit=1, drain_timeout_s=0)
        await self.arrived()
        await asyncio.sleep(.05)
        self.release.set()
        result = await self.wait_done(path)
        run = result["run"]
        self.assertEqual((run["stop_reason"], run["inflight_at_stop"], run["abandoned_requests"]),
                         ("workload_exhausted", 1, 0))
        self.assertEqual(result["summary"]["success"], 1)
        self.assertGreaterEqual(run["drain_duration_s"], .05)

    async def test_legacy_limits_and_immediate_cancel_still_work(self):
        path = await self.launch(request_count=1, concurrency=1)
        await self.arrived()
        self.assertEqual((await self.client.post(path+'/cancel')).status, 200)
        run = (await self.wait_done(path))['run']
        self.assertEqual((run['status'],run['stop_reason']), ('cancelled','user_cancelled'))
        self.assertEqual((run['session_count'],run['planned_requests'],run['request_count']), (1,3,3))
        self.assertEqual((run['concurrency'],run['max_active_sessions'],run['max_inflight_requests']), (1,1,1))
        self.assertIsNone(run['abandoned_requests'])  # hard kills have no final worker accounting

    async def test_normal_completion_and_replayable_request_config(self):
        self.release.set()
        path = await self.launch(session_count=2, max_active_sessions=0, max_inflight_requests=1,
                                 agentx_request_limit=4)
        result = await self.wait_done(path)
        run = result['run']
        self.assertEqual((run['status'],run['stop_reason'],self.peak), ('completed','workload_exhausted',1))
        self.assertEqual((run['session_count'],run['planned_requests'],len(self.requests)), (2,4,4))
        self.assertFalse(run['drain_timed_out'])
        res = await self.client.post('/api/runs', json=run['requested_config'])
        self.assertEqual(res.status, 202, await res.text())
        await self.wait_done('/api/runs/' + (await res.json())['id'])

    async def test_conflicting_or_invalid_controls_are_rejected(self):
        for bad in (dict(session_count=2,request_count=1),dict(planned_requests=4),dict(drain_timeout_s=-1),
                    dict(duration_s=0), dict(max_inflight_requests=-1),dict(mode='sync',max_active_sessions=2)):
            with self.subTest(bad=bad):
                response = await self.client.post('/api/runs', json={**self.payload, **bad})
                self.assertEqual(response.status, 400)
        self.assertEqual(self.requests, [])

    async def test_quality_and_performance_share_the_slot_during_preparation(self):
        preparing, release = asyncio.Event(), asyncio.Event()

        async def failed_preparation(*_):
            preparing.set()
            await release.wait()
            raise ValueError("fixture preparation failed")

        with patch("pybench.web.app.prepare_run", failed_preparation):
            first = asyncio.create_task(self.client.post("/api/runs", json=self.payload))
            try:
                await asyncio.wait_for(preparing.wait(), 5)
                for path in ("/api/runs", "/api/quality"):
                    response = await self.client.post(path, json={"target_id":"mock"})
                    self.assertEqual(response.status, 409)
            finally:
                release.set()
            self.assertEqual((await first).status, 400)
        self.release.set()
        path = await self.launch(agentx_request_limit=1)
        self.assertEqual((await self.wait_done(path))["run"]["status"], "completed")
