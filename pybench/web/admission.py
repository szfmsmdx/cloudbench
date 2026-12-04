"""Resolve one performance request into its persisted settings and frozen workload."""
import asyncio
from contextlib import contextmanager
import json
from pathlib import Path
import uuid

from pybench.datasets import TRUNCATE_RATIO, eligible_count
from pybench.protocols import effective_generation
from pybench.telemetry import utc_now
from pybench.workloads import select_for_run, turn_count
from .http import ApiError, nullable_price, number, required_string


class RunSlot:
    """Quality evaluations, dataset preparation, and performance runs share one slot."""
    def __init__(self):
        self.preparing = False
        self.task = None

    def check(self):
        if self.preparing or (self.task is not None and not self.task.done()):
            raise ApiError("已有测试正在准备或运行，请等待或取消", 409)

    @contextmanager
    def reserve(self):
        self.check()
        self.preparing = True
        try:
            yield
        finally:
            self.preparing = False

    def launch(self, coroutine):
        self.task = asyncio.create_task(coroutine)
        return self.task


def traffic_settings(body, agentx):
    mode = body.get("mode")
    if mode not in {"sync", "async"}:
        raise ApiError("请选择同步或异步模式")
    qps = number(body.get("request_rate"), "目标 QPS", 0, 1000) if mode == "async" else None
    agentx_qps_scope = body.get('agentx_qps_scope') or 'session'
    if agentx and agentx_qps_scope not in ('session', 'request'):
        raise ApiError('请选择 AgentX 会话树或请求 QPS')
    if mode == "async" and body.get("arrival_pattern") not in {None, "", "fixed", "burst"}:
        raise ApiError("当前仅支持固定间隔或 QPS=0 突发模式")
    raw_concurrency = body.get("concurrency")
    concurrency = (1 if mode == "sync" else 0 if raw_concurrency in (None, "") else
                   number(raw_concurrency, "并发数", 1, 1000000000, True))

    def agent_limit(key, label):
        if not agentx:
            return None
        limit = (concurrency if body.get(key) in (None, "") else
                 number(body[key], label, 0, 1000000000, True))
        if mode == "sync" and limit != 1:
            raise ApiError(f"同步执行时{label}只能为 1")
        return limit

    session_limit = agent_limit("max_active_sessions", "活跃会话树上限")
    inflight_limit = agent_limit("max_inflight_requests", "在途请求上限")
    request_limit = (number(body["agentx_request_limit"], "AgentX 模型请求数上限", 1, 1000000000, True)
                     if agentx and body.get("agentx_request_limit") not in (None, "") else None)
    duration = (number(body["duration_s"], "发压时长（秒）", .001, 1e9)
                if body.get("duration_s") not in (None, "") else None)
    grace = number(120 if body.get("drain_timeout_s") in (None, "") else body["drain_timeout_s"],
                   "等待在途请求时长（秒）", 0, 7200)
    return {"mode": mode, "request_rate": qps,
            "arrival_pattern": ("burst" if qps == 0 else "fixed") if mode == "async" else None,
            "concurrency": concurrency, "max_active_sessions": session_limit, "max_inflight_requests": inflight_limit,
            "agentx_request_limit": request_limit, "duration_s": duration, "drain_timeout_s": grace}


def generation_settings(body, agentx):
    context_limit = number(body.get("max_input_tokens") or 131072, "模型上下文上限", 2048, 4194304, True)
    output_limit = number(body.get("max_tokens"), "最大输出 token", 1, 8192, True)
    minimum = number(body.get("min_input_tokens") or 0, "最短输入 token", 0, context_limit - 1, True)
    if agentx:
        if context_limit < 262144 or minimum:
            raise ApiError("AgentX 需要至少 256K 上下文，且最短输入设为 0")
        if not body.get("ignore_eos"):
            raise ApiError("AgentX 按轨迹输出长度回放，请启用忽略 EOS")
    seed = 42 if body.get("seed") in (None, "") else number(body["seed"], "随机种子", 0, 4294967295, True)
    timeout = number(120 if body.get("request_timeout") in (None, "") else body["request_timeout"], "单请求超时", 1, 7200)
    turn_delay = number(body.get("turn_delay_ms") or 0, "轮间等待", 0, 60000)
    chat_template_kwargs = body.get("chat_template_kwargs")
    if chat_template_kwargs is not None and not isinstance(chat_template_kwargs, dict):
        raise ApiError("chat_template_kwargs 必须是 JSON 对象")
    truncate_ratio = number(body.get("truncate_ratio", TRUNCATE_RATIO), "截断比例", .01, 1)
    force_close = body.get("force_close", True)
    if not isinstance(force_close, bool):
        raise ApiError("force_close 必须是布尔值")
    return {"max_input_tokens": context_limit, "max_tokens": output_limit, "min_input_tokens": minimum,
            "seed": seed, "request_timeout": timeout, "turn_delay_ms": turn_delay, "force_close": int(force_close),
            "truncate_ratio": truncate_ratio, "include_usage": 0 if body.get("include_usage") is False else 1,
            "ignore_eos": int(bool(body.get("ignore_eos"))),
            "chat_template_kwargs": json.dumps(chat_template_kwargs, ensure_ascii=False) if chat_template_kwargs is not None else None}


