"""UI regression snapshots and v2 checks for Aivela.

Launches the real Aivela app with isolated APPDATA and no model/network call,
drives the floating shell and the settings window through WebView2 CDP, asserts
the v2 product invariants and writes screenshots. With a baseline directory it
also compares pixels.

Usage (from the repo root, on Windows):
    python scripts/acceptance/ui_snapshot.py
    python scripts/acceptance/ui_snapshot.py --update-baseline
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request

try:
    from websockets.asyncio.client import connect as wsconnect
except Exception as exc:  # pragma: no cover
    print(f"missing dependency: websockets ({exc})")
    sys.exit(2)

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = pathlib.Path(os.environ.get("AIVELA_APP") or (ROOT / "clients" / "target" / "debug" / "aivela.exe"))
BASELINE = ROOT / "scripts" / "acceptance" / "ui_baseline"
OUT = ROOT / "out" / "ui-snapshots"

user32 = None
try:
    import ctypes
    import ctypes.wintypes as wt
    user32 = ctypes.windll.user32
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    if hasattr(user32, "GetWindowTextW"):
        user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
        user32.IsWindowVisible.argtypes = [wt.HWND]
except Exception:
    pass


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def visible_windows() -> list[str]:
    if user32 is None:
        return []
    out: list[str] = []

    def cb(hwnd, _):
        if user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value:
                out.append(buf.value)
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return out


async def targets(port: int):
    def fetch():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
            return json.loads(r.read().decode())

    return await asyncio.to_thread(fetch)


async def eval_js(ws, expr, ident):
    await ws.send(json.dumps({"id": ident, "method": "Runtime.evaluate", "params": {"expression": expr, "returnByValue": True}}))
    while True:
        m = json.loads(await ws.recv())
        if m.get("id") == ident:
            res = m.get("result", {}).get("result", {})
            if res.get("subtype") == "error":
                raise AssertionError(res.get("description", "JS error"))
            return res.get("value")


async def ax_names_roles(ws, ident: int, roles: tuple[str, ...] = ("button", "textbox", "dialog", "status")):
    """Read the real Chromium accessibility tree (the data OS screen readers use)."""
    await ws.send(json.dumps({"id": ident, "method": "Accessibility.getFullAXTree"}))
    while True:
        m = json.loads(await ws.recv())
        if m.get("id") == ident:
            break
    nodes = m.get("result", {}).get("nodes", [])
    out = []
    for n in nodes:
        if n.get("ignored"):
            continue
        role = (n.get("role") or {}).get("value")
        name = (n.get("name") or {}).get("value") or ""
        if role in roles:
            out.append((role, name))
    return out


async def shot(ws, name: str, ident: int):
    await ws.send(json.dumps({"id": ident, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
    while True:
        m = json.loads(await ws.recv())
        if m.get("id") == ident:
            data = m.get("result", {}).get("data")
            assert data, f"no screenshot for {name}"
            (OUT / name).write_bytes(base64.b64decode(data))
            return


async def connect_target(port: int, title: str, tries: int = 80):
    for _ in range(tries):
        try:
            for p in await targets(port):
                if p.get("type") == "page" and p.get("title") == title:
                    return await wsconnect(p["webSocketDebuggerUrl"], max_size=16 << 20, proxy=None)
        except Exception:
            pass
        await asyncio.sleep(0.2)
    return None


async def wait_js(ws, expr: str, timeout_s: float = 8.0, ident: int = 50):
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        try:
            last = await eval_js(ws, expr, ident)
            if last:
                return last
        except Exception:
            pass
        await asyncio.sleep(0.15)
    return last


async def launch(tmp: pathlib.Path, onboarded: bool, language: str = "en"):
    name = "Aivela" if onboarded else ("Aivela-onb" if language == "en" else "Aivela-onb-zh")
    appdata = tmp / name
    (appdata / "Aivela").mkdir(parents=True, exist_ok=True)
    settings = {
        "backend": "opencode" if onboarded else "native",
        "provider": "deepseek" if onboarded else "demo",
        "model": "deepseek-flash" if onboarded else "demo",
        "stt": "deepseek:asr" if onboarded else "off",
        "mode": "dry-run",
        "private_app": "",
        "idle_visibility": "bar",
        "onboarded": onboarded,
        "start_in_background": True,
        "voice_replies": False,
        "live_speak": False,
        "theme": "light",
        "language": language,
        "reduced_motion": True,
    }
    (appdata / "Aivela" / "settings.json").write_text(json.dumps(settings), encoding="utf-8")
    cdp = free_port()
    env = dict(os.environ)
    env["APPDATA"] = str(appdata)
    env["PATH"] = r"D:\tools\opencode-1.19.6;" + env.get("PATH", "")
    env.update({
        "FREEFALL_BRAIN_URL": "ws://127.0.0.1:1/v1/session",
        "FREEFALL_OWNER_BRAIN": "ws://127.0.0.1:1/v1/session",
        "FREEFALL_OWNER_TOKEN": "a" * 64,
        "WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS": f"--remote-debugging-port={cdp}",
        "AIVELA_INSTANCE_MUTEX": "Local" + chr(92) + f"AivelaSnapshot-{cdp}",
        # Legacy V3.0 UI checks; the V3.1 React UI is covered by v3_1_* smokes.
        "AIVELA_UI_ENGINE": "legacy",
    })
    log = open(tmp / f"app-{name}.log", "w", encoding="utf-8")
    app = subprocess.Popen([str(APP)], env=env, stdout=log, stderr=subprocess.STDOUT)
    mgr = await connect_target(cdp, "Aivela", 120)
    assert mgr, f"Aivela manager page did not appear (exit={app.poll()})"
    ok = await wait_js(mgr, "typeof window.__ff === 'object'", 8.0, 101)
    assert ok, "manager script not ready"
    return app, mgr, cdp, log


async def close_app(app, ws, log=None):
    try:
        await ws.close()
    except Exception:
        pass
    if app.poll() is None:
        app.terminate()
        try:
            app.wait(timeout=5)
        except Exception:
            app.kill()
    if log is not None:
        log.close()


def task_snapshot(phase="running", notice=None):
    now = time.time()
    task = {
        "id": "ui-task-1", "revision": 2, "phase": phase, "title": "Type hello in Notepad",
        "verified_count": 2, "total": 3, "source": "aivela",
    }
    return {
        "schema_version": 1, "generation": 1, "seq": 1, "surface": "capsule", "mic": "off", "speech": "silent",
        "screen": {"state": "off", "scope_label": None}, "live_enabled": False,
        "task": task, "target": None,
        "capabilities": {"pause": True, "resume": True, "revise": True, "cancel": True, "target_tracking": True},
        "confirmation_pending": False, "notice": notice, "mic_level": 0,
        "theme": "light", "language": "en", "reduced_motion": True, "entry_style": "bar",
        "live_available": False, "drive_consent": False, "mode": "background", "private_app": "Notepad",
        "apps": [{"exe": "Notepad", "title": "Untitled - Notepad"}],
        "run": {
            "id": "ui-task-1", "revision": 2, "phase": phase, "title": "Type hello in Notepad",
            "app": "Notepad", "mode": "background", "started_at": now - 18, "finished_at": None,
            "last_error": "", "result_summary": "Typed hello in Notepad and verified the text.",
            "steps": [
                {"action_id": "a1", "operation": "observe:uia", "status": "succeeded", "revision": 0,
                 "evidence": {"count": 4}, "updated_at": now},
                {"action_id": "a2", "operation": "act:mcp", "status": "succeeded", "revision": 1,
                 "evidence": {"text": "hello"}, "updated_at": now},
                {"action_id": "a3", "operation": "verify:screen", "status": "running", "revision": 2,
                 "evidence": {}, "updated_at": now},
            ],
        },
    }


async def main_checks(tmp: pathlib.Path):
    app, mgr, cdp, log = await launch(tmp, onboarded=True)
    try:
        prim = await connect_target(cdp, "Aivela Floating", 80)
        assert prim, "floating primary window did not appear"
        ok = await wait_js(prim, "document.getElementById('barPill') && !document.getElementById('barPill').classList.contains('hidden')", 8.0, 102)
        assert ok, "floating input bar did not render"
        await asyncio.sleep(0.6)

        # 1. v2 startup: no manager window; only the compact floating input bar.
        wins = visible_windows()
        assert "Aivela Floating" in wins, f"floating bar not visible: {wins}"
        assert "Aivela" not in wins, f"manager window must stay hidden after onboarding: {wins}"
        bar = json.loads(await eval_js(prim, """JSON.stringify({
          text: document.getElementById('barText').textContent,
          w: Math.round(document.getElementById('barPill').getBoundingClientRect().width),
          rootW: innerWidth, rootH: innerHeight,
          mask: getComputedStyle(document.querySelector('#sail path')).strokeWidth,
          sail: document.querySelector('#sail path').getAttribute('d')
        })""", 110))
        assert bar["text"] == "Ask Aivie…", bar
        assert 220 <= bar["w"] <= 250, bar
        assert bar["rootW"] <= 300 and bar["rootH"] <= 90, bar
        assert "M32.71 10.39" in (bar["sail"] or ""), bar
        # Brand mark on the manager window (used by setup/settings).
        m = json.loads(await eval_js(mgr, "JSON.stringify({mask:getComputedStyle(document.querySelector('.tb-brand .brand-mark'),'::after').webkitMaskImage})", 111))
        assert "M32.71 10.39" in m["mask"], m
        ax = await ax_names_roles(prim, 113)
        assert ("button", "Ask Aivie…") in ax, f"floating bar button missing accessible name: {ax}"
        await shot(prim, "v2-bar.png", 112)

        # 2. Synthetic Task Run states (synthetic UI state; the backend contract
        # is covered by the Python/Rust unit tests).
        running = task_snapshot("running")
        await eval_js(prim, f"window.__floating.state({json.dumps(running)}); true", 120)
        await asyncio.sleep(0.5)
        run = json.loads(await eval_js(prim, """JSON.stringify({
          title: document.getElementById('taskTitle').textContent,
          sub: document.getElementById('taskSubText').textContent,
          hidden: document.getElementById('taskPill').classList.contains('hidden'),
          w: innerWidth, h: innerHeight
        })""", 121))
        assert run["title"] == "Type hello in Notepad" and not run["hidden"], run
        ax_run = await ax_names_roles(prim, 1211)
        assert ("button", "Pause") in ax_run and ("button", "Stop") in ax_run, f"task controls missing accessible names: {ax_run}"
        assert "2 / 3" in run["sub"], run
        assert run["w"] <= 420, run
        await shot(prim, "v2-running.png", 122)
        # U04: listening + running coexist in the same orthogonal state view.
        listen_snap = task_snapshot("running")
        listen_snap["mic"] = "listening"
        await eval_js(prim, f"window.__floating.state({json.dumps(listen_snap)}); true", 1221)
        await asyncio.sleep(0.3)
        both = json.loads(await eval_js(prim, "JSON.stringify({sub: document.getElementById('taskSubText').textContent, hidden: document.getElementById('taskPill').classList.contains('hidden')})", 1222))
        assert not both["hidden"] and "Listening" in both["sub"] and "2 / 3" in both["sub"], both
        await eval_js(prim, f"window.__floating.state({json.dumps(running)}); true", 1223)
        await asyncio.sleep(0.2)
        await eval_js(prim, "document.getElementById('taskCopy').click(); true", 123)
        await asyncio.sleep(0.4)
        panel = json.loads(await eval_js(prim, """JSON.stringify({
          hidden: document.getElementById('taskPanel').classList.contains('hidden'),
          steps: document.querySelectorAll('#tpTimeline .tstep').length,
          evidence: document.getElementById('tpEvidence').textContent
        })""", 124))
        assert not panel["hidden"] and panel["steps"] == 3, panel
        assert "2 / 3" in panel["evidence"], panel
        await shot(prim, "v2-panel.png", 125)

        result_snap = task_snapshot("completed", {"kind": "result", "text": "Done: Type hello in Notepad", "code": None})
        result_snap["run"] = dict(result_snap["run"], phase="completed", finished_at=time.time())
        await eval_js(prim, f"window.__floating.state({json.dumps(result_snap)}); true", 126)
        await asyncio.sleep(0.4)
        res = json.loads(await eval_js(prim, """JSON.stringify({
          hidden: document.getElementById('resultCard').classList.contains('hidden'),
          title: document.getElementById('rcTitle').textContent,
          text: document.getElementById('rcText').textContent
        })""", 127))
        assert not res["hidden"] and "verified the text" in res["text"], res
        await shot(prim, "v2-result.png", 128)

        err_snap = task_snapshot("failed", {"kind": "error", "text": "The engine is not ready.", "code": None})
        err_snap["task"] = dict(err_snap["task"], phase="failed")
        await eval_js(prim, f"window.__floating.state({json.dumps(err_snap)}); true", 129)
        await asyncio.sleep(0.4)
        err = json.loads(await eval_js(prim, """JSON.stringify({
          hidden: document.getElementById('errorCard').classList.contains('hidden'),
          text: document.getElementById('ecText').textContent
        })""", 130))
        assert not err["hidden"] and "engine is not ready" in err["text"], err
        await shot(prim, "v2-error.png", 131)

        # 3. Focusable input pill: open, scope popover, Escape returns to bar.
        await eval_js(prim, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true", 140)
        quick = await connect_target(cdp, "Aivela Floating Quick", 50)
        assert quick, "input window did not open"
        await asyncio.sleep(0.6)
        q = json.loads(await eval_js(quick, """JSON.stringify({
          ph: document.getElementById('q-input').placeholder,
          disabled: document.getElementById('q-send').disabled,
          w: innerWidth, h: innerHeight
        })""", 141))
        assert q["ph"] == "Ask Aivie…" and q["disabled"] is True, q
        ax_q = await ax_names_roles(quick, 1411, roles=("textbox", "button"))
        assert any(role == "textbox" and name == q["ph"] for role, name in ax_q), f"quick input textbox accessible name does not match the visible language: {ax_q} vs {q['ph']}"
        assert q["w"] <= 580 and q["h"] <= 100, q
        await shot(quick, "v2-input.png", 142)
        await eval_js(quick, "document.getElementById('q-input').value='open Notepad'; document.getElementById('q-input').dispatchEvent(new Event('input')); true", 143)
        assert await eval_js(quick, "document.getElementById('q-send').disabled === false", 144), "send did not enable"
        await eval_js(quick, "document.getElementById('scopeChip').click(); true", 145)
        await asyncio.sleep(0.35)
        scope = json.loads(await eval_js(quick, """JSON.stringify({
          hidden: document.getElementById('scopePop').classList.contains('hidden'),
          items: Array.from(document.querySelectorAll('#scopePop .sp-item')).map(x => x.textContent)
        })""", 146))
        assert not scope["hidden"] and any("In-app" in x for x in scope["items"]), scope
        await shot(quick, "v2-scope.png", 147)
        await eval_js(quick, "document.getElementById('q-input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); true", 148)
        await asyncio.sleep(0.2)
        assert await eval_js(quick, "document.getElementById('scopePop').classList.contains('hidden')", 149), "Escape should close scope first"
        await eval_js(quick, "document.getElementById('q-input').dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true})); true", 150)
        await asyncio.sleep(0.6)
        assert await eval_js(prim, "!document.getElementById('barPill').classList.contains('hidden')", 151), "bar did not return after input closed"
        try:
            await quick.close()
        except Exception:
            pass

        # 4. Settings window: only opened on demand; tabs, entry style, Live
        # voice config, language and theme persistence.
        await eval_js(prim, "window.ipc.postMessage(JSON.stringify({cmd:'open_settings'})); true", 160)
        await asyncio.sleep(0.7)
        wins = visible_windows()
        assert "Aivela" in wins, f"settings window did not open: {wins}"
        await eval_js(mgr, "document.querySelector('#settingsNav [data-tab=\"general\"]').click(); true", 161)
        await asyncio.sleep(0.2)
        settings = json.loads(await eval_js(mgr, """JSON.stringify({
          tabs: Array.from(document.querySelectorAll('#settingsNav .m-tab')).map(b => b.dataset.tab),
          active: (document.querySelector('#settingsNav .m-tab.active') || {}).dataset.tab,
          entry: document.querySelectorAll('#stEntryChoice .choice-card').length,
          entryOn: (document.querySelector('#stEntryChoice .choice-card.on') || {}).dataset.entry,
          title: document.querySelector('#settingsMount h2').textContent
        })""", 162))
        assert settings["tabs"] == ["general", "model", "voice", "apps", "history", "advanced"], settings
        assert settings["active"] == "general" and settings["entry"] == 3 and settings["entryOn"] == "bar", settings
        autoq = json.loads(await eval_js(mgr, "JSON.stringify({has: !!document.getElementById('stAutoQuiet'), checked: document.getElementById('stAutoQuiet') && document.getElementById('stAutoQuiet').checked, label: (document.querySelector('#stAutoQuiet') && document.querySelector('#stAutoQuiet').closest('.switch-row') || {}).innerText || ''})", 1621))
        assert autoq["has"] and autoq["checked"] is True and "full-screen" in autoq["label"], autoq
        await eval_js(mgr, "document.getElementById('stAutoQuiet').click(); true", 1622)
        assert await wait_js(mgr, "S.settings.auto_quiet_fullscreen === false", 5.0, 1623), "auto quiet toggle did not persist"
        await eval_js(mgr, "document.getElementById('stAutoQuiet').click(); true", 1624)
        assert await wait_js(mgr, "S.settings.auto_quiet_fullscreen === true", 5.0, 1625), "auto quiet toggle did not restore"
        await shot(mgr, "v2-settings.png", 163)
        # Entry style choice persists through Rust and switches the floating
        # window between the input bar and the compact icon.
        await eval_js(mgr, "document.querySelector('#stEntryChoice [data-entry=\"icon\"]').click(); true", 1631)
        ok = await wait_js(mgr, "S.settings.idle_visibility === 'icon'", 6.0, 1632)
        assert ok, "entry style did not persist"
        await asyncio.sleep(0.5)
        ic = json.loads(await eval_js(prim, "JSON.stringify({icon: !document.getElementById('iconBtn').classList.contains('hidden'), bar: !document.getElementById('barPill').classList.contains('hidden'), w: innerWidth, h: innerHeight})", 1633))
        assert ic["icon"] and not ic["bar"] and ic["w"] <= 120 and ic["h"] <= 120, ic
        await eval_js(mgr, "document.querySelector('#stEntryChoice [data-entry=\"bar\"]').click(); true", 1634)
        ok = await wait_js(mgr, "S.settings.idle_visibility === 'bar'", 6.0, 1635)
        assert ok, "entry style did not switch back"
        await eval_js(mgr, "document.querySelector('#stEntryChoice [data-entry=\"bar\"]').click(); true", 1636)

        await eval_js(mgr, "document.querySelector('#settingsNav [data-tab=\"model\"]').click(); true", 164)
        await asyncio.sleep(0.25)
        model = json.loads(await eval_js(mgr, "JSON.stringify({placeholder: document.getElementById('stApiKey').placeholder, runtime: document.getElementById('stBackend').selectedOptions[0].textContent})", 165))
        assert ("Paste your DeepSeek API key" in model["placeholder"]) or ("Saved" in model["placeholder"]), model
        assert "OpenCode" not in model["runtime"] and "Smart agent engine" in model["runtime"], model
        await eval_js(mgr, "document.querySelector('#settingsNav [data-tab=\"voice\"]').click(); true", 166)
        await asyncio.sleep(0.25)
        live = json.loads(await eval_js(mgr, "JSON.stringify({opts: Array.from(document.getElementById('stLiveProvider').options).map(o=>o.value), gemini: !!document.getElementById('stGeminiKey'), dash: !!document.getElementById('stDashKey')})", 167))
        assert len(live["opts"]) == 5 and live["opts"][0] == "off" and live["gemini"] and live["dash"], live
        await eval_js(mgr, "document.querySelector('#settingsNav [data-tab=\"apps\"]').click(); true", 168)
        await asyncio.sleep(0.25)
        assert await eval_js(mgr, "document.querySelectorAll('#stModeCards .mode-card').length === 4", 169), "mode cards missing"
        await shot(mgr, "v2-settings-apps.png", 170)

        # Language switch applies and persists through Rust.
        await eval_js(mgr, "document.querySelector('#settingsNav [data-tab=\"general\"]').click(); true", 171)
        await asyncio.sleep(0.2)
        await eval_js(mgr, "(() => { const s=document.getElementById('stLanguage'); s.value='zh-CN'; s.dispatchEvent(new Event('change')); return true; })()", 172)
        ok = await wait_js(mgr, "S.settings.language === 'zh-CN' && document.documentElement.lang === 'zh-CN'", 6.0, 173)
        assert ok, "language switch did not persist"
        zh = json.loads(await eval_js(mgr, "JSON.stringify({title: document.querySelector('#settingsMount h2').textContent, tab: document.querySelector('#settingsNav .m-tab').textContent})", 174))
        assert "常规与悬浮条" in zh["title"] and "常规与悬浮条" in zh["tab"], zh
        await shot(mgr, "v2-settings-zh.png", 175)
        await eval_js(mgr, "(() => { const s=document.getElementById('stLanguage'); s.value='en'; s.dispatchEvent(new Event('change')); return true; })()", 176)
        ok = await wait_js(mgr, "S.settings.language === 'en' && document.documentElement.lang === 'en'", 6.0, 177)
        assert ok, "language switch back to en failed"

        # Theme switch persists (Rust apply_settings) and updates the UI.
        await eval_js(mgr, "(() => { const s=document.getElementById('stTheme'); s.value='dark'; s.dispatchEvent(new Event('change')); return true; })()", 178)
        ok = await wait_js(mgr, "S.settings.theme === 'dark' && document.body.dataset.theme === 'dark'", 6.0, 179)
        assert ok, "dark theme did not persist"
        await shot(mgr, "v2-settings-dark.png", 180)
        await eval_js(mgr, "(() => { const s=document.getElementById('stTheme'); s.value='light'; s.dispatchEvent(new Event('change')); return true; })()", 181)
        await wait_js(mgr, "S.settings.theme === 'light' && document.body.dataset.theme === 'light'", 6.0, 182)

        # History tab and closing back to the floating entry.
        await eval_js(mgr, "document.querySelector('#settingsNav [data-tab=\"history\"]').click(); true", 183)
        await asyncio.sleep(0.3)
        assert await eval_js(mgr, "!!document.getElementById('settingsMount').textContent.includes('History')", 184), "history tab missing"
        await eval_js(mgr, "window.ipc.postMessage(JSON.stringify({cmd:'hide'})); true", 185)
        await asyncio.sleep(0.6)
        assert "Aivela Floating" in visible_windows(), "floating entry missing after closing settings"
        assert "Aivela" not in visible_windows(), "settings window should hide, not exit"
    finally:
        await close_app(app, mgr, log)

    # 5. Onboarding: the only startup that shows the settings window.
    app, mgr, cdp, log = await launch(tmp, onboarded=False)
    try:
        await asyncio.sleep(0.8)
        wins = visible_windows()
        assert "Aivela" in wins, f"onboarding window not visible: {wins}"
        onb = json.loads(await eval_js(mgr, """JSON.stringify({
          onb: !document.getElementById('onboarding').classList.contains('hidden'),
          ws: !document.getElementById('workspace').classList.contains('hidden'),
          scenes: document.querySelectorAll('#onbScenarios .scenario').length,
          next: document.getElementById('onbNext1').textContent
        })""", 190))
        assert onb["onb"] and not onb["ws"] and onb["scenes"] == 4, onb
        assert onb["next"] == "Get started", onb
        await shot(mgr, "v2-onboarding.png", 191)
        # Walk through the three steps with the demo provider; finish hides the
        # setup window and shows the floating bar.
        await eval_js(mgr, "document.getElementById('onbNext1').click(); true", 192)
        await asyncio.sleep(0.2)
        await eval_js(mgr, "document.querySelector('[data-onb-provider=\"demo\"]').click(); true", 193)
        await asyncio.sleep(0.2)
        await eval_js(mgr, "document.getElementById('onbNext2').click(); true", 194)
        await asyncio.sleep(0.2)
        assert await eval_js(mgr, "!document.getElementById('onbStep3').classList.contains('hidden')", 195), "onboarding step 3 missing"
        await eval_js(mgr, "document.getElementById('onbAgree').checked = true; document.getElementById('onbFinish').click(); true", 196)
        prim = await connect_target(cdp, "Aivela Floating", 40)
        if prim:
            await wait_js(prim, "document.getElementById('barPill') && !document.getElementById('barPill').classList.contains('hidden')", 8.0, 197)
            try:
                await prim.close()
            except Exception:
                pass
        await asyncio.sleep(0.8)
        wins = visible_windows()
        assert "Aivela" not in wins, f"setup window should close after finishing onboarding: {wins}"
        assert "Aivela Floating" in wins, f"floating bar should appear after onboarding: {wins}"
    finally:
        await close_app(app, mgr, log)

    # 6. Chinese onboarding (language=zh-CN).
    app, mgr, cdp, log = await launch(tmp, onboarded=False, language="zh-CN")
    try:
        await asyncio.sleep(0.8)
        zh = json.loads(await eval_js(mgr, "JSON.stringify({next: document.getElementById('onbNext1').textContent, step: document.getElementById('onbStepText').textContent, lang: document.documentElement.lang})", 200))
        assert zh["next"] == "开始设置" and zh["step"] == "第 1 步，共 3 步" and zh["lang"] == "zh-CN", zh
        await shot(mgr, "v2-onboarding-zh.png", 201)
    finally:
        await close_app(app, mgr, log)


def compare_baseline(names: list[str], update: bool) -> None:
    if update:
        BASELINE.mkdir(parents=True, exist_ok=True)
    elif not BASELINE.exists():
        print(f"NOTE: no baseline at {BASELINE}; screenshots written for review")
        return
    try:
        from PIL import Image, ImageChops, ImageStat
    except Exception:
        print("NOTE: Pillow not installed; skipping pixel comparison")
        return
    for name in names:
        out = OUT / name
        if not out.exists():
            print(f"NOTE: screenshot missing {name}")
            continue
        base = BASELINE / name
        if update:
            shutil.copyfile(out, base)
            continue
        if not base.exists():
            print(f"BASELINE missing {name} (run --update-baseline after intentional UI changes)")
            continue
        a = Image.open(out).convert("RGB")
        b = Image.open(base).convert("RGB")
        if a.size != b.size:
            raise AssertionError(f"{name}: size changed {b.size} -> {a.size}")
        diff = ImageChops.difference(a, b)
        stat = ImageStat.Stat(diff)
        mean = sum(stat.mean) / 3.0
        if mean > 2.0:
            raise AssertionError(f"{name}: screenshot differs from baseline (mean diff {mean:.2f})")
        print(f"OK {name} (mean diff {mean:.2f})")


async def amain(update_baseline: bool) -> int:
    if not APP.is_file():
        print(f"app binary not found: {APP} (set AIVELA_APP or build freefall-app)")
        return 2
    OUT.mkdir(parents=True, exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="aivela-ui-snap-"))
    try:
        await main_checks(tmp)
        names = [
            "v2-bar.png", "v2-running.png", "v2-panel.png", "v2-result.png", "v2-error.png",
            "v2-input.png", "v2-scope.png", "v2-settings.png", "v2-settings-apps.png",
            "v2-settings-zh.png", "v2-settings-dark.png", "v2-onboarding.png", "v2-onboarding-zh.png",
        ]
        compare_baseline(names, update_baseline)
        print("UI checks passed; snapshots in", OUT)
        return 0
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--update-baseline", action="store_true")
    args = ap.parse_args()
    sys.exit(asyncio.run(amain(args.update_baseline)))
