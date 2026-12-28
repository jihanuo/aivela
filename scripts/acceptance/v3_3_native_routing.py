"""Native Windows integration: Wry -> authenticated Hub -> controller -> Wry.

Uses a deterministic in-memory model, dry-run tasks and an isolated profile.
Neither JS bridge nor command receipts are replaced. No live driver is mounted.
"""

import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from types import SimpleNamespace

import v3_1_ui_host_smoke as host
from v3_1_ui_host_smoke import base
from websockets.asyncio.server import serve

sys.path.insert(0, str(host.ROOT / "src"))
sys.path.insert(0, str(host.ROOT / "tests/aivela"))
from test_v3_3_command_routing import Model
from aivela.integration.production import RuntimeHook, _capabilities
from aivela.integration.task_control import TaskControlServer
from aivela.integration.selflock import ActiveWriteBindings, TaskRuntime
from aivela.tasks.controller import TaskController
from freefall.config import Config
from freefall.server import Hub


class OfflineHook(RuntimeHook):
    async def session_ready(self, session, **kwargs):
        slot = session._aivela_pending_slot
        self._active = slot
        slot.generation = 1
        self.model = Model()
        runtime = TaskRuntime(act=None)
        controller = TaskController(self.model, runtime, None, bindings=ActiveWriteBindings(), origin=session.id)
        entry = TaskControlServer(
            runtime, session=session, expected_session=session.id, bindings=controller.bindings, controller=controller
        )
        await entry.start()
        self.entry = entry
        self.controller = controller
        slot.runtime = SimpleNamespace(
            settings=SimpleNamespace(planner_backend="opencode"), task_control=entry, controller=controller
        )
        self._install_stop_wrapper(slot, slot.runtime, session)
        self._install_queue_drain(slot, slot.runtime, session)
        slot.ready.set()
        await session.emit(
            "runtime.ready",
            generation=1,
            backend="opencode",
            capabilities=_capabilities(slot.runtime, entry),
            control=dict(host="127.0.0.1", port=entry.port, token=entry.token, origin=session.id),
        )

    async def session_closed(self, session):
        if getattr(self, "entry", None):
            await self.entry.stop()


