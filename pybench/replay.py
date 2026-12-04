"""Adapt a scheduled sample or session into ordered model requests."""
from __future__ import annotations

import asyncio
import random

from pybench.agentx_dataset import load_delta, load_tree
from pybench.request_limiter import RequestLimitReached
from pybench.trajectory import replay_tree
from pybench.workloads import iter_workload_turns, turn_count


def single_sender(items, seed, issue):
    rng = random.Random(seed)
    order = list(range(len(items)))
    rng.shuffle(order)

    async def send(seq, scheduled_ms):
        offset = (seq - 1) % len(order)
        if seq > 1 and offset == 0:
            rng.shuffle(order)
        index = order[offset]
        item = items[index]
        await issue({'index': item.get('index', index), 'messages': item['messages']}, seq, scheduled_ms)

    return send


def _requests(events):
    """Pre-order IDs stay stable even if concurrent branches complete out of order."""
    for event in events:
        if event['type'] == 'request':
            yield event
        elif event['type'] == 'subagent':
            yield from _requests(event['events'])
        elif event['type'] == 'spawn':
            for child in event['children']:
                yield from _requests(child)


async def _materialize(event, contexts, index):
    if 'payload_id' in event:
        delta, tools = await asyncio.to_thread(load_delta, index, event['payload_id'])
        event = dict(event, tools=tools)
    elif 'delta_messages' in event:
        delta = event['delta_messages']
    else:
        return event
    identity = event.get('conversation_id')
    if event.get('reset_context'):
        contexts.pop(identity, None)
    history = contexts.setdefault(identity, [])
    history.extend(delta)
    if event.get('last_delta'):
        del contexts[identity]
    return dict(event, messages=list(history))


async def _replay_agentx(unit, issue_turn, closed, limiter):
    # The futures represent cross-branch prerequisites in addition to spawn/join.
    # Keep bookkeeping separate from the stored events: a run doesn't edit its trace.
    ordinals, finished, contexts = {}, {}, {}
    loop = asyncio.get_running_loop()
    for index, event in enumerate(_requests(unit['events']), 1):
        ordinals[id(event)] = index
        if event.get('event_id'):
            finished[event['event_id']] = loop.create_future()

    async def send(event):
        if closed.is_set():
            return
        for predecessor in event.get('predecessors', []):
            if predecessor not in finished:
                raise ValueError('AgentX 轨迹的前置请求不存在: ' + predecessor)
            await finished[predecessor]
        if event.get('delay_ms'):
            await asyncio.sleep(max(0, float(event['delay_ms'])) / 1000)
        if limiter:
            await limiter.acquire()
        turn = await _materialize(event, contexts, unit.get('agentx_index'))
        await issue_turn(turn, ordinals[id(event)])
        if limiter:
            limiter.finish()
        if event.get('event_id'):
            finished[event['event_id']].set_result(None)

    try:
        await replay_tree(unit['events'], send)
    except RequestLimitReached:
        pass


def session_sender(units, run, kind, issue, closed, limiter):
    offsets, total = [], 0
    for unit in units:
        offsets.append(total)
        total += turn_count(unit)
    if kind != 'public:agentx' and total != run['request_count']:
        raise ValueError('数据快照请求数与测试配置不一致')

    async def replay(unit_seq, scheduled_ms):
        if closed.is_set():
            return
        unit = units[unit_seq - 1]
        if 'agentx_index' in unit:
            tree = await asyncio.to_thread(load_tree, unit['agentx_index'], unit['id'])
            unit = {**unit, **tree}
        identity = {'index': unit['index'], 'source_item_id': unit['id'],
                    'session_id': f"{unit_seq}:{unit['id']}"}

        async def issue_turn(turn, idx):
            await issue({**turn, **identity, 'turn_index': idx}, offsets[unit_seq - 1] + idx,
                        scheduled_ms if idx == 1 else None)

        if 'events' in unit:
            await _replay_agentx(unit, issue_turn, closed, limiter)
            return
        for idx, turn in enumerate(iter_workload_turns(unit), 1):
            if closed.is_set():
                break
            if idx > 1 and run.get('turn_delay_ms', 0):
                await asyncio.sleep(run['turn_delay_ms'] / 1000)
            await issue_turn(turn, idx)

    return replay
