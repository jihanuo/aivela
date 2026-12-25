#!/usr/bin/env python3
"""V3 continuous voice/subtitle + unified EventStream UI smoke.

Launches the real release app (clients/target/release/aivela.exe) with an
isolated APPDATA / LOCALAPPDATA / WebView2 profile, a unique instance mutex
and a dead FREEFALL_BRAIN_URL (no Python brain, no paid API calls). Drives
only the app's own pages over WebView2 CDP:

  1. runs the real Rust control_bridge unit tests (fake loopback TCP server:
     snapshot -> delta -> gap/resync -> endpoint replacement + malformed
     responses fail closed);
  2. pushes synthetic `window.__ff.state(...)` fixtures and verifies the
     Manager/Run-view live transcript + Activity dock in apple-glass and
     google-material, light/dark, EN/zh: kinds/status/attempt suffix, empty
     state, secret payload values never rendered, bounded scroll, hidden when
     empty;
  3. pushes synthetic `window.__floating.state(...)` fixtures and verifies the
     floating subtitle strip (latest final + current partial, role-aware,
     aria-live, auto-hide/fade while preserving the final briefly, hidden when
     empty), the "Running · Listening" status chip, the barge-in/interrupted
     indicator, reachable Stop, reduced motion and both styles/themes, with no
     pill/card overflow;
  4. captures screenshots of the app's own pages only and writes evidence.json
     under docs/v3/runs/v3-voice-events-ui-2026-12-24/.

The UI is verified with fixtures + Rust tests; no real microphone or hardware
audio is faked, and local sherpa continuous ASR backend-to-UI wiring remains a
documented gap (see evidence.limitations).
"""
from __future__ import annotations

import asyncio
import base64
import ctypes
import hashlib
import json
import os
import pathlib
import re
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
OUT_DIR = ROOT / "docs" / "v3" / "runs" / "v3-voice-events-ui-2026-12-24"
APPLE = "apple-glass"
MATERIAL = "google-material"

SECRET_TOKEN = "sk-voice-secret-12345"
SECRET_KEY = "voice-api-key-secret-67890"
SECRET_PATH = "C:\\Users\\smoke\\secret.txt"
ATTEMPT_ID = "attempt-abc123def456"
ATTEMPT_SUFFIX = "def456"


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def targets(port: int):
    def fetch():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=2) as r:
            return json.loads(r.read().decode())

    return await asyncio.to_thread(fetch)


async def connect_target(port: int, title: str, tries: int = 160, delay: float = 0.25):
    for _ in range(tries):
        try:
            for p in await targets(port):
                if p.get("type") == "page" and p.get("title") == title:
                    return await wsconnect(p["webSocketDebuggerUrl"], max_size=16 << 20, proxy=None)
        except Exception:
            pass
        await asyncio.sleep(delay)
    return None


_ID = [3000]


async def eval_js(ws, expr: str):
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
    _ID[0] += 1
    ident = _ID[0]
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


class Session:
    def __init__(self, tmp: pathlib.Path, language: str = "en"):
        suffix = f"voice-{free_port()}"
        self.appdata = tmp / f"appdata-{suffix}"
        self.localappdata = tmp / f"localappdata-{suffix}"
        self.webview_data = tmp / f"webview2-{suffix}"
        self.settings_path = self.appdata / "Aivela" / "settings.json"
        self.log_path = tmp / f"app-{suffix}.log"
        self.cdp_port = free_port()
        self.mutex = "Local\\AivelaV3VoiceEvents-" + uuid.uuid4().hex
        self.app = None
        self.log = None
        self.mgr = None
        self.prim = None
        self.language = language

    def prepare(self):
        (self.appdata / "Aivela").mkdir(parents=True, exist_ok=True)
        self.localappdata.mkdir(parents=True, exist_ok=True)
        self.webview_data.mkdir(parents=True, exist_ok=True)
        settings = {
            "backend": "native", "provider": "demo", "model": "demo", "stt": "off",
            "mode": "dry-run", "private_app": "", "idle_visibility": "bar",
            "onboarded": True, "start_in_background": True, "voice_replies": False,
            "live_speak": False, "theme": "light", "language": self.language,
            "reduced_motion": False, "ui_style": APPLE,
        }
        self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    async def launch(self):
        self.prepare()
        env = dict(os.environ)
        for k in list(env):
            ku = k.upper()
            if ku.startswith("FREEFALL_") or ku.startswith("AIVELA_") or ku.endswith("_API_KEY"):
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
        self.app = subprocess.Popen([str(APP)], env=env, cwd=str(ROOT), stdout=self.log, stderr=subprocess.STDOUT)
        self.mgr = await connect_target(self.cdp_port, "Aivela", 160, 0.25)
        if not self.mgr:
            raise AssertionError(f"Aivela manager page did not appear (exit={self.app.poll()})")
        ok = await wait_js(self.mgr, "typeof window.__ff === 'object' && !!(S && S.settings)", 10.0)
        if not ok:
            raise AssertionError("manager UI state did not become ready")
        self.prim = await connect_target(self.cdp_port, "Aivela Floating", 100, 0.25)
        if not self.prim:
            raise AssertionError("floating page did not appear")
        return self

    async def close(self) -> dict:
        result = {"clean_quit_ipc": False, "exit_code": None, "forced_terminate": False}
        if self.mgr is not None:
            try:
                await eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'quit'})); true")
                result["clean_quit_ipc"] = True
            except Exception:
                pass
        if self.app is not None:
            try:
                result["exit_code"] = self.app.wait(timeout=10)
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


