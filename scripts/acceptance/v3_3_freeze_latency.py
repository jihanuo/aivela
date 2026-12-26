"""Local time from entering the session stop wrapper to revoking the task binding."""
import asyncio
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests/aivela")]
from test_v3_3_command_routing import stack


async def measure(point):
    values = []
    for _ in range(50):
        owner, model, controller, _, slot = stack()
        await owner.send("a")
        if point != "running":
            for i in range(4):
                await owner.send(f"q{i}")
        if point == "writer":
            controller.runtime.active_writer = "t1"  # simulate a driver that already received the write
        bindings = controller.bindings
        assert bindings.active(owner.id)
        revoked = []
        release = bindings.release

        def record(task_id):
            release(task_id)
            revoked.append(time.perf_counter_ns())

        bindings.release = record
        start = time.perf_counter_ns()
        await owner.stop()
        assert revoked and not bindings.active(owner.id)
        assert not slot.queued and controller.states["t1"].status == "stopped"
        values.append(round((revoked[0] - start) / 1e6, 6))
    ordered = sorted(values)
    return {"n": len(values), "failures": 0, "samples_ms": values, "max_ms": max(values),
            **{f"p{p}_ms": ordered[math.ceil(len(values) * p / 100) - 1] for p in (50, 95)}}


async def main():
    return {point: await measure(point) for point in ("running", "queue_full", "writer")}


if __name__ == "__main__":
    data = asyncio.run(main())
    print(json.dumps(data, indent=2))
