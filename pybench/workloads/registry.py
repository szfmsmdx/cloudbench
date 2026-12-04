"""Descriptions and availability used by the web console and admission."""
import json
from pathlib import Path
from typing import Any

from pybench import agentx_dataset
from pybench.datasets import INDEX_FILES, length_distribution, token_counts
from .raw import source_info
from .specs import AGENTX_FULL, CATALOG, snapshot

def public_entry(root, key):
    spec = CATALOG[key]
    ident = "public:" + key
    if key in ("agentx", AGENTX_FULL):
        return {**spec, **agentx_dataset.catalog_entry(root, key), "id": ident,
                "kind": "public:agentx", "distribution": [], "unit": "会话树"}

    data, _, info = snapshot(root, key)
    if not data.is_file():
        info = {}
    raw = None if info.get("complete") else source_info(root, key)
    progress = None
    if raw:
        info = raw
    else:
        path = root / "datasets" / "prepared" / f"{key}.progress.json"
        if path.is_file():
            progress = json.loads(path.read_text(encoding="utf-8"))
    ready = bool(info) and (info.get("complete") or not progress or progress.get("status") == "complete")
    return {**spec, **info, "id": ident, "kind": ident, "preparation": progress, "ready": bool(ready),
            "source_total": info.get("source_total") or (progress or {}).get("expected_rows"),
            "item_count": info.get("item_count", 0), "distribution": info.get("distribution", []),
            "length_label": info.get("length_label", "尚未准备"),
            "unit": "会话" if spec["category"] == "agent" else "样本"}


def catalog(root: Path) -> list[dict[str, Any]]:
    return [public_entry(root, key) for key in CATALOG]


_LONG_BENCH = {
    "local:longbench": ("LongBench", "local-longbench", 4750, "zai-org/LongBench",
                        "官方原始集，4,750 条；1K–64K token，排除 LongBench-E。",
                        "raw/longbench/extracted/data/multi_news.jsonl"),
    "local:longbench-v2": ("LongBench v2", "local-longbench-v2", 503, "zai-org/LongBench-v2",
                           "官方原始集，503 条；约 10K–4M token，按上下文上限筛选。", "raw/longbench-v2/data.json"),
    "local:longbench-v2-trunc": ("LongBench v2（超限截断）", "local-longbench-v2-trunc", 503,
                                 "zai-org/LongBench-v2", "官方 503 条全量；超过上下文上限的样本只截断 context，保留问题与选项。",
                                 "raw/longbench-v2/data.json"),
}


def dataset_entry(root: Path, dataset_id: str):
    """Look up one UI/API identifier without touching unrelated datasets."""
    if not isinstance(dataset_id, str):
        return None
    if dataset_id in _LONG_BENCH:
        name, kind, count, source, description, raw = _LONG_BENCH[dataset_id]
        directory = root / "datasets"
        if not (directory / raw).is_file() or not (directory / INDEX_FILES[kind]).is_file():
            return None
        return {"id": dataset_id, "name": name, "kind": kind, "item_count": count, "source": source,
                "description": description, "ready": True, "category": "long-context", "unit": "样本",
                "length_label": "Kimi K3 token（不含聊天模板）", "distribution": length_distribution(token_counts(kind, root))}
    prefix, _, key = dataset_id.partition(":")
    if prefix == "public" and key in CATALOG:
        return public_entry(root, key)
    return None


def available_datasets(root: Path):
    local = (dataset_entry(root, key) for key in _LONG_BENCH)
    return [entry for entry in local if entry is not None] + catalog(root)
