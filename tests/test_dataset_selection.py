"""Dataset readiness, admission counts and replay must describe the same inputs."""
import json
import tempfile
import unittest
from pathlib import Path

from pybench import datasets
from pybench.agentx_dataset import catalog_entry
from pybench.workloads import select_for_run, write_snapshot
from pybench.workloads.raw import selected_rows


class SelectionTests(unittest.TestCase):
    def test_parquet_selection_preserves_order_across_files_and_row_groups(self):
        import pyarrow as pa
        import pyarrow.parquet as pq

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            raw = root / 'datasets/raw/open-swe'
            raw.mkdir(parents=True)
            files = []
            for start in (0, 5):
                name = f'{start}.parquet'
                table = pa.table({'instance_id': list(range(start, start + 5)), 'unused': [42] * 5})
                pq.write_table(table, raw / name, row_group_size=2)
                files.append({'filename': name, 'num_rows': 5})
            indices = [9, 0, 7, 4, 5, 2]
            rows = selected_rows(root, 'open-swe', {'format': 'parquet', 'files': files}, indices)
            self.assertEqual(list(rows), [(i, {'instance_id': i}) for i in indices])

    def test_longbench_truncation_keeps_upper_tail_but_respects_minimum(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root / 'datasets'
            raw = data / 'raw/longbench-v2'
            raw.mkdir(parents=True)
            (raw / 'data.json').write_text(json.dumps([{'context': 'x' * 200, 'question': str(i)}
                                                       for i in range(3)]), encoding='utf-8')
            (data / 'longbench-v2-token-counts.json').write_text('{"counts":[20,600,4000]}', encoding='utf-8')
            for kind, expected in [('local-longbench-v2', [1]), ('local-longbench-v2-trunc', [1, 2])]:
                with self.subTest(kind=kind):
                    args = kind, root, 2048, 128, 500
                    self.assertEqual(datasets.eligible_count(*args), len(expected))
                    self.assertEqual([row['index'] for row in datasets.load_local_items(*args)], expected)

    def test_selecting_snapshot_does_not_open_another_datasets_metadata(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            write_snapshot(root, 'hotpotqa',
                           [{'id': 'valid', 'turns': [{'messages': [], 'input_tokens': 18}]}],
                           {'complete': True})
            (root / 'datasets/prepared/crag.meta.json').write_text('unreadable', encoding='utf-8')
            chosen, = select_for_run(root, 'public:hotpotqa', 4096, 128, 0, 1, 42)
            self.assertEqual(chosen['id'], 'valid')

    def test_agentx_256k_requires_turn_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            cache = root / 'datasets/prepared/agentx'
            cache.mkdir(parents=True)
            (cache / 'index.dat').write_text('{"conversation_ids":["root"]}', encoding='utf-8')
            for name in ['counts.json', 'dependencies.json']:
                (cache / name).write_text('{}', encoding='utf-8')
            self.assertFalse(catalog_entry(root)['ready'])
            (cache / 'dataset.dat').touch()
            self.assertTrue(catalog_entry(root)['ready'])
