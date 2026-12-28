import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from aivela.integration.clause_gate import ClauseGate, Segment, PREFIX
from freefall.computer_use import TaskContext
from freefall.computer_use.gateway import ComputerUseGateway


@pytest.mark.parametrize("case", ["ok", "cancel", "negative", "stale", "busy", "unverified", "late", "mismatch"])
def test_segment_gate_and_actual_gateway_fence(case):
    async def run():
        turn = SimpleNamespace(request={"utterance_id": "u"}, live_identity="dev", phase="recording",
                               invalid=False, ticket=SimpleNamespace(request={}))
        driver = SimpleNamespace(invoke=AsyncMock(return_value={"ok": True}))
        def prepare(record):
            if case == "late":
                turn.phase = "transcribing"
        gateway = ComputerUseGateway(driver, authorize=lambda *_: True, authorize_write=lambda _: True,
                                     on_prepare=prepare)
        gateway._started = True
        lease = SimpleNamespace(context=TaskContext("reserved", 0), valid=lambda: True, freeze=Mock(),
                                blank_app_path=r"C:\fixture\blank.exe",
                                window_ready=AsyncMock(return_value=case != "unverified"),
                                continue_same_task=AsyncMock(return_value=True))
        port = SimpleNamespace(decode_again=AsyncMock(return_value="别打开" if case=="mismatch" else PREFIX),
                               claim=Mock(return_value=lease))
        segment = Segment("old" if case=="stale" else "u", 20, 160, True, True)
        live = SimpleNamespace(task=None, generation=1, authorized=lambda _: True, identity=lambda: "dev",
            capture=SimpleNamespace(stream=SimpleNamespace(confirmed_segment=lambda: segment)),
            turns=SimpleNamespace(current=turn, live_ready=lambda: True),
            router=SimpleNamespace(slot=SimpleNamespace(stopping=False, queued=[], queue_paused=False),
                entry=SimpleNamespace(computer_use=gateway), controller=object(), busy=lambda: case=="busy"))
        gate = ClauseGate(live, turn, port)
        first = "新任务，打开空白测试应用，然后查看标题"
        await gate.consider("新任务，打开", bytes(480))
        await gate.consider(first if case!="negative" else first+"，别打开", bytes(960))
        await gate.consider(first, bytes(1024))
        assert driver.invoke.await_count == int(case in ("ok","cancel","unverified"))
        if case in ("ok","cancel","unverified"):
            assert driver.invoke.await_args.args[3] == {"path":lease.blank_app_path}
            assert turn.phase == "recording"
            assert port.claim.call_count == 1
        turn.phase = "submitting"
        result = await gate.finish(first if case!="cancel" else first+"，等等")
        if case=="ok":
            assert result == "submitted"
            lease.continue_same_task.assert_awaited_once_with("查看标题")
            assert live.task == "reserved"
        else:
            assert result == "draft" and not lease.continue_same_task.called
        assert await gate.finish(first) == "draft"
    asyncio.run(run())