def manager_fixture_js(style: str, theme: str, lang: str, empty_events: bool = False, no_data: bool = False) -> str:
    transcripts = [
        {"role": "user", "text": "Click the save button", "is_final": True},
        {"role": "assistant", "text": "Sure, I am clicking", "is_final": False},
    ]
    events = [
        {"schema_version": 1, "seq": 8, "kind": "task.updated", "task_id": "task-voice",
         "revision": 3, "attempt_id": None, "payload": {"phase": "running"}},
        {"schema_version": 1, "seq": 9, "kind": "entity.updated", "task_id": "task-voice",
         "revision": 3, "attempt_id": None, "payload": {"entity_id": "e1", "label": "Save button"}},
        {"schema_version": 1, "seq": 10, "kind": "action.started", "task_id": "task-voice",
         "revision": 3, "attempt_id": ATTEMPT_ID,
         "payload": {"action": "click", "label": "Click Save", "outcome": "started",
                     "token": SECRET_TOKEN, "api_key": SECRET_KEY, "file": SECRET_PATH,
                     "note": "saved to " + SECRET_PATH, "password": "hunter2"}},
        {"schema_version": 1, "seq": 11, "kind": "action.result", "task_id": "task-voice",
         "revision": 3, "attempt_id": ATTEMPT_ID,
         "payload": {"outcome": "verified", "label": "Clicked Save", "token": SECRET_TOKEN}},
        {"schema_version": 1, "seq": 12, "kind": "control.revoked", "task_id": "task-voice",
         "revision": 4, "attempt_id": None, "payload": {"reason": "user", "raw_path": SECRET_PATH}},
    ]
    if empty_events or no_data:
        events = []
    if no_data:
        transcripts = []
    payload = {
        "style": style, "theme": theme, "lang": lang,
        "transcripts": transcripts, "events": events,
        "empty_events": bool(empty_events), "no_data": bool(no_data),
    }
    return f"""
(() => {{
  const f = {json.dumps(payload)};
  const base = JSON.parse(JSON.stringify(S));
  base.settings = Object.assign({{}}, base.settings, {{ ui_style: f.style, theme: f.theme, language: f.lang, reduced_motion: true }});
  base.transcripts = f.transcripts;
  base.events = f.events;
  base.events_seq = f.events.length ? 12 : 0;
  base.events_resync_count = f.empty_events ? 0 : 1;
  if (f.no_data) {{ base.run = null; base.desktop = null; base.session = Object.assign({{}}, base.session, {{ phase: 'waiting' }}); }}
  window.__ff.state(base);
  return true;
}})()
"""


MANAGER_PROBE_JS = r"""
(() => {
  const dock = document.getElementById('liveDock');
  const block = dock ? dock.querySelector('.live-block') : null;
  const list = document.getElementById('liveActivityList');
  const tl = document.getElementById('liveTranscriptList');
  const cs = block ? getComputedStyle(block) : null;
  const lcs = list ? getComputedStyle(list) : null;
  return JSON.stringify({
    rootStyle: document.documentElement.getAttribute('data-ui-style'),
    bodyTheme: document.body.dataset.theme,
    reducedMotion: document.body.dataset.reducedMotion || '',
    lang: document.documentElement.lang,
    dockShown: !!dock && !dock.classList.contains('hidden') && dock.offsetParent !== null,
    dockText: dock ? dock.textContent : '',
    dockAria: dock ? dock.getAttribute('aria-label') : '',
    transcriptShown: !!document.getElementById('liveTranscript') && !document.getElementById('liveTranscript').classList.contains('hidden'),
    transcriptLines: Array.from(document.querySelectorAll('#liveTranscriptList .live-line')).map((el) => ({
      cls: el.className, role: el.dataset.role, final: el.dataset.final, text: el.textContent,
      roleBg: getComputedStyle(el.querySelector('.live-role')).backgroundColor,
    })),
    transcriptAriaLive: document.getElementById('liveTranscript') ? document.getElementById('liveTranscript').getAttribute('aria-live') : '',
    activityShown: !!document.getElementById('liveActivity') && !document.getElementById('liveActivity').classList.contains('hidden'),
    events: Array.from(document.querySelectorAll('#liveActivityList .live-event')).map((el) => ({
      kind: el.dataset.kind, text: el.textContent,
    })),
    emptyState: (document.querySelector('#liveActivityList .live-empty') || {}).textContent || '',
    titles: Array.from(document.querySelectorAll('#liveDock .live-title')).map((el) => el.textContent),
    activityMeta: (document.getElementById('liveActivityMeta') || {}).textContent || '',
    activityStyle: lcs ? { maxHeight: lcs.maxHeight, overflowY: lcs.overflowY } : null,
    blockStyle: cs ? {
      bg: cs.backgroundColor, radius: cs.borderRadius, shadow: cs.boxShadow.slice(0, 120),
      backdrop: cs.backdropFilter || cs.webkitBackdropFilter || '',
    } : null,
    dockRect: dock ? { w: dock.getBoundingClientRect().width, h: dock.getBoundingClientRect().height } : null,
    bodyOverflowX: document.documentElement.scrollWidth - document.documentElement.clientWidth,
  });
})()
"""


