"""Measure one model request, independently of any workload or worker process."""
from __future__ import annotations

import asyncio
import codecs
import json
import re
import uuid
from dataclasses import dataclass, field
from typing import Any, Callable

import aiohttp

from pybench.protocols import anthropic_output, request_body, request_headers, target_endpoint, target_protocol
from pybench.telemetry import percentiles, utc_now


def usage_from(raw: Any) -> dict[str, Any]:
    usage = raw if isinstance(raw, dict) else {}

    def nonnegative(value: Any) -> int | None:
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    prompt = nonnegative(usage.get("prompt_tokens", usage.get("input_tokens")))
    output = nonnegative(usage.get("completion_tokens", usage.get("output_tokens")))
    cached = nonnegative(usage.get("prompt_cache_hit_tokens"))
    for key in ("prompt_tokens_details", "input_tokens_details"):
        details = usage.get(key)
        if cached is None and isinstance(details, dict):
            cached = nonnegative(details.get("cached_tokens"))
    writes = nonnegative(usage.get("cache_creation_input_tokens"))
    anthropic_input = nonnegative(usage.get('input_tokens'))
    if 'cache_read_input_tokens' in usage:
        cached = nonnegative(usage['cache_read_input_tokens'])
        if anthropic_input is not None and 'prompt_tokens' not in usage:
            prompt = anthropic_input + (cached or 0) + (writes or 0)
    misses = nonnegative(usage.get("prompt_cache_miss_tokens"))
    uncached = misses if misses is not None else (
        max(prompt - cached - (writes or 0), 0) if prompt is not None and cached is not None else None
    )
    return {
        "prompt_tokens": prompt,
        "completion_tokens": output,
        "cached_tokens": cached,
        "uncached_tokens": uncached,
        "cache_write_tokens": writes,
        "usage_source": "provider" if prompt is not None or output is not None else "unavailable",
    }


def estimate_cost(usage: dict[str, Any], price: dict[str, Any] | None) -> float | None:
    if not price or usage["prompt_tokens"] is None or usage["completion_tokens"] is None:
        return None
    cached, writes = usage["cached_tokens"], usage["cache_write_tokens"]
    if price.get("cache_read_price") is not None and cached is None:
        return None
    if price.get("cache_write_price") is not None and writes is None:
        return None
    uncached = usage["uncached_tokens"]
    if uncached is None:
        uncached = max(usage["prompt_tokens"] - (cached or 0) - (writes or 0), 0)
    cost = (
        uncached * price["input_price"]
        + (cached or 0) * (price.get("cache_read_price") if price.get("cache_read_price") is not None else price["input_price"])
        + (writes or 0) * (price.get("cache_write_price") if price.get("cache_write_price") is not None else price["input_price"])
        + usage["completion_tokens"] * price["output_price"]
    ) / 1_000_000
    return round(cost, 8)


def has_output(chunk: dict[str, Any]) -> bool:
    for choice in chunk.get("choices") or []:
        delta = choice.get("delta") or {}
        if delta.get("content") or delta.get("reasoning_content") or delta.get("reasoning") or delta.get("tool_calls"):
            return True
    return bool(chunk.get("output"))



@dataclass
class _Observation:
    usage: dict | None = None
    finish_reason: str | None = None
    output_seen: bool = False
    first_output: float | None = None
    previous_output: float | None = None
    gaps: list[float] = field(default_factory=list)

    def output(self, received_at):
        self.output_seen = True
        if self.previous_output is None:
            self.first_output = received_at
        else:
            self.gaps.append(round((received_at - self.previous_output) * 1000, 3))
        self.previous_output = received_at


async def _sse_data(content, clock):
    """Keep one arrival timestamp per network read (not per decoded event)."""
    decoder = codecs.getincrementaldecoder("utf-8")()
    buffer = ""
    separator = re.compile(r"\r?\n\r?\n")

    def data(event):
        return "\n".join(line[5:].lstrip() for line in event.splitlines() if line.startswith("data:"))

    async for chunk in content.iter_any():
        received_at = clock()
        buffer += decoder.decode(chunk)
        frames = separator.split(buffer)
        buffer = frames.pop()
        for frame in frames:
            if payload := data(frame):
                yield payload, received_at

    buffer += decoder.decode(b"", final=True)
    if payload := data(buffer):
        yield payload, clock()


def _provider_error(body):
    if not isinstance(body, dict):
        raise ValueError('响应不是 JSON 对象')
    error = body.get('error')
    if error:
        raise RuntimeError(str(error.get('message', error) if isinstance(error, dict) else error))


