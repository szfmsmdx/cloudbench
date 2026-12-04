"""Read original public records on demand, before benchmark timing starts."""
from __future__ import annotations

import hashlib
import json
import random
from bisect import bisect_right
from contextlib import closing
from itertools import accumulate, chain, islice
from pathlib import Path

from pybench.datasets import prompt_budget
from pybench.sources import local_rows, replay_columns

from .adapters import adapt_record, eligible_prefix
from .tokenizer import Counter


def manifest_path(root, key):
    return root / 'datasets' / 'raw' / key / 'source-manifest.json'


def source_info(root: Path, key: str):
    path = manifest_path(root, key)
    if not path.is_file():
        return None
    manifest = json.loads(path.read_text(encoding='utf-8'))
    if manifest.get('key') != key or not manifest.get('expected_rows'):
        return None
    directory = path.parent
    for spec in manifest['files']:
        file = directory / spec['filename']
        if not file.is_file() or (spec.get('size') and file.stat().st_size != spec['size']):
            return None
    if manifest['format'] == 'parquet':
        import pyarrow.parquet as pq
        total = 0
        for spec in manifest['files']:
            rows = pq.ParquetFile(directory / spec['filename'], pre_buffer=False).metadata.num_rows
            if spec.get('num_rows') is not None and spec['num_rows'] != rows:
                raise ValueError('原始文件行数已变化')
            spec['num_rows'] = rows
            total += rows
        if total != manifest['expected_rows']:
            raise ValueError('原始文件总行数与来源清单不一致')
    signature = [{**spec, 'mtime_ns': (directory / spec['filename']).stat().st_mtime_ns}
                 for spec in manifest['files']]
    fingerprint = hashlib.sha256(json.dumps({**manifest, 'files': signature}, sort_keys=True).encode()).hexdigest()
    return {'format': 'raw-source-v1', 'source_manifest': manifest, 'sha256': fingerprint,
            'scope': manifest['scope'], 'source_total': manifest['expected_rows'],
            'raw_count': manifest['expected_rows'], 'item_count': manifest['expected_rows'],
            'complete': True, 'sampling': 'on-demand original source', 'request_total': None,
            'tokenizer': 'kimi-k3', 'length_label': '本次选中数据按原有 Kimi K3 口径筛选；全量分布未预计算',
            'distribution': [], 'raw_records_preserved': True}


def _partition(indices, sizes):
    """Group local indices by (partition, starting offset)."""
    ends = list(accumulate(sizes))
    groups = {}
    for index in indices:
        part = bisect_right(ends, index)
        offset = ends[part - 1] if part else 0
        groups.setdefault((part, offset), []).append(index - offset)
    return groups


def _parquet_rows(directory, key, files, indices):
    import pyarrow.parquet as pq

    for (file_index, start), rows in _partition(indices, (f["num_rows"] for f in files)).items():
        file = pq.ParquetFile(directory / files[file_index]["filename"], pre_buffer=False)
        columns = replay_columns(key, file.schema_arrow.names)
        group_sizes = (file.metadata.row_group(i).num_rows for i in range(file.num_row_groups))
        for (group, group_start), selected in _partition(rows, group_sizes).items():
            table = file.read_row_group(group, columns=columns, use_threads=False)
            for offset in selected:
                yield start + group_start + offset, table.slice(offset, 1).to_pylist()[0]


def selected_rows(root: Path, key: str, manifest, indices):
    """Yield original replay fields in requested order, including across shards."""
    directory = manifest_path(root, key).parent
    files = manifest["files"]
    wanted = set(indices)
    if manifest["format"] == "parquet":
        found = dict(_parquet_rows(directory, key, files, indices))
    else:
        rows = chain.from_iterable(local_rows(directory / f["filename"]) for f in files)
        stop = max(wanted, default=-1) + 1
        found = {i: row for i, row in enumerate(islice(rows, stop)) if i in wanted}
    if len(found) != len(wanted):
        raise ValueError("原始文件缺少选中的记录；未发起模型请求")
    for index in indices:
        yield index, found.pop(index)


def select_raw(root: Path, key: str, context: int, output: int, minimum: int, count, seed: int, *, info=None):
    if info is None:
        info = source_info(root, key)
    if info is None:
        raise ValueError('完整原始数据尚未准备')
    total = info['source_total']
    if count is not None and count > total:
        raise ValueError(f'来源只有 {total} 条，不能通过重复样本补足 {count} 条')
    order = list(range(total))
    random.Random(seed).shuffle(order)
    limit = prompt_budget(context, output)
    selected = []
    failures = []
    # Only adapt/tokenize candidates needed by this run. Narrow length filters
    # may require checking more records; never substitute or repeat records.
    with closing(Counter(root, 'kimi-k3')) as counter:
        position = 0
        while position < total and (count is None or len(selected) < count):
            chunk = 32 if info['source_manifest']['format'] == 'parquet' else total
            size = min(chunk, total - position, (count - len(selected)) if count is not None else chunk)
            batch = order[position:position + size]
            position += size
            for index, raw in selected_rows(root, key, info['source_manifest'], batch):
                try:
                    item = adapt_record(key, raw, index)
                    counter.count_item(item)
                except (ValueError, KeyError, TypeError) as exc:
                    if len(failures) < 3:
                        failures.append(f'{index}: {str(exc)[:120]}')
                    continue
                turns = item["turns"]
                n = eligible_prefix((turn["input_tokens"] for turn in turns), minimum, limit)
                if n:
                    item.pop("reference_answer", None)
                    selected.append({**item, "index": index, "turns": turns[:n]})
        if not selected and count is None:
            raise ValueError('所选长度范围内没有可用会话/样本；未发起模型请求')
        if count is not None and len(selected) != count:
            raise ValueError(f'所选长度范围只有 {len(selected)} 个可用样本/会话，不能通过重复样本补足 {count} 条。'
                             + ('未适配记录示例：' + '; '.join(failures) if failures else ''))
        current = source_info(root, key)
        if current is None or current['sha256'] != info['sha256']:
            raise ValueError('数据在准备期间已变化；未发起模型请求')
        return selected
