"""Persisted quality evaluation API, separate from performance benchmark runs."""
from __future__ import annotations

import asyncio
import json
import uuid

import aiohttp

from pybench import gpqa
from pybench.protocols import effective_generation, request_body, request_headers, target_endpoint, target_protocol
from pybench.telemetry import utc_now
from pybench.measurement import usage_from, estimate_cost
from pybench.web.admission import RunSlot
from pybench.web.http import ApiError, body_json, number, json_response
from pybench.web.storage import Store


def answer_fields(body, anthropic):
    if not isinstance(body, dict):
        raise ValueError('响应不是 JSON 对象')
    if body.get('error'):
        raise RuntimeError(str(body['error']))
    if anthropic:
        blocks = body.get('content')
        if not isinstance(blocks, list) or any(not isinstance(b, dict) for b in blocks):
            raise ValueError('Anthropic 响应的 content 应为内容块列表')
        text = ''.join(b.get('text', '') for b in blocks if b.get('type') == 'text')
        reasoning = ''.join(b.get('thinking', '') for b in blocks if b.get('type') == 'thinking')
        finish = body.get('stop_reason')
    else:
        choices = body.get('choices')
        if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
            raise ValueError('OpenAI 响应缺少有效 choices')
        message = choices[0].get('message')
        if not isinstance(message, dict):
            raise ValueError('OpenAI 响应缺少有效 message')
        text = message.get('content')
        reasoning = message.get('reasoning_content') or message.get('reasoning')
        finish = choices[0].get('finish_reason')
    if any(v is not None and not isinstance(v, str) for v in (text, reasoning, finish)):
        raise ValueError('回答、推理内容与结束原因必须是文本或 null')
    return text or '', reasoning or '', finish


async def answer_question(session, run, target, key, headers, seq, question):
    """Score one non-streaming response; transport and parsing failures stay in the denominator."""
    anthropic = target_protocol(target) == 'anthropic'
    sample = {**question, 'seq': seq, 'response': '', 'status': 'error', 'correct': False,
              'answer': None, 'estimated_cost': None, 'error': None}
    try:
        payload = request_body(target, run,
                               {'messages': [{'role': 'user', 'content': question['prompt']}]})
        if run.get('reasoning_effort') is not None:
            payload['reasoning_effort'] = run['reasoning_effort']
        # Non-streaming generation keeps quality scoring independent of SSE chunks.
        payload['stream'] = False
        payload.pop('stream_options', None)
        async with session.post(target_endpoint(target), json=payload, headers=headers,
                                allow_redirects=False) as response:
            if response.status >= 300:
                raise RuntimeError(f'HTTP {response.status}: {(await response.text())[:300]}')
            body = await response.json()
        text, reasoning, finish = answer_fields(body, anthropic)
        parsed = usage_from(body.get('usage'))
        sample.update(response=text, reasoning=reasoning, finish_reason=finish,
                      returned_model=body.get('model'), **parsed, **gpqa.score(text, question['expected'], finish))
        sample['estimated_cost'] = estimate_cost(parsed, run['price'])
    except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, RuntimeError, TypeError) as exc:
        sample['error'] = (str(exc).replace(key, '[REDACTED]') if key else str(exc))[:400] or '请求超时'
    return sample


