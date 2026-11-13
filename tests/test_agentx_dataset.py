import json
import tempfile
import unittest
from pathlib import Path
from pybench.agentx_dataset import load_tree
from pybench.workloads import turn_count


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
