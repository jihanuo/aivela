import asyncio
import hashlib
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock

import pytest

from aivela.integration.blank_lease import BlankTestPort


def setup_port(tmp_path):
    exe = tmp_path / "fixture.exe"
    exe.write_bytes(b"test fixture")
    consent = [True]
    absent = [True]
    controller = NS(blank_lease=None, per_task_origins=False,
                    runtime=NS(active_writer=False), bindings=NS(busy=lambda _: False),
                    origin="owner", states={}, start=AsyncMock(), cancel=AsyncMock())
    from unittest.mock import Mock
    slot = NS(starting=0, queued=[], queue_paused=False, task_scopes={},
              runtime=NS(), receipts=NS(set=Mock()))
    hook = NS(_scope_problem=lambda *_: None, _start_task=AsyncMock())
    router = NS(controller=controller, slot=slot, hook=hook, busy=lambda: False)
    turn = NS(phase="recording", request={"command_id": "voice"})
    live = NS(router=router, task=None, turns=NS(current=turn), allow_idle=True,
              authorized=lambda _: True, generation=1, scope=("desktop",),
              session=NS(mode="drive", consent=True))
    port = BlankTestPort(exe, hashlib.sha256(exe.read_bytes()).hexdigest(),
                         decode_again=AsyncMock(), consent=lambda _: consent[0],
                         absent=lambda: absent[0], first_frame=AsyncMock(return_value=True))
    return port, live, turn, controller, slot, consent, absent, exe


def test_one_shot_lease_and_same_task(tmp_path):
    async def run():
        port, live, turn, controller, slot, consent, absent, exe = setup_port(tmp_path)
        lease = port.reserve(live, turn)
        assert lease.permits(lease.context) and slot.starting == 1
        assert not lease.permits(NS(task_id=lease.context.task_id))
        with pytest.raises(ValueError):
            port.reserve(live, turn)
        assert await lease.window_ready()
        assert not lease.permits(lease.context)
        turn.phase = "submitting"
        live.router.hook._start_task.return_value = {"task_id": lease.context.task_id}
        assert await lease.continue_same_task("查看标题")
        assert live.router.hook._start_task.await_args.kwargs["task_id"] == lease.context.task_id
        assert slot.starting == 0 and controller.blank_lease is None
        assert slot.task_scopes[lease.context.task_id] == live.scope
    asyncio.run(run())


@pytest.mark.parametrize("change", ["consent", "file", "phase", "absent"])
def test_revoked_before_dispatch(tmp_path, change):
    port, live, turn, controller, slot, consent, absent, exe = setup_port(tmp_path)
    lease = port.reserve(live, turn)
    if change == "consent":
        consent[0] = False
    elif change == "file":
        exe.write_bytes(b"changed fixture")
    elif change == "phase":
        turn.phase = "transcribing"
    else:
        absent[0] = False
    assert not lease.permits(lease.context)
    lease.freeze()
    lease.freeze()
    assert slot.starting == 0 and controller.blank_lease is None
    with pytest.raises(ValueError):
        port.reserve(live, turn)
