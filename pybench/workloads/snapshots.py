"""Read, verify and write existing CloudBench JSONL and indexed SQLite snapshots."""
from __future__ import annotations

import hashlib
import json
import sqlite3
import zlib
from bisect import bisect_right
from contextlib import closing
from pathlib import Path
from typing import Any

from pybench.datasets import LENGTH_BOUNDS, LENGTH_LABELS, length_distribution, prompt_budget
from pybench.sources import file_hash

from .adapters import adapt_record, eligible_prefix
from .specs import paths, snapshot

_VERIFIED = set()


def load_workloads(root: Path, kind: str, context: int, output: int, minimum: int = 0) -> list[dict[str, Any]]:
    data, meta, info = snapshot(root, kind.removeprefix("public:"))
    if not data.is_file() or not meta.is_file():
        raise ValueError("数据集尚未准备，请先运行 README 中的数据准备命令")
    stat = data.stat()
    signature = (str(data), stat.st_size, stat.st_mtime_ns, info["sha256"])
    if signature not in _VERIFIED:
        if file_hash(data) != info["sha256"]:
            raise ValueError("数据快照已变化，请重新准备后运行")
        if len(_VERIFIED) > 32:
            _VERIFIED.clear()
        _VERIFIED.add(signature)
    if info.get("format") == "indexed-raw-v1":
        result = []
        limit = prompt_budget(context, output)
        with closing(sqlite3.connect(f"file:{data.as_posix()}?mode=ro", uri=True)) as db:
            for index, identity, raw_sizes in db.execute("SELECT idx,source_id,turn_tokens FROM workloads ORDER BY idx"):
                count = eligible_prefix(json.loads(raw_sizes), minimum, limit)
                if count:
                    result.append({"id": identity, "index": index, "turn_count": count, "storage": "indexed-raw-v1"})
        if not result:
            raise ValueError("所选长度范围内没有可用会话/样本")
        return result
    limit = prompt_budget(context, output)
    result = []
    with data.open(encoding="utf-8") as stream:
        for index, line in enumerate(stream):
            item = json.loads(line)
            turns = item["turns"]
            count = eligible_prefix((turn["input_tokens"] for turn in turns), minimum, limit)
            if count:
                result.append({**item, "index": index, "turns": turns[:count]})
    if not result:
        raise ValueError("所选长度范围内没有可用会话/样本")
    return result


def hydrate_workload(root: Path, kind: str, unit: dict[str, Any]) -> dict[str, Any]:
    return hydrate_selected(root, kind, [unit])[0]


def hydrate_selected(root, kind, units):
    """A selection comes from one snapshot. Open its payload store once."""
    if not units or units[0].get("storage") != "indexed-raw-v1":
        return units
    key = kind.removeprefix("public:")
    data, _ = paths(root, key)
    with closing(sqlite3.connect(f"file:{data.as_posix()}?mode=ro", uri=True)) as db:
        return [_indexed_item(db, key, unit) for unit in units]


def _indexed_item(db, key, unit):
    payload, raw_sizes = db.execute(
        "SELECT raw_record,turn_tokens FROM workloads WHERE idx=?", (unit["index"],)
    ).fetchone()
    raw = json.loads(zlib.decompress(payload))
    item = adapt_record(key, raw, unit["index"])
    turns = item["turns"][:unit["turn_count"]]
    for turn, size in zip(turns, json.loads(raw_sizes)):
        turn["input_tokens"] = size
    return {**item, **unit, "turns": turns}


class IndexedWriter:
    """Preserve every raw record; load conversation bodies only for selected sessions."""
    def __init__(self, root: Path, key: str):
        self.base = root / "datasets" / "prepared" / key
        self.base.parent.mkdir(parents=True, exist_ok=True)
        self.temp = self.base.with_suffix(".sqlite3.build")
        if self.temp.exists():
            self.temp.unlink()
        self.db = sqlite3.connect(self.temp)
        self.db.execute("CREATE TABLE workloads(idx INTEGER PRIMARY KEY,source_id TEXT,turn_tokens TEXT,raw_record BLOB,error TEXT)")
        self.rows = self.accepted = self.requests = 0
        self.bins = [0] * len(LENGTH_LABELS)

    def append(self, raw, item=None, error=None):
        sizes = [turn["input_tokens"] for turn in item["turns"]] if item else []
        self.db.execute("INSERT INTO workloads VALUES(?,?,?,?,?)", (self.rows, item["id"] if item else str(self.rows),
            json.dumps(sizes, separators=(",", ":")), zlib.compress(json.dumps(raw, ensure_ascii=False).encode(), 3), error))
        self.rows += 1
        self.accepted += bool(sizes)
        self.requests += len(sizes)
        for size in sizes:
            self.bins[bisect_right(LENGTH_BOUNDS, size)] += 1
        if self.rows % 100 == 0:
            self.db.commit()

    def finish(self, metadata):
        self.db.commit()
        self.db.close()
        digest = file_hash(self.temp)
        info = {**metadata, "format": "indexed-raw-v1", "raw_count": self.rows, "item_count": self.accepted,
            "request_total": self.requests, "sha256": digest, "distribution": [
                {"range": label, "count": count, "percentage": round(count / self.requests * 100, 2) if self.requests else 0}
                for label, count in zip(LENGTH_LABELS, self.bins)]}
        self.temp.replace(self.base.with_suffix(".sqlite3"))
        meta = self.base.with_suffix(".meta.json")
        temp_meta = meta.with_suffix(".tmp")
        temp_meta.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
        temp_meta.replace(meta)
        return info

    def close(self):
        self.db.close()


def write_snapshot(root: Path, key: str, items: list[dict[str, Any]], metadata: dict[str, Any]) -> dict[str, Any]:
    _, meta = paths(root, key)
    data = root / "datasets" / "prepared" / f"{key}.jsonl"
    if not items:
        raise ValueError("没有转换成功的样本；原快照未改动")
    data.parent.mkdir(parents=True, exist_ok=True)
    payload = "".join(json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n" for item in items)
    counts = [turn["input_tokens"] for item in items for turn in item["turns"]]
    info = {**metadata, "item_count": len(items), "request_total": len(counts),
            "distribution": length_distribution(counts),
            "sha256": hashlib.sha256(payload.encode()).hexdigest()}
    temp = data.with_suffix(".tmp")
    # Hash and persist identical bytes on Windows as well as Unix.
    temp.write_bytes(payload.encode("utf-8"))
    temp.replace(data)
    temp_meta = meta.with_suffix(".tmp")
    temp_meta.write_text(json.dumps(info, ensure_ascii=False, indent=2), encoding="utf-8")
    temp_meta.replace(meta)
    return info
