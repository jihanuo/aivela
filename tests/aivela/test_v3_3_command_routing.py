"""V3.3 production router + real TaskControl socket; deterministic in-memory model."""
from __future__ import annotations

import asyncio
import json
import random
from types import SimpleNamespace

import pytest

from aivela.integration.command_receipts import CommandReceipts, MAX_RESULTS
from aivela.integration.live_coordinator import classify_intent
from aivela.integration.production import RuntimeHook, _RuntimeSlot, _looks_like_progress_query
from aivela.integration.selflock import ActiveWriteBindings, TaskRuntime
from aivela.integration.task_control import TaskControlClient, TaskControlServer
from aivela.tasks.actions import ActionRefused
from aivela.tasks.controller import TaskController
from freefall.server.session import Session


class Model:
    def __init__(self):
        self.prompts = []
        self.steers = []
        self.steer_result = {"applied": True}
        self.interrupted = []
        self.start_gate = asyncio.Event()
        self.steer_gate = asyncio.Event()
        self.start_gate.set()
        self.steer_gate.set()

    async def submit(self, text, *, task_id=None):
        self.prompts.append(text)
        i = len(self.prompts)
        await self.start_gate.wait()
        return {"task_id": f"t{i}", "session_id": f"oc{i}"}

    async def steer(self, task_id, reason):
        self.steers.append((task_id, reason))
        await self.steer_gate.wait()
        return self.steer_result

    async def interrupt(self, task_id):
        self.interrupted.append(task_id)


class Owner:
    owner = True
    id = "test-owner"
    target_app = "notepad"
    mode = "background"
    modes = {"background", "dry-run"}
    closed = False
    validate_mode = Session.validate_mode

    async def stop(self, notify=True):
        pass

    async def emit(self, *args, **kwargs):
        pass

    async def send(self, cid, text="独立任务", *, replay=False):
        data = {"command_id": cid, "text": text, "mode": self.mode, "scope": self.target_app, "replay": replay}
        return await Session.receive(self, json.dumps({"type": "input.task.enqueue", "data": data}))


def stack():
    owner, model = Owner(), Model()
    runtime = TaskRuntime(act=None)
    controller = TaskController(model, runtime, None, bindings=ActiveWriteBindings(), origin=owner.id)
    server = TaskControlServer(runtime, session=owner, expected_session=owner.id,
                               bindings=controller.bindings, controller=controller)
    app = SimpleNamespace(settings=SimpleNamespace(planner_backend="opencode"), task_control=server,
                          controller=controller)
    slot = _RuntimeSlot(generation=1, session=owner, session_id=owner.id, runtime=app)
    slot.ready.set()
    hook = RuntimeHook(cfg=None)
    hook._active = slot
    hook._install_task_router(slot, owner, structured=True)
    hook._install_stop_wrapper(slot, app, owner)
    hook._install_queue_drain(slot, app, owner)
    return owner, model, controller, server, slot


def status(server):
    return server._status(Owner.id, {})


def test_explicit_legacy_and_replay_do_not_cross_intent():
    async def go():
        owner, model, controller, server, slot = stack()
        initial = status(server)
        assert initial["task"] is None and not initial["queue"] and not initial["command_receipts"]
        assert all(initial["capabilities"][key] for key in
                   ("explicit_enqueue_v1", "queue_control_v1", "command_receipts_v1"))
        answer = await owner.send("a", "draft a summary", replay=True)
        assert answer["origin"] == "model" and answer["task_id"] == "t1"
        for i, text in enumerate(("修改另一份合同", "帮我整理项目进度表", "北京明天天气怎么样？", "暂停")):
            item = await owner.send(f"item{i}", text)
            assert item["outcome"] == "queued" and item["queue_position"] == i + 1
            assert not item["task_id"] and item["queue_id"].startswith("q_")
        assert (await owner.send("overflow"))["outcome"] == "rejected"
        assert controller.states["t1"].revision == 0 and not model.steers
        assert len(model.prompts) == 1 and len(slot.queued) == 4
        redacted = json.dumps([status(server)["command_receipts"], status(server)["queue"]], ensure_ascii=False)
        assert "合同" not in redacted and "summary" not in redacted
        assert (await owner.send("item0", "修改另一份合同"))["outcome"] == "queued"
        with pytest.raises(ActionRefused):
            await owner.send("item0", "change a different file")
        for text in ("帮我整理项目进度表", "北京明天天气怎么样？", "who won?"):
            assert not _looks_like_progress_query(text)
            assert classify_intent(text, [{"task_id": "t1", "revision": 0}]).kind != "query_status"
        assert _looks_like_progress_query("现在做到哪了？")
    asyncio.run(go())


