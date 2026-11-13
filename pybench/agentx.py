"""Run the official AgentX harness behind a bounded, credential-free local proxy."""
from __future__ import annotations

import asyncio
import json
import os
import re
import signal
import sys
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web
from pybench.results import utc_now


class AgentX:
    def __init__(self, owner):
        self.owner = owner
        self.api = sys.modules[type(owner).__module__]
        self.tasks = {}
        self.processes = {}
        self.directory = Path(os.environ.get('CLOUDBENCH_AGENTX_DATA', owner.root / 'data' / 'agentx'))
        self.directory.mkdir(parents=True, exist_ok=True)
        self.executable = os.environ.get('CLOUDBENCH_AGENTX_BIN', '/home/ubuntu/.venvs/cloudbench-agentx-py311/bin/agentx')
        self.owner.db.execute('CREATE TABLE IF NOT EXISTS agentx_runs (id TEXT PRIMARY KEY,data_json TEXT NOT NULL)')
        for row in self.owner.db.execute('SELECT data_json FROM agentx_runs').fetchall():
            run = json.loads(row[0])
            if run['status'] == 'running':
                run.update(status='error', error='服务重启，测试中断', finished_at=utc_now())
                self.save(run)

    def save(self, run):
        self.owner.db.execute('INSERT OR REPLACE INTO agentx_runs VALUES (?,?)', (run['id'], json.dumps(run, ensure_ascii=False)))

    def read(self, ident):
        row = self.owner.db.execute('SELECT data_json FROM agentx_runs WHERE id=?', (ident,)).fetchone()
        if row is None:
            raise self.api.ApiError('AgentX 测试不存在', 404)
        return json.loads(row[0])

    async def list_runs(self, request):
        return self.api.json_response({'ready': Path(self.executable).is_file(), 'runs': [json.loads(r[0]) for r in self.owner.db.execute('SELECT data_json FROM agentx_runs ORDER BY rowid DESC LIMIT 30')]})

    async def get(self, request):
        run = self.read(request.match_info['id'])
        path = self.directory / run['id'] / 'harness.log'
        if path.is_file():
            with path.open('rb') as stream:
                stream.seek(max(0, path.stat().st_size - 12000))
                run['log_tail'] = stream.read().decode('utf-8', errors='replace')
        if run.get('mode') == 'official':
            results = self.directory / run['id'] / 'artifacts' / 'profile_export.jsonl'
            if results.is_file():
                with results.open('rb') as stream:
                    run['completed_requests'] = sum(1 for line in stream if line.strip())
            run['elapsed_seconds'] = max(0, int((__import__('datetime').datetime.now(__import__('datetime').timezone.utc) - __import__('datetime').datetime.fromisoformat(run['started_at'].replace('Z', '+00:00'))).total_seconds()))
            if run['status'] == 'running':
                try:
                    parsed = urlsplit(run['endpoint'])
                    async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
                        async with session.get(f'{parsed.scheme}://{parsed.netloc}/metrics') as response:
                            data = await response.text() if response.status == 200 else ''
                    run['metrics'] = [line for line in data.splitlines() if not line.startswith('#') and re.search(r'sglang:.*(running_reqs|queue|token_usage|cache_hit|mamba)', line)][:30]
                except (aiohttp.ClientError, asyncio.TimeoutError, KeyError):
                    run['metrics'] = []
        return self.api.json_response(run)

    async def cancel(self, request):
        ident = request.match_info['id']
        self.read(ident)
        task = self.tasks.get(ident)
        if task:
            task.cancel()
        return self.api.json_response({'ok': True})

    async def create(self, request):
        body = await self.api.body_json(request)
        if self.tasks or self.owner.active or self.owner.quality.tasks or getattr(self.owner, 'preparing', False):
            raise self.api.ApiError('已有测试正在运行', 409)
        if not Path(self.executable).is_file():
            raise self.api.ApiError('AgentX 独立环境未安装')
        target = self.owner.one('SELECT * FROM targets WHERE id=?', (body.get('target_id'),))
        if target is None:
            raise self.api.ApiError('请选择端点')
        parsed = urlsplit(target.get('endpoint_url') or target['base_url'])
        if target.get('protocol') == 'anthropic' and parsed.hostname != 'api.deepseek.com':
            raise self.api.ApiError('AgentX 需要 OpenAI Chat Completions 端点')
        endpoint = 'https://api.deepseek.com/chat/completions' if parsed.hostname == 'api.deepseek.com' else target.get('endpoint_url') or target['base_url']
        if body.get('mode') == 'official':
            if target.get('protocol') != 'openai' or self.owner.credentials.get(target['id']):
                raise self.api.ApiError('正式回放需要无需密钥的 OpenAI 兼容端点')
            tokenizer = self.api.required_string(body.get('tokenizer'), 'Tokenizer', 500)
            concurrency = self.api.number(body.get('concurrency', 4), '会话树并发', 1, 64, True)
            duration = self.api.number(body.get('duration', 1800), '测量时长', 900, 7200, True)
            entries = self.api.number(body.get('entries', 16), '源轨迹数', concurrency, 393, True)
            run = dict(id=str(uuid.uuid4()), target_name=target['name'], model=target['model'], mode='official', status='running', started_at=utc_now(), finished_at=None,
                       sent=0, samples=[], tokenizer=tokenizer, endpoint=endpoint, dataset='semianalysis_cc_traces_weka_062126_256k', concurrency=concurrency,
                       duration=duration, entries=entries, completed_requests=0, note='官方 Harness 回放；实际选用前 N 条符合条件的轨迹', error=None)
            self.save(run)
            self.tasks[run['id']] = asyncio.create_task(self.execute_official(run, endpoint))
            return self.api.json_response({'id': run['id']}, 202)
        count = self.api.number(body.get('request_count', 10), '总请求上限（包含预热）', 1, 1000, True)
        tokenizer = self.api.required_string(body.get('tokenizer'), 'Tokenizer', 500)
        run = dict(id=str(uuid.uuid4()), target_name=target['name'], model=target['model'], status='running', started_at=utc_now(), finished_at=None,
                   request_limit=count, sent=0, samples=[], tokenizer=tokenizer, dataset='semianalysis_cc_traces_weka_062126_256k',
                   submission_valid=False, note='流程试跑；总请求包含预热，输出限制为 128 token，非官方可比成绩', error=None)
        self.save(run)
        self.tasks[run['id']] = asyncio.create_task(self.execute(run, endpoint, self.owner.credentials.get(target['id'], '')))
        return self.api.json_response({'id': run['id']}, 202)

    async def execute_official(self, run, endpoint):
        directory = self.directory / run['id']
        directory.mkdir()
        process = None
        try:
            parsed = urlsplit(endpoint)
            url = f'{parsed.scheme}://{parsed.netloc}'
            args = [self.executable, 'profile', '--scenario', 'inferencex-agentx-mvp', '--url', url, '--endpoint', parsed.path,
                    '--model', run['model'], '--tokenizer', run['tokenizer'], '--tokenizer-trust-remote-code',
                    '--public-dataset', run['dataset'], '--max-context-length', '262144', '--num-dataset-entries', str(run['entries']),
                    '--concurrency', str(run['concurrency']), '--benchmark-duration', str(run['duration']), '--random-seed', '42',
                    '--use-server-token-count', '--output-artifact-dir', str(directory / 'artifacts'), '--ui', 'simple']
            env = {**os.environ, 'XDG_CACHE_HOME': str(self.directory / 'cache'), 'HF_HOME': str(self.directory / 'cache/huggingface'),
                   'AIPERF_DATASET_MMAP_CACHE_DIR': str(self.directory / 'cache/mmap'), 'HF_ENDPOINT': os.environ.get('CLOUDBENCH_AGENTX_HF_ENDPOINT', 'https://hf-mirror.com')}
            with (directory / 'harness.log').open('wb') as log:
                process = await asyncio.create_subprocess_exec(*args, stdout=log, stderr=log, start_new_session=os.name != 'nt', env=env)
                self.processes[run['id']] = process
                await process.wait()
            run['exit_code'] = process.returncode
            run['status'] = 'completed' if process.returncode == 0 else 'error'
            if process.returncode:
                run['error'] = f'Harness 退出码 {process.returncode}，请查看日志'
        except asyncio.CancelledError:
            run['status'] = 'cancelled'
        except Exception as exc:
            run.update(status='error', error=str(exc))
        finally:
            if process and process.returncode is None:
                if os.name != 'nt': os.killpg(process.pid, signal.SIGTERM)
                else: process.terminate()
                try: await asyncio.wait_for(process.wait(), 10)
                except asyncio.TimeoutError:
                    if os.name != 'nt': os.killpg(process.pid, signal.SIGKILL)
                    else: process.kill()
                    await process.wait()
            run['finished_at'] = utc_now()
            self.save(run)
            self.tasks.pop(run['id'], None)
            self.processes.pop(run['id'], None)

    async def execute(self, run, endpoint, key):
        proxy_runner = None
        process = None
        quota_task = None
        directory = self.directory / run['id']
        directory.mkdir()
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=180)) as client:
                async def forward(request):
                    if run['sent'] >= run['request_limit']:
                        return web.json_response({'error': {'message': 'CloudBench request limit reached'}}, status=429)
                    body = await request.json()
                    run['sent'] += 1
                    output_limit = max(1, min(128, int(body.get('max_tokens') or body.get('max_completion_tokens') or 128)))
                    body.pop('ignore_eos', None)
                    body.pop('min_tokens', None)
                    body.pop('max_completion_tokens', None)
                    body.update(model=run['model'], max_tokens=output_limit, thinking={'type': 'disabled'})
                    sample = dict(index=run['sent'], started_at=utc_now(), status='running')
                    run['samples'].append(sample)
                    self.save(run)
                    try:
                        started = time.monotonic()
                        pending = b''
                        headers = {'Authorization': 'Bearer ' + key} if key else {}
                        async with client.post(endpoint, json=body, headers=headers) as upstream:
                            sample['http_status'] = upstream.status
                            response = web.StreamResponse(status=upstream.status, headers={'Content-Type': upstream.headers.get('Content-Type', 'application/json')})
                            await response.prepare(request)
                            async for chunk in upstream.content.iter_any():
                                pending += chunk
                                while b'\n' in pending:
                                    line, pending = pending.split(b'\n', 1)
                                    if line.startswith(b'data:'):
                                        try:
                                            event = json.loads(line[5:].strip())
                                            if event.get('usage'):
                                                sample['usage'] = event['usage']
                                            for choice in event.get('choices', []):
                                                if choice.get('delta', {}).get('content') and 'ttft_ms' not in sample:
                                                    sample['ttft_ms'] = (time.monotonic() - started) * 1000
                                                if choice.get('finish_reason'):
                                                    sample['finish_reason'] = choice['finish_reason']
                                        except (ValueError, TypeError):
                                            pass
                                await response.write(chunk)
                            await response.write_eof()
                            sample['status'] = 'success' if upstream.status == 200 else 'error'
                            return response
                    finally:
                        if sample['status'] == 'running':
                            sample['status'] = 'error'
                        sample['e2e_ms'] = (time.monotonic() - started) * 1000
                        sample['finished_at'] = utc_now()
                        self.save(run)
                app = web.Application(client_max_size=20_000_000)
                app.router.add_post('/v1/chat/completions', forward)
                proxy_runner = web.AppRunner(app)
                await proxy_runner.setup()
                site = web.TCPSite(proxy_runner, '127.0.0.1', 0)
                await site.start()
                port = site._server.sockets[0].getsockname()[1]
                args = [self.executable, 'profile', '--url', f'http://127.0.0.1:{port}', '--endpoint', '/v1/chat/completions',
                        '--model', run['model'], '--tokenizer', run['tokenizer'], '--public-dataset', run['dataset'],
                        '--concurrency', '1', '--request-count', str(run['request_limit']), '--warmup-requests-per-lane', '1',
                        '--num-dataset-entries', '1',
                        '--benchmark-duration', '120', '--unsafe-override', '--output-artifact-dir', str(directory / 'artifacts'), '--ui', 'none']
                with (directory / 'harness.log').open('wb') as log:
                    process = await asyncio.create_subprocess_exec(*args, stdout=log, stderr=log, start_new_session=os.name != 'nt', env={**os.environ, 'XDG_CACHE_HOME': str(self.directory / 'cache'), 'HF_HOME': str(self.directory / 'cache/huggingface'), 'AIPERF_DATASET_MMAP_CACHE_DIR': str(self.directory / 'cache/mmap'), 'HF_ENDPOINT': os.environ.get('CLOUDBENCH_AGENTX_HF_ENDPOINT', 'https://hf-mirror.com')})
                    self.processes[run['id']] = process
                    async def stop_at_quota():
                        while process.returncode is None:
                            if len(run['samples']) == run['request_limit'] and all(s['status'] != 'running' for s in run['samples']):
                                process.send_signal(signal.SIGINT)
                                return
                            await asyncio.sleep(.25)
                    quota_task = asyncio.create_task(stop_at_quota())
                    await asyncio.wait_for(process.wait(), 900)
                run['exit_code'] = process.returncode
                success = sum(s['status'] == 'success' for s in run['samples'])
                run['status'] = 'completed' if success == run['request_limit'] else 'error'
                if run['status'] == 'error':
                    run['error'] = '未完成全部请求，请查看日志'
        except asyncio.CancelledError:
            run['status'] = 'cancelled'
        except Exception as exc:
            run.update(status='error', error=str(exc))
        finally:
            if quota_task:
                quota_task.cancel()
                await asyncio.gather(quota_task, return_exceptions=True)
            if process and process.returncode is None:
                if os.name != 'nt':
                    os.killpg(process.pid, signal.SIGTERM)
                else:
                    process.terminate()
                try:
                    await asyncio.wait_for(process.wait(), 10)
                except asyncio.TimeoutError:
                    if os.name != 'nt':
                        os.killpg(process.pid, signal.SIGKILL)
                    else:
                        process.kill()
                    await process.wait()
            if proxy_runner:
                await proxy_runner.cleanup()
            log_path = directory / 'harness.log'
            run['log_tail'] = log_path.read_text(encoding='utf-8', errors='replace')[-12000:] if log_path.exists() else ''
            run['finished_at'] = utc_now()
            self.save(run)
            self.tasks.pop(run['id'], None)
            self.processes.pop(run['id'], None)

