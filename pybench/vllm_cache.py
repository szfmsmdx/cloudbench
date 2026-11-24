"""Per-run prefix-cache token deltas from a dedicated model endpoint."""
import asyncio
from decimal import Decimal, InvalidOperation
import json
import re
from pathlib import Path

import aiohttp

DEVICE_FIELDS = {'hits_total', 'queries_total'}
HOST_SERIES = 'vllm:prompt_tokens_cached_by_source_total'
SERIES = {
    'vllm:prefix_cache_hits_total': 'hits_total',
    'vllm:prefix_cache_queries_total': 'queries_total',
    'vllm:external_prefix_cache_queries_total': 'external_queries',
    HOST_SERIES: 'host_hits',
}


def decode(text, model, ranks):
    values = {}
    for line in text.splitlines():
        metric, sep, tail = line.partition('{')
        if not sep or metric not in SERIES:
            continue
        labels, sample = tail.split('}', 1)
        tags = dict(re.findall(r'(\w+)="([^"]*)"', labels))
        if tags.get('model_name') != model or (metric == HOST_SERIES and tags.get('source') != 'host'):
            continue
        try:
            value = Decimal(sample.split()[0])
        except (IndexError, InvalidOperation):
            continue
        key = (tags['engine'], SERIES[metric])
        if key in values:
            return None
        if value.is_finite() and value >= 0 and value == value.to_integral_value():
            values[key] = int(value)
    ids = {engine for engine, field in values if field in DEVICE_FIELDS}
    if len(ids) != ranks or any((engine, field) not in values for engine in ids for field in DEVICE_FIELDS):
        return None
    return {k: v for k, v in values.items() if k[0] in ids}


class CacheMeter:
    def __init__(self, db, run, config):
        self.db, self.run, self.config = db, run, config
        self.base = self.previous = None
        self.reset = False
        self.invalid_fields = set()

    @classmethod
    def for_run(cls, db, root, run):
        path = Path(root)/'data'/'dedicated-vllm-metrics.json'
        if not path.is_file(): return None
        config = json.loads(path.read_text()).get(run['target_id'])
        return cls(db,run,config) if config else None

    async def read(self):
        try:
            async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60, connect=3)) as session:
                async with session.get(self.config['url']) as resp:
                    resp.raise_for_status()
                    return decode(await resp.text(),self.run['model'],self.config['ranks'])
        except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, KeyError):
            return None

    async def start(self):
        self.base = await self.read()
        if self.base is not None:
            self.previous = dict(self.base)
            self.engines = {engine for engine, field in self.base if field in DEVICE_FIELDS}

    def save(self, hits=None, queries=None, host_hits=None, external_queries=None):
        self.db.execute('UPDATE runs SET engine_cache_hits=?,engine_cache_queries=?,'
                        'engine_cache_host_hits=?,engine_cache_external_queries=? WHERE id=?',
                        (hits, queries, host_hits, external_queries, self.run['id']))

    async def sample(self, *, final=False):
        if self.base is None or self.reset: return
        now = await self.read()
        if now is None:
            if final:
                self.save()
            return
        self.invalid_fields.update(field for (engine, field), n in now.items()
                                   if n < self.previous.get((engine, field), n))
        if (self.engines != {engine for engine, field in now if field in DEVICE_FIELDS}
                or self.invalid_fields & DEVICE_FIELDS):
            self.reset = True
            self.save()
            return
        self.previous.update(now)

        def delta(field):
            keys = [(engine, field) for engine in self.engines]
            if field in self.invalid_fields or any(k not in self.base or k not in now for k in keys):
                return None
            return sum(now[k] - self.base[k] for k in keys)

        hits, queries = delta('hits_total'), delta('queries_total')
        host_hits, external_queries = delta('host_hits'), delta('external_queries')
        if hits > queries:
            self.save()
            return
        if host_hits is not None and (hits + host_hits > queries or
                                     (external_queries is not None and host_hits > external_queries)):
            host_hits = None
        self.save(hits, queries, host_hits, external_queries)

    async def poll(self):
        while True:
            await asyncio.sleep(5)
            await self.sample()
