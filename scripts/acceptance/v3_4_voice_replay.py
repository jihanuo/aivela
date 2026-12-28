"""Seeded V3.4 owner-session replay. Synthetic PCM and transcript, no device or model."""
import argparse
import asyncio
import json
from pathlib import Path
import random
import statistics
import sys
import time

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests/aivela")]
from test_v3_4_bound_ptt import fixture, begin, finish, take


async def sample(seed, case):
    rng = random.Random(seed)
    owner, model, control, server, slot = fixture()
    await owner.send("first")
    start = time.perf_counter_ns()
    await begin(owner)
    elapsed = (time.perf_counter_ns() - start) / 1e6
    assert control.bindings.binding(owner.id).frozen
    assert owner.events[-1][0] == "turn.hold"
    for _ in range(rng.randrange(4)):
        await asyncio.sleep(0)
    if case == "duplicate":
        await finish(owner, "只保留已付款行，先别保存")
        for _ in range(rng.randrange(1, 6)):
            await owner.event("input.turn.end", utterance_id="u1")
        assert len(model.steers) == 1 and control.states["t1"].revision == 1
    elif case == "ambiguous":
        await finish(owner, rng.choice(["把停止写进去", "别停", "改成一万二，不，十二万", "这个改一下"]))
        assert not model.steers and not model.interrupted
        assert control.bindings.binding(owner.id).frozen
    elif case == "takeover":
        model.steer_gate.clear()
        pending = asyncio.create_task(finish(owner, "只保留已付款行，先别保存"))
        try:
            for _ in range(rng.randrange(1, 7)):
                await asyncio.sleep(0)
            await take(owner, control.states["t1"].revision)
        finally:
            model.steer_gate.set()
            await pending
        assert "user_takeover" in control.states["t1"].pause_reasons
        assert control.bindings.binding(owner.id).frozen
    else:
        await control.cancel("t1")
        await finish(owner, "只保留华东")
        assert not model.steers
    assert len(model.prompts) == 1
    return elapsed


async def main(args):
    result = {"layer": "L1", "microphone": False, "asr": "stub", "model": "memory",
              "samples_per_case": args.count, "passed": {}, "failures": []}
    for case in ("duplicate", "ambiguous", "takeover", "cancel"):
        times = []
        for seed in range(args.count):
            try:
                times.append(await asyncio.wait_for(sample(seed, case), 3))
            except Exception as exc:
                result["failures"].append(dict(case=case, seed=seed, error=type(exc).__name__))
        result["passed"][case] = len(times)
        if times:
            result.setdefault("in_process_begin_to_hold_ms", {})[case] = {
                "median": statistics.median(times), "max": max(times),
                "p95": sorted(times)[(95 * len(times) - 1) // 100],
            }
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2), encoding="utf8")
    print(result["passed"], "failed", len(result["failures"]))
    return int(bool(result["failures"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--count", type=int, default=100)
    parser.add_argument("--out", type=Path, required=True)
    opts = parser.parse_args()
    if opts.count < 1 or not __debug__:
        parser.error("positive sample count and assertions required")
    sys.exit(asyncio.run(main(opts)))
