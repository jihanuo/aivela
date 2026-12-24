"""V3 bounded parallel tasks: safe per-task origin/session refactor and the
default-off, prerequisite-gated queue switch.

No paid model or network is used: OpenCode is a fake client, the desktop is a
recording fake act callable, and the gateway is a fake. The tests prove the
invariants that make two concurrent tasks safe *when* a trusted per-task
origin path is supplied, and prove the production queue stays serialized by
default and whenever that path is missing.
"""

from __future__ import annotations

import asyncio
import types

import pytest

from aivela.integration import production
from aivela.integration.production import (
    MAX_PARALLEL_TASKS,
    MAX_QUEUED_TASKS,
    RuntimeHook,
    _RuntimeSlot,
    parallel_tasks_plan,
)
from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.tasks.actions import (
    ActiveWriteBindings,
    NoActiveTask,
    OriginBusy,
    make_task_origin,
    split_task_origin,
)
from aivela.tasks.controller import TaskController
from aivela.tasks.journal import TaskJournal
from freefall.tasks import TaskStore

ORIGIN = "s_app_parallel"
TOK_A = "tok_aaaaaaaaaaaa"
TOK_B = "tok_bbbbbbbbbbbb"


class Recorder:
    def __init__(self):
        self.calls: list[list[str]] = []

    async def __call__(self, lines):
        self.calls.append(list(lines))
        return [f"{line} (ok)" for line in lines]


class FakeSession:
    def __init__(self, session_id=ORIGIN):
        self.id = session_id
        self.calls = []

    async def call(self, op, **args):
        self.calls.append((op, args))
        if op == "observe":
            return {"jpeg": "", "seq": 1, "label": "test", "mode": "dry-run", "tasks": []}
        if op == "act":
            return [f"{line} (ok)" for line in args.get("lines", [])]
        if op == "stop":
            return {"stopped": True}
        raise ValueError(f"unexpected op {op}")


def journal_for(tmp_path):
    store = TaskStore(tmp_path / "tasks.sqlite")
    journal = TaskJournal(store.db, path=tmp_path / "tasks.sqlite")
    journal.migrate()
    return journal, store


# --------------------------------------------------------- origin primitives


def test_task_origin_format_is_strict_and_unambiguous():
    scoped = make_task_origin(ORIGIN, TOK_A)
    assert split_task_origin(scoped, ORIGIN) == (ORIGIN, TOK_A)
    assert split_task_origin(ORIGIN, ORIGIN) == (ORIGIN, None)
    # Foreign session, malformed suffix, separator in the base and short token
    # are refused instead of being matched by prefix.
    with pytest.raises(ValueError):
        split_task_origin(make_task_origin("s_other", TOK_A), ORIGIN)
    with pytest.raises(ValueError):
        split_task_origin(ORIGIN + "#task:bad token!", ORIGIN)
    with pytest.raises(ValueError):
        split_task_origin(ORIGIN + "#task:short", ORIGIN)
    with pytest.raises(ValueError):
        split_task_origin(ORIGIN + "#other:" + TOK_A, ORIGIN)
    with pytest.raises(ValueError):
        make_task_origin(ORIGIN + "#task:x", TOK_A)
    with pytest.raises(ValueError):
        make_task_origin("", TOK_A)
    with pytest.raises(ValueError):
        make_task_origin(ORIGIN, "short")


