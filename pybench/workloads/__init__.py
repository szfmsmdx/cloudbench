"""Select reproducible workloads for a run; loading their messages happens before dispatch."""
from __future__ import annotations

import random
from pathlib import Path
from typing import Any

from pybench import agentx_dataset
from pybench.datasets import TRUNCATE_RATIO, load_local_items
from .adapters import iter_workload_turns, turn_count
from .raw import select_raw
from .registry import available_datasets, catalog, dataset_entry, public_entry
from .snapshots import IndexedWriter, hydrate_workload, hydrate_selected, load_workloads, write_snapshot
from .specs import AGENTX_FULL, CATALOG, paths, snapshot


def select_for_run(root: Path, kind: str, context: int, output: int, minimum: int, count, seed: int):
    """Freeze selected inputs. Only inspect the dataset the caller selected."""
    key = kind.removeprefix("public:")
    if key in ("agentx", AGENTX_FULL):
        return agentx_dataset.select(root, count, seed, key)
    info = public_entry(root, key)
    if info.get("format") == "raw-source-v1":
        return select_raw(root, key, context, output, minimum, count, seed, info=info)
    items = load_workloads(root, kind, context, output, minimum)
    return hydrate_selected(root, kind, select_workloads(items, count, seed))


def select_workloads(items: list[dict[str, Any]], count: int | None, seed: int) -> list[dict[str, Any]]:
    rng = random.Random(seed)
    order = list(items)
    rng.shuffle(order)
    if count is not None and count > len(order):
        raise ValueError(f"所选长度范围只有 {len(order)} 个可用样本/会话，不能通过重复样本补足 {count} 条")
    return order if count is None else order[:count]


def load_inputs(config):
    """Resolve a frozen workload before starting the measurement clock."""
    dataset, run = config['dataset'], config['run']
    root = Path(dataset.get('root') or Path(__file__).resolve().parents[2])
    kind = dataset['kind']
    if kind.startswith('public:') and 'selected' in dataset:
        return dataset['selected']
    lengths = (run['max_input_tokens'], run['max_tokens'], run.get('min_input_tokens', 0))
    if not kind.startswith('public:'):
        return load_local_items(kind, root, *lengths, run.get('truncate_ratio', TRUNCATE_RATIO))
    # Older callers supply an on-disk snapshot rather than preselected units.
    _, _, info = snapshot(root, kind.removeprefix('public:'))
    if info.get('sha256') != dataset['sha256']:
        raise ValueError('数据快照在创建测试后已变化，请重新创建测试')
    chosen = select_workloads(load_workloads(root, kind, *lengths), run['unit_count'], run['seed'])
    return hydrate_selected(root, kind, chosen)
