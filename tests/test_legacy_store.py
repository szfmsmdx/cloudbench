"""A pre-control-fields SQLite file remains readable without rewriting completed runs."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from pybench.results import summarize
from server import CloudBench


class ExistingDatabaseTests(unittest.TestCase):
    def test_legacy_records_and_partial_quality_answers_survive_upgrade(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "public").mkdir()
            data = root / "data"
            data.mkdir()
            db = sqlite3.connect(data / "cloudbench.sqlite")
            # Original run and sample layouts from CloudBench's initial release (aca0f07).
            db.executescript("""
                CREATE TABLE IF NOT EXISTS runs (
                  id TEXT PRIMARY KEY, target_id TEXT NOT NULL, target_name TEXT NOT NULL,
                  model TEXT NOT NULL, base_url TEXT NOT NULL, price_snapshot TEXT,
                  prompt TEXT NOT NULL, max_tokens INTEGER NOT NULL, request_count INTEGER NOT NULL,
                  concurrency INTEGER NOT NULL, include_usage INTEGER NOT NULL,
                  gpu_count INTEGER, gpu_hour_price REAL, gpu_currency TEXT,
                  dataset_id TEXT, dataset_name TEXT, mode TEXT, request_rate REAL,
                  arrival_pattern TEXT, seed INTEGER, input_words INTEGER, max_input_tokens INTEGER,
                  status TEXT NOT NULL, started_at TEXT NOT NULL, finished_at TEXT, error TEXT
                );
                CREATE TABLE IF NOT EXISTS samples (
                  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER NOT NULL,
                  status TEXT NOT NULL, http_status INTEGER, started_at TEXT NOT NULL,
                  ttft_ms REAL, e2e_ms REAL, tpot_ms REAL,
                  prompt_tokens INTEGER, completion_tokens INTEGER, cached_tokens INTEGER,
                  uncached_tokens INTEGER, cache_write_tokens INTEGER,
                  usage_source TEXT NOT NULL, estimated_cost REAL, error TEXT,
                  dataset_item_index INTEGER, scheduled_offset_ms REAL, sent_offset_ms REAL, queue_delay_ms REAL,
                  FOREIGN KEY (run_id) REFERENCES runs(id)
                );
                INSERT INTO runs (id,target_id,target_name,model,base_url,prompt,max_tokens,request_count,
                    concurrency,include_usage,status,started_at,finished_at)
                VALUES ('done','t','demo','m','http://localhost','test',20,1,1,1,'completed',
                    '2026-01-01T00:00:00Z','2026-01-01T00:00:02Z'),
                    ('live','t','demo','m','http://localhost','test',20,1,1,1,'running',
                    '2026-01-02T00:00:00Z',NULL);
                INSERT INTO samples (id,run_id,seq,status,started_at,completion_tokens,usage_source)
                VALUES ('one','done',1,'ok','2026-01-01T00:00:00Z',20,'provider');
                CREATE TABLE quality_runs(id TEXT PRIMARY KEY, data_json TEXT NOT NULL);
            """)
            original = dict(id="quality", method="cloudbench-gpqa-diamond-v1", status="running",
                            samples=[dict(seq=1, status="scored", correct=True)], count=198)
            db.execute("INSERT INTO quality_runs VALUES (?,?)", ("quality", json.dumps(original)))
            db.commit()
            db.close()
            app = CloudBench(data, root)
            try:
                history = app.read_run("done")
                self.assertEqual((history["status"], history["finished_at"]), ("completed", "2026-01-01T00:00:02Z"))
                self.assertEqual(summarize(history, app.samples("done"))["output_tps"], 10)
                self.assertIsNone(history["admission_stopped_at"])
                self.assertIsNone(history["effective_config"])
                self.assertEqual(app.read_run("live")["stop_reason"], "server_restarted")
                recovered = app.quality.read("quality")
                self.assertEqual((recovered["status"], recovered["method"], recovered["samples"]),
                                 ("error", original["method"], original["samples"]))
            finally:
                app.db.close()