def test_bindings_keep_single_task_default_and_isolate_scoped_task_origins():
    bindings = ActiveWriteBindings()
    b1 = bindings.bind(ORIGIN, "t1", 0)
    assert b1.task_session is None and b1.origin == ORIGIN
    with pytest.raises(OriginBusy):
        bindings.bind(ORIGIN, "t2", 0)

    scoped = ActiveWriteBindings()
    o1 = make_task_origin(ORIGIN, TOK_A)
    o2 = make_task_origin(ORIGIN, TOK_B)
    s1 = scoped.bind(ORIGIN, "t1", 0, task_session=TOK_A)
    s2 = scoped.bind(ORIGIN, "t2", 0, task_session=TOK_B)
    assert s1.origin == o1 and s2.origin == o2
    assert s1.task_session == TOK_A and s2.task_session == TOK_B
    assert scoped.active(ORIGIN) is None  # bare origin never resolves scoped
    assert scoped.binding(ORIGIN) is None
    assert scoped.active(o1) == ("t1", 0) and scoped.active(o2) == ("t2", 0)
    assert scoped.busy(ORIGIN) is True  # conservative for legacy starts
    assert scoped.busy(o1) is True and scoped.busy(o2) is True
    assert scoped.task_origins(ORIGIN) == [o1, o2]
    with pytest.raises(OriginBusy):
        scoped.bind(ORIGIN, "t3", 0, task_session=TOK_A)
    with pytest.raises(OriginBusy):
        scoped.bind(ORIGIN, "t1", 0, task_session=TOK_B)
    with pytest.raises(ValueError):
        scoped.bind(ORIGIN, "t3", 0, task_session="x")
    with pytest.raises(ValueError):
        scoped.bind(o1, "t3", 0)

    # Freeze and release are per task, never per Brain session.
    scoped.freeze("t1")
    assert scoped.binding(o1).frozen is True
    assert scoped.binding(o2).frozen is False
    assert scoped.is_current(o1, "t1", 0) is False
    assert scoped.is_current(o2, "t2", 0) is True
    scoped.release("t1")
    assert scoped.binding(o1) is None and scoped.active(o1) is None
    assert scoped.active(o2) == ("t2", 0)
    scoped.release("t2")
    assert scoped.busy(ORIGIN) is False and scoped.task_origins(ORIGIN) == []


# --------------------------------------------- controller per-task origins


def _controller(tmp_path, *, per_task_origins):
    from opencode_fakes import FakeClient
    from aivela.runtime.opencode.backend import OpenCodeBackend

    journal, store = journal_for(tmp_path)
    backend = OpenCodeBackend(FakeClient())
    runtime = __import__("aivela.integration.selflock", fromlist=["TaskRuntime"]).TaskRuntime(
        act=Recorder(), journal=journal
    )
    bindings = ActiveWriteBindings()
    controller = TaskController(
        backend,
        runtime,
        journal,
        bindings=bindings,
        origin=ORIGIN,
        per_task_origins=per_task_origins,
    )
    return controller, backend, bindings, journal, store


def test_controller_default_off_still_refuses_a_second_task_before_submit(tmp_path):
    async def run():
        controller, backend, bindings, journal, store = _controller(tmp_path, per_task_origins=False)
        try:
            await controller.start("first", task_id="t1")
            with pytest.raises(OriginBusy):
                await controller.start("second", task_id="t2")
            assert list(backend.task_ids()) == ["t1"]
            assert bindings.active(ORIGIN) == ("t1", 0)
            assert bindings.binding_for_task("t1").task_session is None
        finally:
            await backend.close()
            store.close()

    asyncio.run(run())


def test_controller_per_task_origins_runs_two_tasks_isolated_and_rebinds_same_scope(tmp_path):
    async def run():
        controller, backend, bindings, journal, store = _controller(tmp_path, per_task_origins=True)
        try:
            s1 = await controller.start("first", task_id="t1")
            s2 = await controller.start("second", task_id="t2")
            assert s1["task_id"] == "t1" and s2["task_id"] == "t2"
            assert set(backend.task_ids()) == {"t1", "t2"}
            o1 = controller.task_origin("t1")
            o2 = controller.task_origin("t2")
            assert o1 and o2 and o1 != o2
            assert o1.startswith(ORIGIN + "#task:") and o2.startswith(ORIGIN + "#task:")
            assert bindings.active(ORIGIN) is None
            assert bindings.is_current(o1, "t1", 0) is True
            assert bindings.is_current(o2, "t2", 0) is True
            assert bindings.is_current(o1, "t2", 0) is False

            # Pausing t1 freezes only t1's scoped attempt; t2 stays current.
            await controller.pause("t1")
            assert controller.states["t1"].status == "paused"
            assert bindings.binding_for_task("t1").frozen is True
            assert bindings.binding_for_task("t2").frozen is False
            assert bindings.is_current(o1, "t1", 0) is False
            assert bindings.is_current(o2, "t2", 0) is True

            # Revising t2 freezes t2 only; confirming starts a fresh attempt
            # at the same scoped origin, not a bare origin and not t1's scope.
            await controller.update("t2", {"count": 2}, "more rows")
            assert controller.states["t2"].status == "updating"
            assert bindings.binding_for_task("t2").frozen is True
            await controller.confirm_plan("t2", True, note="checked")
            assert controller.states["t2"].status == "running"
            b2 = bindings.binding_for_task("t2")
            assert b2.origin == o2 and b2.task_session is not None
            assert b2.task_revision == 1 and b2.frozen is False
            assert bindings.is_current(o2, "t2", 1) is True
            assert bindings.active(o1) == ("t1", 0)  # frozen but still bound

            # Cancelling t1 releases only t1's binding; t2 keeps writing.
            await controller.cancel("t1")
            assert bindings.binding_for_task("t1") is None
            assert bindings.active(o1) is None
            assert bindings.is_current(o2, "t2", 1) is True
            await controller.cancel("t2")
            assert bindings.binding_for_task("t2") is None
            assert bindings.task_origins(ORIGIN) == []
        finally:
            await backend.close()
            store.close()

    asyncio.run(run())