def floating_snap(style: str, theme: str, lang: str, transcripts: list, mic: str = "off",
                  speech: str = "silent", events: list | None = None,
                  reduced_motion: bool = False, task: bool = True) -> dict:
    now = time.time()
    t = None
    run = None
    if task:
        t = {"id": "task-voice", "revision": 3, "phase": "running", "title": "Type hello in Notepad",
             "verified_count": 1, "total": 3, "source": "aivela"}
        run = {"id": "task-voice", "revision": 3, "phase": "running", "title": "Type hello in Notepad",
               "app": "Notepad", "mode": "background", "started_at": now - 12, "finished_at": None,
               "last_error": "", "result_summary": "", "steps": []}
    return {
        "schema_version": 1, "generation": 1, "seq": 1, "surface": "capsule", "mic": mic,
        "speech": speech, "screen": {"state": "off", "scope_label": None}, "live_enabled": False,
        "task": t, "target": None,
        "capabilities": {"pause": True, "resume": True, "revise": True, "cancel": True, "target_tracking": True},
        "confirmation_pending": False, "notice": None, "mic_level": 0,
        "theme": theme, "language": lang, "reduced_motion": reduced_motion, "entry_style": "bar",
        "ui_style": style, "material": "tint", "feedback_mode": "collaborative",
        "live_available": False, "drive_consent": False, "mode": "background", "private_app": "Notepad",
        "apps": [{"exe": "Notepad", "title": "Untitled - Notepad"}],
        "run": run, "transcripts": transcripts, "events": events or [],
        "live": {"on": False, "provider": None, "error": None},
        "ptt": {"recording": False, "error": None},
    }


FLOAT_PROBE_JS = r"""
(() => {
  const strip = document.getElementById('subtitleStrip');
  const finalRow = document.getElementById('subtitleFinal');
  const partialRow = document.getElementById('subtitlePartial');
  const root = document.getElementById('pillRoot');
  const pill = document.getElementById('taskPill');
  const bar = document.getElementById('barPill');
  const vis = (el) => !!el && !el.classList.contains('hidden') && !(el.closest && el.closest('.hidden')) && el.offsetParent !== null;
  const cs = strip ? getComputedStyle(strip) : null;
  return JSON.stringify({
    rootStyle: document.documentElement.getAttribute('data-ui-style'),
    rootTheme: document.documentElement.getAttribute('data-theme'),
    reducedAttr: document.documentElement.getAttribute('data-reduced-motion') || '',
    lang: document.documentElement.lang,
    stripShown: vis(strip),
    stripAriaLive: strip ? strip.getAttribute('aria-live') : '',
    stripAriaLabel: strip ? strip.getAttribute('aria-label') : '',
    stripStyle: cs ? {
      bg: cs.backgroundColor, radius: cs.borderRadius, shadow: cs.boxShadow.slice(0, 120),
      backdrop: cs.backdropFilter || cs.webkitBackdropFilter || '', transition: cs.transitionDuration,
      w: strip.getBoundingClientRect().width,
    } : null,
    finalShown: vis(finalRow),
    finalText: finalRow ? finalRow.textContent : '',
    finalRole: finalRow ? finalRow.dataset.role : '',
    partialShown: vis(partialRow),
    partialText: partialRow ? partialRow.textContent : '',
    partialRole: partialRow ? partialRow.dataset.role : '',
    taskChipShown: vis(document.getElementById('taskStatusChip')),
    taskChip: (document.getElementById('taskStatusChip') || {}).textContent || '',
    taskBargeShown: vis(document.getElementById('taskBargeChip')),
    taskBarge: (document.getElementById('taskBargeChip') || {}).textContent || '',
    barBargeShown: vis(document.getElementById('barBargeChip')),
    barBarge: (document.getElementById('barBargeChip') || {}).textContent || '',
    stopShown: vis(document.getElementById('taskStop')),
    stopDisabled: document.getElementById('taskStop') ? document.getElementById('taskStop').disabled : null,
    taskPillShown: vis(pill),
    barPillShown: vis(bar),
    statusRowShown: vis(document.getElementById('taskStatusRow')),
    pillClipY: pill ? pill.scrollHeight - pill.clientHeight : null,
    titleClipped: (() => { const el = document.getElementById('taskTitle'); return el ? el.scrollWidth - el.clientWidth : null; })(),
    subClipped: (() => { const el = document.getElementById('taskSubText'); return el ? el.scrollWidth - el.clientWidth : null; })(),
    subWhiteSpace: (() => { const el = document.getElementById('taskSubText'); return el ? getComputedStyle(el).whiteSpace : ''; })(),
    subText: (document.getElementById('taskSubText') || {}).textContent || '',
    overflow: {
      root: root ? root.scrollWidth - root.clientWidth : null,
      pill: pill ? pill.scrollWidth - pill.clientWidth : null,
      strip: strip ? strip.scrollWidth - strip.clientWidth : null,
      bar: bar ? bar.scrollWidth - bar.clientWidth : null,
    },
    stripWidth: strip ? strip.getBoundingClientRect().width : 0,
    rootWidth: root ? root.getBoundingClientRect().width : 0,
  });
})()
"""