def test_socket_stop_holds_queue_and_target_changes_block_resume():
    async def go():
        owner, model, controller, server, slot = stack()
        await server.start()
        try:
            client = TaskControlClient("127.0.0.1", server.port, server.token, owner.id)
            await owner.send("a")
            q1 = (await owner.send("b"))["queue_id"]
            q2 = (await owner.send("c"))["queue_id"]
            await client._call("cancel", command_id="stop", task_id="t1", revision=0)
            snap = await client.status()
            assert snap["queue_paused"] and len(snap["queue"]) == 2
            assert len(model.prompts) == 1
            owner.target_app = "editor"
            assert (await client.status())["queue"][0]["blocked"]
            with pytest.raises(ActionRefused):
                await client._call("queue_resume", command_id="resume")
            await client._call("queue_remove", command_id="rm", queue_id=q1)
            owner.target_app = "notepad"
            await client._call("queue_resume", command_id="resume2")
            snap = await client.status()
            assert not snap["queue"] and snap["task"]["id"] == "t2"
            rows = {row["command_id"]: row for row in snap["command_receipts"]}
            assert rows["b"]["outcome"] == "removed"
            assert rows["c"]["task_id"] == "t2" and rows["c"]["queue_id"] == q2
            assert rows["stop"]["intent"] == "cancel"
            with pytest.raises(ActionRefused):
                await client._call("queue_remove", command_id="rm2", queue_id=q2)
            await owner.send("d")
            await client._call("queue_clear", command_id="clear")
            assert not (await client.status())["queue"]
        finally:
            await server.stop()
    asyncio.run(go())


@pytest.mark.parametrize("changed", ["target_app", "mode", "capture_mode", "closed", "owner"])
def test_automatic_drain_never_retargets(changed):
    async def go():
        owner, model, controller, server, slot = stack()
        await owner.send("a")
        await owner.send("b")
        setattr(owner, changed, {"owner": False, "closed": True}.get(changed, "different"))
        controller._set(controller.states["t1"], "done")
        await asyncio.sleep(0)
        view = status(server)
        assert view["queue"][0]["blocked"] and len(model.prompts) == 1
    asyncio.run(go())


def test_receipts_only_confirm_applied_steers_and_reject_stale_retries():
    async def go():
        owner, model, controller, server, slot = stack()
        await owner.send("a")
        model.steer_result = {"applied": False, "status": "queued"}
        req = {"command_id": "rev1", "task_id": "t1", "revision": 0, "instruction": "private note"}
        a = await server._control("update", req, "transport-1")
        assert a["outcome"] == "applying" and a["revision"] == 1
        assert (await server._control("update", req, "transport-2"))["outcome"] == "applying"
        with pytest.raises(ActionRefused):
            await server._control("update", {**req, "command_id": "rev2", "revision": 1}, None)
        assert len(model.steers) == 1
        await controller.confirm_plan("t1", True)
        rows = {row["command_id"]: row for row in status(server)["command_receipts"]}
        assert rows["rev1"]["outcome"] == "applied" and "private note" not in str(rows)
        model.steer_result = {"applied": False, "status": "failed"}
        b = await server._control("update", {**req, "command_id": "rev3", "revision": 1}, None)
        assert b["outcome"] == "rejected" and b["phase"] == "paused"
    asyncio.run(go())


def test_stop_during_model_start_never_restores_unseen_task():
    async def go():
        owner, model, controller, server, slot = stack()
        model.start_gate.clear()
        first = asyncio.create_task(owner.send("a"))
        await asyncio.sleep(0)
        assert (await owner.send("a"))["outcome"] == "received"
        assert (await owner.send("b"))["outcome"] == "queued"
        await owner.stop()
        model.start_gate.set()
        assert (await first)["outcome"] == "superseded"
        assert not slot.queued and controller.states["t1"].status == "stopped"
        assert model.interrupted == ["t1"] and len(model.prompts) == 1
    asyncio.run(go())


