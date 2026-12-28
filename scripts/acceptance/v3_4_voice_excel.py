"""Explicit opt-in private Excel COM exercise. Scripted ASR, UI tree and takeover event."""
import argparse
import asyncio
import json
import sys
from pathlib import Path

from v3_3_runtime_local import ROOT, PrivateWorkbook, ComputerUseGateway, TaskControlClient, TaskContext
from test_v3_4_bound_ptt import fixture, begin, finish, take
sys.path.insert(0, str(ROOT / "tests"))
from test_computer_use_v2 import FakeDriver


async def prompt(step, expected):
    import subprocess
    result = await asyncio.to_thread(
        subprocess.run, ["powershell.exe", "-STA", "-NoProfile", "-ExecutionPolicy", "Bypass",
                         "-File", str(Path(__file__).with_name("v3_4_local_prompt.ps1")), step],
        stdout=subprocess.PIPE, timeout=70)
    if result.returncode or result.stdout.strip() != expected:
        raise RuntimeError(f"{step} missing or not confirmed: {result.stdout.strip()!r}")


async def run(interactive):
    import win32process
    owner, model, controller, server, slot = fixture()
    owner.target_app = "Excel"
    book = PrivateWorkbook()
    gw = ComputerUseGateway(
        FakeDriver(), authorize=lambda tid, rev: controller.states[tid].revision == rev,
        authorize_write=lambda ctx: controller.bindings.is_current(
            owner.id, ctx.task_id, ctx.task_revision, attempt_id=ctx.attempt_id),
        office_adapters={"excel": book}, request_confirmation=lambda _: False)
    server.computer_use = slot.runtime.computer_use = gw
    await gw.start()
    try:
        await server.start()
        client = TaskControlClient("127.0.0.1", server.port, server.token, owner.id)

        async def write(rev, value):
            return await client._call("desktop_office_act", app="excel", desktop_op="write_range",
                                      expected_revision=rev,
                                      args={"sheet": "V33", "address": "A1", "values": [[value]]})

        await owner.send("a", "整理销售记录")
        assert (await write(0, 27000))["status"] == "verified"
        await gw.observe(TaskContext("t1", 0), window_id="win_001")
        await begin(owner)
        assert controller.bindings.binding(owner.id).frozen
        if interactive:
            await prompt("speech", b"recognized")
        await finish(owner, "只保留已付款行" if interactive else "只保留已付款行，先别保存")
        assert controller.states["t1"].revision == 1 and len(model.steers) == 1, owner.events
        assert (await write(1, 12000))["status"] == "verified"
        assert book.read_range("V33", "A1")["values"] == [[12000]]
        if interactive:
            await prompt("takeover", b"takeover")
        await take(owner, 1)
        assert controller.bindings.binding(owner.id).frozen
        book.call(lambda app: setattr(book._book(app).Worksheets(1).Range("A1"), "Value", 900))
        revision = book.read_range("V33", "A1")["revision"]
        from aivela.tasks.actions import NoActiveTask, ActionRefused
        try:
            result = await write(revision, 999)
            assert result["status"] == "refused", result
        except (NoActiveTask, ActionRefused):
            pass
        assert book.read_range("V33", "A1")["values"] == [[900]]
    finally:
        await server.stop()
        await gw.close()
    for _ in range(300):
        if book.pid not in win32process.EnumProcesses():
            return dict(excel="COM", asr="SAPI limited grammar" if interactive else "fixture",
                        window="fake", takeover="test button" if interactive else "event",
                        revision=1, readback=[27000, 12000, 900], blocked=True, exited=True)
        await asyncio.sleep(.1)
    raise AssertionError("Excel still running")


if __name__ == "__main__":
    if not __debug__:
        raise RuntimeError("Validation requires Python assertions")
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--interactive", action="store_true")
    opts = parser.parse_args()
    opts.out.write_text(json.dumps(asyncio.run(run(opts.interactive)), indent=2), encoding="utf8")
