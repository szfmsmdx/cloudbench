"""Summarize the standalone Harness exports without changing their raw values."""

from collections import defaultdict
import json
import math


LATENCIES = (
    "time_to_first_token", "inter_token_latency",
    "full_response_inter_token_latency", "request_latency",
)
PERCENTILES = ("p50", "p90", "p95", "p99")
PHASES = ("warmup", "profiling")
CACHE_COUNTERS = {
    "vllm_gpu": ("vllm:prefix_cache_hits", "vllm:prefix_cache_queries"),
    "sglang_combined": ("sglang:cached_tokens", "sglang:prompt_tokens"),
}
KV_GAUGES = ("vllm:kv_cache_usage_perc", "vllm:gpu_cache_usage_perc", "sglang:token_usage")


def finite(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def latency_metrics(metrics):
    result = {}
    for name in LATENCIES:
        raw = metrics.get(name)
        if not isinstance(raw, dict) or raw.get("unit") not in (None, "ms"):
            continue
        points = {p: raw[p] for p in PERCENTILES if finite(raw.get(p)) and raw[p] >= 0}
        if points:
            count = raw.get("count")
            result[name] = {"unit": "ms", **points, **(
                {"count": count} if type(count) is int and count >= 0 else {})}
    full_itl = result.get("full_response_inter_token_latency", {}).get("p90")
    return result, 1000 / full_itl if full_itl else None


def samples(metrics, name, model):
    """One value per rank/label set; counters in the JSONL use Prometheus family names."""
    rows = metrics.get(name, metrics.get(name + "_total", ()))
    values = {}
    for row in rows:
        value, labels = row.get("value"), row.get("labels") or {}
        if labels.get("model_name", model) != model or not finite(value) or value < 0:
            continue
        key = tuple(sorted(labels.items()))
        if key in values:
            return {}
        values[key] = value
    return values


def counter_pair(metrics, model):
    for source, names in CACHE_COUNTERS.items():
        hits, queries = (samples(metrics, name, model) for name in names)
        if hits and hits.keys() == queries.keys():
            return source, hits, queries
    return None


def cache_delta(prior, current):
    if not prior or not current:
        return None
    old_source, old_hits, old_queries = prior
    source, hits, queries = current
    if source != old_source or hits.keys() != old_hits.keys():
        return None
    ds = [(hits[key] - old_hits[key], queries[key] - old_queries[key]) for key in hits]
    if any(not 0 <= h <= q for h, q in ds):
        return None
    return source, sum(h for h, _ in ds), sum(q for _, q in ds)


def server_telemetry(path, model, output, selected_endpoints=()):
    """Use adjacent scrapes within the same endpoint and phase; never bridge resets."""
    endpoints = defaultdict(list)
    with path.open(encoding="utf-8") as stream:
        for line in stream:
            if not line.strip():
                continue
            row = json.loads(line)
            phase, endpoint = row.get("benchmark_phase"), row.get("endpoint_url")
            if selected_endpoints and endpoint not in selected_endpoints:
                continue
            stamp, metrics = row.get("timestamp_ns"), row.get("metrics")
            if phase in PHASES and isinstance(endpoint, str) and type(stamp) is int and isinstance(metrics, dict):
                for name in KV_GAUGES:
                    gauges = samples(metrics, name, model)
                    if gauges:
                        break
                endpoints[phase, endpoint].append((
                    stamp, [v * 100 for v in gauges.values() if v <= 1], counter_pair(metrics, model)))

    phases, timeline = {}, []
    for phase in PHASES:
        kv_sum = kv_count = scrapes = observed_endpoints = 0
        peak = None
        coverage = defaultdict(lambda: {"hits": 0, "queries": 0, "intervals": 0})
        for (kind, endpoint), rows in endpoints.items():
            if kind != phase:
                continue
            prior, prev_stamp = None, None
            observed = False
            for stamp, gauges, current in sorted(rows, key=lambda row: row[0]):
                if stamp == prev_stamp:
                    continue
                prev_stamp = stamp
                point = {"phase": phase, "endpoint": endpoint, "timestamp_ns": str(stamp)}
                if gauges:
                    kv_sum += sum(gauges)
                    kv_count += len(gauges)
                    peak = max(max(gauges), peak if peak is not None else 0)
                    point.update(kv_cache_usage_pct=sum(gauges) / len(gauges),
                                 kv_cache_rank_peak_pct=max(gauges), kv_samples=len(gauges))
                delta = cache_delta(prior, current)
                prior = current
                if delta:
                    source, hits, queries = delta
                    totals = coverage[source]
                    totals["hits"] += hits
                    totals["queries"] += queries
                    totals["intervals"] += 1
                    point["prefix_cache"] = {"source": source, "hits": hits, "queries": queries,
                                             "hit_pct": 100 * hits / queries if queries else None}
                if gauges or current:
                    timeline.append(point)
                    scrapes += 1
                    observed = True
            observed_endpoints += int(observed)
        if scrapes:
            phases[phase] = {
                "scrapes": scrapes, "endpoints": observed_endpoints, "kv_samples": kv_count,
                "kv_cache_usage_pct": kv_sum / kv_count if kv_count else None,
                "kv_cache_rank_peak_pct": peak,
                "prefix_cache": {source: {**counts, "hit_pct": 100 * counts["hits"] / counts["queries"]
                                          if counts["queries"] else None}
                                 for source, counts in coverage.items()},
            }

    if phases:
        timeline.sort(key=lambda point: int(point["timestamp_ns"]))
        output.write_text(json.dumps({"phases": phases, "samples": timeline}, ensure_ascii=False), encoding="utf-8")
    return phases