class Quality:
    def __init__(self, store: Store, root, credentials, slot: RunSlot):
        self.store = store
        self.data_path = root / "datasets/gpqa-diamond.json"
        self.credentials = credentials
        self.slot = slot
        self.tasks = {}

    def read(self, ident):
        return self.store.read_quality(ident)

    def public(self, run, samples=True):
        result = {**run, 'summary': gpqa.summary(run)}
        if not samples:
            result.pop('samples')
        return result

    async def list_runs(self, request):
        return json_response({'ready': self.data_path.is_file(),
                              'runs': [self.public(run, False) for run in self.store.recent_quality()]})

    async def get(self, request):
        return json_response(self.public(self.read(request.match_info['id'])))

    async def export(self, request):
        response = json_response(self.public(self.read(request.match_info['id'])))
        response.headers['Content-Disposition'] = f'attachment; filename="gpqa-{request.match_info["id"]}.json"'
        return response

    async def create(self, request):
        body = await body_json(request)
        with self.slot.reserve():
            return json_response(self.public(self.start(body)), 201)

    def start(self, body):
        target = self.store.target(body.get('target_id'))
        if target is None:
            raise ApiError('请选择模型端点')
        if not self.credentials.get(target['id']) and body.get('require_key'):
            raise ApiError('请先在模型端点页面设置 API Key')
        path = self.data_path
        if not path.is_file():
            raise ApiError('GPQA 数据未准备，请运行 python -m pybench.gpqa')
        data = json.loads(path.read_text(encoding='utf-8'))
        count = number(body.get('count', 198), 'GPQA 全量题数', 198, 198, True)
        seed = number(body.get('seed', 42), '随机种子', 0, 4294967295, True)
        max_tokens = number(body.get('max_tokens', 8192), '输出上限', 128, 65536, True)
        timeout = number(body.get('timeout', 900), '单题超时', 10, 3600, True)
        concurrency = number(body.get('concurrency', 1), '并发数', 1, 64, True)
        chat_template_kwargs = body.get('chat_template_kwargs')
        if chat_template_kwargs is not None and not isinstance(chat_template_kwargs, dict):
            raise ApiError('chat_template_kwargs 必须是 JSON 对象')
        reasoning_effort = body.get('reasoning_effort')
        if reasoning_effort is not None and (isinstance(reasoning_effort, bool) or not isinstance(reasoning_effort, (int, float, str))):
            raise ApiError('reasoning_effort 必须是数字或字符串')
        price = self.store.price(body.get('price_id'))
        run = {'id': str(uuid.uuid4()), 'target_name': target['name'], 'model': target['model'],
               'protocol': target_protocol(target), 'dataset': 'GPQA-Diamond', 'method': gpqa.METHOD,
               'dataset_revision': data['revision'], 'dataset_sha256': data['csv_sha256'],
               'prompt_instruction': gpqa.INSTRUCTION, 'count': count, 'seed': seed, 'max_tokens': max_tokens,
               'timeout': timeout, 'price': price, 'status': 'running', 'started_at': utc_now(),
               'finished_at': None, 'samples': [], 'error': None, 'temperature': 'provider-default',
               'reasoning': 'provider-default', 'repeats': 1, 'chat_template_kwargs': chat_template_kwargs,
               'concurrency': concurrency, 'reasoning_effort': reasoning_effort}
        requested = {'max_tokens': max_tokens, 'chat_template_kwargs': chat_template_kwargs,
                     'reasoning_effort': reasoning_effort}
        run['requested_config'] = requested
        run['effective_config'] = {**effective_generation(target, requested, streaming=False),
                                   'reasoning_effort': reasoning_effort}
        self.store.save_quality(run)
        task = self.slot.launch(self.execute(run, target, gpqa.questions(data, count, seed)))
        self.tasks[run['id']] = task
        return run

    async def execute(self, run, target, questions):
        key = self.credentials.get(target['id'], '')
        headers = request_headers(target, key)
        semaphore = asyncio.Semaphore(max(1, int(run.get('concurrency') or 1)))

        async def solve(seq, question, session):
            async with semaphore:
                sample = await answer_question(session, run, target, key, headers, seq, question)
                run['samples'].append(sample)
                self.store.save_quality(run)

        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=run['timeout'])) as session:
                await asyncio.gather(*(solve(seq, question, session)
                                       for seq, question in enumerate(questions, 1)))
                run['samples'].sort(key=lambda item: item['seq'])
            run['status'] = 'completed'
        except asyncio.CancelledError:
            run['status'] = 'cancelled'
        except Exception:
            run.update(status='error', error='评测执行异常，已完成题目保留')
        finally:
            run['finished_at'] = utc_now()
            self.store.save_quality(run)
            self.tasks.pop(run['id'], None)

    async def cancel(self, request):
        self.read(request.match_info['id'])
        task = self.tasks.get(request.match_info['id'])
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return json_response({'ok': True})

    async def close(self):
        tasks = list(self.tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
