"""Whole-run summaries and CSV exports shared by the Python API."""

from __future__ import annotations

import csv
import io
import json
from typing import Any

from pybench.progress import ProgressTotals, elapsed_seconds
from pybench.telemetry import percentile, percentiles, utc_now


def rounded(value: float | None, digits: int = 3) -> float | None:
    return round(value, digits) if value is not None else None


def summarize(run: dict[str, Any], samples: list[dict[str, Any]]) -> dict[str, Any]:
    totals = ProgressTotals()
    ok = []
    for sample in samples:
        totals.record(sample)
        if sample['status'] == 'ok':
            ok.append(sample)

    def metric(key: str) -> dict[str, Any]:
        return percentiles(s[key] for s in ok if s.get(key) is not None)

    itl = percentiles(gap for s in ok if s.get('itl_gaps_json') for gap in json.loads(s['itl_gaps_json']))
    itl['requests'] = sum(1 for s in ok if s.get('itl_count'))

    known_cache = [s for s in ok if s["cached_tokens"] is not None and s["prompt_tokens"] is not None]
    cache_input = sum(s["prompt_tokens"] for s in known_cache)
    cache_hits = sum(s["cached_tokens"] for s in known_cache)
    gpu_hits, host_hits = run.get("engine_cache_hits"), run.get("engine_cache_host_hits")
    engine_queries = run.get("engine_cache_queries")
    cache_source = "usage"
    if engine_queries and gpu_hits is not None:
        if host_hits is not None:
            # One denominator for the whole prefix: external queries cover only local misses.
            cache_hits, cache_input = gpu_hits + host_hits, engine_queries
            cache_source = "engine_gpu_cpu"
        elif not cache_input or len(known_cache) < len(ok):
            cache_hits, cache_input = gpu_hits, engine_queries
            cache_source = "engine"
    duration = elapsed_seconds(run)
    output = totals.known_total_output
    request_rate = run.get('dataset_id') in ('public:agentx', 'public:agentx-ds1017') and json.loads(run.get('dataset_snapshot') or '{}').get('qps_scope') == 'request'
    sent = sorted(s["sent_offset_ms"] for s in samples if s["sent_offset_ms"] is not None and
                  (request_rate or s.get("turn_index") in (None, 1)))
    priced = [s for s in ok if s["estimated_cost"] is not None]
    hourly = run["gpu_count"] * run["gpu_hour_price"] if run["gpu_count"] and run["gpu_hour_price"] is not None else None
    hardware_cost = hourly * duration / 3600 if hourly is not None else None
    arrival_qps = (len(sent) - 1) * 1000 / (sent[-1] - sent[0]) if (
        run["arrival_pattern"] != "burst" and len(sent) >= 2 and sent[-1] > sent[0]
    ) else None
    return {
        **totals.for_window(duration),
        "ttft": metric("ttft_ms"), "tpot": metric("tpot_ms"), "itl": itl, "e2e": metric("e2e_ms"),
        "stream_tail": metric("stream_tail_ms"),
        "engine_tpot_mean_ms": run.get("engine_tpot_mean_ms"), "engine_tpot_n": run.get("engine_tpot_n"),
        "actual_arrival_qps": rounded(arrival_qps, 2),
        "queue_delay_p50_ms": percentile([s["queue_delay_ms"] for s in samples if s["queue_delay_ms"] is not None], .5, 2),
        "cache_hit_rate": rounded(cache_hits / cache_input * 100, 1) if cache_input else None,
        "cache_coverage": len(known_cache), "cache_source": cache_source,
        "engine_cache_gpu_hit_tokens": gpu_hits,
        "engine_cache_cpu_hit_tokens": host_hits,
        "engine_cache_query_tokens": engine_queries,
        "engine_cache_external_query_tokens": run.get("engine_cache_external_queries"),
        "estimated_cost": rounded(sum(s["estimated_cost"] for s in priced), 8) if ok and len(priced) == len(ok) else None,
        "price_coverage": len(priced), "hardware_hourly_cost": rounded(hourly, 4),
        "hardware_run_cost": rounded(hardware_cost, 6),
        "hardware_per_1m_output": rounded(hardware_cost / output * 1_000_000, 4) if hardware_cost is not None and output else None,
    }


