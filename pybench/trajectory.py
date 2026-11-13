"""Replay an agent trajectory while preserving child-agent dependencies."""
import asyncio


async def replay_tree(events, send):
    """Child groups overlap; the next parent request waits for that group."""
    children = []
    try:
        for event in events:
            if event['type'] == 'subagent':
                children.append(asyncio.create_task(replay_tree(event['events'], send)))
            elif event['type'] == 'request':
                if children:
                    await asyncio.gather(*children)
                    children.clear()
                await send(event)
            else:
                raise ValueError('未知轨迹事件类型')
        if children:
            await asyncio.gather(*children)
    finally:
        for child in children:
            if not child.done():
                child.cancel()
        if children:
            await asyncio.gather(*children, return_exceptions=True)
