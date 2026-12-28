import asyncio


def run(coro):
    return asyncio.run(coro)


async def until(predicate, *, timeout=3.0):
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while not predicate():
        if loop.time() > deadline:
            raise AssertionError('condition not met within %.1fs' % timeout)
        await asyncio.sleep(0.005)
