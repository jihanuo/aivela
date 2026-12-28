"""WebSocket echo server run with the *stage's* Python and its bundled
``websockets`` package (the same library the brain listens with).

    <stage python> -I -B _ws_echo_server.py <ready-file> <timeout-seconds>

Prints one JSON line to stdout when listening and writes the same line to
<ready-file>. Echoes every text message back; exits when stdin closes, after
<timeout-seconds> without a client, or when the parent stops it. Binds
127.0.0.1 only, on a dynamic port.
"""
import asyncio
import json
import os
import sys


async def main() -> None:
    ready_file = sys.argv[1]
    idle = float(sys.argv[2]) if len(sys.argv) > 2 else 120.0
    try:
        from websockets.asyncio.server import serve
    except ImportError:  # websockets < 13
        from websockets.server import serve  # type: ignore

    async def echo(ws):
        async for message in ws:
            await ws.send(message)

    async def watch_stdin():
        loop = asyncio.get_running_loop()
        await asyncio.to_thread(sys.stdin.buffer.read, 1)

    async with serve(echo, "127.0.0.1", 0) as server:
        port = server.sockets[0].getsockname()[1]
        line = json.dumps({"listening": True, "host": "127.0.0.1", "port": port, "pid": os.getpid()})
        with open(ready_file, "w", encoding="utf-8") as handle:
            handle.write(line)
        print(line, flush=True)
        # Exit on the first of: stdin closed by the parent, or the idle timeout.
        waiters = [asyncio.create_task(watch_stdin()), asyncio.create_task(asyncio.sleep(idle))]
        try:
            await asyncio.wait(waiters, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waiters:
                task.cancel()


if __name__ == "__main__":
    asyncio.run(main())