def requested_units(body, agentx):
    requested_count = body.get("request_count")
    units = None if requested_count in (None, "") else number(requested_count, "测试条数/会话数", 1, 1000000000, True)
    if "planned_requests" in body:
        raise ApiError("planned_requests 是只读结果；请使用 session_count 或 request_count 指定测试规模")
    if not agentx and any(body.get(k) not in (None, "") for k in
                          ("session_count", "max_active_sessions", "max_inflight_requests")):
        raise ApiError("独立会话数、会话并发和请求并发限额仅适用于 AgentX")
    if body.get("session_count") not in (None, ""):
        sessions = number(body["session_count"], "AgentX 会话树数", 1, 1000000000, True)
        if units is not None and units != sessions:
            raise ApiError("session_count 与旧接口 request_count 不一致")
        units = sessions
    return units


async def select_dataset(root, dataset, run, units):
    if dataset["kind"].startswith("public:"):
        selected = await asyncio.to_thread(select_for_run, root, dataset["id"], run["max_input_tokens"], run["max_tokens"],
                                           run["min_input_tokens"], units, run["seed"])
        units = len(selected)
        count = sum(turn_count(item) for item in selected)
        if run["agentx_request_limit"] is not None:
            count = min(count, run["agentx_request_limit"])
        dataset = {**dataset, "selected": selected}
    else:
        available = eligible_count(dataset["kind"], root, run["max_input_tokens"], run["max_tokens"], run["min_input_tokens"])
        if units is not None and units > available:
            raise ApiError(f"所选长度范围只有 {available} 条可用样本，不能通过重复样本补足 {units} 条")
        units = available if units is None else units
        count = units
    return dataset, units, count


def hardware_costs(body):
    run = {
        "gpu_count": number(body["gpu_count"], "GPU 数量", 1, 128, True) if body.get("gpu_count") else None,
        "gpu_hour_price": nullable_price(body.get("gpu_hour_price"), "每卡每小时成本"),
        "gpu_currency": required_string(body["gpu_currency"], "硬件成本币种", 8).upper() if body.get("gpu_currency") else None,
    }
    if (run["gpu_count"] is None) != (run["gpu_hour_price"] is None):
        raise ApiError("GPU 数量和每卡每小时成本需同时填写")
    if run["gpu_count"] and not run["gpu_currency"]:
        run["gpu_currency"] = "CNY"
    return run


# This allowlist excludes credentials and excludes result-only values from repeat runs.
REPLAY_FIELDS = ("target_id dataset_id mode price_id request_rate arrival_pattern concurrency "
                 "max_input_tokens min_input_tokens request_count seed request_timeout turn_delay_ms "
                 "truncate_ratio force_close gpu_count gpu_hour_price gpu_currency agentx_qps_scope "
                 "agentx_request_limit session_count max_active_sessions max_inflight_requests "
                 "duration_s drain_timeout_s require_full_baseline collect_engine_tpot").split()


def requested_full_baseline(body):
    require_baseline = body.get("require_full_baseline", False)
    if not isinstance(require_baseline, bool):
        raise ApiError("require_full_baseline 必须是布尔值")
    return require_baseline


async def prepare_run(body, root: Path, target, price, dataset):
    """Freeze the workload and record both the requested and the wire-level settings."""
    agentx = dataset["kind"] == "public:agentx"
    require_baseline = requested_full_baseline(body)
    if not isinstance(body.get("collect_engine_tpot", False), bool):
        raise ApiError("collect_engine_tpot 必须是布尔值")
    run = {**traffic_settings(body, agentx), **generation_settings(body, agentx), **hardware_costs(body)}
    requested = {key: body[key] for key in REPLAY_FIELDS if key in body}
    requested.update(max_tokens=run["max_tokens"], ignore_eos=bool(run["ignore_eos"]),
                     include_usage=bool(run["include_usage"]), chat_template_kwargs=body.get("chat_template_kwargs"))
    effective = effective_generation(target, requested, trajectory=agentx)
    dataset, units, count = await select_dataset(root, dataset, run, requested_units(body, agentx))
    snapshot = {k: dataset.get(k) for k in
                ("sha256", "tokenizer", "length_label", "prepared_at", "sampling", "source", "offset", "max_turns")}
    if agentx:
        snapshot["qps_scope"] = body.get("agentx_qps_scope") or "session"
    run.update(id=str(uuid.uuid4()), target_id=target["id"], target_name=target["name"], model=target["model"],
               base_url=target["base_url"], price_snapshot=json.dumps(price, ensure_ascii=False) if price else None,
               prompt=dataset["name"], dataset_name=dataset["name"], dataset_id=dataset["id"], input_words=None,
               request_count=count, planned_requests=count, unit_count=units, session_count=units if agentx else None,
               dataset_snapshot=json.dumps(snapshot, ensure_ascii=False),
               requested_config=json.dumps(requested, ensure_ascii=False), effective_config=json.dumps(effective, ensure_ascii=False),
               require_full_baseline=int(require_baseline), cache_baseline=json.dumps({"status":"pending","required":require_baseline}),
               status="running", started_at=utc_now(), finished_at=None, error=None)
    return run, dataset
