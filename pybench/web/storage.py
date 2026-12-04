"""SQLite schema, in-place upgrades, and the persisted run & sample read model."""
import json
import sqlite3
from pathlib import Path
from typing import Any

from pybench.progress import ProgressTotals
from pybench.latency_migration import migrate as migrate_client_latency
from pybench.telemetry import utc_now


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS quality_runs (id TEXT PRIMARY KEY, data_json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS targets (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, base_url TEXT NOT NULL,
  model TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prices (
  id TEXT PRIMARY KEY, provider TEXT NOT NULL, model TEXT NOT NULL,
  currency TEXT NOT NULL, input_price REAL NOT NULL,
  cache_read_price REAL, cache_write_price REAL, output_price REAL NOT NULL,
  source_url TEXT, checked_at TEXT NOT NULL, created_at TEXT NOT NULL
);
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
CREATE TABLE IF NOT EXISTS run_timeline (
  run_id TEXT NOT NULL, seq INTEGER NOT NULL, data_json TEXT NOT NULL,
  PRIMARY KEY (run_id,seq), FOREIGN KEY (run_id) REFERENCES runs(id)
);
CREATE TABLE IF NOT EXISTS samples (
  id TEXT PRIMARY KEY, run_id TEXT NOT NULL, seq INTEGER NOT NULL,
  status TEXT NOT NULL, http_status INTEGER, started_at TEXT NOT NULL,
  ttft_ms REAL, e2e_ms REAL, tpot_ms REAL,
  itl_count INTEGER, itl_p50_ms REAL, itl_p95_ms REAL, itl_p99_ms REAL, itl_gaps_json TEXT,
  prompt_tokens INTEGER, completion_tokens INTEGER, cached_tokens INTEGER,
  uncached_tokens INTEGER, cache_write_tokens INTEGER,
  usage_source TEXT NOT NULL, estimated_cost REAL, error TEXT,
  dataset_item_index INTEGER, scheduled_offset_ms REAL, sent_offset_ms REAL, queue_delay_ms REAL,
  FOREIGN KEY (run_id) REFERENCES runs(id)
);
CREATE INDEX IF NOT EXISTS samples_run_seq ON samples(run_id,seq);
CREATE INDEX IF NOT EXISTS samples_run_arrival ON samples(run_id);
"""

class RecordNotFound(LookupError):
    """No stored performance run or quality evaluation has this ID."""


class Store:
    def __init__(self, data_dir: Path):
        data_dir.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(data_dir / "cloudbench.sqlite", isolation_level=None)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        migrations = {
            "targets": {"protocol": "TEXT", "endpoint_url": "TEXT", "checked_at": "TEXT"},
            "runs": {"requested_config": "TEXT", "effective_config": "TEXT",
                     "require_full_baseline": "INTEGER", "cache_baseline": "TEXT",
                     "engine_cache_hits": "INTEGER", "engine_cache_queries": "INTEGER",
                     "engine_cache_host_hits": "INTEGER", "engine_cache_external_queries": "INTEGER",
                     "dataset_id": "TEXT", "dataset_name": "TEXT", "mode": "TEXT", "request_rate": "REAL",
                     "arrival_pattern": "TEXT", "seed": "INTEGER", "input_words": "INTEGER", "max_input_tokens": "INTEGER",
                     "unit_count": "INTEGER", "min_input_tokens": "INTEGER", "request_timeout": "REAL",
                     "turn_delay_ms": "REAL", "dataset_snapshot": "TEXT", "ignore_eos": "INTEGER", "chat_template_kwargs": "TEXT",
                     "truncate_ratio": "REAL", "force_close": "INTEGER"},
            "samples": {"requested_output_tokens": "INTEGER",
                        "dataset_item_index": "INTEGER", "scheduled_offset_ms": "REAL", "sent_offset_ms": "REAL", "queue_delay_ms": "REAL",
                        "session_id": "TEXT", "turn_index": "INTEGER", "source_item_id": "TEXT", "finish_reason": "TEXT",
                        "itl_count": "INTEGER", "itl_p50_ms": "REAL", "itl_p95_ms": "REAL", "itl_p99_ms": "REAL", "itl_gaps_json": "TEXT"},
        }
        migrations["runs"].update({
            "engine_tpot_mean_ms": "REAL", "engine_tpot_n": "INTEGER",
            "duration_s": "REAL", "drain_timeout_s": "REAL", "session_count": "INTEGER",
            "planned_requests": "INTEGER", "agentx_request_limit": "INTEGER",
            "max_active_sessions": "INTEGER", "max_inflight_requests": "INTEGER",
            "stop_reason": "TEXT", "admission_stopped_at": "TEXT", "measurement_duration_s": "REAL",
            "drain_duration_s": "REAL", "inflight_at_stop": "INTEGER", "drain_timed_out": "INTEGER",
            "abandoned_requests": "INTEGER",
        })
        for table, columns in migrations.items():
            present = {row["name"] for row in self.db.execute(f"PRAGMA table_info({table})")}
            for name, kind in columns.items():
                if name not in present:
                    self.db.execute(f"ALTER TABLE {table} ADD COLUMN {name} {kind}")
        migrate_client_latency(self.db)
        self.db.execute("UPDATE runs SET status='error',stop_reason='server_restarted',finished_at=?,error=? WHERE status='running'",
                        (utc_now(), "后台进程已重启，此测试已中断"))

    def recover_quality(self):
        for row in self.db.execute("SELECT data_json FROM quality_runs").fetchall():
            run = json.loads(row["data_json"])
            if run["status"] == "running":
                run.update(status="error", finished_at=utc_now(), error="服务重启，评测已中断；已完成题目保留")
                self.save_quality(run)

    def save_quality(self, run):
        self.db.execute("INSERT OR REPLACE INTO quality_runs VALUES (?,?)",
                        (run["id"], json.dumps(run, ensure_ascii=False)))

    def read_quality(self, ident):
        row = self.db.execute("SELECT data_json FROM quality_runs WHERE id=?", (ident,)).fetchone()
        if row is None:
            raise RecordNotFound("评测不存在")
        return json.loads(row["data_json"])

    def recent_quality(self):
        return [json.loads(row["data_json"]) for row in
                self.db.execute("SELECT data_json FROM quality_runs ORDER BY rowid DESC LIMIT 30")]

    def rows(self, sql: str, parameters: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
        return [dict(row) for row in self.db.execute(sql, parameters).fetchall()]

    def one(self, sql: str, parameters: tuple[Any, ...]) -> dict[str, Any] | None:
        row = self.db.execute(sql, parameters).fetchone()
        return dict(row) if row is not None else None

    def insert(self, table: str, record: dict[str, Any]) -> None:
        if table not in {"targets", "prices", "runs", "samples"}:
            raise ValueError("未知数据表")
        columns = ",".join(record)
        values = ",".join("?" for _ in record)
        self.db.execute(f"INSERT INTO {table} ({columns}) VALUES ({values})", tuple(record.values()))

    def update_run(self, ident, **fields):
        changes = ','.join(f'{name}=?' for name in fields)
        self.db.execute(f'UPDATE runs SET {changes} WHERE id=?', (*fields.values(), ident))

    def read_run(self, run_id: str) -> dict[str, Any]:
        run = self.one("SELECT * FROM runs WHERE id=?", (run_id,))
        if run is None:
            raise RecordNotFound("测试不存在")
        for key in ('chat_template_kwargs', 'effective_config', 'requested_config', 'cache_baseline'):
            if run.get(key) is not None:
                run[key] = json.loads(run[key])
        return run

    def progress_totals(self, run_id) -> ProgressTotals:
        row = self.db.execute("""
            SELECT count(*), count(CASE WHEN status='ok' THEN 1 END),
                   count(CASE WHEN status='ok' THEN completion_tokens END),
                   coalesce(sum(CASE WHEN status='ok' THEN completion_tokens END),0),
                   count(CASE WHEN status='ok' AND requested_output_tokens IS NOT NULL THEN completion_tokens END),
                   count(CASE WHEN status='ok' AND requested_output_tokens=completion_tokens THEN 1 END)
            FROM samples WHERE run_id=?
        """, (run_id,)).fetchone()
        return ProgressTotals(*row)

    def samples(self, run_id: str) -> list[dict[str, Any]]:
        return self.rows("SELECT * FROM samples WHERE run_id=? ORDER BY seq", (run_id,))

    def timeline(self, run_id: str) -> list[dict[str, Any]]:
        return [json.loads(row["data_json"]) for row in self.db.execute("SELECT data_json FROM run_timeline WHERE run_id=? ORDER BY seq", (run_id,))]

    def target(self, ident):
        return self.one("SELECT * FROM targets WHERE id=?", (ident,))

    def price(self, ident):
        if not ident:
            return None
        price = self.one("SELECT * FROM prices WHERE id=?", (ident,))
        if price is None:
            raise ValueError("价格版本不存在")
        return price

    def page(self, run_id, table, cursor_column, columns, cursor, limit):
        # rowid follows sample insertion order; trace sequence numbers can finish late.
        args = [run_id]
        where = 'run_id=?'
        if cursor is not None:
            where += f' AND {cursor_column}>?'
            args.append(cursor)
        rows = self.rows(f'SELECT {cursor_column} AS cursor,{columns} FROM {table} WHERE {where} '
                         f'ORDER BY {cursor_column} {"ASC" if cursor is not None else "DESC"} LIMIT ?', (*args, limit))
        if cursor is None:
            rows.reverse()
        return rows, rows[-1]['cursor'] if rows else cursor
