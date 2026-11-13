"""Read AgentX conversations reconstructed by the dataset preparation step."""
import json
import random
from pathlib import Path


def cache_index(root):
    path = Path(root) / 'datasets' / 'prepared' / 'agentx' / 'index.dat'
    return path


def catalog_entry(root):
    path = cache_index(root)
    if not path.is_file():
        return {'ready': False, 'item_count': 0}
    index = json.loads(path.read_text(encoding='utf-8'))
    roots = [identity for identity in index['conversation_ids'] if '::' not in identity]
    return {'ready': bool(roots), 'item_count': len(roots), 'source_total': 393,
            'length_label': 'AgentX 合成轨迹缓存', 'format': 'agentx-mmap-v1'}


def select(root, count, seed):
    path = cache_index(root)
    index = json.loads(path.read_text(encoding='utf-8'))
    roots = [identity for identity in index['conversation_ids'] if '::' not in identity]
    random.Random(seed).shuffle(roots)
    if count is not None and count > len(roots):
        raise ValueError(f'当前已转换 {len(roots)} 条 AgentX 轨迹，无法选择 {count} 条')
    roots = roots if count is None else roots[:count]
    return [{**load_tree(path, identity), 'index': i} for i, identity in enumerate(roots)]


def load_tree(index_file, root_id):
    index_file = Path(index_file)
    index = json.loads(index_file.read_text(encoding='utf-8'))
    offsets = index['offsets']
    with index_file.with_name('dataset.dat').open('rb') as stream:
        def read(identity):
            offset = offsets[identity]
            stream.seek(offset['offset'])
            return json.loads(stream.read(offset['size']))

        seen = set()
        def convert(identity):
            if identity in seen:
                raise ValueError('AgentX 轨迹存在循环或重复分支')
            seen.add(identity)
            conversation = read(identity)
            branches = {branch['branch_id']: branch for branch in conversation.get('branches') or []}
            events = []
            for turn in conversation['turns']:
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
                               'delta_messages': turn.get('raw_messages') or [],
                               'reset_context': bool(turn.get('reset_context')),
                               'output_tokens': max(1, int(turn.get('max_tokens') or 1)),
                               'tools': turn.get('raw_tools')})
                spawn('post')
            return events
        return {'id': root_id, 'events': convert(root_id)}
