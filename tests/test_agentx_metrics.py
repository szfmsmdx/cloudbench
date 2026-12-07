import json
from pathlib import Path
import tempfile
import unittest

from pybench.agentx_metrics import latency_metrics, server_telemetry


class AgentXMetricsTest(unittest.TestCase):
    def test_latency_and_inverse_percentile_use_full_response_itl(self):
        summary = {
            "time_to_first_token": {"unit": "ms", "p50": 0, "p99": 8, "count": 4},
            "inter_token_latency": {"unit": "ms", "p90": 1},
            "full_response_inter_token_latency": {"unit": "ms", "p90": 5, "p95": 6, "p99": 8},
            "request_latency": {"unit": "s", "p90": 3},
        }
        rows, speed = latency_metrics(summary)
        self.assertEqual(rows["time_to_first_token"], {"unit": "ms", "count": 4, "p50": 0, "p99": 8})
        self.assertNotIn("request_latency", rows)
        self.assertEqual(speed, 200)
        self.assertIsNone(latency_metrics({"full_response_inter_token_latency": {"p90": 0}})[1])

    def test_phase_scoped_deltas_weight_tokens_and_do_not_bridge_resets(self):
        def row(phase, stamp, hits, queries, gauges, *, endpoint="worker"):
            def ranks(values):
                return [{"labels": {"model_name": "Qwen/Test", "engine": str(i)}, "value": v}
                        for i, v in enumerate(values)]
            return {"benchmark_phase": phase, "timestamp_ns": stamp, "endpoint_url": endpoint, "metrics": {
                "vllm:prefix_cache_hits": ranks(hits),
                "vllm:prefix_cache_queries_total": ranks(queries),
                "vllm:kv_cache_usage_perc": ranks(gauges) + [
                    {"labels": {"model_name": "other"}, "value": .99}],
            }}

        records = [
            row(None, 1, [0], [0], [1]),
            row("warmup", 2, [20], [80], [.1]),
            row("warmup", 3, [55], [150], [.3]),
            row("profiling", 4, [90, 20], [180, 45], [.2, .6]),
            row("profiling", 5, [120, 45], [220, 100], [.3, .5]),
            row("profiling", 6, [0, 50], [0, 110], [0, .4]),  # rank 0 restarted
            row("profiling", 7, [5, 55], [10, 120], [.1, .3]),
            row("profiling", 8, [80], [100], [.2], endpoint="another"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            source, output = Path(tmp) / "scrapes.jsonl", Path(tmp) / "normalized.json"
            source.write_text("\n".join(map(json.dumps, reversed(records))), encoding="utf-8")
            phases = server_telemetry(source, "Qwen/Test", output)
            exported = json.loads(output.read_text())
            worker_only = server_telemetry(source, "Qwen/Test", output, ["worker"])
        self.assertEqual(exported["phases"], phases)
        self.assertEqual(len(exported["samples"]), 7)
        warmup, profiling = phases["warmup"], phases["profiling"]
        self.assertEqual(warmup["prefix_cache"]["vllm_gpu"]["hit_pct"], 50)
        self.assertEqual(profiling["kv_cache_rank_peak_pct"], 60)
        self.assertEqual(profiling["endpoints"], 2)
        self.assertEqual(worker_only["profiling"]["endpoints"], 1)
        self.assertEqual(profiling["kv_samples"], 9)
        hits = profiling["prefix_cache"]["vllm_gpu"]
        self.assertEqual((hits["hits"], hits["queries"], hits["intervals"]), (65, 115, 2))
        self.assertAlmostEqual(hits["hit_pct"], 100 * 65 / 115)
        self.assertNotIn("prefix_cache", exported["samples"][2])  # first profiling scrape
        self.assertNotIn("prefix_cache", exported["samples"][4])  # reset interval

    def test_sglang_does_not_masquerade_as_gpu_only_and_missing_data_is_not_zero(self):
        rows = [{"benchmark_phase": "profiling", "endpoint_url": "one", "timestamp_ns": t, "metrics": {
            "sglang:token_usage": [{"value": .05}], "sglang:cached_tokens": [{"value": t * 3}],
            "sglang:prompt_tokens": [{"value": t * 10}],
        }} for t in (1, 2)]
        with tempfile.TemporaryDirectory() as tmp:
            path, out = Path(tmp) / "a", Path(tmp) / "b"
            path.write_text("\n".join(map(json.dumps, rows)), encoding="utf-8")
            phases = server_telemetry(path, "Qwen/Test", out)
        self.assertNotIn("warmup", phases)
        self.assertEqual(phases["profiling"]["prefix_cache"], {
            "sglang_combined": {"hits": 3, "queries": 10, "intervals": 1, "hit_pct": 30}})
