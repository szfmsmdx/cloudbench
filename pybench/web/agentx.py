"""Run the standalone AgentX Harness without using the legacy replay worker."""
import asyncio
from contextlib import asynccontextmanager
from dataclasses import dataclass
import errno
import json
import math
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit
from uuid import uuid4

from aiohttp import web

from pybench.agentx_metrics import latency_metrics, server_telemetry
from pybench.telemetry import utc_now
from .agentx_archive import ARTIFACTS, CHUNK, MAX_UPLOAD, pack_archive, unpack_archive
from .http import ApiError, body_json, json_response, number, required_string


DATASETS = {
    "full": "semianalysis_cc_traces_weka_062126",
    "256k": "semianalysis_cc_traces_weka_062126_256k",
}
KEY_ENV = "CLOUDBENCH_AGENTX_TARGET_KEY"
ACTIVE = {"running", "stopping"}


def metrics_urls(value):
    if not isinstance(value, str) or len(value) > 4096:
        raise ApiError("服务端指标地址须为 HTTP(S) URL，每行一个")
    urls = list(dict.fromkeys(value.split()))
    if len(urls) > 16:
        raise ApiError("每次最多采集 16 个服务端指标地址")
    for url in urls:
        try:
            parsed = urlsplit(url)
            if (parsed.scheme in {"http", "https"} and parsed.hostname and
                    parsed.username is None and parsed.password is None and
                    not parsed.query and not parsed.fragment and
                    (parsed.port is None or parsed.port > 0)):
                continue
        except ValueError:
            pass
        raise ApiError("服务端指标地址须为 HTTP(S) URL，不能包含凭据、查询参数或片段")
    normalized = (url.rstrip("/") for url in urls)
    return list(dict.fromkeys(url if url.endswith("/metrics") else url + "/metrics" for url in normalized))


def options(body):
    smoke = body.get("profile") == "smoke"
    if body.get("profile") not in ("smoke", "standard"):
        raise ApiError("请选择正式回放或流程试跑")
    if body.get("dataset") not in tuple(DATASETS):
        raise ApiError("请选择有效的 AgentX 轨迹")
    tokenizer = required_string(body.get("tokenizer"), "Tokenizer")
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", tokenizer, re.ASCII):
        raise ApiError("Tokenizer 请填写 Hugging Face 仓库名，例如 Qwen/Qwen3.5-4B")
    concurrency = number(body.get("concurrency"), "活跃会话树数", 1, 8 if smoke else 256, True)
    context = body.get("max_context_length")
    return dict(profile=body["profile"], dataset=body["dataset"], tokenizer=tokenizer,
                concurrency=concurrency,
                duration_s=number(body.get("duration_s"), "正式发压时长", 10 if smoke else 900,
                                  300 if smoke else 86400, True),
                seed=number(body.get("seed", 42), "随机种子", 0, 4294967295, True),
                server_metrics_urls=metrics_urls(body.get("server_metrics_urls", "")),
                max_context_length=number(context, "服务上下文上限", 1024, 4194304, True)
                if context not in (None, "") else None)


def command(executable, run, endpoint, directory, key):
    url = urlsplit(endpoint)
    args = [executable, "profile", "--url", f"{url.scheme}://{url.netloc}", "--endpoint", url.path,
            "--model=" + run["model"], "--tokenizer=" + run["tokenizer"],
            "--public-dataset", DATASETS[run["dataset"]], "--concurrency", str(run["concurrency"]),
            "--benchmark-duration", str(run["duration_s"]), "--random-seed", str(run["seed"]),
            "--use-server-token-count", "--output-artifact-dir", str(directory), "--ui", "simple",
            "--server-metrics-formats", "json", "csv", "jsonl"]
    if run.get("server_metrics_urls"):
        args.extend(["--server-metrics", *run["server_metrics_urls"]])
    if run["max_context_length"] is not None:
        args.extend(["--max-context-length", str(run["max_context_length"])])
    if run["profile"] == "smoke":
        args.extend(["--unsafe-override", "--num-dataset-entries", "8", "--warmup-requests-per-lane", "1"])
    if key:
        args.extend(["--api-key", "${" + KEY_ENV + "}"])
    return args


