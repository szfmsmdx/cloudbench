"""Build the local console: HTTP resources share one SQLite store and one benchmark slot."""
import os
from pathlib import Path

from aiohttp import web

from pybench.quality import Quality
from pybench.secrets import CredentialStore
from pybench.vllm_cache import target_cache_config
from pybench.workloads import available_datasets, dataset_entry
from . import ROOT
from .admission import prepare_run, requested_full_baseline, RunSlot
from .agentx import AgentX
from .http import ApiError, body_json, errors, json_response
from .reports import Reports
from .storage import Store
from .supervisor import Supervisor
from .targets import Targets


class CloudBench:
    def __init__(self, data_dir: Path, root: Path = ROOT):
        self.root = root.resolve()
        self.store = Store(data_dir)
        key_path = Path(os.environ.get("CLOUDBENCH_MASTER_KEY_FILE", data_dir / "secrets/master.key")).absolute()
        try:
            self.credential_store = CredentialStore(self.store.db, key_path)
            self.store.recover_quality()
        except Exception:
            self.store.db.close()
            raise
        self.credentials = self.credential_store.loaded
        self.slot = RunSlot()
        self.targets = Targets(self.store, self.credential_store)
        self.supervisor = Supervisor(self.store, self.root, self.credentials, self.slot)
        self.reports = Reports(self.store, self.supervisor.active)
        self.quality = Quality(self.store, self.root, self.credentials, self.slot)
        self.agentx = AgentX(self.store, data_dir, self.credentials, self.slot)
        # Existing Python integrations can still seed/query a local CloudBench directly.
        self.db = self.store.db
        self.active = self.supervisor.active
        self.read_run, self.samples, self.timeline = self.store.read_run, self.store.samples, self.store.timeline
        self.rows, self.one = self.store.rows, self.store.one

        self.app = web.Application(middlewares=[errors], client_max_size=1_000_000)
        self.app.add_routes([
            web.get("/api/state", self.state), web.post("/api/targets", self.targets.create_target),
            *self.agentx.routes(),
            web.get('/api/quality', self.quality.list_runs), web.post('/api/quality', self.quality.create),
            web.get('/api/quality/{id}', self.quality.get),
            web.get('/api/quality/{id}/export', self.quality.export),
            web.post('/api/quality/{id}/cancel', self.quality.cancel),
            web.post("/api/targets/{id}/connect", self.targets.reconnect_target),
            web.post("/api/targets/{id}/key", self.targets.set_key), web.delete("/api/targets/{id}", self.targets.delete_target),
            web.delete('/api/targets/{id}/key', self.targets.clear_key),
            web.post("/api/prices", self.targets.create_price), web.post("/api/runs", self.create_run),
            web.get("/api/runs/{id}/progress", self.reports.get_progress),
            web.get("/api/runs/{id}", self.reports.get_run), web.post("/api/runs/{id}/cancel", self.cancel_run),
            web.post("/api/runs/{id}/stop", self.stop_admission),
            web.get("/api/runs/{id}/{kind:summary|samples|timeline}.csv", self.reports.download_csv),
            web.get("/", self.index), web.static("/", self.root / "public", follow_symlinks=False),
        ])
        self.app.on_cleanup.append(self.close)

    def insert(self, table, record):
        if table == "samples":
            self.supervisor.record_sample(record)
        else:
            self.store.insert(table, record)

    def datasets(self):
        return available_datasets(self.root)

    async def index(self, request: web.Request) -> web.FileResponse:
        return web.FileResponse(self.root / "public" / "index.html")

    async def state(self, request: web.Request) -> web.Response:
        targets = [{**target, "has_key": target["id"] in self.credentials}
                   for target in self.store.rows("SELECT * FROM targets ORDER BY created_at DESC")]
        return json_response({"targets": targets, "prices": self.store.rows("SELECT * FROM prices ORDER BY created_at DESC"),
                              "datasets": self.datasets(), "runs": self.store.rows("SELECT id,target_name,model,dataset_name,mode,request_rate,status,started_at,finished_at,request_count FROM runs ORDER BY started_at DESC LIMIT 30")})

    async def create_run(self, request):
        self.slot.check()
        body = await body_json(request)
        with self.slot.reserve():
            target = self.store.target(body.get("target_id"))
            if target is None:
                raise ApiError("目标不存在", 404)
            if not target.get("endpoint_url"):
                if (requested_full_baseline(body) or
                        target_cache_config(self.root, target["id"]).get("require_full_baseline")):
                    raise ApiError("此测试要求完整缓存基线。请先在模型端点页点击「重新连接」验证端点，再创建测试。")
                await self.targets.verify_target(target)
            price = self.store.price(body.get("price_id"))
            dataset = dataset_entry(self.root, body.get("dataset_id"))
            if dataset is None:
                raise ApiError("请选择有效数据集")
            if not dataset.get("ready", True):
                raise ApiError("数据集尚未准备，见 README 中的数据准备命令")
            run, dataset = await prepare_run(body, self.root, target, price, dataset)
            self.supervisor.start(run, target, price, dataset)
        return json_response({"id": run["id"]}, 202)

    async def stop_admission(self, request):
        reason = await self.supervisor.stop_admission(request.match_info["id"])
        return json_response({"ok": True, "stop_reason": reason})

    async def cancel_run(self, request):
        self.supervisor.cancel(request.match_info["id"])
        return json_response({"ok": True})

    async def close(self, app):
        await self.agentx.close()
        await self.quality.close()
        await self.supervisor.close()
        self.credentials.clear()
        self.store.db.close()


def create_app(data_dir: Path | None = None, root: Path = ROOT) -> web.Application:
    directory = data_dir or Path(os.environ.get("CLOUDBENCH_DATA_DIR", ROOT / "data")).resolve()
    return CloudBench(directory, root).app
