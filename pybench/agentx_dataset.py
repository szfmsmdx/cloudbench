"""Read AgentX conversations reconstructed by the dataset preparation step."""
import json
import hashlib
import random
import sqlite3
import zlib
from contextlib import closing
from functools import lru_cache
from pathlib import Path


def cache_index(root, key='agentx'):
    path = Path(root) / 'datasets' / 'prepared' / key / 'index.dat'
    return path


def catalog_entry(root, key='agentx'):
    path = cache_index(root, key)
    if not path.is_file():
        return {'ready': False, 'item_count': 0}
    index = json.loads(path.read_text(encoding='utf-8'))
    roots = [identity for identity in index['conversation_ids'] if '::' not in identity]
    packed = key == 'agentx-ds1017'
    files = ('counts.json', 'dependencies.json', 'ready', 'turns.sqlite') if packed else ('counts.json', 'dependencies.json')
    return {'ready': bool(roots) and all(path.with_name(name).is_file() for name in files),
            'item_count': len(roots), 'source_total': 393,
            'complete': len(roots) == 393, 'scope': '全部 393 条' if len(roots) == 393 else f'已转换 {len(roots)} 条',
            'sha256': hashlib.sha256(path.read_bytes()).hexdigest(),
            'tokenizer': 'deepseek-ai/DeepSeek-V4.1-Flash-1017' if packed else 'moonshotai/Kimi-K3', 'sampling': 'seeded shuffle',
            'length_label': 'AgentX 合成轨迹缓存', 'format': 'agentx-mmap-v1'}


def select(root, count, seed, key='agentx'):
    path = cache_index(root, key)
    index = json.loads(path.read_text(encoding='utf-8'))
    roots = [identity for identity in index['conversation_ids'] if '::' not in identity]
    random.Random(seed).shuffle(roots)
    if count is not None and count > len(roots):
        raise ValueError(f'当前已转换 {len(roots)} 条 AgentX 轨迹，无法选择 {count} 条')
    roots = roots if count is None else roots[:count]
    counts = json.loads(path.with_name('counts.json').read_text(encoding='utf-8'))
    return [{'id': identity, 'index': i, 'turn_count': counts[identity], 'agentx_index': str(path)}
            for i, identity in enumerate(roots)]


def load_tree(index_file, root_id):
    index_file = Path(index_file)
    if index_file.parent.name == 'agentx-ds1017':
        with closing(_db(index_file)) as db:
            def read(identity):
                row = db.execute('SELECT meta FROM conversations WHERE id=?', (identity,)).fetchone()
                return json.loads(row[0])
            return _events(root_id, _deps(str(index_file.parent)).get(root_id, {}), read)
    index = json.loads(index_file.read_text(encoding='utf-8'))
    offsets = index['offsets']
    deps = json.loads(index_file.with_name('dependencies.json').read_text(encoding='utf-8')).get(root_id, {})
    with index_file.with_name('dataset.dat').open('rb') as stream:
        def read(identity):
            offset = offsets[identity]
            stream.seek(offset['offset'])
            return json.loads(stream.read(offset['size']))

        return _events(root_id, deps, read)


def _events(root_id, deps, read):
    seen = set()
    def convert(identity):
        if identity in seen:
            raise ValueError('AgentX 轨迹存在循环或重复分支')
        seen.add(identity)
        conversation = read(identity)
        branches = {branch['branch_id']: branch for branch in conversation.get('branches') or []}
        events = []
        for turn_index, turn in enumerate(conversation['turns']):
            for prerequisite in turn.get('prerequisites') or []:
                if prerequisite.get('kind') != 'spawn_join':
                    raise ValueError('AgentX 存在尚不支持的等待条件: ' + str(prerequisite.get('kind')))
                events.append({'type': 'join', 'branch_id': prerequisite['branch_id']})
            branch_ids = turn.get('branch_ids') or []
            def spawn(timing):
                for branch_id in branch_ids:
                    branch = branches[branch_id]
                    if branch.get('dispatch_timing', 'post') == timing:
                        events.append({'type': 'spawn', 'branch_id': branch_id,
                                       'children': [convert(child) for child in branch['child_conversation_ids']]})
            spawn('pre')
            events.append({'type': 'request', 'conversation_id': identity,
                           'event_id': f'{identity}:{turn_index}',
                           'predecessors': deps.get(identity, {}).get(str(turn_index), []),
                           'delay_ms': turn.get('delay'),
                           'delta_messages': turn.get('raw_messages') or [],
                           'reset_context': bool(turn.get('reset_context')),
                           'output_tokens': max(1, int(turn.get('max_tokens') or 1)),
                           'tools': turn.get('raw_tools')})
            if 'payload_id' in turn:
                events[-1]['payload_id'] = turn['payload_id']
                events[-1]['last_delta'] = turn_index + 1 == len(conversation['turns'])
            spawn('post')
        return events
    return {'id': root_id, 'events': convert(root_id)}


@lru_cache(maxsize=2)
def _deps(directory):
    return json.loads((Path(directory) / 'dependencies.json').read_text())


def _db(index_file):
    return sqlite3.connect(index_file.with_name('turns.sqlite').as_uri() + '?mode=ro&immutable=1', uri=True)


def load_delta(index_file, payload_id):
    with closing(_db(Path(index_file))) as db:
        row = db.execute('SELECT payload FROM turns WHERE id=?', (payload_id,)).fetchone()
    return json.loads(zlib.decompress(row[0]))