@dataclass
class Job:
    run: dict
    task: asyncio.Task | None = None
    process: asyncio.subprocess.Process | None = None
    stop: asyncio.Event | None = None


class AgentX:
    def __init__(self, store, data_dir, credentials, slot):
        self.db, self.directory, self.credentials, self.slot = store.db, data_dir / "agentx-harness", credentials, slot
        self.active: Job | None = None
        self.archive_slot = asyncio.Lock()
        self.executable = os.environ.get("CLOUDBENCH_AGENTX_BIN", "agentx")
        self.db.execute("CREATE TABLE IF NOT EXISTS agentx_harness_runs (id TEXT PRIMARY KEY, data_json TEXT NOT NULL)")
        for record in self.db.execute("SELECT data_json FROM agentx_harness_runs").fetchall():
            run = json.loads(record[0])
            if run["status"] in ACTIVE:
                run.update(status="error", finished_at=utc_now(), error="CloudBench 已重启，运行中断。")
                self.save(run)

    def routes(self):
        return [web.get("/api/agentx", self.list_runs), web.post("/api/agentx", self.create),
                web.post("/api/agentx/import", self.import_archive),
                web.get("/api/agentx/{id}/archive", self.export_archive, allow_head=False),
                web.get("/api/agentx/{id}", self.get), web.post("/api/agentx/{id}/stop", self.stop),
                web.get("/api/agentx/{id}/artifacts/{name}", self.download)]

    def save(self, run):
        self.db.execute("INSERT INTO agentx_harness_runs VALUES (?, ?) "
                        "ON CONFLICT(id) DO UPDATE SET data_json=excluded.data_json",
                        (run["id"], json.dumps(run, ensure_ascii=False)))

    def read(self, ident):
        row = self.db.execute("SELECT data_json FROM agentx_harness_runs WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise ApiError("AgentX 测试不存在", 404)
        return json.loads(row[0])

    def file(self, run, name):
        return self.directory / run["id"] / ARTIFACTS[name]

    async def list_runs(self, request):
        try:
            self.slot.check()
            busy = False
        except ApiError:
            busy = True
        runs = [json.loads(r[0]) for r in self.db.execute(
            "SELECT data_json FROM agentx_harness_runs ORDER BY rowid DESC LIMIT 30")]
        return json_response({"ready": bool(shutil.which(self.executable)), "busy": busy,
                              "runs": runs, "active_id": self.active.run["id"] if self.active else None})

    async def get(self, request):
        run = self.read(request.match_info["id"])
        files = {name: self.file(run, name) for name in ARTIFACTS}
        tail = ""
        if files["log"].is_file():
            with files["log"].open("rb") as stream:
                stream.seek(max(0, files["log"].stat().st_size - 12000))
                tail = stream.read(12000).decode("utf-8", "replace")
        return json_response({**run, "log_tail": tail,
                              "artifacts": [k for k, p in files.items() if p.is_file() and run["status"] not in ACTIVE]})

    async def download(self, request):
        run = self.read(request.match_info["id"])
        name = request.match_info["name"]
        if name not in ARTIFACTS or run["status"] in ACTIVE:
            raise ApiError("产物尚不可下载", 404)
        path = self.file(run, name)
        if not path.is_file():
            raise ApiError("Harness 没有导出这项产物", 404)
        return web.FileResponse(path, headers={"Content-Disposition": f'attachment; filename="{path.name}"',
                                               "Cache-Control": "no-store"})

    @asynccontextmanager
    async def archive_workspace(self):
        if self.archive_slot.locked():
            raise ApiError("已有 AgentX 导入或导出正在进行，请稍后再试", 409)
        async with self.archive_slot:
            try:
                self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
                with TemporaryDirectory(prefix=".archive-", dir=self.directory) as folder:
                    yield Path(folder)
            except OSError as exc:
                if exc.errno == errno.ENOSPC:
                    raise ApiError("AgentX 存储空间不足", 507) from None
                raise

    async def import_archive(self, request):
        if (request.content_type != "application/zip"
                or request.headers.get("Content-Encoding", "identity") != "identity"):
            raise ApiError("请选择 CloudBench AgentX 的 ZIP 导入包", 415)
        if request.content_length is not None and request.content_length > MAX_UPLOAD:
            raise ApiError("AgentX 导入包不能超过 1 GiB", 413)
        async with self.archive_workspace() as workspace:
            source, files = workspace / "upload.zip", workspace / "files"
            received = 0
            with source.open("xb") as stream:
                async for chunk in request.content.iter_chunked(CHUNK):
                    received += len(chunk)
                    if received > MAX_UPLOAD:
                        raise ApiError("AgentX 导入包不能超过 1 GiB", 413)
                    stream.write(chunk)
            run = await archive_io(unpack_archive, source, files)
            imported = self.publish_archive(run, files)
        return json_response({"id": run["id"], "imported": imported}, 201 if imported else 200)

    def publish_archive(self, run, files):
        ident = run["id"]
        target = self.directory / ident
        moved = False
        try:
            with self.db:
                self.db.execute("BEGIN IMMEDIATE")
                if self.db.execute("SELECT 1 FROM agentx_harness_runs WHERE id=?", (ident,)).fetchone():
                    return False
                if target.exists():
                    raise ApiError("该 Run ID 已有产物目录，未覆盖原文件", 409)
                files.rename(target)
                moved = True
                self.db.execute("INSERT INTO agentx_harness_runs (id,data_json) VALUES (?,?)",
                                (ident, json.dumps(run, ensure_ascii=False, allow_nan=False)))
        except Exception:
            if moved:
                target.rename(files)
            raise
        return True

    async def export_archive(self, request):
        run = self.read(request.match_info["id"])
        if run["status"] != "completed":
            raise ApiError("只有已完成的记录可以下载导入包", 409)
        async with self.archive_workspace() as workspace:
            package = workspace / "record.zip"
            await archive_io(pack_archive, package, self.directory / run["id"], run)
            response = web.StreamResponse(headers={
                "Content-Type": "application/zip", "Content-Length": str(package.stat().st_size),
                "Content-Disposition": f'attachment; filename="cloudbench-agentx-{run["id"]}.zip"',
                "Cache-Control": "no-store",
            })
            await response.prepare(request)
            with package.open("rb") as stream:
                while chunk := stream.read(CHUNK):
                    await response.write(chunk)
            await response.write_eof()
            return response

    async def create(self, request):
        body = await body_json(request)
        with self.slot.reserve():
            executable = shutil.which(self.executable)
            if not executable:
                raise ApiError("服务器尚未安装 AgentX Harness", 503)
            target = self.db.execute("SELECT * FROM targets WHERE id=?", (required_string(body.get("target_id"), "模型端点"),)).fetchone()
            if target is None:
                raise ApiError("模型端点不存在", 404)
            endpoint = target["endpoint_url"]
            if target["protocol"] != "openai" or not endpoint:
                raise ApiError("请在模型端点页连接并验证 OpenAI Chat Completions 端点")
            url = urlsplit(endpoint)
            if (url.scheme not in {"http", "https"} or not url.hostname or url.username or
                    url.password or url.query or url.fragment or not url.path.endswith("/chat/completions")):
                raise ApiError("AgentX 需要不含查询参数的 Chat Completions 地址")
            run = dict(**options(body), id=str(uuid4()), status="running", started_at=utc_now(), finished_at=None,
                       target_id=target["id"], target_name=target["name"], model=target["model"], error=None)
            folder = self.directory / run["id"]
            folder.mkdir(parents=True)
            job = Job(run, stop=asyncio.Event())
            self.save(run)
            self.active = job
            job.task = self.slot.launch(self.execute(job, executable, endpoint, folder,
                                                     self.credentials.get(target["id"], "")))
        return json_response({"id": run["id"]}, 202)

    async def stop(self, request):
        if not self.active or self.active.run["id"] != request.match_info["id"]:
            raise ApiError("没有正在运行的该项 AgentX 测试", 404)
        self.active.run["status"] = "stopping"
        self.save(self.active.run)
        self.active.stop.set()
        return json_response({"ok": True}, 202)

    async def execute(self, job, executable, endpoint, folder, key):
        run = job.run
        secret = key.encode()
        env = dict(os.environ)
        env.pop(KEY_ENV, None)
        if key:
            env[KEY_ENV] = key
        env.update(PYTHONUNBUFFERED="1", NO_COLOR="1")
        stopper = None
        try:
            if job.stop.is_set():
                return
            launch = {"start_new_session": True} if os.name != "nt" else {
                "creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
            job.process = await asyncio.create_subprocess_exec(
                *command(executable, run, endpoint, folder, key),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT, env=env, limit=1024 * 1024, **launch)
            stopper = asyncio.create_task(self.wait_for_stop(job))
            with (folder / ARTIFACTS["log"]).open("wb") as log:
                async for line in job.process.stdout:
                    log.write(line.replace(secret, b"[REDACTED]") if secret else line)
                    log.flush()
            run["exit_code"] = await job.process.wait()
            report = self.file(run, "summary")
            if report.is_file():
                run.update(read_summary(report))
            source = self.file(run, "server_metrics")
            if source.is_file():
                try:
                    expected = run["server_metrics_urls"]
                    run["cache_phases"] = await asyncio.to_thread(
                        server_telemetry, source, run["model"], self.file(run, "cache_timeline"), expected)
                    observed = run["cache_phases"].get("profiling", {}).get("endpoints", 0)
                    if expected and observed < len(expected):
                        run["cache_warning"] = f"正式阶段仅采到 {observed}/{len(expected)} 个指定端点，不代表整组。"
                except (OSError, ValueError, TypeError, AttributeError, OverflowError):
                    run["cache_warning"] = "无法读取服务端指标，原始导出仍可下载。"
            if not job.stop.is_set():
                if run["exit_code"]:
                    run.update(status="error", error=f"Harness 退出（代码 {run['exit_code']}），请查看运行日志。")
                elif not report.is_file():
                    run.update(status="error", error="Harness 未导出汇总，请查看运行日志。")
                else:
                    run["status"] = "completed"
        except Exception as exc:
            message = str(exc)
            run.update(status="error", error=(message.replace(key, "[REDACTED]") if key else message)[:400])
        finally:
            if stopper:
                stopper.cancel()
                await asyncio.gather(stopper, return_exceptions=True)
            if job.process and job.process.returncode is None:
                await kill_group(job.process)
                await job.process.wait()
            if job.stop.is_set():
                run.update(status="cancelled", submission_valid=False)
            run["finished_at"] = utc_now()
            self.save(run)
            self.active = None

    async def wait_for_stop(self, job):
        await job.stop.wait()
        process = job.process
        if process.returncode is not None:
            return
        try:
            if os.name == "nt":
                process.send_signal(signal.CTRL_BREAK_EVENT)
            else:
                os.killpg(process.pid, signal.SIGINT)
            await asyncio.wait_for(process.wait(), 30)
        except (asyncio.TimeoutError, OSError):
            await kill_group(process)

    async def close(self):
        if self.active:
            self.active.stop.set()
            await self.active.task


async def kill_group(process):
    if process.returncode is not None:
        return
    if os.name == "nt":
        killer = await asyncio.create_subprocess_exec("taskkill", "/PID", str(process.pid), "/T", "/F",
                                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                                      creationflags=subprocess.CREATE_NO_WINDOW)
        await killer.wait()
    else:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


async def archive_io(function, *args):
    # Let the file operation finish before its temporary directory is removed on cancellation.
    task = asyncio.create_task(asyncio.to_thread(function, *args))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.gather(task, return_exceptions=True)
        raise


def read_summary(path: Path):
    result = json.loads(path.read_text(encoding="utf-8"))
    metadata = result.get("metadata") or {}
    metrics = result.get("metrics") or result
    fields = {"request_count": "avg", "request_throughput": "avg", "output_token_throughput": "avg",
              "time_to_first_token": "p50", "inter_token_latency": "p50"}
    values = {}
    for key, stat in fields.items():
        value = metrics.get(key)
        value = value.get(stat) if isinstance(value, dict) else value
        if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value):
            values[key] = value
    latency, interactivity = latency_metrics(metrics)
    return {"metrics": values, "latency": latency, "interactivity_p90": interactivity,
            "harness_version": result.get("aiperf_version"),
            "submission_valid": metadata.get("submission_valid"),
            "invalid_reasons": metadata.get("submission_invalid_reasons") or []}
