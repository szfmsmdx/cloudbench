"""Per-run prefix-cache token deltas from a dedicated model endpoint."""
import asyncio
import json
import re
from pathlib import Path

import aiohttp

PREFIX = 'vllm:prefix_cache_'

def decode(text, model, ranks):
    values = {}
    for line in text.splitlines():
        if not line.startswith((PREFIX+'hits_total{', PREFIX+'queries_total{')):
            continue
        metric, tail = line.split('{', 1)
        labels, sample = tail.split('}', 1)
        tags = dict(re.findall(r'(\w+)="([^"]*)"', labels))
        if tags.get('model_name') == model:
            values[tags['engine'],metric[len(PREFIX):]] = int(float(sample.split()[0]))
    ids = {i for i,k in values}
    if len(ids) != ranks or any((i,k) not in values for i in ids for k in ('hits_total','queries_total')):
        return None
    return values


class CacheMeter:
    def __init__(self, db, run, config):
        self.db, self.run, self.config = db, run, config
        self.base = self.previous = None
        self.reset = False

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
        self.base = self.previous = await self.read()

    async def sample(self):
        if self.base is None or self.reset: return
        now = await self.read()
        if now is None: return
        if now.keys()!=self.base.keys() or any(now[k]<self.previous[k] for k in now):
            self.reset = True
            self.db.execute('UPDATE runs SET engine_cache_hits=NULL,engine_cache_queries=NULL WHERE id=?',(self.run['id'],))
            return
        self.previous = now
        hits,queries = [sum(n-self.base[k] for k,n in now.items() if k[1]==name) for name in ('hits_total','queries_total')]
        if 0 <= hits <= queries:
            self.db.execute('UPDATE runs SET engine_cache_hits=?,engine_cache_queries=? WHERE id=?',(hits,queries,self.run['id']))

    async def poll(self):
        while True:
            await asyncio.sleep(5)
            await self.sample()