def test_stop_and_revise_interleavings_100():
    async def go():
        for seed in range(100):
            owner, model, controller, server, slot = stack()
            await owner.send("first")
            await owner.send("second")
            model.steer_gate.clear()
            req = {"command_id": "change", "task_id": "t1", "revision": 0, "instruction": "adjust"}
            steer = asyncio.create_task(server._control("update", req, "r1"))
            await asyncio.sleep(0)
            rng = random.Random(seed)
            if rng.getrandbits(1):
                model.steer_gate.set()
                await asyncio.sleep(0)
            if rng.getrandbits(1):
                await owner.stop()
            else:
                await server._control("cancel", {"task_id": "t1", "revision": 1, "command_id": "cancel"}, None)
            model.steer_gate.set()
            await steer
            await asyncio.sleep(0)
            assert controller.states["t1"].status in ("stopped", "cancelled"), seed
            assert not controller.bindings.active(owner.id), seed
            assert len(model.prompts) == 1 and len(model.steers) == 1, seed
    asyncio.run(go())


def test_receipt_eviction_does_not_reissue_an_old_command():
    ledger = CommandReceipts()
    ledger.begin("pending", "revise", {})
    for i in range(MAX_RESULTS + 1):
        ledger.begin(str(i), "enqueue", {})
        ledger.set(str(i), "started")
    assert len(ledger.snapshot()) == MAX_RESULTS
    assert ledger.begin("pending", "revise", {})["outcome"] == "received"
    with pytest.raises(ActionRefused):
        ledger.begin("0", "enqueue", {})


def test_unknown_task_still_owns_capacity_until_stopped():
    async def go():
        owner, model, controller, server, slot = stack()
        await owner.send("a")
        await controller.on_event("t1", SimpleNamespace(kind="session.unknown"))
        assert (await owner.send("b"))["outcome"] == "queued"
        await owner.stop()
        assert model.interrupted == ["t1"] and len(model.prompts) == 1
        assert not slot.queued and not controller.bindings.active(owner.id)
    asyncio.run(go())


def test_stop_while_draining_writer_never_dispatches_steer():
    async def go():
        owner, model, controller, server, slot = stack()
        await owner.send("a")
        drain = asyncio.Event()
        controller._wait_writer = lambda *_: drain.wait()
        req = {"task_id": "t1", "command_id": "rev", "instruction": "revise", "revision": 0}
        update = asyncio.create_task(server._control("update", req, None))
        await asyncio.sleep(0)
        assert controller.states["t1"].status == "updating"
        await owner.stop()
        drain.set()
        assert (await update)["outcome"] == "superseded"
        assert not model.steers and not controller.bindings.active(owner.id)
    asyncio.run(go())


def test_late_resume_response_cannot_claim_success_after_stop():
    async def go():
        owner, model, controller, server, slot = stack()
        await owner.send("a")
        await controller.pause("t1")
        response = asyncio.Event()
        model.resume = lambda _: response.wait()
        pending = asyncio.create_task(controller.resume("t1", target_ok=True, last_action_ok=True))
        await asyncio.sleep(0)
        await owner.stop()
        response.set()
        assert (await pending)["resumed"] is False
        assert controller.states["t1"].status == "stopped"
        assert not controller.bindings.active(owner.id)
    asyncio.run(go())


def test_stop_freezes_every_binding_before_bounded_parallel_interrupt(monkeypatch):
    monkeypatch.setattr("aivela.tasks.controller.STOP_INTERRUPT_TIMEOUT_S", .04)

    async def go():
        owner, model, controller, server, slot = stack()
        controller.per_task_origins = True
        for text in ("first", "second"):
            await controller.start(text)
        assert all(controller.bindings.binding_for_task(tid) for tid in controller.states)
        native, release, interrupted = asyncio.Event(), asyncio.Event(), asyncio.Event()
        observed = []

        def snapshot():
            return [(s.status, controller.bindings.binding_for_task(tid)) for tid, s in controller.states.items()]

        async def audio_stop(notify=True):
            observed.append(snapshot())
            native.set()

        async def interrupt(task_id):
            observed.append(snapshot())
            model.interrupted.append(task_id)
            if task_id == "t1":
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    # A slow provider can even defer cancellation cleanup.
                    await release.wait()
            else:
                interrupted.set()

        owner._aivela_original_stop = audio_stop
        RuntimeHook(cfg=None)._install_stop_wrapper(slot, slot.runtime, owner)
        model.interrupt = interrupt
        try:
            stop = asyncio.create_task(owner.stop())
            await asyncio.wait_for(asyncio.gather(native.wait(), interrupted.wait()), .3)
            await asyncio.wait_for(stop, .3)
            assert observed == [[("stopped", None), ("stopped", None)]] * 3
            assert "unconfirmed" in controller.states["t1"].errors[-1]
            await owner.stop()
            assert sorted(model.interrupted) == ["t1", "t2"]
        finally:
            release.set()
            await asyncio.gather(*controller._stop_interrupts, return_exceptions=True)

    asyncio.run(go())