async def check_ui(session, hook, data):
    async def check(name, test):
        for _ in range(100):
            if test():
                data["checks"].append(name)
                return
            await asyncio.sleep(0.1)
        raise AssertionError(name)

    assert await base.wait_js(session.mgr, "typeof window.__ff?.state==='function'")

    def status():
        return hook.entry._status(hook._active.session_id, {})

    await base.eval_js(session.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'}));true")
    q = await base.connect_target(session.cdp_port, "Aivela Floating Quick", 40, 0.2)
    assert q

    def el(name):
        return f"""document.querySelector('[data-testid="{name}"]')"""

    field = el("command-textarea")

    async def wait(label, expr):
        assert await base.wait_js(q, expr, 8), label
        data["checks"].append(label)

    async def type_in(text):
        await wait("field ready", f"!!{field} && !{field}.disabled && !{field}.value")
        await base.eval_js(q, f"{field}.focus();true")
        await host.type_text(q, text)
        await wait("draft typed", f"{field}.value==={json.dumps(text)}")

    async def submit():
        await base.eval_js(q, f"{field}.focus();true")
        await host.press_key(q, "Enter", "Enter", 13)

    async def click(name):
        query = el(name)
        await wait(name, f"!!{query} && !{query}.disabled")
        await base.eval_js(q, query + ".click();true")

    try:
        await type_in("Summarize sample")
        await submit()
        await check("authenticated runtime", lambda: hasattr(hook, "entry"))
        await check("single task", lambda: len(hook.model.prompts) == 1)
        await wait("revision controls", "!!" + el("steer-toggle"))
        await type_in("Only East")
        await click("command-progress")
        await wait("draft preserved", f"{field}.value==='Only East'")
        await submit()
        await submit()
        await check("single revision", lambda: len(hook.model.steers) == 1)
        await check("applied", lambda: status()["command_receipts"][-1]["outcome"] == "applied")
        await wait("revision acknowledged", f"!{field}.value && !{field}.disabled")
        for pos, text in enumerate(
            ["修改另一份合同", "帮我整理项目进度表", "北京明天天气怎么样？", "Another sample"], 1
        ):
            await click("queue-toggle")
            await type_in(text)
            await submit()
            await check(f"queue {pos}", lambda pos=pos: len(status()["queue"]) == pos)
            await wait("enqueue acknowledged", f"!{field}.value && !{field}.disabled")
        assert len(hook.model.prompts) == len(hook.model.steers) == 1
        assert hook.controller.states["t1"].revision == 1
        data["checks"].append("four independent requests, no repeated revision")
        await click("queue-toggle")
        await type_in("Overflow")
        await submit()
        await check("queue full", lambda: status()["command_receipts"][-1]["outcome"] == "rejected")
        await wait("rejected draft retained", f"{field}.value==='Overflow' && !{field}.disabled")
        assert len(status()["queue"]) == 4
        await click("command-stop")
        await check("stopped", lambda: status()["queue_paused"] and len(hook.model.interrupted) == 1)
        assert len(hook.model.prompts) == 1
        for label in ("Tasks", "Remove", "Continue queue"):
            action = f"Array.from(document.querySelectorAll('button')).find(b=>!b.disabled&&b.textContent.trim()==={json.dumps(label)})"
            assert await base.wait_js(session.mgr, "!!" + action, 8), label
            await base.eval_js(session.mgr, action + ".click();true")
            if label == "Remove":
                await check("removed while paused", lambda: len(status()["queue"]) == 3 and status()["queue_paused"])
        await check("manual resume", lambda: len(hook.model.prompts) == 2)
        assert "帮我整理项目进度表" in hook.model.prompts[-1] and len(status()["queue"]) == 2
        data["checks"].append("next task identity")
    finally:
        assert hasattr(hook, "entry"), "no owner"
        data["outcomes"] = [r["outcome"] for r in status()["command_receipts"]]
        data["buttons"] = await base.eval_js(
            q, "Array.from(document.querySelectorAll('[data-testid]'),el=>el.dataset.testid)"
        )
        data["counts"] = [len(hook.model.prompts), len(hook.model.steers), len(status()["queue"])]


async def main():
    os.environ["FREEFALL_PLANNER_BACKEND"] = "opencode"
    os.environ["FREEFALL_COMPUTER_USE"] = "structured"
    token = secrets.token_hex(32)
    data = {"checks": [], "model": "in-memory", "mode": "dry-run"}
    with tempfile.TemporaryDirectory(prefix="v33-routing-", ignore_cleanup_errors=True) as folder:
        root = Path(folder)
        os.environ["FREEFALL_DATA_DIR"] = str(root / "data")
        cfg = Config(provider="fake:demo", decider="local", stt="off")
        hook = OfflineHook(cfg=cfg)
        hub = Hub(cfg, token, session_hook=hook)
        async with serve(hub.websocket, "127.0.0.1", 0, origins=[None], max_size=8 << 20) as server:
            url = f"ws://127.0.0.1:{server.sockets[0].getsockname()[1]}/v1/session"
            session = host.HostSession(
                root, env_extra=dict(FREEFALL_BRAIN_URL=url, FREEFALL_OWNER_BRAIN=url, FREEFALL_OWNER_TOKEN=token)
            )
            await session.launch()
            try:
                await check_ui(session, hook, data)
            finally:
                data["shutdown"] = await session.close()
                data["passed"] = sys.exc_info()[0] is None and data["shutdown"]["exit_code"] == 0
                (host.OUT_DIR / "native-routing.json").write_text(json.dumps(data, indent=2), encoding="utf8")
                print(data, flush=True)
            assert data["passed"]


if __name__ == "__main__":
    asyncio.run(main())