async def _read_stream(response, anthropic, observed, clock, progress):
    anthropic_final_usage = False
    async for data, at in _sse_data(response.content, clock):
        if data == "[DONE]":
            if not anthropic:
                return
            continue
        chunk = json.loads(data)
        _provider_error(chunk)
        if anthropic:
            event = chunk.get('type')
            report = ((chunk.get('message') or {}).get('usage') if event == 'message_start'
                      else chunk.get('usage'))
            if isinstance(report, dict):
                observed.usage = {**(observed.usage or {}), **report}
                if event in ('message_delta', 'message_stop') and usage_from(report)['completion_tokens'] is not None:
                    anthropic_final_usage = True
            reason = (chunk.get('delta') or {}).get('stop_reason')
            output = anthropic_output(chunk)
        else:
            report = chunk.get('usage')
            output = has_output(chunk)
            if output and observed.usage:
                # Output after a usage update makes that output count provisional.
                # Input and cache counters still describe the same request.
                observed.usage.pop('completion_tokens', None)
                observed.usage.pop('output_tokens', None)
            if isinstance(report, dict):
                observed.usage = {**(observed.usage or {}), **report}
            reason = next((c['finish_reason'] for c in chunk.get('choices') or [] if c.get('finish_reason')), None)
        if reason:
            observed.finish_reason = reason
        if output:
            observed.output(at)
        if progress and (output or isinstance(report, dict)):
            tokens = usage_from(observed.usage)['completion_tokens'] if isinstance(report, dict) else None
            progress(tokens, output)
        if anthropic and event == 'message_stop':
            if observed.usage and not anthropic_final_usage:
                # The count at message_start is progress, not the final length.
                observed.usage.pop('output_tokens', None)
                observed.usage.pop('completion_tokens', None)
            return

    # Some OpenAI-compatible endpoints end the HTTP stream after finish_reason;
    # read until EOF in that case so a later usage/error frame is not discarded.
    if anthropic:
        raise RuntimeError('Anthropic 流在 message_stop 之前中断')
    if not observed.finish_reason:
        raise RuntimeError('OpenAI 流提前结束：未收到 [DONE] 或 finish_reason')


def _read_json(body, anthropic, observed):
    _provider_error(body)
    observed.usage = body.get('usage')
    if anthropic:
        observed.finish_reason = body.get('stop_reason')
        observed.output_seen = any(anthropic_output({'type': 'content_block_start', 'content_block': block})
                                   for block in body.get('content') or [])
    else:
        choice = (body.get('choices') or [{}])[0]
        observed.finish_reason = choice.get('finish_reason')
        observed.output_seen = has_output({'choices': [{'delta': choice.get('message')}]})


async def measure_request(
    session: aiohttp.ClientSession,
    config: dict[str, Any],
    item: dict[str, Any],
    seq: int,
    run_start: float,
    scheduled_offset_ms: float | None,
    on_progress: Callable[[int | None, bool], None] | None = None,
) -> dict[str, Any]:
    clock = asyncio.get_running_loop().time
    target, run = config['target'], config['run']
    key = target.get('api_key') or ''
    anthropic = target_protocol(target) == 'anthropic'
    headers = request_headers(target)
    if 'payload_id' in item and item.get('session_id'):
        headers['X-Session-ID'] = item['session_id']

    started, started_at = clock(), utc_now()
    observed = _Observation()
    requested_output_tokens = http_status = error = None
    streamed = False
    try:
        payload = request_body(target, run, item)
        requested_output_tokens = payload['max_tokens']
        # Protocol adaptation is client preparation, not inference time.
        started, started_at = clock(), utc_now()
        async with session.post(target_endpoint(target), json=payload, headers=headers, allow_redirects=False) as response:
            http_status = response.status
            if not 200 <= response.status < 300:
                detail = (await response.text())[:300]
                raise RuntimeError(f"HTTP {response.status}: {detail}")
            streamed = response.content_type == 'text/event-stream'
            if streamed:
                await _read_stream(response, anthropic, observed, clock, on_progress)
            else:
                _read_json(await response.json(), anthropic, observed)
            if not observed.output_seen:
                raise RuntimeError('响应没有生成内容')
    except (aiohttp.ClientError, asyncio.TimeoutError, RuntimeError, ValueError) as exc:
        detail = str(exc) or type(exc).__name__
        error = (detail.replace(key, '[REDACTED]') if key else detail)[:400]

    ended = clock()
    status = 'error' if error is not None else 'ok'
    parsed = usage_from(observed.usage)
    sent_offset_ms = (started - run_start) * 1000
    ttft = (observed.first_output - started) * 1000 if observed.first_output is not None else None
    e2e = (ended - started) * 1000
    output_tokens = parsed['completion_tokens']
    last = observed.previous_output
    tail = (ended - last) * 1000 if last is not None and error is None else None
    tpot = ((last - observed.first_output) * 1000 / (output_tokens - 1)
            if tail is not None and observed.gaps and output_tokens is not None and output_tokens >= 2 else None)
    itl = percentiles(observed.gaps)
    return {
        "id": str(uuid.uuid4()),
        "seq": seq,
        "status": status,
        "http_status": http_status,
        "started_at": started_at,
        "ttft_ms": round(ttft, 2) if ttft is not None else None,
        "e2e_ms": round(e2e, 2),
        "tpot_ms": round(tpot, 2) if tpot is not None else None,
        "stream_tail_ms": round(tail, 2) if tail is not None else None,
        "itl_count": len(observed.gaps) if streamed else None,
        "itl_p50_ms": itl['p50'], "itl_p95_ms": itl['p95'], "itl_p99_ms": itl['p99'],
        "itl_gaps_json": json.dumps(observed.gaps, separators=(',', ':')) if observed.gaps else None,
        "dataset_item_index": item["index"],
        "session_id": item.get("session_id"), "turn_index": item.get("turn_index"),
        "source_item_id": item.get("source_item_id"), "finish_reason": observed.finish_reason,
        "requested_output_tokens": requested_output_tokens,
        "scheduled_offset_ms": round(scheduled_offset_ms, 2) if scheduled_offset_ms is not None else None,
        "sent_offset_ms": round(sent_offset_ms, 2),
        "queue_delay_ms": round(max(0, sent_offset_ms - scheduled_offset_ms), 2) if scheduled_offset_ms is not None else None,
        **parsed,
        "estimated_cost": estimate_cost(parsed, config.get("price")) if status == "ok" else None,
        "error": error,
    }
