import asyncio
import unittest

from pybench.trajectory import replay_tree
from pybench.protocols import request_body


class TrajectoryTest(unittest.IsolatedAsyncioTestCase):
    async def test_children_overlap_and_parent_waits(self):
        started = set()
        completed = set()
        both = asyncio.Event()
        events = [
            {'type': 'request', 'id': 'root'},
            {'type': 'subagent', 'events': [{'type': 'request', 'id': 'a'}]},
            {'type': 'subagent', 'events': [{'type': 'request', 'id': 'b'}]},
            {'type': 'request', 'id': 'after'},
        ]

        async def send(event):
            ident = event['id']
            if ident in {'a', 'b'}:
                started.add(ident)
                if len(started) == 2:
                    both.set()
                await asyncio.wait_for(both.wait(), 1)
            if ident == 'after':
                self.assertEqual(completed, {'root', 'a', 'b'})
            completed.add(ident)

        await replay_tree(events, send)
        self.assertEqual(completed, {'root', 'a', 'b', 'after'})

    def test_request_uses_trace_output_length(self):
        payload = request_body({'model': 'm', 'base_url': 'http://localhost'},
                               {'max_tokens': 2048, 'ignore_eos': True},
                               {'messages': [{'role': 'user', 'content': 'x'}], 'output_tokens': 13})
        self.assertEqual(payload['max_tokens'], 13)
        self.assertTrue(payload['ignore_eos'])

    async def test_explicit_join_allows_parent_progress(self):
        child_started = asyncio.Event()
        release_child = asyncio.Event()
        completed = []
        events = [
            {'type': 'spawn', 'branch_id': 'a', 'children': [[{'type': 'request', 'id': 'child'}]]},
            {'type': 'request', 'id': 'parent'},
            {'type': 'join', 'branch_id': 'a'},
            {'type': 'request', 'id': 'after'},
        ]
        async def send(event):
            if event['id'] == 'child':
                child_started.set()
                await release_child.wait()
            if event['id'] == 'parent':
                await child_started.wait()
                release_child.set()
            if event['id'] == 'after':
                self.assertIn('child', completed)
            completed.append(event['id'])
        await asyncio.wait_for(replay_tree(events, send), 1)
        self.assertEqual(completed[-1], 'after')
