"""Run results: bounded live updates, exact final aggregates, and exports."""
import asyncio
import json
import os
from urllib.parse import urlsplit

import aiohttp
from aiohttp import web

from pybench.results import SAMPLE_COLUMNS, TIMELINE_COLUMNS, csv_bytes, export_csv, summarize
from .http import json_response, number
from .storage import Store


class Reports:
    def __init__(self, store: Store, active_runs):
        self.store = store
        self.active = active_runs

    async def get_run(self, request: web.Request) -> web.Response:
        run = self.store.read_run(request.match_info["id"])
        samples = self.store.samples(run["id"])
        public_samples = [{k: v for k, v in sample.items() if k != "itl_gaps_json"} for sample in samples]
        return json_response({"run": {key: value for key, value in run.items() if key != "prompt"}, "samples": public_samples,
                              "timeline": self.store.timeline(run["id"]), "summary": summarize(run, samples),
                              'gpu_metrics': await self.gpu_metrics(run)})

    async def get_progress(self, request: web.Request) -> web.Response:
        run = self.store.read_run(request.match_info['id'])
        ident = run['id']

        def cursor(key):
            value = request.query.get(key)
            return None if value is None else number(value, key, 0, 2**53-1, True)

        fields = ','.join(['id', *(k for k in SAMPLE_COLUMNS if k != 'schema_version')])
        samples, sample_cursor = self.store.page(ident, 'samples', 'rowid', fields, cursor('after_sample'), 40)
        ticks, tick_cursor = self.store.page(ident, 'run_timeline', 'seq', 'data_json', cursor('after_tick'), 120)
        active = self.active.get(ident)
        totals = active.totals if active else self.store.progress_totals(ident)
        return json_response({'run': {k: v for k, v in run.items() if k != 'prompt'},
                              'summary': totals.summary(run), 'samples': samples,
                              'timeline': [json.loads(row['data_json']) for row in ticks],
                              'cursors': {'sample': sample_cursor, 'tick': tick_cursor},
                              'gpu_metrics': await self.gpu_metrics(run)})

    async def gpu_metrics(self, run):
        gpu_metrics = []
        monitor_host = os.environ.get('CLOUDBENCH_GPU_MONITOR_HOST')
        if run['status'] == 'running' and monitor_host and urlsplit(run['base_url']).hostname == monitor_host:
            try:
                async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=2)) as session:
                    async with session.get('http://127.0.0.1:9090/api/v1/query',
                            params={'query': '{__name__=~"cloudbench_gpu_.*"}'}) as response:
                        gpu_metrics = (await response.json())['data']['result']
            except (aiohttp.ClientError, asyncio.TimeoutError, KeyError, ValueError):
                pass
        return gpu_metrics

    async def download_csv(self, request: web.Request) -> web.Response:
        run_id, kind = request.match_info["id"], request.match_info["kind"]
        run = self.store.read_run(run_id)
        if kind == "timeline":
            content = csv_bytes([{"run_id": run_id, **p} for p in self.store.timeline(run_id)], TIMELINE_COLUMNS)
        else:
            content = export_csv(run, self.store.samples(run_id), kind)
        return web.Response(body=content, content_type="text/csv", charset="utf-8",
                            headers={"Content-Disposition": f'attachment; filename="cloudbench-{run_id}-{kind}.csv"', "Cache-Control": "no-store"})
