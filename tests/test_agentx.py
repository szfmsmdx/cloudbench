import asyncio
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from server import CloudBench


class AgentXTests(unittest.IsolatedAsyncioTestCase):
    async def test_wire_limit_includes_warmup_and_credentials_stay_in_proxy(self):
        with tempfile.TemporaryDirectory() as tmp:
            with patch.dict(os.environ, {'CLOUDBENCH_AGENTX_DATA': tmp + '/agentx', 'CLOUDBENCH_AGENTX_BIN': sys.executable}):
                owner = CloudBench(Path(tmp) / 'db')
            received = []
            async def upstream(request):
                received.append((request.headers.get('Authorization'), await request.json()))
                return web.Response(text='data: [DONE]\n\n', content_type='text/event-stream')
            app = web.Application()
            app.router.add_post('/chat/completions', upstream)
            server = TestServer(app)
            await server.start_server()
            owner.insert('targets', dict(id='ds', name='test', base_url=str(server.make_url('/chat/completions')), model='test', created_at='now', protocol='openai', endpoint_url=str(server.make_url('/chat/completions'))))
            owner.credentials['ds'] = 'private-key'
            client = TestClient(TestServer(owner.app))
            await client.start_server()
            captured = []
            class Process:
                returncode = None
                async def wait(self):
                    url = captured[captured.index('--url') + 1] + '/v1/chat/completions'
                    async with aiohttp.ClientSession() as session:
                        async def send():
                            async with session.post(url, json={'model':'test', 'ignore_eos':True, 'max_completion_tokens':999}) as response:
                                await response.read()
                        await asyncio.gather(*(send() for _ in range(12)))
                    self.returncode = 0
                    return 0
            async def spawn(*args, **kwargs):
                captured.extend(args)
                self.assertNotIn('private-key', str(args) + str(kwargs))
                return Process()
            try:
                with patch('pybench.agentx.asyncio.create_subprocess_exec', spawn):
                    response = await client.post('/api/agentx', json={'target_id':'ds', 'tokenizer':'test', 'request_count':10})
                    self.assertEqual(response.status, 202)
                    ident = (await response.json())['id']
                    tasks = list(owner.agentx.tasks.values())
                    await asyncio.gather(*tasks)
                run = owner.agentx.read(ident)
                self.assertEqual(run['status'], 'completed')
                self.assertEqual(run['sent'], 10)
                self.assertEqual(len(received), 10)
                self.assertTrue(all(auth == 'Bearer private-key' and body['max_tokens'] == 128 and 'ignore_eos' not in body for auth, body in received))
                self.assertNotIn('private-key', str(run))
            finally:
                await client.close()
                await server.close()
