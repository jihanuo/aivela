"""P3: the OpenCode backend behind the Live delegate hook — one note per
completion, verified facts only, "state to verify" when it cannot be known."""

import asyncio
from types import SimpleNamespace

from aivela.integration.live import OpenCodeDelegate, make_live_agent
from aivela.integration.selflock import ActiveWriteBindings, TaskRuntime
from aivela.runtime.opencode.backend import OpenCodeBackend
from aivela.tasks.controller import TaskController
from aivela.tasks.journal import TaskJournal
from freefall.clock import SessionClock
from freefall.live.agent import NativeDelegate
from freefall.live.fake import FakeLiveBackend

from opencode_fakes import FakeClient


class NoteBackend(FakeLiveBackend):
    def __init__(self):
        super().__init__()
        self.notes: list[str] = []

    async def send_text(self, text: str) -> None:
        self.notes.append(text)


def session():
    return SimpleNamespace(clock=SessionClock(), emit=AsyncMockEmit(), emit_media=None, live=None)


class AsyncMockEmit:
    def __init__(self):
        self.calls = []

    async def __call__(self, *a, **k):
        self.calls.append((a, k))


def journal_for(tmp_path):
    from freefall.tasks import TaskStore

    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    return journal, store


def test_the_delegate_waits_on_the_backend_completion_and_notes_once(tmp_path):
    async def run():
        journal, store = journal_for(tmp_path)
        client = FakeClient()
        backend = OpenCodeBackend(client)
        delegate = OpenCodeDelegate(backend, journal)
        s = session()
        agent = make_live_agent(s, NoteBackend(), None, None, planner_backend="opencode", opencode_backend=backend, journal=journal)
        result = await agent.tool_task("delegate", text="write 10 records")
        tid = result["task_id"]
        assert result["state"] == "running"
        # Verified progress is counted from the journal, not from the model.
        sid = backend._state(tid).session_id
        journal.record_prepared("a1", tid, 0, "act:type", "field", {"count": 1})
        journal.mark_executing("a1")
        journal.mark_succeeded("a1", {"result_count": 1})
        journal.mark_verified("a1", {"written": 1})
        await asyncio.sleep(0.02)
        assert agent.backend.notes == []  # no note before the end
        client.emit(sid, "session.idle")
        await asyncio.sleep(0.05)
        assert agent.backend.notes == ["[Freefall note] Delegated task #oc_1 ended (done): verified actions: 1"]
        # A repeated idle changes nothing: one completion, one note.
        client.emit(sid, "session.idle")
        await asyncio.sleep(0.02)
        assert len(agent.backend.notes) == 1
        status = await agent.tool_task("status")
        assert status["ok"] and status["tasks"][0]["status"] == "done"
        assert status["tasks"][0]["progress"] == "verified actions: 1"
        await agent.tool_task("stop")
        assert agent.delegate.notes_sent == [tid]
        await backend.close()
        store.close()

    asyncio.run(run())


def test_a_lost_stream_says_the_state_is_to_verify(tmp_path):
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        delegate = OpenCodeDelegate(backend)
        s = session()
        agent = make_live_agent(s, NoteBackend(), None, None, planner_backend="opencode", opencode_backend=backend)
        result = await agent.tool_task("delegate", text="write 10 records")
        sid = backend._state(result["task_id"]).session_id
        client.end_stream(sid)  # the server went away mid-turn
        await asyncio.sleep(0.05)
        assert len(agent.backend.notes) == 1
        assert "ended (unknown): state to verify" in agent.backend.notes[0]
        await backend.close()

    asyncio.run(run())


def test_cancel_interrupts_the_running_task():
    async def run():
        client = FakeClient()
        backend = OpenCodeBackend(client)
        delegate = OpenCodeDelegate(backend)
        s = session()
        agent = make_live_agent(s, NoteBackend(), None, None, planner_backend="opencode", opencode_backend=backend)
        result = await agent.tool_task("delegate", text="write 10 records")
        await agent.tool_task("stop")
        assert len(client.interrupts) == 1
        state = backend._state(result["task_id"])
        assert state.status == "interrupted" and state.completion.is_set()
        await backend.close()

    asyncio.run(run())


def test_the_native_path_is_the_default_and_injects_nothing():
    async def run():
        agent = make_live_agent(session(), NoteBackend(), None, None)
        assert isinstance(agent.delegate, NativeDelegate)
        # An OpenCode backend given with the native path is not used.
        client = FakeClient()
        backend = OpenCodeBackend(client)
        agent2 = make_live_agent(session(), NoteBackend(), None, None, planner_backend="native", opencode_backend=backend)
        assert isinstance(agent2.delegate, NativeDelegate)
        await backend.close()

    asyncio.run(run())


def test_the_opencode_path_requires_a_backend():
    import pytest

    with pytest.raises(ValueError, match="needs opencode_backend"):
        make_live_agent(session(), NoteBackend(), None, None, planner_backend="opencode")
    with pytest.raises(ValueError, match="native or opencode"):
        make_live_agent(session(), NoteBackend(), None, None, planner_backend="other")


class Recorder:
    async def __call__(self, lines):
        return [f"{line} (ok)" for line in lines]


def test_delegate_submit_and_controller_start_share_one_creation_path(tmp_path):
    """R2: one submission path, one backend session, one runtime binding."""

    async def run():
        journal, store = journal_for(tmp_path)
        client = FakeClient()
        backend = OpenCodeBackend(client)
        runtime = TaskRuntime(act=Recorder(), journal=journal)
        bindings = ActiveWriteBindings()
        controller = TaskController(backend, runtime, journal, bindings=bindings, origin="s_app")
        delegate = OpenCodeDelegate(backend, journal, runtime=runtime, controller=controller)
        submitted: list[str] = []
        original_submit = backend.submit

        async def counted_submit(text, **kwargs):
            submitted.append(text)
            return await original_submit(text, **kwargs)

        backend.submit = counted_submit
        agent = make_live_agent(
            session(),
            NoteBackend(),
            None,
            None,
            planner_backend="opencode",
            opencode_backend=backend,
            journal=journal,
            runtime=runtime,
            controller=controller,
        )
        try:
            result = await agent.tool_task("delegate", text="write 10 records")
            task_id = result["task_id"]
            # The delegate did not submit behind the controller's back.
            assert submitted == ["write 10 records"]
            assert len(client.sessions) == 1
            assert len([call for call in client.calls if call[0] == "create_session"]) == 1
            # One control state and one runtime binding, both from this start.
            assert task_id in controller.states and task_id in runtime.tasks
            sid = backend._state(task_id).session_id
            assert runtime.get(task_id).session_id == sid
            assert bindings.active("s_app") == (task_id, 0)
        finally:
            await backend.close()
            store.close()

    asyncio.run(run())


def test_the_delegate_without_a_controller_still_creates_exactly_one_session(tmp_path):
    async def run():
        journal, store = journal_for(tmp_path)
        client = FakeClient()
        backend = OpenCodeBackend(client)
        runtime = TaskRuntime(act=Recorder(), journal=journal)
        delegate = OpenCodeDelegate(backend, journal, runtime=runtime)
        try:
            result = await delegate.submit("write 10 records")
            assert result["task_id"] in runtime.tasks
            assert len(client.sessions) == 1
            assert len([call for call in client.calls if call[0] == "create_session"]) == 1
        finally:
            await backend.close()
            store.close()

    asyncio.run(run())
