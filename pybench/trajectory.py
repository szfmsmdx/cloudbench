"""Replay an agent trajectory while preserving child-agent dependencies."""
import asyncio


async def replay_tree(events, send):
    """Child groups overlap; the next parent request waits for that group."""
    children = []
    branches = {}
    try:
        for event in events:
            if event['type'] == 'subagent':
                children.append(asyncio.create_task(replay_tree(event['events'], send)))
            elif event['type'] == 'spawn':
                branch = event['branch_id']
                if branch in branches:
                    raise ValueError('重复分支 ID')
                branches[branch] = [asyncio.create_task(replay_tree(child, send)) for child in event['children']]
            elif event['type'] == 'join':
                if event['branch_id'] not in branches:
                    raise ValueError('未知分支 ID')
                await asyncio.gather(*branches[event['branch_id']])
            elif event['type'] == 'request':
                if children:
                    await asyncio.gather(*children)
                    children.clear()
                await send(event)
            else:
                raise ValueError('未知轨迹事件类型')
        if children:
            await asyncio.gather(*children)
        if branches:
            await asyncio.gather(*(task for group in branches.values() for task in group))
    finally:
        all_children = children + [task for group in branches.values() for task in group]
        for child in all_children:
            if not child.done():
                child.cancel()
        if all_children:
            await asyncio.gather(*all_children, return_exceptions=True)