# ------------------------------------------- task-control scoped resolution


async def _scoped_server(runtime, bindings, *, allow=True, gateway=None, controller=None):
    server = TaskControlServer(
        runtime,
        session=FakeSession(),
        bindings=bindings,
        expected_session=ORIGIN,
        allow_task_origins=allow,
        computer_use=gateway,
        controller=controller,
    )
    await server.start()
    return server


def _client(server, origin):
    return TaskControlClient("127.0.0.1", server.port, server.token, origin)


def test_task_control_routes_scoped_origins_and_never_trusts_request_ids(tmp_path):
    async def run():
        from aivela.integration.selflock import TaskRuntime

        journal, store = journal_for(tmp_path)
        recorder = Recorder()
        runtime = TaskRuntime(act=recorder, journal=journal)
        runtime.register("t1", "ses_1", revision=0)
        runtime.register("t2", "ses_2", revision=0)
        bindings = ActiveWriteBindings()
        o1 = bindings.bind(ORIGIN, "t1", 0, task_session=TOK_A).origin
        o2 = bindings.bind(ORIGIN, "t2", 0, task_session=TOK_B).origin

        class StatusController:
            def __init__(self):
                self.journal = journal
                self.states = {
                    tid: types.SimpleNamespace(
                        status="running", revision=0, title="", constraints={},
                        created_at=0.0, updated_at=0.0, finished_at=None,
                        last_error="", result_summary="",
                    )
                    for tid in ("t1", "t2")
                }

            def progress(self, task_id):
                return {"verified": 0, "actions": len(journal.actions(task_id))}

        server = await _scoped_server(runtime, bindings, controller=StatusController())
        try:
            # Two task-scoped MCP clients act concurrently; each lands in its
            # own task's journal with its own revision.
            out = await asyncio.gather(
                _client(server, o1).act(["click A"]),
                _client(server, o2).act(["type B"]),
            )
            assert out == [["click A (ok)"], ["type B (ok)"]]
            rows1 = journal.actions("t1")
            rows2 = journal.actions("t2")
            assert [r["task_id"] for r in rows1] == ["t1"] and rows1[0]["operation"] == "act:mcp"
            assert [r["task_id"] for r in rows2] == ["t2"] and rows2[0]["operation"] == "act:mcp"
            assert sorted(recorder.calls) == [["click A"], ["type B"]]  # both ran; order free

            # A model-supplied task id/revision is ignored: the trusted
            # scoped binding still names t1.
            got = await _client(server, o1)._call(
                "run_action", lines=["press enter"], task_id="t2", revision=99
            )
            assert got == ["press enter (ok)"]
            assert journal.actions("t1")[-1]["revision"] == 0
            assert len(journal.actions("t2")) == 1

            # The bare Brain session resolves no scoped binding (no ambiguity
            # fallback), and an unknown session token resolves nothing either.
            for bad_origin, exc in ((ORIGIN, NoActiveTask), (make_task_origin(ORIGIN, "tok_cccccccccccc"), NoActiveTask)):
                with pytest.raises(exc):
                    await _client(server, bad_origin).act(["press enter"])
            assert len(recorder.calls) == 3  # no refused call reached the desktop
            # Malformed or foreign origins are a permission refusal.
            from aivela.integration.mcp import PermissionDenied

            for bad_origin in ("s_other", ORIGIN + "#task:short", ORIGIN + "#task:bad token!"):
                with pytest.raises(PermissionDenied):
                    await _client(server, bad_origin).act(["press enter"])

            # Status read with the scoped origin reports its own task; the
            # model-supplied task_id still cannot select another view unless
            # the caller explicitly names it (UI path), and status is read-only.
            view1 = await _client(server, o1).status()
            view2 = await _client(server, o2).status()
            assert view1["task"]["id"] == "t1" and view2["task"]["id"] == "t2"
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


