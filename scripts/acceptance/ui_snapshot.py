"""UI regression snapshots and Sprint-1 checks for Aivela.

Launches the real Aivela app with isolated APPDATA and no model/network call,
drives it through the WebView2 CDP endpoint, asserts the P0 UI invariants and
writes screenshots. With a baseline directory it also compares pixels.

Usage (from the repo root, on Windows):
    python scripts/acceptance/ui_snapshot.py
    python scripts/acceptance/ui_snapshot.py --update-baseline
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import ctypes
import ctypes.wintypes as wt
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

user32 = ctypes.windll.user32
EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
if hasattr(user32, "GetWindowTextW"):
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.IsWindowVisible.argtypes = [wt.HWND]


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def visible_windows() -> list[str]:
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


async def shot(ws, name: str, ident: int):
    await ws.send(json.dumps({"id": ident, "method": "Page.captureScreenshot", "params": {"format": "png"}}))
    while True:
        m = json.loads(await ws.recv())
        if m.get("id") == ident:
            data = m.get("result", {}).get("data")
            assert data, f"no screenshot for {name}"
            (OUT / name).write_bytes(base64.b64decode(data))
            return


async def launch(tmp: pathlib.Path, onboarded: bool, language: str = "en"):
    appdata = tmp / ("Aivela" if onboarded else ("Aivela-onb" if language == "en" else "Aivela-onb-zh"))
    (appdata / "Aivela").mkdir(parents=True, exist_ok=True)
    settings = {
        "backend": "opencode" if onboarded else "native",
        "provider": "deepseek" if onboarded else "demo",
        "model": "deepseek-flash" if onboarded else "demo",
        "stt": "deepseek:asr" if onboarded else "off",
        "mode": "background",
        "private_app": "Notepad",
        "desktop_state": True,
        "task_control": True,
        "onboarded": onboarded,
        "start_in_background": False,
        "voice_replies": True,
        "live_speak": True,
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
        # Isolated single-instance lock so a manually running Aivela does not
        # block the snapshot/test instance.
        "AIVELA_INSTANCE_MUTEX": "Local" + chr(92) + f"AivelaSnapshot-{cdp}",
    })
    app = subprocess.Popen([str(APP)], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    page = None
    for _ in range(100):
        await asyncio.sleep(0.25)
        try:
            for p in await targets(cdp):
                if p.get("type") == "page" and p.get("title") == "Aivela":
                    page = p
        except Exception:
            pass
        if page:
            break
    assert page, f"Aivela page did not appear (exe launched: {app.poll()})"
    ws = await wsconnect(page["webSocketDebuggerUrl"], max_size=16 << 20, proxy=None)
    for i in range(50):
        if await eval_js(ws, "typeof window.__ff === 'object'", 100 + i):
            break
        await asyncio.sleep(0.2)
    await asyncio.sleep(0.8)
    return app, ws, cdp


def stop(app, ws):
    awaitable = ws.close()
    return awaitable, app


async def close_app(app, ws):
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


async def main_checks(tmp: pathlib.Path):
    app, ws, cdp = await launch(tmp, onboarded=True)
    try:
        # 1. Brand mark: the gradient avatars must render the white sailboat
        # mask, never a filtered full-colour tile.
        marks = json.loads(await eval_js(ws, "JSON.stringify(Array.from(document.querySelectorAll('.brand-mark')).map(e => getComputedStyle(e).webkitMaskImage))", 200))
        assert len(marks) >= 2, f"brand marks missing: {marks}"
        assert any("M35.5 8.5" in m for m in marks), f"wrong brand mask: {marks}"
        assert any("M10.5 54" in m for m in marks), f"sail arc missing from brand mask: {marks}"
        filtered = await eval_js(ws, "Array.from(document.querySelectorAll('.hero-avatar img, .rail-avatar img, .answer-avatar img')).length", 201)
        assert filtered == 0, "full-colour logo images still filtered into avatars"
        live_btn = json.loads(await eval_js(ws, "JSON.stringify({disabled: document.getElementById('liveBtn').disabled, title: document.getElementById('liveBtn').title})", 209))
        assert live_btn["disabled"] is True, live_btn
        assert "Settings" in live_btn["title"], live_btn
        await shot(ws, "home-light.png", 210)

        # 1b. Sprint 2: user-language mode labels, scope summary and a Task Run
        # View driven by the new `run` snapshot shape (synthetic UI state here;
        # the backend contract is covered by the Python/Rust unit tests).
        modes = json.loads(await eval_js(ws, "JSON.stringify(Array.from(document.querySelectorAll('#modes button')).map(b => b.textContent))", 211))
        assert modes == ["Preview only", "In-app", "Control PC", "Show me"], modes
        scope = await eval_js(ws, "document.getElementById('scopeSummary').textContent", 212)
        assert "In-app" in scope and "Notepad" in scope, scope
        await eval_js(ws, """(() => {
          const now = Date.now() / 1000;
          S.desktop = Object.assign({}, S.desktop || {}, {
            task: { id: 'ui-run-1', revision: 2, phase: 'running' },
            task_phase: 'running',
            capabilities: { pause: true, resume: true, revise: true, cancel: true }
          });
          S.run = {
            id: 'ui-run-1', revision: 2, phase: 'running', title: 'Type hello in Notepad',
            app: 'Notepad', mode: 'background', started_at: now - 18, updated_at: now,
            finished_at: null, verified_count: 2, total: 3, last_error: '', result_summary: '',
            steps: [
              { action_id: 'a1', operation: 'observe:uia', status: 'succeeded', revision: 0, evidence: { count: 4 }, updated_at: now },
              { action_id: 'a2', operation: 'act:mcp', status: 'succeeded', revision: 1, evidence: { text: 'hello' }, updated_at: now },
              { action_id: 'a3', operation: 'verify:screen', status: 'running', revision: 2, evidence: {}, updated_at: now }
            ]
          };
          renderHome();
          return true;
        })()""", 213)
        run = json.loads(await eval_js(ws, """JSON.stringify({
          title: (document.querySelector('#taskCard .run-card .task-title') || {}).textContent,
          phase: (document.querySelector('#taskCard .run-phase') || {}).textContent,
          steps: document.querySelectorAll('#taskCard .tstep').length,
          evidence: Array.from(document.querySelectorAll('#taskCard .evidence-chip')).map(e => e.textContent),
          actions: Array.from(document.querySelectorAll('#taskCard .run-actions [data-act]')).map(e => e.dataset.act),
          placeholder: document.getElementById('cmdInput').placeholder
        })""", 214))
        assert run["title"] == "Type hello in Notepad", run
        assert "Working" in run["phase"], run
        assert run["steps"] == 3, run
        assert any("2 / 3 verified" in e for e in run["evidence"]), run
        assert {"task-pause", "task-revise", "task-cancel"}.issubset(set(run["actions"])), run
        assert "progress" in run["placeholder"].lower(), run
        await shot(ws, "run-view-light.png", 215)
        await eval_js(ws, """(() => {
          const now = Date.now() / 1000;
          S.desktop.task = { id: 'ui-run-1', revision: 2, phase: 'completed' };
          S.desktop.task_phase = 'completed';
          S.run = Object.assign({}, S.run, { phase: 'completed', finished_at: now, result_summary: 'Typed hello in Notepad and verified the text.' });
          renderHome();
          return true;
        })()""", 216)
        done = json.loads(await eval_js(ws, """JSON.stringify({
          result: (document.querySelector('#taskCard .run-result-text') || {}).textContent,
          actions: Array.from(document.querySelectorAll('#taskCard .run-result-actions [data-act]')).map(e => e.dataset.act),
          activeActions: document.querySelectorAll('#taskCard .run-actions [data-act]').length
        })""", 217))
        assert "verified the text" in (done["result"] or ""), done
        assert "run-again" in done["actions"] and "run-dismiss" in done["actions"], done
        assert done["activeActions"] == 0, done
        await shot(ws, "run-done-light.png", 218)
        await eval_js(ws, "S.run = null; S.desktop.task = null; S.desktop.task_phase = null; dismissedRunKey = ''; renderHome(); true", 219)

        # 2. Theme toggle must round-trip through Rust settings (not snap back).
        await eval_js(ws, "document.getElementById('themeBtn').click(); true", 220)
        ok = False
        for _ in range(40):
            await asyncio.sleep(0.15)
            state = json.loads(await eval_js(ws, "JSON.stringify({theme: S && S.settings && S.settings.theme, dom: document.body.dataset.theme})", 221))
            if state.get("theme") == "dark" and state.get("dom") == "dark":
                ok = True
                break
        assert ok, f"dark theme did not persist: {state}"
        await shot(ws, "home-dark.png", 230)
        await eval_js(ws, "document.getElementById('themeBtn').click(); true", 231)
        for _ in range(30):
            await asyncio.sleep(0.15)
            state = json.loads(await eval_js(ws, "JSON.stringify({theme: S && S.settings && S.settings.theme, dom: document.body.dataset.theme})", 232))
            if state.get("theme") == "light" and state.get("dom") == "light":
                break
        assert state.get("theme") == "light", f"light theme did not restore: {state}"

        # 3. Settings copy: no environment-variable placeholder / internal runtime label.
        await eval_js(ws, "document.getElementById('navSettings').click(); true", 240)
        await asyncio.sleep(0.4)
        copy = json.loads(await eval_js(
            ws,
            "JSON.stringify({placeholder: document.getElementById('stApiKey').placeholder, runtime: document.getElementById('stBackend').selectedOptions[0].textContent})",
            241,
        ))
        assert ("Paste your DeepSeek API key" in copy["placeholder"]) or ("Saved" in copy["placeholder"] and "leave blank" in copy["placeholder"]), copy
        assert "OpenCode" not in copy["runtime"] and "Smart agent engine" in copy["runtime"], copy
        await shot(ws, "settings-light.png", 250)
        # Voice pane exposes the configurable Live provider and provider keys.
        await eval_js(ws, "document.querySelector('.set-tab[data-stab=\"voice\"]').click(); true", 2501)
        live_cfg = json.loads(await eval_js(ws, """JSON.stringify({
          options: Array.from(document.getElementById('stLiveProvider').options).map(o => o.value),
          selected: document.getElementById('stLiveProvider').value,
          gemini: !!document.getElementById('stGeminiKey'),
          dashscope: !!document.getElementById('stDashKey')
        })""", 2502))
        assert live_cfg["options"] == ["off", "gemini-live:gemini-live-1", "gemini-live:gemini-4-live", "openai-realtime:gpt-realtime-2.1", "qwen:qwen3.8-omni-flash-realtime"], live_cfg
        assert live_cfg["selected"] == "off" and live_cfg["gemini"] and live_cfg["dashscope"], live_cfg
        await shot(ws, "settings-voice-light.png", 2503)

        # 3b. Interface language: Settings -> Behavior has Follow Windows /
        # English / 简体中文. Switching applies immediately, persists through
        # Rust (no brain restart) and reaches the floating quick panel.
        await eval_js(ws, "document.querySelector('.set-tab[data-stab=\"behavior\"]').click(); true", 242)
        langs = json.loads(await eval_js(ws, "JSON.stringify(Array.from(document.getElementById('stLanguage').options).map(o => o.value))", 243))
        assert langs == ["system", "en", "zh-CN"], langs
        await eval_js(ws, "(() => { const s = document.getElementById('stLanguage'); s.value = 'zh-CN'; s.dispatchEvent(new Event('change')); return true; })()", 244)
        zh_ok = False
        for _ in range(40):
            await asyncio.sleep(0.15)
            st = json.loads(await eval_js(ws, "JSON.stringify({lang: S && S.settings && S.settings.language, html: document.documentElement.lang, tab: (document.querySelector('.set-tab[data-stab=\"model\"]') || {}).textContent, hint: (document.getElementById('stLanguage') || {}).title})", 245))
            if st.get("lang") == "zh-CN" and st.get("html") == "zh-CN" and "模型与密钥" in (st.get("tab") or ""):
                zh_ok = True
                break
        assert zh_ok, f"language switch to zh-CN did not persist: {st}"
        await shot(ws, "settings-zh.png", 246)
        await eval_js(ws, "document.getElementById('navHome').click(); true", 247)
        await asyncio.sleep(0.4)
        zh_home = json.loads(await eval_js(ws, "JSON.stringify({placeholder: document.getElementById('cmdInput').placeholder, history: document.getElementById('navHistory').title, mode: document.getElementById('heroModeBadge').textContent})", 248))
        assert zh_home["placeholder"] == "让 Aivela 帮你做点什么…", zh_home
        assert zh_home["history"] == "历史", zh_home
        assert zh_home["mode"] == "应用内", zh_home
        await shot(ws, "home-zh.png", 249)
        # Floating quick panel follows the saved language.
        await eval_js(ws, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true", 250)
        quick_zh = False
        for _ in range(30):
            await asyncio.sleep(0.2)
            for p2 in await targets(cdp):
                if p2.get("type") != "page":
                    continue
                try:
                    async with wsconnect(p2["webSocketDebuggerUrl"], max_size=16 << 20, proxy=None) as ws2:
                        if await eval_js(ws2, "!!document.getElementById('quick')", 251):
                            val = json.loads(await eval_js(ws2, "JSON.stringify({ph: document.getElementById('q-input').placeholder, send: document.getElementById('q-send').getAttribute('aria-label'), live: document.getElementById('q-toggle-label').textContent, ready: document.getElementById('q-status').textContent})", 252))
                            if val["ph"] == "问问 Aivela…":
                                quick_zh = True
                                await shot(ws2, "quick-panel-zh.png", 253)
                            break
                except Exception:
                    continue
            if quick_zh:
                break
        assert quick_zh, "floating quick panel did not switch to Chinese"
        await eval_js(ws, "window.ipc.postMessage(JSON.stringify({cmd:'hide_quick'})); true", 254)
        await asyncio.sleep(0.5)
        # Back to English for the remaining English snapshots.
        await eval_js(ws, "document.getElementById('navSettings').click(); true", 255)
        await asyncio.sleep(0.3)
        await eval_js(ws, "document.querySelector('.set-tab[data-stab=\"behavior\"]').click(); true", 256)
        await eval_js(ws, "(() => { const s = document.getElementById('stLanguage'); s.value = 'en'; s.dispatchEvent(new Event('change')); return true; })()", 257)
        en_ok = False
        for _ in range(40):
            await asyncio.sleep(0.15)
            st = json.loads(await eval_js(ws, "JSON.stringify({lang: S && S.settings && S.settings.language, html: document.documentElement.lang})", 258))
            if st.get("lang") == "en" and st.get("html") == "en":
                en_ok = True
                break
        assert en_ok, f"language switch back to en did not persist: {st}"
        await eval_js(ws, "document.getElementById('navHome').click(); true", 259)
        await asyncio.sleep(0.3)

        # 4. Manager's Open quick panel must create/focus the real quick window.
        await eval_js(ws, "document.getElementById('navHome').click(); true", 260)
        await asyncio.sleep(0.3)
        quick_seen = False
        for attempt in range(3):
            await eval_js(ws, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true", 261 + attempt)
            for _ in range(25):
                await asyncio.sleep(0.2)
                if "Aivela Floating Quick" in visible_windows():
                    quick_seen = True
                    break
            if quick_seen:
                break
        assert quick_seen, f"quick panel did not open; visible={visible_windows()}"
        await asyncio.sleep(0.4)
        for p in await targets(cdp):
            if p.get("type") != "page":
                continue
            try:
                async with wsconnect(p["webSocketDebuggerUrl"], max_size=16 << 20, proxy=None) as ws2:
                    if await eval_js(ws2, "!!document.getElementById('quick')", 270):
                        await shot(ws2, "quick-panel.png", 271)
                        break
            except Exception:
                continue
    finally:
        await close_app(app, ws)

    # 5. Onboarding snapshots (fresh user profile).
    app, ws, cdp = await launch(tmp, onboarded=False)
    try:
        await shot(ws, "onboarding-1.png", 300)
        await eval_js(ws, "document.getElementById('onbNext1').click(); true", 301)
        await asyncio.sleep(0.3)
        await shot(ws, "onboarding-2.png", 302)
        marks = json.loads(await eval_js(ws, "JSON.stringify(Array.from(document.querySelectorAll('.brand-mark')).map(e => getComputedStyle(e).webkitMaskImage))", 303))
        assert any("M35.5 8.5" in m for m in marks), f"onboarding brand mask missing: {marks}"
    finally:
        await close_app(app, ws)

    # 6. Onboarding in Chinese (Follow Windows / zh-CN).
    app, ws, cdp = await launch(tmp, onboarded=False, language="zh-CN")
    try:
        zh = json.loads(await eval_js(ws, "JSON.stringify({go: document.getElementById('onbNext1').textContent, step: document.getElementById('onbStepText').textContent, lang: document.documentElement.lang})", 310))
        assert zh["go"] == "开始设置" and zh["step"] == "第 1 步，共 3 步" and zh["lang"] == "zh-CN", zh
        await shot(ws, "onboarding-1-zh.png", 311)
    finally:
        await close_app(app, ws)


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
        names = ["home-light.png", "run-view-light.png", "run-done-light.png", "home-dark.png", "settings-light.png", "settings-voice-light.png", "settings-zh.png", "home-zh.png", "quick-panel-zh.png", "quick-panel.png", "onboarding-1.png", "onboarding-2.png", "onboarding-1-zh.png"]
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
