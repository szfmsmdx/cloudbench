import asyncio
import csv
import io
import json
import unittest

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from pybench.results import export_csv, summarize
from pybench.measurement import measure_request
from pybench.progress import ProgressTotals


class StreamCompletionTests(unittest.IsolatedAsyncioTestCase):
    async def test_clean_http_eof_is_not_a_model_completion(self):
        content = 'data: {"choices":[{"delta":{"content":"first"}}]}\n\n'
        usage = 'data: {"usage":{"completion_tokens":1}}\n\n'
        finish = 'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n'
        done = 'data: [DONE]\n\n'
        frames = {'partial': content, 'partial-usage': content + usage, 'finish': content + finish + usage,
                  'done': content + done, 'no-output': done,
                  'error-after-finish': content + finish + 'data: {"error":{"message":"server failed"}}\n\n',
                  'broken-frame': content + 'data: {incomplete\n\n' + done}
        wire = []

        async def respond(request):
            payload = await request.json()
            wire.append(payload['max_tokens'])
            return web.Response(text=frames[payload['messages'][0]['content']], content_type='text/event-stream')

        app = web.Application()
        app.router.add_post('/v1/chat/completions', respond)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            config = {'target': {'model': 'test', 'base_url': str(server.make_url('/v1'))},
                      'run': {'max_tokens': 8, 'ignore_eos': True}}
            for i, mode in enumerate(frames):
                with self.subTest(mode=mode):
                    item = {'messages': [{'role': 'user', 'content': mode}], 'index': i, 'output_tokens': 4}
                    result = await measure_request(session, config, item, i, asyncio.get_running_loop().time(), 0)
                    self.assertEqual(result['requested_output_tokens'], wire[-1])
                    self.assertEqual(wire[-1], 4)
                    self.assertEqual(result['http_status'], 200)
                    self.assertEqual(result['status'], 'ok' if mode in ('finish', 'done') else 'error')
                    if mode.startswith('partial'):
                        self.assertIn('finish_reason', result['error'])
                    if mode == 'finish':
                        self.assertEqual(result['finish_reason'], 'stop')
                        self.assertEqual(result['completion_tokens'], 1)
                    if mode == 'error-after-finish':
                        self.assertIn('server failed', result['error'])

    async def test_openai_usage_must_cover_the_last_output(self):
        events = [
            {"choices": [{"delta": {"content": "a"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 1}},
            {"choices": [{"delta": {"content": "b"}}]},
        ]

        async def respond(request):
            prompt = (await request.json())["messages"][0]["content"]
            frames = events + ([{"usage": {"completion_tokens": 3}}] if prompt == "final" else [])
            text = "".join(f"data: {json.dumps(event)}\n\n" for event in frames) + "data: [DONE]\n\n"
            return web.Response(text=text, content_type="text/event-stream")

        app = web.Application()
        app.router.add_post("/v1/chat/completions", respond)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            config = {"target": {"model": "mock", "base_url": str(server.make_url("/v1"))}, "run": {"max_tokens": 8}}
            for prompt, expected in (("provisional", None), ("final", 3)):
                with self.subTest(prompt=prompt):
                    item = {"index": 0, "messages": [{"role": "user", "content": prompt}]}
                    row = await measure_request(session, config, item, 1, asyncio.get_running_loop().time(), None)
                    self.assertEqual((row["status"], row["prompt_tokens"], row["completion_tokens"]), ("ok", 5, expected))

    async def test_protocol_done_does_not_need_http_socket_close(self):
        release = asyncio.Event()

        async def respond(request):
            response = web.StreamResponse(headers={'Content-Type': 'text/event-stream'})
            await response.prepare(request)
            await response.write(b'data: {"choices":[{"delta":{"content":"ok"}}]}\n\ndata: [DONE]\n\n')
            await release.wait()
            return response

        app = web.Application()
        app.router.add_post('/v1/chat/completions', respond)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            config = {'target': {'model': 'mock', 'base_url': str(server.make_url('/v1'))}, 'run': {'max_tokens': 2}}
            item = {'index': 0, 'messages': [{'role': 'user', 'content': 'hello'}]}
            try:
                row = await asyncio.wait_for(measure_request(session, config, item, 1,
                                             asyncio.get_running_loop().time(), None), 1)
                self.assertEqual(row['status'], 'ok')
                self.assertIsNone(row['completion_tokens'])
            finally:
                release.set()

    async def test_anthropic_start_usage_is_not_the_final_output_count(self):
        async def respond(request):
            events = [
                {'type': 'message_start', 'message': {'usage': {'input_tokens': 10, 'output_tokens': 1}}},
                {'type': 'content_block_delta', 'delta': {'text': 'several tokens'}},
                {'type': 'message_delta', 'delta': {'stop_reason': 'end_turn'}},
                {'type': 'message_stop'},
            ]
            return web.Response(text=''.join(f'data: {json.dumps(e)}\n\n' for e in events),
                                content_type='text/event-stream')

        app = web.Application()
        app.router.add_post('/v1/messages', respond)
        async with TestServer(app) as server, aiohttp.ClientSession() as session:
            config = {'target': {'model': 'mock', 'base_url': str(server.make_url('/v1/messages'))},
                      'run': {'max_tokens': 8}}
            item = {'index': 0, 'messages': [{'role': 'user', 'content': 'hello'}]}
            row = await measure_request(session, config, item, 1, asyncio.get_running_loop().time(), None)
            self.assertEqual((row['status'], row['prompt_tokens'], row['finish_reason']), ('ok', 10, 'end_turn'))
            self.assertIsNone(row['completion_tokens'])


class SummaryContractTests(unittest.TestCase):
    config = {'id': 'demo', 'started_at': '2026-01-01T00:00:00Z', 'finished_at': '2026-01-01T00:00:10Z',
              'gpu_count': 1, 'gpu_hour_price': 3.6, 'arrival_pattern': 'burst', 'request_rate': 0,
              'price_snapshot': None}

    def sample(self, output, expected=100, status='ok'):
        return {'status': status, 'completion_tokens': output, 'requested_output_tokens': expected,
                'cached_tokens': None, 'prompt_tokens': None, 'estimated_cost': None,
                'sent_offset_ms': 0, 'queue_delay_ms': None}

    def test_missing_zero_and_real_usage_are_distinct(self):
        for tokens, tps, cost, coverage in [
            ([100, None], None, None, 1), ([None], None, None, 0),
            ([0], 0.0, None, 1), ([100, 100], 20.0, 50.0, 2),
        ]:
            with self.subTest(tokens=tokens):
                samples = [self.sample(t) for t in tokens] + [self.sample(None, status='error')]
                summary = summarize(self.config, samples)
                self.assertEqual(summary['output_token_coverage'], coverage)
                self.assertEqual(summary['output_tps'], tps)
                self.assertEqual(summary['hardware_per_1m_output'], cost)
                self.assertEqual(summary['output_length_checked'], coverage)
                self.assertEqual(summary['output_length_matched'], tokens.count(100))

    def test_old_samples_share_live_and_final_accounting(self):
        old = self.sample(100)
        del old['requested_output_tokens']
        missing = dict(old)
        del missing['completion_tokens']
        progress = ProgressTotals()
        for row in [old, missing]:
            progress.record(row)
        expected = progress.summary(self.config)
        full = summarize(self.config, [old, missing])
        self.assertEqual({k: full[k] for k in expected}, expected)
        self.assertEqual(expected['output_length_checked'], 0)
        self.assertEqual(expected['output_token_coverage'], 1)
        self.assertIsNone(expected['output_tps'])

    def test_summary_csv_contains_machine_readable_settings_and_stop_windows(self):
        settings = {'dataset_id': 'public:agentx', 'agentx_qps_scope': 'session', 'ignore_eos': True}
        snapshot = {'protocol': 'openai', 'output_length_policy': 'trace'}
        run = dict(self.config, requested_config=settings, effective_config=snapshot, max_tokens=200,
                   chat_template_kwargs={'enable_thinking': False}, force_close=1, truncate_ratio=.84,
                   session_count=3, planned_requests=12, max_active_sessions=2, max_inflight_requests=8,
                   measurement_duration_s=9, drain_duration_s=1, stop_reason='user_stop')
        row, = csv.DictReader(io.StringIO(export_csv(run, [self.sample(100)], 'summary').decode('utf-8-sig')))
        self.assertEqual(row['schema_version'], '3')
        self.assertEqual(json.loads(row['requested_config']), settings)
        self.assertEqual(json.loads(row['effective_config']), snapshot)
        self.assertEqual(json.loads(row['chat_template_kwargs']), {'enable_thinking': False})
        self.assertEqual([row[k] for k in ('session_count', 'planned_requests', 'max_active_sessions',
                                           'max_inflight_requests', 'measurement_duration_s',
                                           'drain_duration_s', 'stop_reason', 'output_token_coverage')],
                         ['3', '12', '2', '8', '9', '1', 'user_stop', '1'])
