"""Own the worker process, its control pipe, and the lifetime of each performance run."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

from pybench.progress import ProgressTotals
from pybench.engine_latency import engine_monitor
from pybench.telemetry import utc_now
from pybench.vllm_cache import CacheMeter
from . import ROOT
from .admission import RunSlot
from .http import ApiError
from .storage import Store


@dataclass
class ActiveRun:
    totals: ProgressTotals = field(default_factory=ProgressTotals)
    task: asyncio.Task | None = None
    process: asyncio.subprocess.Process | None = None
    cancel_reason: str | None = None
    finished_at: str | None = None
    error: str | None = None
    stop_requested: bool = False
    config_sent: bool = False
    admission_closed: asyncio.Event = field(default_factory=asyncio.Event)

    def cancel(self, reason):
        if self.finished_at:
            return
        self.cancel_reason = reason
        if self.process is not None and self.process.returncode is None:
            try:
                self.process.terminate()
            except ProcessLookupError:
                pass

    async def stop_admission(self):
        self.stop_requested = True
        if self.config_sent:
            self.process.stdin.close()  # EOF closes the worker's admission gate.
        await self.admission_closed.wait()


def worker_config(run, target, key, dataset, price, root):
    settings = {field: run[field] for field in
                ("mode", "request_rate", "concurrency", "request_count", "max_tokens", "seed", "max_input_tokens",
                 "unit_count", "min_input_tokens", "request_timeout", "turn_delay_ms", "ignore_eos",
                 "truncate_ratio", "force_close", "duration_s", "drain_timeout_s")}
    settings["include_usage"] = bool(run["include_usage"])
    if dataset['kind'] == 'public:agentx':
        settings.update(qps_scope=json.loads(run['dataset_snapshot']).get('qps_scope', 'session'),
                        max_active_sessions=run['max_active_sessions'], max_inflight_requests=run['max_inflight_requests'])
    if run['chat_template_kwargs'] is not None:
        settings["chat_template_kwargs"] = json.loads(run["chat_template_kwargs"])
    source = {"kind": dataset["kind"], "sha256": dataset.get("sha256"), "root": str(root)}
    if "selected" in dataset:
        source["selected"] = dataset["selected"]
    return {"target": {"base_url": target["base_url"], "model": target["model"], "api_key": key or None,
                       "endpoint_url": target.get('endpoint_url'), "protocol": target.get('protocol')},
            "run": settings, "dataset": source, "price": price}


async def stderr_tail(stream):
    tail = ""
    while chunk := await stream.read(4096):
        tail = (tail + chunk.decode("utf-8", errors="replace"))[-1000:]
    return tail


@asynccontextmanager
async def cache_monitor(store, root, run):
    meter = await CacheMeter.prepare(store.db, root, run)
    if not meter or meter.base is None:
        yield
        return
    poll = asyncio.create_task(meter.poll())
    try:
        yield
    finally:
        poll.cancel()
        await asyncio.gather(poll, return_exceptions=True)
        await meter.sample(final=True)


class Supervisor:
    def __init__(self, store: Store, root: Path, credentials, slot: RunSlot):
        self.store, self.root = store, root
        self.credentials, self.slot = credentials, slot
        self.active: dict[str, ActiveRun] = {}

    def start(self, run, target, price, dataset):
        self.store.insert("runs", run)
        active = ActiveRun()
        self.active[run["id"]] = active
        active.task = self.slot.launch(self.execute(run, target, price, dataset, active))

    def record_sample(self, sample):
        self.store.insert("samples", sample)
        if active := self.active.get(sample["run_id"]):
            active.totals.record(sample)

    def record_event(self, ident, active, event):
        kind = event["type"]
        if kind == "start":
            self.store.update_run(ident, started_at=event["started_at"])
        elif kind == "sample":
            self.record_sample({**event["sample"], "run_id": ident})
        elif kind == "tick":
            point = event["point"]
            self.store.db.execute("INSERT INTO run_timeline (run_id,seq,data_json) VALUES (?,?,?)",
                                  (ident, point["seq"], json.dumps(point, ensure_ascii=False)))
        elif kind == "admission_stopped":
            self.store.update_run(ident, **{k:event[k] for k in
                                  ("admission_stopped_at", "stop_reason", "measurement_duration_s", "inflight_at_stop")})
            active.admission_closed.set()
        elif kind == "close_control":
            active.process.stdin.close()
        elif kind == "done":
            active.finished_at = event["finished_at"]
            self.store.update_run(ident, **{k:event[k] for k in
                                  ("drain_duration_s", "drain_timed_out", "abandoned_requests")})
            if event["drain_timed_out"]:
                active.error = f"收尾超时，{event['abandoned_requests']} 个在途请求未完成"
        elif kind == "error":
            active.error = event["error"]

    async def communicate(self, ident, active, config):
        process = await asyncio.create_subprocess_exec(
            sys.executable, "-m", "pybench.runner", "--managed", cwd=ROOT,
            stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            limit=1024 * 1024, env={**os.environ, "PYTHONUTF8": "1"},
            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        active.process = process
        stderr_task = asyncio.create_task(stderr_tail(process.stderr))
        try:
            if active.cancel_reason:
                process.terminate()
            else:
                config["stop_before_start"] = active.stop_requested
                process.stdin.write(json.dumps(config, ensure_ascii=False).encode("utf-8") + b"\n")
                active.config_sent = True
                await process.stdin.drain()
                if active.stop_requested:
                    process.stdin.close()
            async for line in process.stdout:
                try:
                    self.record_event(ident, active, json.loads(line))
                except (ValueError, KeyError, sqlite3.Error) as exc:
                    active.error = f"Python 结果无法处理：{exc}"
            await process.wait()
        finally:
            process.stdin.close()
            if process.returncode is None:
                process.kill()
                await process.wait()
            stderr = await stderr_task
        if process.returncode != 0 or not active.finished_at:
            active.error = active.error or stderr or "Python 测试进程异常退出"

    async def execute(self, run, target, price, dataset, active):
        ident = run["id"]
        key = self.credentials.get(target["id"], "")
        try:
            async with cache_monitor(self.store, self.root, run), engine_monitor(self.store, self.root, run):
                await self.communicate(ident, active, worker_config(run, target, key, dataset, price, self.root))
        except Exception as exc:
            active.error = str(exc)
        finally:
            try:
                message = active.error
                if message and key:
                    message = message.replace(key, "[REDACTED]")
                status = "cancelled" if active.cancel_reason else "error" if message else "completed"
                self.store.update_run(ident, status=status, finished_at=active.finished_at or utc_now(),
                                      error=message[:400] if message and not active.cancel_reason else None)
                if active.cancel_reason:
                    self.store.update_run(ident, stop_reason=active.cancel_reason)
                elif message:
                    self.store.db.execute("UPDATE runs SET stop_reason=COALESCE(stop_reason,'execution_error') WHERE id=?", (ident,))
            finally:
                active.admission_closed.set()
                self.active.pop(ident, None)

    async def stop_admission(self, ident):
        if active := self.active.get(ident):
            await active.stop_admission()
        return self.store.read_run(ident)["stop_reason"]

    def cancel(self, ident):
        active = self.active.get(ident)
        if active is None:
            raise ApiError("运行中的测试不存在", 404)
        active.cancel("user_cancelled")

    async def close(self):
        runs = list(self.active.values())
        for run in runs:
            run.cancel("server_shutdown")
        await asyncio.gather(*(r.task for r in runs), return_exceptions=True)