def test_terminal_history_catches_inter_poll_completions_and_preserves_source():
    async def go():
        owner, model, controller, server, slot = stack()
        for i in range(32):
            tid = (await owner.send(f"cmd{i}", f"example {i} {server.token}", replay=i == 31))["task_id"]
            await controller.cancel(tid)
        await owner.send("new")
        rows = status(server)["history"]
        assert len(rows) == 30 and [row["id"] for row in rows] == [f"t{i}" for i in range(3, 33)]
        assert rows[-1]["origin"] == "model" and rows[-2]["origin"] == "user"
        assert rows[-1]["phase"] == "cancelled" and status(server)["task"]["id"] == "t33"
        assert server.token not in str(rows) and all("constraints" not in r for r in rows)
        owner.target_app = "Changed"
        assert status(server)["history"] == rows
    asyncio.run(go())


def test_commit_intent_survives_truncated_titles_and_revisions():
    async def go():
        owner, model, controller, server, slot = stack()
        await owner.send("a", "介绍" * 120 + "提交订单")
        assert controller.states["t1"].commit_intent and "提交" not in controller.states["t1"].title
        await controller.cancel("t1")
        await owner.send("b", "阅读摘要")
        assert not controller.states["t2"].commit_intent
        await controller.update("t2", {}, "说明" * 120 + "提交订单")
        assert controller.states["t2"].commit_intent and "提交" not in controller.states["t2"].reason
    asyncio.run(go())


@pytest.mark.parametrize("cold", [True, False])
def test_owner_websocket_stop_does_not_wait_for_boot_or_submit(monkeypatch, cold):
    from freefall.server import Hub, owner_proof, OWNER_APP_ROLE
    from websockets.asyncio.client import connect
    from websockets.asyncio.server import serve

    monkeypatch.setenv("FREEFALL_PLANNER_BACKEND", "opencode")

    async def go():
        owner, model, controller, server, previous = stack()
        stop_seen, boot, finished = asyncio.Event(), asyncio.Event(), asyncio.Event()
        if not cold:
            boot.set()
            model.start_gate.clear()

        class SocketOwner(Owner):
            start = Session.start
            routines = ()
            def idle(self):
                pass

            async def create(self, data):
                self.errors = []

            async def emit(self, kind, **data):
                if kind == "error":
                    self.errors.append(data["code"])

            async def stop(self, notify=True):
                stop_seen.set()

            async def live_stop(self):
                pass

            async def receive(self, msg):
                assert callable(self.task_submitter)
                result = await Session.receive(self, msg)
                if "computer.input.nack" not in msg:
                    self.result = result
                    finished.set()

            async def close(self):
                pass

        class Hook(RuntimeHook):
            async def session_ready(self, session, **kwargs):
                slot = session._aivela_pending_slot
                await boot.wait()
                slot.runtime = previous.runtime
                self._active = slot
                slot.ready.set()

            async def session_closed(self, session):
                pass

        token, nonce = "x" * 40, "y" * 32
        connection = SocketOwner()
        hub = Hub(None, token, session_factory=lambda *a, **kw: connection, session_hook=Hook(cfg=None))
        async with serve(hub.websocket, "127.0.0.1", 0) as listener:
            port = listener.sockets[0].getsockname()[1]
            async with connect(f"ws://127.0.0.1:{port}/v1/session") as ws:
                await ws.send(json.dumps({"type": "session.create", "data": {
                    "owner_nonce": nonce, "owner_proof": owner_proof(token, OWNER_APP_ROLE, nonce)}}))
                event = {"type": "input.text.append", "data": {"text": "first"}} if cold else {
                    "type": "input.task.enqueue", "data": {"command_id": "x", "text": "first",
                    "mode": connection.mode, "scope": connection.target_app, "replay": False}}
                await ws.send(json.dumps(event))
                await ws.send(json.dumps({"type": "computer.input.nack", "data": {"scope": "escape"}}))
                await asyncio.wait_for(stop_seen.wait(), 2)
                assert not finished.is_set()
                boot.set()
                model.start_gate.set()
                await asyncio.wait_for(finished.wait(), 2)
                if cold:
                    assert not model.prompts and connection.errors == ["task_failed"]
                else:
                    assert connection.result["outcome"] == "superseded"
                    assert model.interrupted == ["t1"] and not controller.bindings.active(connection.id)
    asyncio.run(go())
