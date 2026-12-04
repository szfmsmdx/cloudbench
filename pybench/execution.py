"""One measured run: prepare inputs, admit requests, report samples, then drain."""
from __future__ import annotations

import asyncio

import aiohttp

from pybench.replay import session_sender, single_sender
from pybench.request_limiter import RequestLimiter, schedule_requests
from pybench.run_window import RunWindow
from pybench.telemetry import RunTelemetry, utc_now
from pybench.workloads import load_inputs


async def execute(config, manual_stop, emit, measure_request):
    run_config = config["run"]
    kind = config["dataset"]["kind"]
    prepared = kind.startswith("public:")
    items = load_inputs(config)
    timeout = aiohttp.ClientTimeout(total=run_config.get("request_timeout", 120))
    # aiohttp limit=0 disables its own connection cap as well as our scheduler's.
    # Uvicorn closes idle keep-alive connections after 5s; reusing one produces
    # spurious "Server disconnected" errors during long benchmark runs.
    has_trees = prepared and any('events' in unit or 'agentx_index' in unit for unit in items)
    connector = aiohttp.TCPConnector(limit=0 if has_trees else run_config["concurrency"], force_close=bool(run_config.get("force_close", True)))
    async with aiohttp.ClientSession(timeout=timeout, connector=connector) as session:
        loop = asyncio.get_running_loop()
        run_start = loop.time()
        emit({"type": "start", "started_at": utc_now()})
        telemetry = RunTelemetry(run_start)
        window = RunWindow(run_start, run_config.get("duration_s"), run_config.get("drain_timeout_s", 120),
                           manual_stop, utc_now, emit)
        if config.get("stop_before_start"):
            window.close("user_stop")
        request_qps = kind == 'public:agentx' and run_config.get('qps_scope', 'request') == 'request'
        session_limit = run_config["concurrency"]
        limiter = None
        if kind == 'public:agentx':
            session_limit = run_config.get('max_active_sessions', session_limit)
            inflight_limit = run_config.get('max_inflight_requests', run_config['concurrency'])
            limiter = RequestLimiter((run_config.get('request_rate') or 0) if request_qps else 0,
                                     run_config['request_count'], inflight_limit)

        def record_tick(final: bool = False) -> None:
            point = telemetry.snapshot(loop.time(), final)
            if final:
                point["abandoned_requests"] = window.abandoned
                point["inflight"] -= window.abandoned
            emit({"type": "tick", "point": {**point, "recorded_at": utc_now()}})

        record_tick()
        stop_sampling = asyncio.Event()

        async def collect_timeline() -> None:
            while True:
                try:
                    await asyncio.wait_for(stop_sampling.wait(), timeout=1)
                    return
                except asyncio.TimeoutError:
                    record_tick()

        async def issue(item, seq, scheduled_ms):
            # No await between admission and starting the HTTP measurement.
            if not window.enter():
                return
            try:
                telemetry.request_started()
                sample = await measure_request(session, config, item, seq, run_start, scheduled_ms,
                                               lambda tokens, output: telemetry.progress(seq, tokens, output))
                telemetry.request_finished(sample)
                emit({"type": "sample", "sample": sample})
            finally:
                window.leave()

        send = (session_sender(items, run_config, kind, issue, window.closed, limiter)
                if prepared else single_sender(items, run_config.get("seed", 42), issue))

        sampler = asyncio.create_task(collect_timeline())
        try:
            await window.supervise(schedule_requests(
                len(items) if prepared else run_config["request_count"],
                run_config["mode"],
                0 if request_qps else run_config.get("request_rate"),
                session_limit,
                send,
                stop_event=limiter.done if limiter else None, admission_closed=window.closed,
            ))
        finally:
            stop_sampling.set()
            await sampler
            record_tick(final=True)
        emit({"type": "done", "finished_at": utc_now(), **window.result()})
