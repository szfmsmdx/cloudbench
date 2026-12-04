"""Request-weighted TPOT from a dedicated engine's Prometheus counters."""
import asyncio
from contextlib import asynccontextmanager
import json
import math
import re
from urllib.parse import urljoin

import aiohttp

from pybench.vllm_cache import target_cache_config


HIST = "request_time_per_output_token_seconds"
NAMES = {HIST + "_sum", HIST + "_count", "generation_tokens_total", "prompt_tokens_total"}


def snapshot(text, model):
    result = {}
    for line in text.splitlines():
        name, sep, rest = line.partition("{")
        engine, _, metric = name.partition(":")
        if not sep or engine not in ("vllm", "sglang") or metric not in NAMES:
            continue
        labels, _, sample = rest.rpartition("}")
        tags = dict(re.findall(r'(\w+)="([^"]*)"', labels))
        if tags.get("model_name") != model or tags.get("is_streaming") == "false":
            continue
        key = (engine, metric, tuple(sorted(tags.items())))
        try:
            value = float(sample.split()[0])
        except (ValueError, IndexError):
            return {}
        if key in result or not math.isfinite(value) or value < 0:
            return {}
        result[key] = value
    return result


def engine_tpot(before, after, expected):
    """Require matched series and the same request and token counts as the client."""
    if not before or before.keys() != after.keys() or len({k[0] for k in before}) != 1:
        return None
    sums = {labels for _, name, labels in before if name == HIST + "_sum"}
    counts = {labels for _, name, labels in before if name == HIST + "_count"}
    if not sums or sums != counts:
        return None
    totals = {}
    for key, start in before.items():
        change = after[key] - start
        if change < 0:
            return None
        metric = key[1]
        totals[metric] = totals.get(metric, 0) + change
    n, inputs, outputs = expected
    if (not n or totals.get(HIST + "_count") != n or HIST + "_sum" not in totals
            or totals.get("prompt_tokens_total") != inputs or totals.get("generation_tokens_total") != outputs):
        return None
    return totals[HIST + "_sum"] * 1000 / n, n


def usage_window(db, ident):
    row = db.execute("""SELECT COUNT(*), COUNT(prompt_tokens), COUNT(completion_tokens),
        SUM(completion_tokens > 1), SUM(prompt_tokens), SUM(completion_tokens)
        FROM samples WHERE run_id=? AND status='ok'""", (ident,)).fetchone()
    return tuple(row[3:]) if row[0] == row[1] == row[2] else (None, None, None)


async def read(url, model):
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=5)) as session:
            async with session.get(url, allow_redirects=False) as response:
                if response.status == 200:
                    return snapshot(await response.text(), model)
    except (aiohttp.ClientError, asyncio.TimeoutError, UnicodeError):
        pass
    return {}


@asynccontextmanager
async def engine_monitor(store, root, run):
    config = target_cache_config(root, run["target_id"])
    dedicated = json.loads(run["requested_config"]).get("collect_engine_tpot")
    url = config.get("url") or (urljoin(run["base_url"], "/metrics") if dedicated else None)
    before = await read(url, run["model"]) if url else {}
    yield
    if before:
        value = engine_tpot(before, await read(url, run["model"]), usage_window(store.db, run["id"]))
        if value:
            store.update_run(run["id"], engine_tpot_mean_ms=value[0], engine_tpot_n=value[1])
