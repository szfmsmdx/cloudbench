import json
import sqlite3
import zlib
from contextlib import closing
import tempfile
import unittest
from pathlib import Path
from pybench.agentx_dataset import catalog_entry, load_delta, load_tree
from pybench.workloads import select_for_run, turn_count


class AgentXDatasetTest(unittest.TestCase):
    def test_reconstructs_branches_and_deltas(self):
        conversations = [
            {'session_id': 'root', 'branches': [{'branch_id': 'b', 'dispatch_timing': 'post', 'child_conversation_ids': ['root::child']}],
             'turns': [{'raw_messages': [{'role': 'user', 'content': 'first'}], 'max_tokens': 10, 'branch_ids': ['b']},
                       {'raw_messages': [{'role': 'user', 'content': 'next'}], 'max_tokens': 11,
                        'prerequisites': [{'kind': 'spawn_join', 'branch_id': 'b'}]}]},
            {'session_id': 'root::child', 'branches': [], 'turns': [{'raw_messages': [{'role': 'user', 'content': 'child'}], 'max_tokens': 7, 'delay': 125}]},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            offsets = {}
            with (directory / 'dataset.dat').open('wb') as stream:
                for conv in conversations:
                    payload = json.dumps(conv).encode()
                    offsets[conv['session_id']] = {'offset': stream.tell(), 'size': len(payload)}
                    stream.write(payload)
            (directory / 'index.dat').write_text(json.dumps({'offsets': offsets}))
            (directory / 'dependencies.json').write_text('{}')
            tree = load_tree(directory / 'index.dat', 'root')
        self.assertEqual([e['type'] for e in tree['events']], ['request', 'spawn', 'join', 'request'])
        self.assertEqual(tree['events'][1]['children'][0][0]['output_tokens'], 7)
        self.assertEqual(tree['events'][1]['children'][0][0]['delay_ms'], 125)
        self.assertEqual(turn_count(tree), 3)


    def test_full_snapshot_requires_payload_store_and_reads_exact_delta(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            directory = root / 'datasets' / 'prepared' / 'agentx-ds1017'
            directory.mkdir(parents=True)
            index = directory / 'index.dat'
            index.write_text(json.dumps({'conversation_ids': ['root', 'root::child']}), encoding='utf-8')
            (directory / 'counts.json').write_text('{"root": 1}', encoding='utf-8')
            (directory / 'dependencies.json').write_text('{}', encoding='utf-8')
            (directory / 'ready').touch()
            self.assertFalse(catalog_entry(root, 'agentx-ds1017')['ready'])
            payload = [[{'role': 'user', 'content': 'complete untruncated history'}], None]
            with closing(sqlite3.connect(directory / 'turns.sqlite')) as db:
                with db:
                    db.executescript('CREATE TABLE conversations (id TEXT, meta TEXT);'
                                     'CREATE TABLE turns (id INTEGER, payload BLOB);')
                    db.execute('INSERT INTO conversations VALUES (?,?)',
                               ('root', json.dumps({'turns': [{'payload_id': 1, 'max_tokens': 19}]})))
                    db.execute('INSERT INTO turns VALUES (?,?)', (1, zlib.compress(json.dumps(payload).encode())))
            entry = catalog_entry(root, 'agentx-ds1017')
            self.assertEqual((entry['ready'], entry['item_count']), (True, 1))
            selected, = select_for_run(root, 'public:agentx-ds1017', 1048576, 8192, 0, None, 42)
            self.assertEqual(selected['agentx_index'], str(index))
            event, = load_tree(index, selected['id'])['events']
            self.assertEqual((event['output_tokens'], event['last_delta']), (19, True))
            self.assertEqual(load_delta(index, event['payload_id']), payload)