def test_task_control_refuses_scoped_origins_unless_explicitly_enabled(tmp_path):
    async def run():
        from aivela.integration.mcp import PermissionDenied
        from aivela.integration.selflock import TaskRuntime

        journal, store = journal_for(tmp_path)
        runtime = TaskRuntime(act=Recorder(), journal=journal)
        runtime.register("t1", "ses_1", revision=0)
        bindings = ActiveWriteBindings()
        o1 = bindings.bind(ORIGIN, "t1", 0, task_session=TOK_A).origin
        server = await _scoped_server(runtime, bindings, allow=False)
        try:
            with pytest.raises(PermissionDenied):
                await _client(server, o1).act(["click A"])
            assert journal.actions() == []
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


class FakeGateway:
    def __init__(self):
        self.ctxs = []

    async def list_windows(self, ctx):
        self.ctxs.append(("list_windows", ctx))
        return {"windows": [ctx.task_id]}

    async def act(self, ctx, **kwargs):
        self.ctxs.append(("act", ctx))
        return {"status": "executed_unverified", "task_id": ctx.task_id, "origin": ctx.origin}


def test_task_control_structured_ops_resolve_scoped_binding_and_freeze_per_task(tmp_path):
    async def run():
        from aivela.integration.selflock import TaskRuntime

        journal, store = journal_for(tmp_path)
        runtime = TaskRuntime(act=Recorder(), journal=journal)
        runtime.register("t1", "ses_1", revision=0)
        runtime.register("t2", "ses_2", revision=0)
        bindings = ActiveWriteBindings()
        o1 = bindings.bind(ORIGIN, "t1", 0, task_session=TOK_A).origin
        o2 = bindings.bind(ORIGIN, "t2", 0, task_session=TOK_B).origin
        gateway = FakeGateway()
        server = await _scoped_server(runtime, bindings, gateway=gateway)
        try:
            a = await _client(server, o1).desktop_call("desktop_list", {})
            b = await _client(server, o2).desktop_call("desktop_list", {})
            assert a == {"windows": ["t1"]} and b == {"windows": ["t2"]}
            assert [(op, c.task_id, c.origin, c.attempt_id) for op, c in gateway.ctxs] == [
                ("list_windows", "t1", o1, bindings.binding_for_task("t1").attempt_id),
                ("list_windows", "t2", o2, bindings.binding_for_task("t2").attempt_id),
            ]
            bindings.freeze("t1")
            from aivela.integration.selflock import ActionRefused, StaleRevision

            with pytest.raises(ActionRefused):
                await _client(server, o1).desktop_call("desktop_act", {"action": "press_key", "window_id": "w"})
            out = await _client(server, o2).desktop_call("desktop_act", {"action": "press_key", "window_id": "w"})
            assert out["task_id"] == "t2" and out["origin"] == o2
            # Unscoped call resolves no binding and never reaches the gateway.
            with pytest.raises(NoActiveTask):
                await _client(server, ORIGIN).desktop_call("desktop_list", {})
            assert len(gateway.ctxs) == 3
        finally:
            await server.stop()
            store.close()

    asyncio.run(run())


# --------------------------------------------------------- production gate