async def push_float(ws, snap: dict):
    await eval_js(ws, "window.__floating.state(%s); true" % json.dumps(snap))


async def collect_float(ws) -> dict:
    return json.loads(await eval_js(ws, FLOAT_PROBE_JS))


def transition_seconds(raw: str) -> float:
    s = str(raw or "0").strip().split(",")[0].strip().lower()
    try:
        if s.endswith("ms"):
            return float(s[:-2]) / 1000.0
        if s.endswith("s"):
            return float(s[:-1])
        return float(s)
    except ValueError:
        return 1.0


def find_cargo() -> str | None:
    candidates = [shutil.which("cargo")]
    home = pathlib.Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or "")
    candidates += [str(home / ".cargo" / "bin" / "cargo.exe"), str(home / ".cargo" / "bin" / "cargo")]
    for c in candidates:
        if c and pathlib.Path(c).is_file():
            return c
    return None


def run_rust_tests() -> dict:
    cargo = find_cargo()
    result = {
        "command": None, "returncode": None, "passed": 0, "failed": 0,
        "ok": False, "output_tail": "",
    }
    if not cargo:
        result["error"] = "cargo not found"
        return result
    env = dict(os.environ)
    extra = [
        str(pathlib.Path(os.environ.get("USERPROFILE") or os.environ.get("HOME") or "") / ".cargo" / "bin"),
        r"D:\tools\llvm-mingw\llvm-mingw-20261215-ucrt-x86_64\bin",
    ]
    env["PATH"] = os.pathsep.join(extra + [env.get("PATH", "")])
    cmd = [cargo, "test", "--locked", "--offline", "-p", "freefall-app", "--bin", "aivela", "control_bridge"]
    result["command"] = " ".join(cmd)
    try:
        proc = subprocess.run(cmd, cwd=str(ROOT / "clients"), env=env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=900)
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
        return result
    out = proc.stdout or ""
    result["returncode"] = proc.returncode
    result["output_tail"] = out[-4000:]
    m = re.findall(r"test result: (\w+)\. (\d+) passed; (\d+) failed;", out)
    if m:
        status, passed, failed = m[-1]
        result["passed"] = int(passed)
        result["failed"] = int(failed)
        result["ok"] = proc.returncode == 0 and status == "ok" and int(failed) == 0 and int(passed) >= 7
    else:
        result["ok"] = False
    result["tests_seen"] = re.findall(r"test (control_bridge::tests::\S+) \.\.\. (\w+)", out)
    return result


