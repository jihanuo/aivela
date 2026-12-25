#!/usr/bin/env python3
"""V3 switchable UI styles smoke (real release app + WebView2 CDP).

Launches clients/target/release/aivela.exe with an isolated APPDATA /
LOCALAPPDATA / WebView2 profile, a unique AIVELA_INSTANCE_MUTEX and a dead
FREEFALL_BRAIN_URL (no Python brain, no paid API calls). Drives only the app's
own windows over CDP and captures screenshots of the app's own pages (never
other desktop windows):

  1. Settings -> General/Appearance: the two style cards exist (Apple Glass /
     Google Material), default is google-material (strict Material 3), EN
     labels/descriptions render;
  2. clicking Apple Glass switches the root data-ui-style immediately,
     updates the snapshot and persists settings.json ui_style; the Apple option
     is rendered by vendored Puppertino 2.0.0 components/tokens (p-button,
     p-sidebar-row, p-light-mode, --p-sys-blue) as well as its screenshots;
  3. computed CSS tokens and surface treatments differ between the two styles;
  4. Chinese labels render for the style selector, then back to English;
  5. the OmniParser v3 switch is present next to visual fallback, defaults off
     and persists through the same save flow;
  6. dark theme works for both styles (screenshots + token probes);
  7. floating shell views (idle bar, running task panel, result, error, quick
     input) render in both styles with distinct computed surfaces;
  8. confirmations (Aivela Confirmation window) apply both styles;
  9. onboarding renders in the persisted style for both styles;
 10. relaunching with the same APPDATA keeps google-material;
 11. an invalid ui_style is rejected atomically;
 12. clean quit through the app's own IPC.

Writes PNGs, evidence.json and research-references.json under
docs/v3/runs/v3-ui-styles-2026-12-24/.
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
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
import uuid

try:
    from websockets.asyncio.client import connect as wsconnect
except Exception as exc:  # pragma: no cover
    print(f"missing dependency: websockets ({exc})")
    sys.exit(2)

ROOT = pathlib.Path(__file__).resolve().parents[2]
APP = pathlib.Path(os.environ.get("AIVELA_APP") or (ROOT / "clients" / "target" / "release" / "aivela.exe"))
OUT_DIR = ROOT / "docs" / "v3" / "runs" / "v3-ui-styles-2026-12-24"
APPLE = "apple-glass"
MATERIAL = "google-material"

user32 = None
try:
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
    user32.IsWindowVisible.argtypes = [wt.HWND]
    user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
except Exception:  # pragma: no cover
    user32 = None


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def app_window_visible(pid: int, title: str) -> bool:
    if user32 is None:
        return False
    found = []

    def cb(hwnd, _):
        if not user32.IsWindowVisible(hwnd):
            return True
        owner = wt.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        buf = ctypes.create_unicode_buffer(256)
        user32.GetWindowTextW(hwnd, buf, 256)
        if buf.value == title:
            found.append(hwnd)
        return True

    user32.EnumWindows(EnumProc(cb), 0)
    return bool(found)


async def targets(port: int):
    def fetch():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
            return json.loads(r.read().decode())

    return await asyncio.to_thread(fetch)


async def connect_target(port: int, title: str, tries: int = 120, delay: float = 0.25):
    for _ in range(tries):
        try:
            for p in await targets(port):
                if p.get("type") == "page" and p.get("title") == title:
                    return await wsconnect(p["webSocketDebuggerUrl"], max_size=16 << 20, proxy=None)
        except Exception:
            pass
        await asyncio.sleep(delay)
    return None


_ID = [2000]


async def eval_js(ws, expr: str, ident: int | None = None):
    if ident is None:
        _ID[0] += 1
        ident = _ID[0]
    await ws.send(json.dumps({
        "id": ident, "method": "Runtime.evaluate",
        "params": {"expression": expr, "returnByValue": True, "awaitPromise": True},
    }))
    while True:
        m = json.loads(await ws.recv())
        if m.get("id") == ident:
            res = m.get("result", {}).get("result", {})
            if res.get("subtype") == "error":
                raise AssertionError(res.get("description", "JS error"))
            if "exceptionDetails" in m.get("result", {}):
                raise AssertionError(str(m["result"]["exceptionDetails"])[:500])
            return res.get("value")


async def wait_js(ws, expr: str, timeout_s: float = 8.0):
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        try:
            last = await eval_js(ws, expr)
            if last:
                return last
        except Exception:
            pass
        await asyncio.sleep(0.15)
    return last


async def shot(ws, filename: str) -> pathlib.Path:
    ident = _ID[0] + 1
    _ID[0] += 1
    await ws.send(json.dumps({
        "id": ident, "method": "Page.captureScreenshot",
        "params": {"format": "png", "fromSurface": True},
    }))
    while True:
        m = json.loads(await ws.recv())
        if m.get("id") == ident:
            data = m.get("result", {}).get("data")
            if not data:
                raise AssertionError(f"no screenshot data for {filename}: {m}")
            path = OUT_DIR / filename
            path.write_bytes(base64.b64decode(data))
            return path


def read_settings(path: pathlib.Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def style_fields(s: dict) -> dict:
    return {
        "ui_style": s.get("ui_style"),
        "omniparser_v3": s.get("omniparser_v3"),
        "theme": s.get("theme"),
        "language": s.get("language"),
    }


async def wait_file(path: pathlib.Path, pred, timeout_s: float = 6.0):
    deadline = time.time() + timeout_s
    last = {}
    while time.time() < deadline:
        last = read_settings(path)
        try:
            if pred(last):
                return last
        except Exception:
            pass
        await asyncio.sleep(0.1)
    return last


class Session:
    def __init__(self, tmp: pathlib.Path, language: str = "en", onboarded: bool = True,
                 settings_extra: dict | None = None, appdata: pathlib.Path | None = None, tag: str = ""):
        self.tmp = tmp
        self.language = language
        self.onboarded = onboarded
        self.settings_extra = settings_extra or {}
        suffix = f"{tag or ('onb' if not onboarded else 'main')}-{free_port()}"
        self.appdata = appdata if appdata is not None else tmp / f"appdata-{suffix}"
        self.localappdata = tmp / f"localappdata-{suffix}"
        self.webview_data = tmp / f"webview2-{suffix}"
        self.settings_path = self.appdata / "Aivela" / "settings.json"
        self.log_path = tmp / f"app-{suffix}.log"
        self.cdp_port = free_port()
        self.mutex = "Local\\AivelaV3UiStyles-" + uuid.uuid4().hex
        self.app = None
        self.log = None
        self.mgr = None
        self.prim = None

    def prepare(self, overwrite=True):
        (self.appdata / "Aivela").mkdir(parents=True, exist_ok=True)
        self.localappdata.mkdir(parents=True, exist_ok=True)
        self.webview_data.mkdir(parents=True, exist_ok=True)
        settings = {
            "backend": "native",
            "provider": "demo",
            "model": "demo",
            "stt": "off",
            "mode": "dry-run",
            "private_app": "",
            "idle_visibility": "bar",
            "onboarded": self.onboarded,
            "start_in_background": True,
            "voice_replies": False,
            "live_speak": False,
            "theme": "light",
            "language": self.language,
            "reduced_motion": True,
        }
        settings.update(self.settings_extra)
        if overwrite or not self.settings_path.exists():
            self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    async def launch(self, connect_floating: bool = True, overwrite_settings: bool = True):
        self.prepare(overwrite=overwrite_settings)
        env = dict(os.environ)
        for k in list(env):
            ku = k.upper()
            if ku.startswith("FREEFALL_") or ku.startswith("AIVELA_") or ku.endswith("_API_KEY") or ku in (
                "OPENAI_API_KEY", "ANTHROPIC_API_KEY", "GEMINI_API_KEY", "DEEPSEEK_API_KEY",
                "DEEPGRAM_API_KEY", "DASHSCOPE_API_KEY", "OPENROUTER_API_KEY",
            ):
                env.pop(k, None)
        env["APPDATA"] = str(self.appdata)
        env["LOCALAPPDATA"] = str(self.localappdata)
        env["WEBVIEW2_USER_DATA_FOLDER"] = str(self.webview_data)
        env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={self.cdp_port}"
        # These checks cover the legacy V3.0 UI kept as the AIVELA_UI_ENGINE=legacy fallback.
        env["AIVELA_UI_ENGINE"] = "legacy"
        env["AIVELA_INSTANCE_MUTEX"] = self.mutex
        env["FREEFALL_BRAIN_URL"] = "ws://127.0.0.1:1/v1/session"
        env["FREEFALL_OWNER_BRAIN"] = "ws://127.0.0.1:1/v1/session"
        env["FREEFALL_OWNER_TOKEN"] = "a" * 64
        self.log = open(self.log_path, "w", encoding="utf-8")
        self.app = subprocess.Popen(
            [str(APP)], env=env, cwd=str(ROOT), stdout=self.log, stderr=subprocess.STDOUT,
        )
        self.mgr = await connect_target(self.cdp_port, "Aivela", 160, 0.25)
        if not self.mgr:
            raise AssertionError(f"Aivela manager page did not appear (exit={self.app.poll()})")
        ok = await wait_js(self.mgr, "typeof window.__ff === 'object' && !!(S && S.settings)", 10.0)
        if not ok:
            raise AssertionError("manager UI state did not become ready")
        if connect_floating:
            self.prim = await connect_target(self.cdp_port, "Aivela Floating", 80, 0.25)
        return self

    async def close(self, clean: bool = False) -> dict:
        result = {"clean_quit_ipc": False, "exit_code": None, "forced_terminate": False}
        if clean and self.mgr is not None:
            try:
                await eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'quit'})); true")
                result["clean_quit_ipc"] = True
            except Exception:
                pass
        if self.app is not None:
            try:
                result["exit_code"] = self.app.wait(timeout=10 if clean else 3)
            except Exception:
                result["forced_terminate"] = True
                try:
                    self.app.terminate()
                    result["exit_code"] = self.app.wait(timeout=5)
                except Exception:
                    try:
                        self.app.kill()
                    except Exception:
                        pass
        for ws in (self.prim, self.mgr):
            if ws is not None:
                try:
                    await ws.close()
                except Exception:
                    pass
        if self.log is not None:
            try:
                self.log.close()
            except Exception:
                pass
        return result


# ------------------------------------------------------------------ DOM probes
STYLE_PROBE_JS = r"""
(() => {
  const root = document.documentElement;
  const csBody = getComputedStyle(document.body);
  const token = (n) => csBody.getPropertyValue(n).trim();
  const titlebar = document.getElementById('titlebar');
  const ccard = document.querySelector('#stEntryChoice .choice-card.on') || document.querySelector('.choice-card.on');
  const tab = document.querySelector('#settingsNav .m-tab.active');
  const cards = Array.from(document.querySelectorAll('#stUiStyle .style-card')).map((el) => ({
    option: el.dataset.uiStyleOption,
    on: el.classList.contains('on'),
    ariaChecked: el.getAttribute('aria-checked'),
    label: (el.querySelector('b') || {}).textContent || '',
    desc: (el.querySelector('small') || {}).textContent || '',
    radius: getComputedStyle(el).borderRadius,
    bg: getComputedStyle(el).backgroundColor,
  }));
  return JSON.stringify({
    rootStyle: root.getAttribute('data-ui-style'),
    rootTheme: root.getAttribute('data-theme'),
    bodyTheme: document.body.dataset.theme || '',
    lang: root.lang,
    snapshotStyle: (typeof S !== 'undefined' && S && S.settings) ? S.settings.ui_style : null,
    snapshotTheme: (typeof S !== 'undefined' && S && S.settings) ? S.settings.theme : null,
    snapshotOmni: (typeof S !== 'undefined' && S && S.settings) ? S.settings.omniparser_v3 : null,
    section: (document.querySelector('#settingsMount .sec-label') || {}).textContent || '',
    hint: (document.querySelector('#settingsMount .hint') || {}).textContent || '',
    cards,
    tokens: {
      panel: token('--panel'),
      accent: token('--accent'),
      text: token('--text'),
      radiusCard: token('--ui-radius-card'),
      blur: token('--ui-blur'),
      stroke: token('--ui-stroke'),
      shadowSm: token('--shadow-sm'),
      canvas: getComputedStyle(document.getElementById('app')).backgroundImage + '|' + getComputedStyle(document.getElementById('app')).backgroundColor,
    },
    computed: {
      titlebarBg: titlebar ? getComputedStyle(titlebar).backgroundColor : '',
      titlebarBackdrop: titlebar ? (getComputedStyle(titlebar).backdropFilter || getComputedStyle(titlebar).webkitBackdropFilter || '') : '',
      titlebarRadius: titlebar ? getComputedStyle(titlebar).borderRadius : '',
      activeCardRadius: ccard ? getComputedStyle(ccard).borderRadius : '',
      activeCardBg: ccard ? getComputedStyle(ccard).backgroundColor : '',
      activeTabRadius: tab ? getComputedStyle(tab).borderRadius : '',
      activeTabBg: tab ? getComputedStyle(tab).backgroundColor : '',
    },
  });
})()
"""


async def collect_style_probe(ws) -> dict:
    return json.loads(await eval_js(ws, STYLE_PROBE_JS))


ADVANCED_PROBE_JS = r"""
(() => {
  const el = document.getElementById('stOmniParserV3');
  const row = el ? el.closest('.switch-row') : null;
  const vf = document.getElementById('stVisualFallback');
  const vfRow = vf ? vf.closest('.switch-row') : null;
  return JSON.stringify({
    exists: !!el,
    checked: el ? el.checked : null,
    label: row && row.querySelector('b') ? row.querySelector('b').textContent : '',
    desc: row && row.querySelector('small') ? row.querySelector('small').textContent : '',
    visualFallbackLabel: vfRow && vfRow.querySelector('b') ? vfRow.querySelector('b').textContent : '',
    snapshotOmni: (S && S.settings) ? S.settings.omniparser_v3 : null,
    brainOmni: (S && S.brain) ? S.brain.omniparser_v3 : null,
    rootStyle: document.documentElement.getAttribute('data-ui-style'),
    lang: document.documentElement.lang,
  });
})()
"""


async def collect_optional(ws, expr: str):
    try:
        return json.loads(await eval_js(ws, expr))
    except Exception:
        return None


async def open_settings_general(sess: Session) -> None:
    await eval_js(sess.prim or sess.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_settings'})); true")
    deadline = time.time() + 10
    visible = False
    while time.time() < deadline:
        if app_window_visible(sess.app.pid, "Aivela"):
            visible = True
            break
        await asyncio.sleep(0.1)
    if not visible:
        raise AssertionError("settings window did not become visible")
    await asyncio.sleep(0.35)
    await eval_js(sess.mgr, "document.querySelector('#settingsNav [data-tab=\"general\"]').click(); true")
    ok = await wait_js(sess.mgr, "!!document.getElementById('stUiStyle') && document.querySelectorAll('#stUiStyle .style-card').length === 2", 6.0)
    if not ok:
        raise AssertionError("General pane style selector did not render")
    await eval_js(sess.mgr, "(() => { const c = document.querySelector('.m-content'); if (c) c.scrollTop = 0; return true; })()")
    await asyncio.sleep(0.2)


async def goto_tab(sess: Session, tab: str, wait_id: str) -> None:
    await eval_js(sess.mgr, "document.querySelector('#settingsNav [data-tab=\"%s\"]').click(); true" % tab)
    ok = await wait_js(sess.mgr, "!!document.getElementById('%s')" % wait_id, 6.0)
    if not ok:
        raise AssertionError(f"{tab} pane did not render (#{wait_id} missing)")


async def set_theme(sess: Session, value: str) -> None:
    await goto_tab(sess, "general", "stTheme")
    await eval_js(
        sess.mgr,
        "(() => { const s = document.getElementById('stTheme'); s.value = %s; "
        "s.dispatchEvent(new Event('change', {bubbles:true})); return true; })()" % json.dumps(value),
    )
    want_theme = "dark" if value == "dark" else "light"
    ok = await wait_js(
        sess.mgr,
        "document.body.dataset.theme === %s && S.settings.theme === %s" % (json.dumps(want_theme), json.dumps(value)),
        6.0,
    )
    if not ok:
        raise AssertionError(f"theme did not switch to {value}")
    await wait_file(sess.settings_path, lambda s: s.get("theme") == value, 4.0)
    await asyncio.sleep(0.2)


async def set_language(sess: Session, lang: str) -> None:
    await goto_tab(sess, "general", "stLanguage")
    await eval_js(
        sess.mgr,
        "(() => { const s = document.getElementById('stLanguage'); s.value = %s; "
        "s.dispatchEvent(new Event('change', {bubbles:true})); return true; })()" % json.dumps(lang),
    )
    want = "zh-CN" if lang == "zh-CN" else "en"
    ok = await wait_js(
        sess.mgr,
        "S.settings.language === %s && document.documentElement.lang === %s" % (json.dumps(want), json.dumps(want)),
        8.0,
    )
    if not ok:
        raise AssertionError(f"language did not switch to {lang}")
    ok = await wait_js(sess.mgr, "!!document.getElementById('stUiStyle')", 5.0)
    if not ok:
        raise AssertionError("General pane did not re-render after language switch")
    await asyncio.sleep(0.2)


async def click_style(sess: Session, style: str) -> bool:
    await eval_js(
        sess.mgr,
        "(() => { const b = document.querySelector('#stUiStyle .style-card[data-ui-style-option=\"%s\"]'); "
        "if (b) b.click(); return !!b; })()" % style,
    )
    return bool(await wait_js(
        sess.mgr,
        "document.documentElement.getAttribute('data-ui-style') === %s && S.settings.ui_style === %s"
        % (json.dumps(style), json.dumps(style)),
        8.0,
    ))


async def floating_state(ws, style: str, phase: str, notice=None, extra: dict | None = None) -> dict:
    now = time.time()
    task = None
    run = None
    if phase in ("running", "completed", "failed"):
        task = {
            "id": "smoke-task-1", "revision": 2, "phase": phase, "title": "Type hello in Notepad",
            "verified_count": 2, "total": 3, "source": "aivela",
        }
        if phase == "running":
            task["verified_count"] = 2
    if phase in ("running", "completed"):
        run = {
            "id": "smoke-task-1", "revision": 2, "phase": phase, "title": "Type hello in Notepad",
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
        }
    snap = {
        "schema_version": 1, "generation": 1, "seq": 1, "surface": "capsule", "mic": "off", "speech": "silent",
        "screen": {"state": "off", "scope_label": None}, "live_enabled": False,
        "task": task, "target": None,
        "capabilities": {"pause": True, "resume": True, "revise": True, "cancel": True, "target_tracking": True},
        "confirmation_pending": False, "notice": notice, "mic_level": 0,
        "theme": "light", "language": "en", "reduced_motion": True, "entry_style": "bar",
        "ui_style": style, "material": "tint", "feedback_mode": "collaborative",
        "live_available": False, "drive_consent": False, "mode": "background", "private_app": "Notepad",
        "apps": [{"exe": "Notepad", "title": "Untitled - Notepad"}],
        "run": run,
    }
    if extra:
        snap.update(extra)
    await eval_js(ws, "window.__floating.state(%s); true" % json.dumps(snap))
    return snap


FLOAT_SURFACE_JS = r"""
(() => {
  const pick = (id) => {
    const el = document.getElementById(id);
    if (!el) return null;
    const cs = getComputedStyle(el);
    return {
      shown: !el.classList.contains('hidden') && el.offsetParent !== null,
      bg: cs.backgroundColor,
      border: cs.borderTopColor + ' ' + cs.borderTopWidth,
      radius: cs.borderRadius,
      shadow: cs.boxShadow.slice(0, 160),
      backdrop: cs.backdropFilter || cs.webkitBackdropFilter || '',
      color: cs.color,
    };
  };
  return JSON.stringify({
    rootStyle: document.documentElement.getAttribute('data-ui-style'),
    rootTheme: document.documentElement.getAttribute('data-theme'),
    bar: pick('barPill'),
    task: pick('taskPill'),
    panel: pick('taskPanel'),
    result: pick('resultCard'),
    error: pick('errorCard'),
    inputForm: pick('inputForm'),
    icon: pick('iconBtn'),
    tokens: (() => {
      const cs = getComputedStyle(document.documentElement);
      return { panel: cs.getPropertyValue('--panel').trim(), accent: cs.getPropertyValue('--accent').trim(),
               blur: cs.getPropertyValue('--ui-fl-blur').trim(), stroke: cs.getPropertyValue('--ui-fl-stroke').trim() };
    })(),
  });
})()
"""


async def collect_float_surface(ws) -> dict:
    return json.loads(await eval_js(ws, FLOAT_SURFACE_JS))


async def run() -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="aivela-v3-ui-styles-"))
    checks: list[dict] = []
    bugs: list[dict] = []
    snaps: dict = {}
    screenshots: list[str] = []

    def check(name: str, passed: bool, details=None, required: bool = True):
        checks.append({
            "name": name,
            "status": "pass" if passed else "fail",
            "required": required,
            "details": details,
        })
        return passed

    evidence = {
        "schema_version": 1,
        "date": "2026-12-24",
        "kind": "v3-ui-styles-desktop-e2e",
        "executable": str(APP),
        "executable_sha256": None,
        "executable_mtime": None,
        "python": sys.version.split()[0],
        "command": " ".join(sys.argv),
        "research_references": str(OUT_DIR / "research-references.json"),
        "screenshots": screenshots,
        "checks": checks,
        "settings_snapshots": snaps,
        "bugs": bugs,
        "limitations": [
            "The brain child was not spawned: FREEFALL_BRAIN_URL points at a dead loopback endpoint so the UI can be "
            "tested without a Python brain, OpenCode or any paid API call. AIVELA_OMNIPARSER_V3 env propagation is "
            "covered by Rust unit tests (brain.rs) and the UI snapshot/persisted settings, not by observing a child.",
            "All screenshots are CDP Page.captureScreenshot of the app's own WebView pages (Settings/main, floating "
            "bar/cards/input, confirmation, onboarding); no other desktop windows are captured or enumerated for content.",
            "Floating shell screenshots use synthetic task snapshots pushed into window.__floating.state (same fixture "
            "approach as scripts/acceptance/ui_snapshot.py), so no real task or API call is needed.",
            "The confirmation and floating windows are transparent/frameless; their PNG captures contain the app's own "
            "page pixels and transparent padding, not desktop content.",
        ],
        "environment": {
            "isolated_appdata": True,
            "isolated_localappdata": True,
            "webview2_user_data_folder": "isolated temp dir",
            "instance_mutex": "unique Local\\AivelaV3UiStyles-<uuid>",
            "brain_url": "ws://127.0.0.1:1/v1/session (dead; no brain spawn)",
            "provider": "demo",
            "backend": "native",
            "network_paid_calls": "none",
        },
    }
    if APP.is_file():
        h = hashlib.sha256()
        with open(APP, "rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        evidence["executable_sha256"] = h.hexdigest()
        evidence["executable_mtime"] = time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(APP.stat().st_mtime))
    try:
        evidence["git_head"] = subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), text=True
        ).strip()
    except Exception:
        evidence["git_head"] = None

    if not APP.is_file():
        raise RuntimeError(f"release binary not found: {APP}")

    sess = Session(tmp, language="en", onboarded=True, tag="main")
    # settings.json intentionally omits ui_style/omniparser_v3: an older file
    # must load with the defaults (apple-glass, omniparser off).
    try:
        await sess.launch()
        await open_settings_general(sess)

        # 1. Default style + EN selector.
        p0 = await collect_style_probe(sess.mgr)
        snaps["initial_probe_en"] = p0
        snaps["initial_settings_json"] = style_fields(read_settings(sess.settings_path))
        apple_card = next((c for c in p0["cards"] if c["option"] == APPLE), {})
        mat_card = next((c for c in p0["cards"] if c["option"] == MATERIAL), {})
        check(
            "style_selector_present_with_two_cards_en",
            p0["rootStyle"] == MATERIAL
            and apple_card.get("label") == "Apple Glass"
            and mat_card.get("label") == "Google Material"
            and bool(apple_card.get("desc")) and bool(mat_card.get("desc"))
            and mat_card.get("on") is True and mat_card.get("ariaChecked") == "true"
            and apple_card.get("on") is False and apple_card.get("ariaChecked") == "false",
            {
                "rootStyle": p0["rootStyle"], "section": p0["section"], "hint": p0["hint"],
                "cards": p0["cards"],
            },
        )
        check(
            "default_style_is_google_material_for_old_settings_file",
            p0["snapshotStyle"] == MATERIAL
            and p0["rootStyle"] == MATERIAL
            and read_settings(sess.settings_path).get("ui_style") in (None, MATERIAL),
            {"snapshotStyle": p0["snapshotStyle"], "settings_json": snaps["initial_settings_json"]},
        )
        # Strict Material 3 must be flat: no gradient background or gradient buttons.
        material_flat = json.loads(await eval_js(
            sess.mgr,
            "(() => { const g = (el) => el ? getComputedStyle(el).backgroundImage : null; "
            "const app = document.getElementById('app'); const tb = document.getElementById('titlebar'); "
            "const btn = document.querySelector('.btn.primary'); const card = document.querySelector('.style-card'); "
            "return JSON.stringify({app: g(app), titlebar: g(tb), button: g(btn), card: g(card), "
            "grad: getComputedStyle(document.body).getPropertyValue('--grad').trim(), "
            "canvas: getComputedStyle(document.body).getPropertyValue('--ui-canvas').trim()}); })()",
        ))
        snaps["material_flat_surface"] = material_flat
        check(
            "material_3_is_flat_without_background_gradients",
            material_flat["app"] in ("none", "") and material_flat["titlebar"] in ("none", "")
            and material_flat["button"] in ("none", "") and material_flat["card"] in ("none", "")
            and "gradient" not in material_flat["grad"] and "gradient" not in material_flat["canvas"],
            material_flat,
        )
        screenshots.append((await shot(sess.mgr, "settings-appearance-material-en.png")).name)

        # 2. Click Apple Glass -> immediate DOM + snapshot + settings.json, then
        # switch back to Material and verify persistence.
        ok_click = await click_style(sess, APPLE)
        saved_apple = await wait_file(sess.settings_path, lambda s: s.get("ui_style") == APPLE, 6.0)
        p_apple = await collect_style_probe(sess.mgr)
        snaps["after_click_apple_en"] = p_apple
        snaps["after_click_apple_settings_json"] = style_fields(saved_apple)
        check(
            "click_switches_dom_attr_and_snapshot",
            ok_click
            and p_apple["rootStyle"] == APPLE
            and p_apple["snapshotStyle"] == APPLE
            and next((c for c in p_apple["cards"] if c["option"] == APPLE), {}).get("on") is True
            and next((c for c in p_apple["cards"] if c["option"] == MATERIAL), {}).get("on") is False,
            {"rootStyle": p_apple["rootStyle"], "snapshotStyle": p_apple["snapshotStyle"], "cards": p_apple["cards"]},
        )
        screenshots.append((await shot(sess.mgr, "settings-appearance-apple-en.png")).name)
        puppertino = json.loads(await eval_js(sess.mgr, """(() => {
          const root = getComputedStyle(document.documentElement);
          const save = document.getElementById('stSave');
          const tab = document.querySelector('#settingsNav .m-tab.active');
          const card = document.querySelector('#stUiStyle .style-card');
          return JSON.stringify({
            sysBlue: root.getPropertyValue('--p-sys-blue').trim(),
            bodyLight: document.body.classList.contains('p-light-mode'),
            saveClasses: save ? save.className : '',
            saveHeight: save ? getComputedStyle(save).height : '',
            saveRadius: save ? getComputedStyle(save).borderRadius : '',
            sidebarRow: !!(tab && tab.classList.contains('p-sidebar-row')),
            tabSelected: !!(tab && tab.classList.contains('p-selected')),
            boxFill: card ? getComputedStyle(card).getPropertyValue('--p-box-fill').trim() : '',
            boxClass: !!(card && card.classList.contains('p-box')),
          });
        })()"""))
        snaps["puppertino_components"] = puppertino
        check(
            "apple_glass_uses_vendored_puppertino_components",
            puppertino.get("sysBlue", "").lower() in ("#08f", "#0088ff")
            and puppertino.get("bodyLight") is True
            and "p-button" in puppertino.get("saveClasses", "")
            and "p-button-primary" in puppertino.get("saveClasses", "")
            and "p-button-large" in puppertino.get("saveClasses", "")
            and puppertino.get("saveHeight") == "32px"
            and puppertino.get("saveRadius") == "8px"
            and puppertino.get("sidebarRow") is True
            and puppertino.get("tabSelected") is True
            and puppertino.get("boxClass") is True
            and bool(puppertino.get("boxFill")),
            puppertino,
        )
        check(
            "style_switch_persists_settings_json_ui_style",
            saved_apple.get("ui_style") == APPLE,
            {"settings_json": snaps["after_click_apple_settings_json"], "file": sess.settings_path.name},
        )
        ok_back = await click_style(sess, MATERIAL)
        saved_mat = await wait_file(sess.settings_path, lambda s: s.get("ui_style") == MATERIAL, 6.0)
        p_mat = await collect_style_probe(sess.mgr)
        snaps["after_return_material_en"] = p_mat
        check(
            "material_flat_surface_after_return",
            ok_back
            and p_mat["rootStyle"] == MATERIAL
            and p_mat["snapshotStyle"] == MATERIAL
            and saved_mat.get("ui_style") == MATERIAL,
            {"rootStyle": p_mat["rootStyle"], "snapshotStyle": p_mat["snapshotStyle"]},
        )
        check(
            "computed_tokens_and_surfaces_differ_between_styles",
            p_apple["tokens"]["panel"] != p_mat["tokens"]["panel"]
            and p_apple["tokens"]["accent"] != p_mat["tokens"]["accent"]
            and p_apple["tokens"]["radiusCard"] != p_mat["tokens"]["radiusCard"]
            and "blur" in p_apple["computed"]["titlebarBackdrop"].lower()
            and (p_mat["computed"]["titlebarBackdrop"] in ("", "none"))
            and p_apple["computed"]["activeCardBg"] != p_mat["computed"]["activeCardBg"]
            and p_apple["computed"]["activeTabRadius"] != p_mat["computed"]["activeTabRadius"]
            and p_apple["tokens"]["canvas"] != p_mat["tokens"]["canvas"],
            {"apple": {"tokens": p_apple["tokens"], "computed": p_apple["computed"]},
             "material": {"tokens": p_mat["tokens"], "computed": p_mat["computed"]}},
        )
        # Host pushes the new snapshot to the floating window through floating_snapshot().
        float_attr_ok = bool(await wait_js(sess.prim, "document.documentElement.getAttribute('data-ui-style') === %s" % json.dumps(MATERIAL), 8.0)) if sess.prim else False
        check(
            "floating_window_receives_style_snapshot",
            float_attr_ok,
            {"floating_root_style": (await eval_js(sess.prim, "document.documentElement.getAttribute('data-ui-style')")) if sess.prim else None},
        )
        screenshots.append((await shot(sess.mgr, "settings-appearance-material-returned-en.png")).name)

        # 3. zh-CN style selector labels, then back to EN.
        await set_language(sess, "zh-CN")
        p_zh = await collect_style_probe(sess.mgr)
        snaps["style_selector_zh"] = p_zh
        zh_apple = next((c for c in p_zh["cards"] if c["option"] == APPLE), {})
        zh_mat = next((c for c in p_zh["cards"] if c["option"] == MATERIAL), {})
        check(
            "zh_labels_render_for_style_selector",
            p_zh["lang"] == "zh-CN"
            and p_zh["section"] == "界面风格"
            and zh_apple.get("label") == "Apple 玻璃"
            and zh_mat.get("label") == "Google Material"
            and bool(zh_apple.get("desc")) and bool(zh_mat.get("desc"))
            and p_zh["rootStyle"] == MATERIAL and zh_mat.get("on") is True,
            {"lang": p_zh["lang"], "section": p_zh["section"], "cards": p_zh["cards"], "hint": p_zh["hint"]},
        )
        screenshots.append((await shot(sess.mgr, "settings-appearance-material-zh.png")).name)
        await set_language(sess, "en")

        # 4. OmniParser v3 switch in Advanced near visual fallback.
        await goto_tab(sess, "advanced", "stOmniParserV3")
        adv0 = json.loads(await eval_js(sess.mgr, ADVANCED_PROBE_JS))
        snaps["advanced_omni_initial"] = adv0
        check(
            "omniparser_v3_switch_present_near_visual_fallback_en",
            adv0["exists"] is True
            and adv0["checked"] is False
            and adv0["label"] == "OmniParser v3 icons (experimental)"
            and bool(adv0["desc"])
            and adv0["visualFallbackLabel"] == "Visual fallback (local OCR)"
            and adv0["snapshotOmni"] is False
            and adv0["brainOmni"] is False
            and abs((await eval_js(sess.mgr, "(() => { const a = document.getElementById('stVisualFallback').closest('.switch-row').getBoundingClientRect().top; const b = document.getElementById('stOmniParserV3').closest('.switch-row').getBoundingClientRect().top; return b - a; })()")) or 0) > 0,
            adv0,
        )
        await eval_js(sess.mgr, "(() => { const c = document.querySelector('.m-content'); const el = document.getElementById('stVisualFallback'); if (el) el.closest('.switch-row').scrollIntoView({block:'center'}); return true; })()")
        await asyncio.sleep(0.25)
        await eval_js(sess.mgr, "document.getElementById('stOmniParserV3').click(); true")
        ok_omni = await wait_js(sess.mgr, "S.settings.omniparser_v3 === true && S.brain.omniparser_v3 === true", 6.0)
        omni_on = await wait_file(sess.settings_path, lambda s: s.get("omniparser_v3") is True, 6.0)
        adv1 = json.loads(await eval_js(sess.mgr, ADVANCED_PROBE_JS))
        snaps["advanced_omni_on"] = {"probe": adv1, "settings_json": style_fields(omni_on)}
        check(
            "omniparser_v3_switch_persists_settings_json",
            bool(ok_omni) and omni_on.get("omniparser_v3") is True and adv1["checked"] is True and adv1["brainOmni"] is True,
            snaps["advanced_omni_on"],
        )
        screenshots.append((await shot(sess.mgr, "settings-advanced-material-en.png")).name)
        await eval_js(sess.mgr, "document.getElementById('stOmniParserV3').click(); true")
        await wait_js(sess.mgr, "S.settings.omniparser_v3 === false && S.brain.omniparser_v3 === false", 6.0)
        omni_off = await wait_file(sess.settings_path, lambda s: s.get("omniparser_v3") is False, 6.0)
        check(
            "omniparser_v3_restores_off",
            omni_off.get("omniparser_v3") is False,
            {"settings_json": style_fields(omni_off)},
        )

        # 5. Dark theme works for both styles (tokens + screenshots).
        await set_theme(sess, "dark")
        await goto_tab(sess, "general", "stUiStyle")
        p_mat_dark = await collect_style_probe(sess.mgr)
        screenshots.append((await shot(sess.mgr, "settings-appearance-material-dark-en.png")).name)
        ok_apple_dark = await click_style(sess, APPLE)
        await wait_file(sess.settings_path, lambda s: s.get("ui_style") == APPLE, 6.0)
        p_apple_dark = await collect_style_probe(sess.mgr)
        screenshots.append((await shot(sess.mgr, "settings-appearance-apple-dark-en.png")).name)
        snaps["dark_probes"] = {"material": p_mat_dark, "apple": p_apple_dark}
        check(
            "both_styles_support_dark_theme",
            ok_apple_dark
            and p_mat_dark["bodyTheme"] == "dark" and p_apple_dark["bodyTheme"] == "dark"
            and p_mat_dark["rootStyle"] == MATERIAL and p_apple_dark["rootStyle"] == APPLE
            and p_mat_dark["tokens"]["panel"] != p_apple_dark["tokens"]["panel"]
            and p_mat_dark["tokens"]["canvas"] != p_mat["tokens"]["canvas"]
            and p_apple_dark["tokens"]["canvas"] != p_apple["tokens"]["canvas"]
            and p_mat_dark["tokens"]["text"] != p_mat["tokens"]["text"],
            {"material_dark": p_mat_dark["tokens"], "apple_dark": p_apple_dark["tokens"]},
        )
        await set_theme(sess, "light")

        # 6. Switch back to Google Material and keep it persisted for the
        # floating snapshots, confirmation, and restart check.
        await goto_tab(sess, "general", "stUiStyle")
        ok_mat_again = await click_style(sess, MATERIAL)
        saved_final = await wait_file(sess.settings_path, lambda s: s.get("ui_style") == MATERIAL and s.get("theme") == "light", 6.0)
        check(
            "return_to_material_persists",
            ok_mat_again and saved_final.get("ui_style") == MATERIAL,
            {"settings_json": style_fields(saved_final)},
        )

        # 7. Floating shell views in both styles (synthetic snapshots).
        float_probes: dict = {}
        float_shots: list[str] = []
        if sess.prim is not None:
            for style in (APPLE, MATERIAL):
                tag = "apple" if style == APPLE else "material"
                await floating_state(sess.prim, style, "idle")
                ok_bar = await wait_js(
                    sess.prim,
                    "document.documentElement.getAttribute('data-ui-style') === %s && !document.getElementById('barPill').classList.contains('hidden')" % json.dumps(style),
                    6.0,
                )
                await asyncio.sleep(0.45)
                float_probes[f"{tag}_bar"] = await collect_float_surface(sess.prim)
                float_shots.append((await shot(sess.prim, f"floating-bar-{tag}.png")).name)

                await floating_state(sess.prim, style, "running")
                ok_task = await wait_js(sess.prim, "!document.getElementById('taskPill').classList.contains('hidden')", 6.0)
                await eval_js(sess.prim, "document.getElementById('taskCopy').click(); true")
                ok_panel = await wait_js(sess.prim, "!document.getElementById('taskPanel').classList.contains('hidden')", 6.0)
                await asyncio.sleep(0.45)
                float_probes[f"{tag}_running"] = await collect_float_surface(sess.prim)
                float_shots.append((await shot(sess.prim, f"floating-running-panel-{tag}.png")).name)

                await floating_state(sess.prim, style, "completed", notice={"kind": "result", "text": "Done: Type hello in Notepad", "code": None})
                await wait_js(sess.prim, "!document.getElementById('resultCard').classList.contains('hidden')", 6.0)
                await asyncio.sleep(0.4)
                float_probes[f"{tag}_result"] = await collect_float_surface(sess.prim)
                float_shots.append((await shot(sess.prim, f"floating-result-{tag}.png")).name)

                await floating_state(sess.prim, style, "failed", notice={"kind": "error", "text": "The engine is not ready.", "code": None})
                await wait_js(sess.prim, "!document.getElementById('errorCard').classList.contains('hidden')", 6.0)
                await asyncio.sleep(0.4)
                float_probes[f"{tag}_error"] = await collect_float_surface(sess.prim)
                float_shots.append((await shot(sess.prim, f"floating-error-{tag}.png")).name)
                float_probes[f"{tag}_states"] = {"bar_visible": bool(ok_bar), "task_visible": bool(ok_task), "panel_visible": bool(ok_panel)}
            screenshots.extend(float_shots)
            fa = float_probes.get("apple_bar", {})
            fm = float_probes.get("material_bar", {})
            fa_card = float_probes.get("apple_result", {}).get("result") or {}
            fm_card = float_probes.get("material_result", {}).get("result") or {}
            check(
                "floating_views_render_in_both_styles",
                fa.get("rootStyle") == APPLE and fm.get("rootStyle") == MATERIAL
                and (fa.get("bar") or {}).get("shown") and (fm.get("bar") or {}).get("shown")
                and "blur" in ((fa.get("bar") or {}).get("backdrop") or "").lower()
                and (fm.get("bar") or {}).get("backdrop") in ("", "none")
                and fa.get("tokens") != fm.get("tokens")
                and fa_card.get("bg") != fm_card.get("bg")
                and fa_card.get("shadow") != fm_card.get("shadow")
                and all((v.get("bar_visible") and v.get("task_visible") and v.get("panel_visible")) for k, v in float_probes.items() if k.endswith("_states")),
                {"apple_bar": fa, "material_bar": fm, "apple_result": float_probes.get("apple_result", {}).get("result"),
                 "material_result": float_probes.get("material_result", {}).get("result"),
                 "states": {k: v for k, v in float_probes.items() if k.endswith("_states")}},
            )

            # Quick input window in both styles.
            await eval_js(sess.prim, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true")
            quick = await connect_target(sess.cdp_port, "Aivela Floating Quick", 60, 0.25)
            if quick is not None:
                await asyncio.sleep(0.5)
                quick_probes = {}
                for style in (APPLE, MATERIAL):
                    tag = "apple" if style == APPLE else "material"
                    await floating_state(quick, style, "idle", extra={"private_app": "Notepad"})
                    await wait_js(quick, "document.documentElement.getAttribute('data-ui-style') === %s" % json.dumps(style), 5.0)
                    await asyncio.sleep(0.4)
                    quick_probes[tag] = await collect_float_surface(quick)
                    screenshots.append((await shot(quick, f"floating-input-{tag}.png")).name)
                snaps["floating_quick"] = quick_probes
                check(
                    "floating_quick_input_renders_in_both_styles",
                    quick_probes.get("apple", {}).get("rootStyle") == APPLE
                    and quick_probes.get("material", {}).get("rootStyle") == MATERIAL
                    and (quick_probes.get("apple", {}).get("inputForm") or {}).get("shown")
                    and (quick_probes.get("material", {}).get("inputForm") or {}).get("shown")
                    and quick_probes["apple"]["tokens"] != quick_probes["material"]["tokens"],
                    {"apple": quick_probes.get("apple", {}).get("inputForm"),
                     "material": quick_probes.get("material", {}).get("inputForm")},
                )
                try:
                    await quick.close()
                except Exception:
                    pass
        else:
            check("floating_views_render_in_both_styles", False, {"error": "floating target unavailable"})

        # 8. Confirmation card applies both styles.
        confirm = await connect_target(sess.cdp_port, "Aivela Confirmation", 20, 0.25)
        confirm_probes: dict = {}
        if confirm is not None:
            for style in (APPLE, MATERIAL):
                tag = "apple" if style == APPLE else "material"
                await eval_js(
                    confirm,
                    "window.__ffConfirm(%s); true" % json.dumps({
                        "show": True, "id": f"smoke-{tag}", "summary": "Type hello in Notepad",
                        "countdown_s": 60, "language": "en", "ui_style": style, "theme": "light",
                    }),
                )
                ok_c = await wait_js(
                    confirm,
                    "document.documentElement.getAttribute('data-ui-style') === %s && document.getElementById('card').classList.contains('show')" % json.dumps(style),
                    5.0,
                )
                await asyncio.sleep(0.35)
                cp = json.loads(await eval_js(confirm, r"""
                (() => {
                  const c = document.getElementById('card');
                  const cs = getComputedStyle(c, '::before');
                  const btn = getComputedStyle(document.getElementById('approve'));
                  const cancel = getComputedStyle(document.getElementById('cancel'));
                  const body = getComputedStyle(document.body);
                  return JSON.stringify({
                    rootStyle: document.documentElement.getAttribute('data-ui-style'),
                    rootTheme: document.documentElement.getAttribute('data-theme'),
                    shown: c.classList.contains('show'),
                    approveBg: btn.backgroundImage + '|' + btn.backgroundColor,
                    approveColor: btn.color,
                    cancelBg: cancel.backgroundColor,
                    cancelBorder: cancel.borderTopColor,
                    barBg: cs.backgroundImage + '|' + cs.backgroundColor,
                    barH: cs.height,
                    bodyBg: body.backgroundImage + '|' + body.backgroundColor,
                    text: getComputedStyle(document.getElementById('summary')).color,
                  });
                })()
                """))
                cp["ok"] = bool(ok_c)
                confirm_probes[tag] = cp
                screenshots.append((await shot(confirm, f"confirm-{tag}.png")).name)
            snaps["confirm_probes"] = confirm_probes
            ca = confirm_probes.get("apple", {})
            cm = confirm_probes.get("material", {})
            check(
                "confirm_card_applies_both_styles",
                ca.get("rootStyle") == APPLE and cm.get("rootStyle") == MATERIAL
                and ca.get("shown") and cm.get("shown")
                and ca.get("approveBg") != cm.get("approveBg")
                and ca.get("bodyBg") != cm.get("bodyBg")
                and ca.get("barH") != cm.get("barH"),
                {"apple": ca, "material": cm},
            )
            try:
                await confirm.close()
            except Exception:
                pass
        else:
            check("confirm_card_applies_both_styles", False, {"error": "confirmation CDP target unavailable"}, required=False)
            evidence["limitations"].append("Aivela Confirmation CDP target was not exposed; confirmation style check skipped.")

        # 9. Invalid ui_style is rejected atomically (settings.json unchanged).
        before_invalid = read_settings(sess.settings_path)
        await eval_js(
            sess.mgr,
            "window.ipc.postMessage(JSON.stringify({cmd:'save_settings', ui_style:'neon', theme:'dark', omniparser_v3:true})); true",
        )
        got_err = await wait_js(
            sess.mgr,
            "S.entries && S.entries.some(e => e.role === 'error' && String(e.text||'').includes('unknown ui_style'))",
            6.0,
        )
        await asyncio.sleep(0.3)
        after_invalid = read_settings(sess.settings_path)
        p_invalid = await collect_style_probe(sess.mgr)
        snaps["invalid_ui_style"] = {
            "error_seen": bool(got_err),
            "settings_before": style_fields(before_invalid),
            "settings_after": style_fields(after_invalid),
            "snapshot_style": p_invalid["snapshotStyle"],
            "snapshot_theme": p_invalid["snapshotTheme"],
            "snapshot_omni": p_invalid["snapshotOmni"],
            "root_style": p_invalid["rootStyle"],
        }
        check(
            "invalid_ui_style_rejected_atomically",
            bool(got_err)
            and style_fields(after_invalid) == style_fields(before_invalid)
            and p_invalid["snapshotStyle"] == MATERIAL
            and p_invalid["snapshotTheme"] == "light"
            and p_invalid["snapshotOmni"] is False
            and p_invalid["rootStyle"] == MATERIAL,
            snaps["invalid_ui_style"],
            required=False,
        )

        # 10. Save and quit cleanly.
        await eval_js(sess.mgr, "document.getElementById('stSave').click(); true")
        await asyncio.sleep(0.35)
        saved_quit = await wait_file(sess.settings_path, lambda s: s.get("ui_style") == MATERIAL and s.get("theme") == "light", 6.0)
        close_info = await sess.close(clean=True)
        snaps["close_main"] = close_info
        check(
            "app_closed_cleanly_via_quit_ipc",
            close_info["clean_quit_ipc"] and not close_info["forced_terminate"] and saved_quit.get("ui_style") == MATERIAL,
            {"close": close_info, "settings_json": style_fields(saved_quit)},
        )
    finally:
        if sess.app is not None and sess.app.poll() is None:
            await sess.close(clean=False)
        try:
            sess.log.close()
        except Exception:
            pass

    # 11. Restart with the same APPDATA: google-material is loaded from disk.
    try:
        sess2 = Session(tmp, language="en", onboarded=True, appdata=sess.appdata, tag="restart")
        await sess2.launch(overwrite_settings=False)
        ok_restart = await wait_js(sess2.mgr, "document.documentElement.getAttribute('data-ui-style') === %s && S.settings.ui_style === %s" % (json.dumps(MATERIAL), json.dumps(MATERIAL)), 8.0)
        p_restart = await collect_style_probe(sess2.mgr)
        snaps["restart_probe"] = p_restart
        check(
            "style_persists_across_restart",
            bool(ok_restart) and p_restart["rootStyle"] == MATERIAL and p_restart["snapshotStyle"] == MATERIAL,
            {"rootStyle": p_restart["rootStyle"], "snapshotStyle": p_restart["snapshotStyle"]},
        )
        await eval_js(sess2.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_settings'})); true")
        await asyncio.sleep(0.5)
        await open_settings_general(sess2)
        screenshots.append((await shot(sess2.mgr, "settings-appearance-material-after-restart-en.png")).name)
        close2 = await sess2.close(clean=True)
        check("restart_app_closed_cleanly", close2["clean_quit_ipc"] and not close2["forced_terminate"], close2)
    except Exception as exc:  # noqa: BLE001
        check("style_persists_across_restart", False, {"error": f"{type(exc).__name__}: {exc}"})
        evidence["limitations"].append(f"Restart persistence session failed: {type(exc).__name__}: {exc}")

    # 12. Onboarding renders in both persisted styles.
    onboarding_probes: dict = {}
    for style, tag in ((APPLE, "apple"), (MATERIAL, "material")):
        onb = None
        try:
            onb = Session(tmp, language="en", onboarded=False, settings_extra={"ui_style": style}, tag=f"onb-{tag}")
            await onb.launch(connect_floating=False)
            ok_onb = await wait_js(
                onb.mgr,
                "document.documentElement.getAttribute('data-ui-style') === %s && !document.getElementById('onboarding').classList.contains('hidden')" % json.dumps(style),
                8.0,
            )
            await asyncio.sleep(0.45)
            pr = await collect_optional(onb.mgr, r"""
            (() => {
              const side = document.querySelector('.setup-side');
              const main = document.querySelector('.setup-main');
              const scen = document.querySelector('.scenario');
              const csSide = getComputedStyle(side);
              const csMain = getComputedStyle(main);
              const csScen = scen ? getComputedStyle(scen) : null;
              return JSON.stringify({
                rootStyle: document.documentElement.getAttribute('data-ui-style'),
                shown: !document.getElementById('onboarding').classList.contains('hidden'),
                sideBg: csSide.backgroundImage + '|' + csSide.backgroundColor,
                mainBg: csMain.backgroundColor,
                scenRadius: csScen ? csScen.borderRadius : '',
                scenBg: csScen ? csScen.backgroundColor : '',
                scenShadow: csScen ? csScen.boxShadow.slice(0, 120) : '',
                title: (document.querySelector('.setup-main h2') || {}).textContent || '',
              });
            })()
            """)
            if pr is not None:
                pr["ok"] = bool(ok_onb)
            onboarding_probes[tag] = pr or {"ok": False, "rootStyle": None}
            screenshots.append((await shot(onb.mgr, f"onboarding-{tag}-en.png")).name)
        except Exception as exc:  # noqa: BLE001
            onboarding_probes[tag] = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
        finally:
            if onb is not None and onb.app is not None and onb.app.poll() is None:
                await onb.close(clean=False)
            if onb is not None and onb.log is not None:
                try:
                    onb.log.close()
                except Exception:
                    pass
    snaps["onboarding_probes"] = onboarding_probes
    oa = onboarding_probes.get("apple", {})
    om = onboarding_probes.get("material", {})
    check(
        "onboarding_applies_persisted_style_in_both_styles",
        oa.get("ok") is True and om.get("ok") is True
        and oa.get("rootStyle") == APPLE and om.get("rootStyle") == MATERIAL
        and oa.get("sideBg") != om.get("sideBg")
        and oa.get("scenBg") != om.get("scenBg")
        and oa.get("scenShadow") != om.get("scenShadow"),
        {"apple": oa, "material": om},
    )

    # Clean up WebView2 temp tree (retry: child processes can hold it briefly).
    for _ in range(16):
        shutil.rmtree(tmp, ignore_errors=True)
        if not tmp.exists():
            break
        time.sleep(0.25)

    required_failed = [c["name"] for c in checks if c["required"] and c["status"] != "pass"]
    overall = "pass" if not required_failed else "fail"
    evidence["required_failures"] = required_failed
    evidence["bugs_found"] = len(bugs)
    evidence["summary"] = {
        "status": overall,
        "required_checks": sum(1 for c in checks if c["required"]),
        "required_passed": sum(1 for c in checks if c["required"] and c["status"] == "pass"),
        "optional_checks": sum(1 for c in checks if not c["required"]),
        "optional_passed": sum(1 for c in checks if not c["required"] and c["status"] == "pass"),
        "screenshots": len(screenshots),
        "bugs_found": len(bugs),
    }
    evidence["temp_dir_cleaned"] = not tmp.exists()
    out = OUT_DIR / "evidence.json"
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(evidence["summary"], ensure_ascii=False, indent=2))
    for c in checks:
        print(f"  [{'PASS' if c['status'] == 'pass' else 'FAIL'}] {c['name']}" + ("" if c["required"] else " (optional)"))
    print(f"screenshots: {', '.join(screenshots)}")
    print(f"evidence: {out}")
    return {"status": overall, "evidence": str(out), "required_failures": required_failed, "screenshots": screenshots}


def main() -> int:
    try:
        res = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        ev = {
            "schema_version": 1,
            "date": "2026-12-24",
            "kind": "v3-ui-styles-desktop-e2e",
            "status": "blocked",
            "error": f"{type(exc).__name__}: {exc}",
            "executable": str(APP),
            "command": " ".join(sys.argv),
            "screenshots": [],
            "checks": [],
            "settings_snapshots": {},
            "bugs": [],
            "limitations": ["Run aborted before/while driving the UI; see error."],
        }
        (OUT_DIR / "evidence.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"BLOCKED: {type(exc).__name__}: {exc}")
        return 1
    return 0 if res["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
