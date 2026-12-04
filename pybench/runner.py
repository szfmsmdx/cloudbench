"""Run OpenAI/Anthropic streaming benchmarks from a JSON configuration on stdin.

Stdout is JSON Lines: start, tick, sample, admission_stopped, done or error.
Diagnostics go to stderr. The browser/API process can persist samples without doing load work.
"""

from __future__ import annotations

import asyncio
import json
import sys
from typing import Any

from pybench.execution import execute
# Keep the historical Python entry points as well as python -m pybench.runner.
from pybench.measurement import estimate_cost, has_output, measure_request, usage_from
from pybench.request_limiter import schedule_requests
from pybench.telemetry import utc_now


def emit(event: dict[str, Any]) -> None:
    print(json.dumps(event, ensure_ascii=False, separators=(",", ":")), flush=True)


async def run(config: dict[str, Any], manual_stop: asyncio.Event | None = None) -> None:
    await execute(config, manual_stop, emit, measure_request)


async def managed_run(config):
    """One JSON config line, then EOF from the supervisor closes request admission."""
    stop = asyncio.Event()

    async def watch_stdin():
        await asyncio.to_thread(sys.stdin.buffer.read, 1)
        stop.set()

    reader = asyncio.create_task(watch_stdin())
    try:
        await run(config, stop)
    finally:
        # Also release the blocking stdin read on natural completion or errors.
        emit({"type": "close_control"})
        reader.cancel()
        await asyncio.gather(reader, return_exceptions=True)


def main() -> None:
    # The API process sends and reads UTF-8 even on Windows with a GBK locale.
    for stream in (sys.stdin, sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")
    try:
        if "--managed" in sys.argv:
            config = json.loads(sys.stdin.buffer.readline())
            asyncio.run(managed_run(config))
        else:
            asyncio.run(run(json.load(sys.stdin)))
    except Exception as exc:
        emit({"type": "error", "error": str(exc)[:400]})
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