async def run() -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="aivela-v3-voice-events-"))
    checks: list[dict] = []
    screenshots: list[str] = []
    snaps: dict = {}

    def check(name: str, passed: bool, details=None, required: bool = True):
        checks.append({"name": name, "status": "pass" if passed else "fail",
                       "required": required, "details": details})
        return passed

    evidence = {
        "schema_version": 1,
        "date": "2026-12-24",
        "kind": "v3-voice-events-ui-desktop-e2e",
        "executable": str(APP),
        "executable_sha256": None,
        "executable_mtime": None,
        "python": sys.version.split()[0],
        "command": " ".join(sys.argv),
        "screenshots": screenshots,
        "checks": checks,
        "fixtures": {},
        "rust_tests": {},
        "limitations": [
            "The brain child is not spawned: FREEFALL_BRAIN_URL points at a dead loopback endpoint, so no Python brain, "
            "OpenCode or paid API call is involved. No real microphone or hardware audio is faked: the subtitle strip, "
            "barge-in and running+listening states are verified with synthetic window.__ff.state / window.__floating.state "
            "fixtures in the real release WebView2 pages.",
            "Local sherpa continuous ASR backend-to-UI wiring remains a documented gap: this smoke does not exercise real "
            "audio capture or speech recognition; brain Live transcripts reach the UI through the existing Transcript "
            "plumbing, verified here through fixtures.",
            "Unified EventStream UI rendering is verified with fixtures; the real Rust polling/validation/sanitization is "
            "verified by the control_bridge unit tests against a fake loopback TCP control entry (snapshot, delta, gap/"
            "resync, endpoint replacement, malformed/out-of-order fail-closed).",
            "Screenshots are CDP Page.captureScreenshot of the app's own WebView pages only; no other desktop window is "
            "captured or enumerated for content.",
        ],
        "environment": {
            "isolated_appdata": True,
            "isolated_localappdata": True,
            "webview2_user_data_folder": "isolated temp dir",
            "instance_mutex": "unique Local\\AivelaV3VoiceEvents-<uuid>",
            "brain_url": "ws://127.0.0.1:1/v1/session (dead; no brain spawn)",
            "provider": "demo", "backend": "native", "network_paid_calls": "none",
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
            ["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), text=True).strip()
    except Exception:
        evidence["git_head"] = None
    if not APP.is_file():
        raise RuntimeError(f"release binary not found: {APP}")

    # 1. Real Rust unit tests for the control bridge EventStream polling.
    rt = run_rust_tests()
    evidence["rust_tests"] = rt
    check(
        "rust_control_bridge_eventstream_unit_tests_pass",
        rt.get("ok") is True and rt.get("passed", 0) >= 7 and rt.get("failed", 0) == 0,
        {k: rt.get(k) for k in ("command", "returncode", "passed", "failed", "tests_seen", "output_tail")},
    )

    sess = Session(tmp, language="en")
    try:
        await sess.launch()
        await wait_js(sess.prim, "typeof window.__floating === 'object'", 8.0)
        # Show the Manager window (its page is still the app's own WebView).
        await eval_js(sess.prim, "window.ipc.postMessage(JSON.stringify({cmd:'open_settings'})); true")
        await asyncio.sleep(1.2)

        # 2. Manager/Run-view live dock fixtures in both styles.
        m_probes: dict = {}
        for style, tag in ((APPLE, "apple"), (MATERIAL, "material")):
            await eval_js(sess.mgr, manager_fixture_js(style, "light", "en"))
            await wait_js(sess.mgr,
                          "document.documentElement.getAttribute('data-ui-style') === %s && !document.getElementById('liveDock').classList.contains('hidden')" % json.dumps(style),
                          6.0)
            await asyncio.sleep(0.35)
            p = json.loads(await eval_js(sess.mgr, MANAGER_PROBE_JS))
            m_probes[f"{tag}_light"] = p
            screenshots.append((await shot(sess.mgr, f"manager-live-{tag}-light-en.png")).name)
        await eval_js(sess.mgr, manager_fixture_js(MATERIAL, "dark", "en"))
        await wait_js(sess.mgr, "document.body.dataset.theme === 'dark'", 5.0)
        await asyncio.sleep(0.3)
        m_probes["material_dark"] = json.loads(await eval_js(sess.mgr, MANAGER_PROBE_JS))
        screenshots.append((await shot(sess.mgr, "manager-live-material-dark-en.png")).name)
        await eval_js(sess.mgr, manager_fixture_js(APPLE, "light", "zh-CN"))
        await wait_js(sess.mgr, "document.documentElement.lang === 'zh-CN'", 5.0)
        await asyncio.sleep(0.3)
        m_probes["apple_zh"] = json.loads(await eval_js(sess.mgr, MANAGER_PROBE_JS))
        screenshots.append((await shot(sess.mgr, "manager-live-apple-light-zh.png")).name)
        await eval_js(sess.mgr, manager_fixture_js(APPLE, "light", "zh-CN", empty_events=True))
        await asyncio.sleep(0.3)
        m_probes["zh_empty_events"] = json.loads(await eval_js(sess.mgr, MANAGER_PROBE_JS))
        await eval_js(sess.mgr, manager_fixture_js(APPLE, "light", "en", no_data=True))
        await asyncio.sleep(0.3)
        m_probes["no_data"] = json.loads(await eval_js(sess.mgr, MANAGER_PROBE_JS))
        snaps["manager"] = m_probes

        ml = m_probes.get("apple_light", {})
        mm = m_probes.get("material_light", {})
        text_en = ml.get("dockText", "")
        check(
            "manager_transcript_section_renders_role_aware_final_and_partial",
            ml.get("dockShown") is True and ml.get("transcriptShown") is True
            and ml.get("transcriptAriaLive") == "polite"
            and len(ml.get("transcriptLines", [])) == 2
            and any("You" in x["text"] and "Click the save button" in x["text"] and x["final"] == "true" and x["role"] == "user" for x in ml["transcriptLines"])
            and any("Aivie" in x["text"] and "Sure, I am clicking" in x["text"] and x["final"] == "false" and x["role"] == "assistant" for x in ml["transcriptLines"]),
            {"transcriptLines": ml.get("transcriptLines"), "titles": ml.get("titles")},
        )
        kinds = [e["kind"] for e in ml.get("events", [])]
        check(
            "manager_event_activity_renders_kinds_status_and_attempt_suffix",
            ml.get("dockShown") is True and ml.get("activityShown") is True
            and {"task.updated", "entity.updated", "action.started", "action.result", "control.revoked"}.issubset(set(kinds))
            and "started" in text_en and "verified" in text_en and "user" in text_en
            and ATTEMPT_SUFFIX in text_en and "attempt" in text_en
            and "running" in text_en and "Click Save" in text_en
            and "task-voice" in text_en and "[redacted]" not in text_en,
            {"events": ml.get("events"), "activityMeta": ml.get("activityMeta")},
        )
        check(
            "manager_event_activity_never_renders_secret_payload_fields",
            SECRET_TOKEN not in text_en and SECRET_KEY not in text_en
            and "secret.txt" not in text_en and "hunter2" not in text_en
            and "raw_path" not in text_en,
            {"secret_probes": {"token": SECRET_TOKEN in text_en, "key": SECRET_KEY in text_en,
                                "path": "secret.txt" in text_en}},
        )
        check(
            "manager_activity_list_is_bounded_and_scrollable",
            ml.get("activityStyle", {}).get("overflowY") == "auto"
            and ml.get("activityStyle", {}).get("maxHeight") not in ("", "none", None)
            and ml.get("bodyOverflowX", 0) <= 1,
            {"activityStyle": ml.get("activityStyle"), "bodyOverflowX": ml.get("bodyOverflowX")},
        )
        check(
            "manager_event_activity_empty_state",
            m_probes.get("zh_empty_events", {}).get("events") == []
            and m_probes.get("zh_empty_events", {}).get("emptyState") == "暂无最近事件。"
            and m_probes.get("zh_empty_events", {}).get("transcriptShown") is True
            and m_probes.get("zh_empty_events", {}).get("titles") == ["实时字幕", "活动"],
            {k: m_probes.get("zh_empty_events", {}).get(k) for k in ("emptyState", "titles", "events")},
        )
        check(
            "manager_live_dock_hidden_when_empty",
            m_probes.get("no_data", {}).get("dockShown") is False,
            {"dockShown": m_probes.get("no_data", {}).get("dockShown")},
        )
        check(
            "manager_live_dock_renders_both_styles_and_themes",
            ml.get("rootStyle") == APPLE and mm.get("rootStyle") == MATERIAL
            and m_probes.get("material_dark", {}).get("bodyTheme") == "dark"
            and ml.get("blockStyle", {}).get("bg") != mm.get("blockStyle", {}).get("bg")
            and ml.get("blockStyle", {}).get("shadow") != mm.get("blockStyle", {}).get("shadow")
            and ml.get("blockStyle", {}).get("backdrop", "") != mm.get("blockStyle", {}).get("backdrop", "")
            and m_probes.get("material_dark", {}).get("blockStyle", {}).get("bg") != mm.get("blockStyle", {}).get("bg"),
            {"apple": ml.get("blockStyle"), "material": mm.get("blockStyle"),
             "material_dark": m_probes.get("material_dark", {}).get("blockStyle")},
        )

        # 3. Floating subtitle strip + running/listening + barge-in.
        transcripts = [
            {"role": "user", "text": "Click the save button", "is_final": True},
            {"role": "assistant", "text": "Working on it", "is_final": False},
        ]
        barge_events = [
            {"schema_version": 1, "seq": 4, "kind": "speech.final", "task_id": "task-voice",
             "revision": 3, "attempt_id": None, "payload": {"text": "stop", "interrupted": True, "barge_in": True}},
            {"schema_version": 1, "seq": 5, "kind": "control.revoked", "task_id": "task-voice",
             "revision": 4, "attempt_id": None, "payload": {"reason": "user"}},
        ]
        f_probes: dict = {}
        for style, tag in ((APPLE, "apple"), (MATERIAL, "material")):
            for theme in ("light", "dark"):
                snap = floating_snap(style, theme, "en", transcripts, mic="listening", speech="silent",
                                     events=barge_events, reduced_motion=(theme == "dark"))
                await push_float(sess.prim, snap)
                key = f"{tag}_{theme}"
                await wait_js(sess.prim,
                              "document.documentElement.getAttribute('data-ui-style') === %s && document.documentElement.getAttribute('data-theme') === %s && !document.getElementById('subtitleStrip').classList.contains('hidden')"
                              % (json.dumps(style), json.dumps(theme)), 6.0)
                await asyncio.sleep(0.35)
                p = await collect_float(sess.prim)
                f_probes[key] = p
                screenshots.append((await shot(sess.prim, f"floating-subtitles-{tag}-{theme}-en.png")).name)
        await push_float(sess.prim, floating_snap(APPLE, "light", "zh-CN", transcripts, mic="listening",
                                                   speech="interrupting", events=barge_events, reduced_motion=True))
        await wait_js(sess.prim, "document.documentElement.getAttribute('data-reduced-motion') === '1'", 5.0)
        await asyncio.sleep(0.3)
        f_probes["apple_zh"] = await collect_float(sess.prim)
        screenshots.append((await shot(sess.prim, "floating-subtitles-apple-light-zh.png")).name)
        # Empty transcripts hide the strip.
        await push_float(sess.prim, floating_snap(APPLE, "light", "en", [], mic="off", events=[], reduced_motion=True))
        await wait_js(sess.prim, "document.getElementById('subtitleStrip').classList.contains('hidden')", 5.0)
        await asyncio.sleep(0.25)
        f_probes["empty"] = await collect_float(sess.prim)
        snaps["floating"] = f_probes

        fa = f_probes.get("apple_light", {})
        fm = f_probes.get("material_light", {})
        check(
            "floating_subtitle_strip_shows_latest_final_and_current_partial",
            fa.get("stripShown") is True and fa.get("stripAriaLive") == "polite"
            and fa.get("finalShown") is True and "You" in fa.get("finalText", "")
            and "Click the save button" in fa.get("finalText", "") and fa.get("finalRole") == "user"
            and fa.get("partialShown") is True and "Aivie" in fa.get("partialText", "")
            and "Working on it" in fa.get("partialText", "") and fa.get("partialRole") == "assistant",
            {k: fa.get(k) for k in ("stripShown", "stripAriaLive", "finalShown", "finalText", "finalRole",
                                    "partialShown", "partialText", "partialRole")},
        )
        check(
            "floating_running_listening_status_and_bargein_indicator",
            fa.get("taskPillShown") is True and fa.get("taskChipShown") is True
            and fa.get("taskChip") == "Running · Listening"
            and fa.get("taskBargeShown") is True and fa.get("taskBarge") == "Interrupted"
            and fa.get("stopShown") is True and fa.get("stopDisabled") is False,
            {k: fa.get(k) for k in ("taskChipShown", "taskChip", "taskBargeShown", "taskBarge",
                                    "stopShown", "stopDisabled")},
        )
        check(
            "floating_subtitle_strip_and_pill_do_not_overflow",
            all((fa.get("overflow") or {}).get(k, 99) is not None and (fa.get("overflow") or {}).get(k, 99) <= 1
                for k in ("root", "pill", "strip"))
            and fa.get("stripWidth", 999) <= 396.5
            and fa.get("pillClipY") is not None and abs(fa.get("pillClipY")) <= 1
            and fa.get("titleClipped") is not None and fa.get("titleClipped") <= 1
            and fa.get("subClipped") is not None and fa.get("subClipped") <= 1
            and fa.get("subWhiteSpace") == "nowrap"
            and fa.get("statusRowShown") is True
            and all((f_probes.get(k, {}).get("overflow") or {}).get("root", 99) <= 1
                    for k in ("apple_light", "apple_dark", "material_light", "material_dark"))
            and all(abs(f_probes.get(k, {}).get("pillClipY", 99)) <= 1
                    for k in ("apple_light", "apple_dark", "material_light", "material_dark")),
            {"apple_overflow": fa.get("overflow"), "stripWidth": fa.get("stripWidth"),
             "rootWidth": fa.get("rootWidth"), "pillClipY": fa.get("pillClipY"),
             "titleClipped": fa.get("titleClipped"), "subClipped": fa.get("subClipped"),
             "subWhiteSpace": fa.get("subWhiteSpace"), "subText": fa.get("subText"),
             "statusRowShown": fa.get("statusRowShown")},
        )
        check(
            "floating_subtitles_render_in_both_styles_and_themes_with_reduced_motion",
            fa.get("rootStyle") == APPLE and fm.get("rootStyle") == MATERIAL
            and f_probes.get("apple_dark", {}).get("rootTheme") == "dark"
            and f_probes.get("material_dark", {}).get("rootTheme") == "dark"
            and fa.get("stripStyle", {}).get("bg") != fm.get("stripStyle", {}).get("bg")
            and "blur" in fa.get("stripStyle", {}).get("backdrop", "").lower()
            and fm.get("stripStyle", {}).get("backdrop", "") in ("", "none")
            and fa.get("stripStyle", {}).get("shadow") != fm.get("stripStyle", {}).get("shadow")
            and f_probes.get("apple_dark", {}).get("stripStyle", {}).get("bg") != fa.get("stripStyle", {}).get("bg")
            and f_probes.get("apple_dark", {}).get("reducedAttr") == "1"
            and transition_seconds(f_probes.get("apple_dark", {}).get("stripStyle", {}).get("transition", "1s")) < 0.02,
            {"apple": fa.get("stripStyle"), "material": fm.get("stripStyle"),
             "apple_dark": f_probes.get("apple_dark", {}).get("stripStyle"),
             "reducedAttr": f_probes.get("apple_dark", {}).get("reducedAttr")},
        )
        fz = f_probes.get("apple_zh", {})
        check(
            "floating_subtitles_and_status_localized_zh",
            fz.get("lang") == "zh-CN" and "你" in fz.get("finalText", "") and "Aivie" in fz.get("partialText", "")
            and fz.get("taskChip") == "运行中 · 聆听中" and fz.get("taskBarge") == "已打断"
            and fz.get("stripAriaLabel") == "实时字幕",
            {k: fz.get(k) for k in ("lang", "finalText", "partialText", "taskChip", "taskBarge", "stripAriaLabel")},
        )
        check(
            "floating_subtitle_strip_hidden_when_transcripts_empty",
            f_probes.get("empty", {}).get("stripShown") is False,
            {"stripShown": f_probes.get("empty", {}).get("stripShown")},
        )
        # Auto-hide: partial-only fades out after its short idle TTL.
        await push_float(sess.prim, floating_snap(APPLE, "light", "en",
                                                   [{"role": "user", "text": "partial only", "is_final": False}],
                                                   mic="listening", reduced_motion=False))
        await wait_js(sess.prim, "!document.getElementById('subtitleStrip').classList.contains('hidden')", 3.0)
        t0 = time.time()
        hidden = await wait_js(sess.prim, "document.getElementById('subtitleStrip').classList.contains('hidden')", 6.0)
        elapsed = time.time() - t0
        check(
            "floating_subtitles_auto_hide_after_short_idle",
            hidden is True and 2.0 <= elapsed <= 5.5,
            {"hidden": hidden, "elapsed_s": round(elapsed, 2)},
        )
        # A final is preserved briefly (still visible after 1.5 s).
        await push_float(sess.prim, floating_snap(APPLE, "light", "en",
                                                   [{"role": "assistant", "text": "Final answer stays briefly", "is_final": True}],
                                                   mic="off", task=False, reduced_motion=False))
        await wait_js(sess.prim, "!document.getElementById('subtitleStrip').classList.contains('hidden')", 3.0)
        await asyncio.sleep(1.5)
        still = await eval_js(sess.prim, "!document.getElementById('subtitleStrip').classList.contains('hidden') && document.getElementById('subtitleStrip').textContent.includes('Final answer stays briefly')")
        check("floating_final_subtitle_preserved_briefly", bool(still), {"still_visible_after_1_5s": bool(still)})

        await eval_js(sess.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'hide'})); true")
        close_res = await sess.close()
        evidence["close"] = close_res
    except Exception:
        await sess.close()
        raise

    for _ in range(16):
        shutil.rmtree(tmp, ignore_errors=True)
        if not tmp.exists():
            break
        time.sleep(0.25)

    required_failed = [c["name"] for c in checks if c["required"] and c["status"] != "pass"]
    overall = "pass" if not required_failed else "fail"
    evidence["required_failures"] = required_failed
    evidence["summary"] = {
        "status": overall,
        "required_checks": sum(1 for c in checks if c["required"]),
        "required_passed": sum(1 for c in checks if c["required"] and c["status"] == "pass"),
        "screenshots": len(screenshots),
        "rust_tests_passed": rt.get("passed", 0),
        "rust_tests_failed": rt.get("failed", 0),
    }
    evidence["temp_dir_cleaned"] = not tmp.exists()
    out = OUT_DIR / "evidence.json"
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(evidence["summary"], ensure_ascii=False, indent=2))
    for c in checks:
        print(f"  [{'PASS' if c['status'] == 'pass' else 'FAIL'}] {c['name']}")
    print(f"screenshots: {', '.join(screenshots)}")
    print(f"evidence: {out}")
    return {"status": overall, "evidence": str(out), "required_failures": required_failed}


def main() -> int:
    try:
        res = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        ev = {
            "schema_version": 1, "date": "2026-12-24", "kind": "v3-voice-events-ui-desktop-e2e",
            "status": "blocked", "error": f"{type(exc).__name__}: {exc}", "executable": str(APP),
            "command": " ".join(sys.argv), "screenshots": [], "checks": [], "limitations": [],
        }
        (OUT_DIR / "evidence.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"BLOCKED: {type(exc).__name__}: {exc}")
        return 1
    return 0 if res["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