RUN_COLUMNS = """
schema_version run_id target_name model dataset_id dataset_name mode request_rate_qps
arrival_pattern seed input_words max_input_tokens min_input_tokens unit_count request_timeout
turn_delay_ms dataset_snapshot status started_at finished_at request_count concurrency completed
success failed success_rate_pct ttft_p50_ms ttft_p95_ms ttft_p99_ms tpot_p50_ms tpot_p95_ms
tpot_p99_ms itl_p50_ms itl_p95_ms itl_p99_ms itl_gap_count itl_request_count e2e_p50_ms
e2e_p95_ms e2e_p99_ms output_tps request_tps actual_arrival_qps queue_delay_p50_ms
cache_hit_rate_pct cache_coverage estimated_cost currency price_source price_checked_at
gpu_count gpu_hour_price gpu_currency hardware_hourly_cost hardware_run_cost
hardware_per_1m_output cache_source engine_cache_gpu_hit_tokens engine_cache_cpu_hit_tokens
engine_cache_query_tokens engine_cache_external_query_tokens target_id max_tokens ignore_eos
include_usage chat_template_kwargs force_close truncate_ratio requested_config effective_config
price_snapshot require_full_baseline cache_baseline session_count max_active_sessions
max_inflight_requests agentx_request_limit planned_requests duration_s drain_timeout_s
admission_stopped_at stop_reason drain_timed_out abandoned_requests measurement_duration_s
drain_duration_s inflight_at_stop output_token_coverage output_length_checked
output_length_matched engine_tpot_mean_ms engine_tpot_n stream_tail_p50_ms stream_tail_p95_ms stream_tail_p99_ms
""".split()
SAMPLE_COLUMNS = """
schema_version run_id seq dataset_item_index source_item_id session_id turn_index finish_reason
scheduled_offset_ms sent_offset_ms queue_delay_ms status http_status started_at ttft_ms tpot_ms
itl_count itl_p50_ms itl_p95_ms itl_p99_ms e2e_ms prompt_tokens completion_tokens cached_tokens
uncached_tokens cache_write_tokens usage_source estimated_cost error requested_output_tokens stream_tail_ms
""".split()
TIMELINE_COLUMNS = """
run_id seq recorded_at elapsed_ms window_ms rate_window_ms sent_qps completed_qps success_qps
failed_qps reported_output_tps stream_events_per_s sent completed success failed inflight
reported_output_tokens usage_known usage_missing ttft_p50_ms ttft_p95_ms e2e_p95_ms final
""".split()


def csv_bytes(rows: list[dict[str, Any]], columns: list[str]) -> bytes:
    def cell(value: Any) -> Any:
        if isinstance(value, str) and value.startswith(("=", "+", "@", "-", "\t", "\r")):
            return "'" + value
        if isinstance(value, bool):
            return str(value).lower()
        if isinstance(value, (dict, list)):
            return json.dumps(value, ensure_ascii=False, separators=(',', ':'))
        return value

    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(columns)
    writer.writerows([cell(row.get(column)) for column in columns] for row in rows)
    return output.getvalue().encode("utf-8-sig")


def export_csv(run: dict[str, Any], samples: list[dict[str, Any]], kind: str) -> bytes:
    if kind == "samples":
        return csv_bytes([{"schema_version": 4, **sample} for sample in samples], SAMPLE_COLUMNS)
    summary = summarize(run, samples)
    price = json.loads(run["price_snapshot"]) if run["price_snapshot"] else {}
    row = {**run, **summary, "schema_version": 4, "run_id": run["id"],
           "request_rate_qps": run["request_rate"], "success_rate_pct": summary["success_rate"],
           "cache_hit_rate_pct": summary["cache_hit_rate"], "currency": price.get("currency"),
           "price_source": price.get("source_url"), "price_checked_at": price.get("checked_at")}
    row['itl_gap_count'] = summary['itl']['n']
    row['itl_request_count'] = summary['itl']['requests']
    for metric in ("ttft", "tpot", "itl", "e2e", "stream_tail"):
        for p in ("p50", "p95", "p99"):
            row[f"{metric}_{p}_ms"] = summary[metric][p]
    return csv_bytes([row], RUN_COLUMNS)
