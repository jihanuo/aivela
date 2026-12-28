"""V3.3 isolated runtime journey. Real Excel COM + local-only managed Edge.

No model, user browser profile or pre-existing spreadsheet is used. Run with
--excel to opt in to a private invisible COM instance. Never kills processes.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import pathlib
import subprocess
import sys
import tempfile
import time
import traceback

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests/aivela"), str(ROOT / "scripts/acceptance")]
from aivela.integration.task_control import TaskControlClient
from aivela.tasks.actions import NoActiveTask
from freefall.computer_use import ComputerUseGateway, TaskContext
from freefall.computer_use.contracts import Refused, StaleState
from freefall.computer_use.drivers.browser import BrowserAdapter, HybridDriver
from freefall.computer_use.drivers.office import ExcelComAdapter
from test_v3_3_command_routing import stack
from v3_browser_authorized_smoke import DummyPrimary
from v3_browser_multitab_external_smoke import _LocalServer
from v3_office_gateway_smoke import StubDriver


async def browser(section):
    with _LocalServer() as local, tempfile.TemporaryDirectory(prefix="v33-edge-") as tmp:
        browser = BrowserAdapter(headless=True, profile_root=tmp, enforce_policy_on_subresources=True)
        ctx = TaskContext("tab-probe", 0)
        terminal = []
        gw = ComputerUseGateway(HybridDriver(DummyPrimary(), browser), authorize=lambda *_: True,
                                on_action=lambda record: terminal.append(record["status"]))
        await gw.start()
        try:
            opened = await gw.browser_open(ctx, url=local.base + "/popup.html")
            if opened["status"] != "verified":
                section["open_status"] = opened["status"]
                section["open_error_kind"] = opened.get("error_kind")
                raise AssertionError(str(opened.get("reason", "browser_open failed"))[:250])
            profile = pathlib.Path(browser._profile_dir)
            assert profile.resolve().parent == pathlib.Path(tmp).resolve()
            first = (await browser.list_windows())[0].key
            old = (await browser.observe_window(first)).elements
            token = next(row["element_token"] for row in old if row["name"] == "Popup action")
            await browser.open_new_tab(local.base + "/popup.html")
            windows = await browser.list_windows()
            assert len(windows) == 2
            second = next(w.key for w in windows if w.key != first)
            await browser.focus_tab(second)
            for target in (first, second):
                try:
                    await browser.invoke(target, {"element_token": token}, "invoke", {})
                except StaleState:
                    continue
                raise AssertionError("old tab token usable")
            fresh = await browser.observe_window(second)
            second_token = next(r["element_token"] for r in fresh.elements if r["name"] == "Popup action")
            try:
                await browser.invoke(first, {"element_token": second_token}, "invoke", {})
            except StaleState:
                pass
            else:
                raise AssertionError("cross-tab token usable")
            token_result = await browser.invoke(second, {"element_token": second_token}, "invoke", {})
            assert token_result["ok"]
            for key, value in ((first, "idle"), (second, "clicked")):
                obs = await browser.observe_window(key)
                assert next(r for r in obs.elements if r["name"] == "popup-status")["value"] == value
            await browser._page.reload(wait_until="load")
            try:
                await browser.invoke(second, {"element_token": second_token}, "invoke", {})
            except StaleState:
                pass
            else:
                raise AssertionError("old document token usable")
            # Refused at URL validation; no DNS request or page load required.
            try:
                await browser.open_new_tab("https://unauthorized.invalid/")
            except Refused:
                pass
            else:
                raise AssertionError("unlisted host accepted")
            assert len(await browser.list_windows()) == 2
            section.update(isolated_profile=True, tabs=2, target_readback=["idle", "clicked"],
                           open_gateway=terminal, stale_after_open=True, cross_tab_refused=True,
                           stale_after_reload=True, unauthorized_before_creation=True,
                           hits=local.snapshot(), executable=pathlib.Path(browser.executable_path).name)
            # Freeze in the write-ahead hook on a real managed session.
            gw.on_prepare = lambda _: gw.emergency_stop("acceptance stop")
            refused = await gw.browser_open(ctx, url=local.base + "/next.html")
            assert refused["status"] == "refused" and not local.snapshot().get("/next.html")
            section["stopped_before_navigation"] = True
        finally:
            await gw.close()
        assert not profile.exists()
        section["profile_removed"] = True


class PrivateWorkbook(ExcelComAdapter):
    """Refuse a reused process or a changed workbook before every COM read/write."""

    def __init__(self):
        super().__init__(app_factory=self.create, owned_app=False, timeout=30)
        self.book = None
        self.pid = None

    def create(self):
        import win32com.client
        import win32process

        previous = set(win32process.EnumProcesses())
        app = win32com.client.DispatchEx("Excel.Application")
        pid = win32process.GetWindowThreadProcessId(app.Hwnd)[1]
        if not pid or pid in previous or app.Workbooks.Count or app.Visible:
            raise RuntimeError("could not prove Excel isolation")
        self.pid = pid
        app.DisplayAlerts = False
        app.EnableEvents = False
        try:
            self.book = app.Workbooks.Add()
            self.book.Worksheets(1).Name = "V33"
            return app
        except Exception:
            if self.book is not None:
                self.book.Close(False)
            if app.Workbooks.Count == 0:
                app.Quit()
            raise

    def _book(self, app):
        if app.Visible or app.Workbooks.Count != 1 or app.ActiveWorkbook.Name != self.book.Name:
            raise RuntimeError("unexpected workbook change")
        return self.book

    def close(self):
        if self._app is not None:
            def cleanup(app):
                self.book.Close(False)
                self.book = None
                if not app.Visible and app.Workbooks.Count == 0:
                    app.Quit()
                self._app = None
            self.call(cleanup)
        super().close()


async def excel(section):
    import win32process

    owner, model, controller, server, slot = stack()
    owner.target_app = "Excel"
    book = PrivateWorkbook()
    prepared, finished = [], []
    def permitted(task_id, revision):
        state = controller.states.get(task_id)
        return state is not None and state.revision == revision and state.status == "running"
    gw = ComputerUseGateway(
        StubDriver(), authorize=permitted,
        authorize_write=lambda ctx: controller.bindings.is_current(
            owner.id, ctx.task_id, ctx.task_revision, attempt_id=ctx.attempt_id
        ),
        office_adapters={"excel": book}, request_confirmation=lambda _: False,
        on_prepare=lambda r: prepared.append(r["action"]),
        on_action=lambda r: finished.append(r["status"]),
    )
    server.computer_use = gw
    slot.runtime.computer_use = gw
    await gw.start()
    await server.start()
    try:
        client = TaskControlClient("127.0.0.1", server.port, server.token, owner.id)
        async def write(rev, value):
            return await client._call("desktop_office_act", app="excel", desktop_op="write_range",
                                      expected_revision=rev,
                                      args={"sheet": "V33", "address": "A1", "values": [[value]]})
        await owner.send("a", "整理销售记录")
        first = await write(0, 27000)
        assert first["status"] == "verified"
        assert (await client.status("t1"))["task"]["revision"] == 0
        changed = await client._call("update", command_id="revise", task_id="t1",
                                     revision=0, instruction="只保留华东")
        assert changed["outcome"] == "applied" and changed["revision"] == 1
        assert (await write(1, 12000))["status"] == "verified"
        assert (await write(0, 999))["status"] == "stale"
        assert book.call(lambda app: book._book(app).Worksheets(1).Range("A1").Value) == 12000
        before = len(prepared)
        refused = await client._call("desktop_office_act", app="excel", desktop_op="save",
                                     expected_revision=2, args={})
        assert refused["status"] == "refused" and len(prepared) == before
        qid = (await owner.send("b", "修改另一份合同的标题"))["queue_id"]
        await client._call("cancel", task_id="t1", revision=1, command_id="cancel")
        snap = await client.status()
        assert snap["queue_paused"] and snap["queue"][0]["queue_id"] == qid
        assert len(model.prompts) == len(model.steers) == 1
        try:
            await write(2, 0)
        except NoActiveTask:
            pass
        else:
            raise AssertionError("late write accepted")
        assert book.call(lambda app: book._book(app).Worksheets(1).Range("A1").Value) == 12000
        await client._call("queue_clear", command_id="clear")
        assert not (await client.status())["queue"]
        # Independent COM probe after the controller journey. Simulate an
        # external edit, then try the previous observation against real Excel.
        snapshot = book.read_range("V33", "C2:C18")
        def manual_edit(app):
            book._book(app).Worksheets(1).Range("C7").Value = 900
        book.call(manual_edit)
        from freefall.computer_use.drivers.office import OfficeStale
        try:
            book.write_range("V33", "C7", [[999]], expected_revision=snapshot["revision"])
        except OfficeStale:
            assert book.read_range("V33", "C7")["values"] == [[900]]
            section["observed_range_external_edit_preserved"] = True
        else:
            raise AssertionError("stale overwrite after external edit")
        section.update(
            provider=book.call(lambda app: str(app.Name)), version=book.call(lambda app: str(app.Version)),
            new_hidden_instance=True, initial_value=27000, final_readback=12000, query_revision=0,
            revised_outcome=changed["outcome"], model="deterministic fake", prepared=prepared, finished=finished,
            stale_write_refused=True, save_declined=True, no_file_saved=True, queued_then_held=True,
            queued_then_cleared=True, stopped_late_write_refused=True,
        )
    finally:
        await server.stop()
        await gw.close()
    start = time.monotonic()
    for _ in range(600):
        if book.pid not in win32process.EnumProcesses():
            break
        await asyncio.sleep(.1)
    section["isolated_process_exited"] = book.pid not in win32process.EnumProcesses()
    section["cleanup_wait_s"] = round(time.monotonic() - start, 3)
    assert section["isolated_process_exited"]


async def main(opts):
    try:
        head = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        head = "unknown"
    evidence = {"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                "baseline": head + " + V3.4 worktree", "native_host": False}
    failed = 0
    for func in [browser] + ([excel] if opts.excel else []):
        section = evidence[func.__name__] = {}
        try:
            await func(section)
        except Exception as exc:
            failed += 1
            section.update(status="failed", error=type(exc).__name__)
            traceback.print_exc()
        else:
            section["status"] = "pass"
    content = json.dumps(evidence, indent=2, ensure_ascii=False)
    print(content)
    if opts.out:
        opts.out.parent.mkdir(parents=True, exist_ok=True)
        opts.out.write_text(content + "\n", encoding="utf8")
    return failed


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--excel", action="store_true")
    parser.add_argument("--out", type=pathlib.Path)
    sys.exit(asyncio.run(main(parser.parse_args())))