def _cfg_env(monkeypatch, tmp_path, *, parallel=None):
    exe = tmp_path / "opencode.exe"
    exe.write_bytes(b"MZ")
    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", "opencode")
    monkeypatch.setenv("FREEFALL_OPENCODE_BIN", str(exe))
    monkeypatch.setenv("FREEFALL_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("AIVELA_PARALLEL_TASKS", raising=False)
    if parallel is not None:
        monkeypatch.setenv("AIVELA_PARALLEL_TASKS", parallel)
    return types.SimpleNamespace(provider="deepseek:deepseek-flash", data_dir=str(tmp_path / "data"))


def test_parallel_switch_defaults_off_and_requires_every_prerequisite(monkeypatch, tmp_path):
    cfg = production._parse_config(_cfg_env(monkeypatch, tmp_path))
    assert cfg.parallel_tasks is False
    on = production._parse_config(_cfg_env(monkeypatch, tmp_path, parallel="1"))
    assert on.parallel_tasks is True

    off = parallel_tasks_plan(False)
    assert off == {
        "requested": False,
        "enabled": False,
        "max_active": 1,
        "max_queued": MAX_QUEUED_TASKS,
        "missing": [
            "no trusted per-task MCP origin delivery path",
            "controller per_task_origins is off",
            "task-control entry does not accept task-scoped origins",
        ],
        "reason": None,
    }
    blocked = parallel_tasks_plan(True)
    assert blocked["enabled"] is False and blocked["max_active"] == 1
    assert "no trusted per-task MCP origin delivery path" in blocked["reason"]
    # Supplying only some prerequisites still leaves the queue serialized.
    partial = parallel_tasks_plan(True, per_task_origin_delivery=True)
    assert partial["enabled"] is False and partial["max_active"] == 1
    ready = parallel_tasks_plan(
        True,
        per_task_origin_delivery=True,
        controller_per_task_origins=True,
        task_control_allows_task_origins=True,
    )
    assert ready["enabled"] is True
    assert ready["max_active"] == MAX_PARALLEL_TASKS == 2
    assert ready["max_queued"] == MAX_QUEUED_TASKS == 4 and ready["reason"] is None


class QueueController:
    """Fake controller with the per-task origin surface the queue gate uses."""

    def __init__(self):
        self.states = {}
        self.started = []
        self.on_terminal = None
        self.per_task_origins = True

    async def start(self, prompt, *, title=None, task_id=None, constraints=None):
        self.started.append((prompt, title))
        tid = task_id or f"t_started_{len(self.started)}"
        self.states[tid] = types.SimpleNamespace(status="running", revision=0)
        return {"task_id": tid}

    def task_origin(self, task_id):
        return make_task_origin(ORIGIN, f"tok_{task_id:0>8}") if task_id else None


class QueueSession:
    def __init__(self):
        self.owner = True
        self.id = ORIGIN
        self.target_app = "notepad"
        self.mode = "background"
        self.closed = False
        self.task_submitter = None
        self.emitted = []

    async def emit(self, kind, **data):
        self.emitted.append((kind, data))


def _queue_setup(*, parallel_tasks, delivery, per_task_origins=True, allow_scoped=True):
    hook = RuntimeHook(cfg=None)
    session = QueueSession()
    controller = QueueController()
    controller.per_task_origins = per_task_origins
    task_control = types.SimpleNamespace(allow_task_origins=allow_scoped)
    runtime = types.SimpleNamespace(
        controller=controller,
        task_control=task_control,
        settings=types.SimpleNamespace(planner_backend="opencode"),
    )
    slot = _RuntimeSlot(generation=1, session=session, session_id=ORIGIN, parallel_tasks=parallel_tasks)
    slot.runtime = runtime
    slot.ready.set()
    if delivery is not None:
        slot.holder["per_task_origin_delivery"] = delivery
    hook._active = slot
    return hook, slot, session, controller


def test_queue_default_serialized_even_when_other_prerequisites_exist(tmp_path):
    async def go():
        delivered = []
        hook, slot, session, controller = _queue_setup(
            parallel_tasks=False, delivery=lambda tid, origin: delivered.append((tid, origin))
        )
        hook._install_task_router(slot, session, structured=True)
        assert hook._max_active_tasks(slot, slot.runtime) == 1
        out1 = await session.task_submitter(session, "first", mode="background", user=True)
        out2 = await session.task_submitter(session, "second", mode="background", user=True)
        assert out1["state"] == "active"
        assert out2["state"] == "queued" and out2["queued_behind"] == "t_started_1"
        assert [title for _, title in controller.started] == ["first"]
        assert delivered == []  # serialized mode never needs per-task delivery

    asyncio.run(go())


def test_queue_stays_serialized_when_switch_on_but_delivery_missing():
    async def go():
        hook, slot, session, controller = _queue_setup(parallel_tasks=True, delivery=None)
        hook._install_task_router(slot, session, structured=True)
        plan = hook._parallel_plan(slot, slot.runtime)
        assert plan["requested"] is True and plan["enabled"] is False
        assert plan["max_active"] == 1 and "no trusted per-task MCP origin delivery" in plan["reason"]
        await session.task_submitter(session, "first", mode="background", user=True)
        out2 = await session.task_submitter(session, "second", mode="background", user=True)
        assert out2["state"] == "queued"
        assert [title for _, title in controller.started] == ["first"]

    asyncio.run(go())


def test_queue_runs_up_to_two_when_enabled_and_starts_next_on_any_finish():
    async def go():
        delivered = []
        hook, slot, session, controller = _queue_setup(
            parallel_tasks=True, delivery=lambda tid, origin: delivered.append((tid, origin))
        )
        hook._install_task_router(slot, session, structured=True)
        hook._install_queue_drain(slot, slot.runtime, session)
        assert hook._max_active_tasks(slot, slot.runtime) == 2
        hook._queue_seq = 0

        out1 = await session.task_submitter(session, "first", mode="background", user=True)
        out2 = await session.task_submitter(session, "second", mode="background", user=True)
        out3 = await session.task_submitter(session, "third", mode="background", user=True)
        assert out1["state"] == "active" and out2["state"] == "active"
        assert out3["state"] == "queued" and out3["queued_behind"] == "t_started_1"
        assert [title for _, title in controller.started] == ["first", "second"]
        # Each started task received its exact scoped origin, and the two
        # origins are distinct.
        assert len(delivered) == 2 and len({origin for _, origin in delivered}) == 2
        assert all(origin.startswith(ORIGIN + "#task:") for _, origin in delivered)

        # Any active task finishing frees capacity; the queued task starts
        # while the other task is still active (FIFO).
        controller.states["t_started_1"].status = "done"
        controller.on_terminal("t_started_1")
        await asyncio.sleep(0.05)
        assert [title for _, title in controller.started] == ["first", "second", "third"]
        assert slot.queued == []
        assert controller.states["t_started_2"].status == "running"
        assert controller.states["t_started_3"].status == "running"
        assert len(delivered) == 3 and len({origin for _, origin in delivered}) == 3
        # A fourth task queues (capacity still 2) and the queue is bounded.
        for i in range(MAX_QUEUED_TASKS):
            item = await session.task_submitter(session, f"queued {i}", mode="background", user=True)
            assert item["state"] == "queued"
        full = await session.task_submitter(session, "overflow", mode="background", user=True)
        assert full.get("error", "").startswith("Task queue is full")
        assert len(slot.queued) == MAX_QUEUED_TASKS

        # Finishing a running task starts queued items in FIFO order, still
        # respecting the two-active cap.
        controller.states["t_started_2"].status = "done"
        controller.on_terminal("t_started_2")
        await asyncio.sleep(0.05)
        assert [title for _, title in controller.started][-1] == "queued 0"
        active_after = [
            tid for tid, st in controller.states.items() if st.status == "running"
        ]
        assert len(active_after) == 2

    asyncio.run(go())


def test_queue_stays_serialized_when_origin_support_is_incomplete():
    async def go():
        # Switch on and delivery present, but the controller/entry are not
        # configured for task-scoped origins: still serialized.
        hook, slot, session, controller = _queue_setup(
            parallel_tasks=True,
            delivery=lambda tid, origin: None,
            per_task_origins=False,
            allow_scoped=False,
        )
        hook._install_task_router(slot, session, structured=True)
        assert hook._max_active_tasks(slot, slot.runtime) == 1
        await session.task_submitter(session, "first", mode="background", user=True)
        out2 = await session.task_submitter(session, "second", mode="background", user=True)
        assert out2["state"] == "queued"
        assert [title for _, title in controller.started] == ["first"]

    asyncio.run(go())
