#!/usr/bin/env python3
"""V3 settings desktop UI E2E smoke (real release app + WebView2 CDP).

Launches the rebuilt release binary (clients/target/release/aivela.exe) with an
isolated APPDATA / LOCALAPPDATA temp tree, a unique AIVELA_INSTANCE_MUTEX, and
FREEFALL_BRAIN_URL pointed at a dead loopback endpoint (no brain spawn, no paid
API calls). Drives the app's own Settings window over WebView2 CDP:

  1. open Settings from the floating shell, navigate to the Advanced tab;
  2. verify the three new V3 controls exist and default to off/empty;
  3. toggle Visual fallback, enter "Example.com, docs.example.org" (normalized
     to "example.com,docs.example.org"), toggle Parallel scheduling, Save;
  4. verify persisted settings.json in the isolated APPDATA;
  5. switch to zh-CN and capture the localized Advanced pane, then back to EN;
  6. attempt an invalid domain "*.example.com" and verify it is rejected and
     the previous settings.json values are kept (also records UI feedback /
     atomicity observations separately as findings, not source edits);
  7. restore defaults, save, and quit the app cleanly through its own IPC.

Only the app's own settings page is captured (Page.captureScreenshot); no other
desktop windows are captured. Writes PNGs and evidence.json under
docs/v3/runs/v3-settings-ui-2026-12-24/.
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
OUT_DIR = ROOT / "docs" / "v3" / "runs" / "v3-settings-ui-2026-12-24"
EXPECTED_DOMAINS_RAW = "Example.com, docs.example.org"
EXPECTED_DOMAINS_NORM = "example.com,docs.example.org"
INVALID_DOMAIN = "*.example.com"

# Read-only Win32 window-title/PID check (never captures or enumerates content).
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


_ID = [1000]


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


async def ax_names_roles(ws, roles=("checkbox", "textbox", "button")):
    ident = _ID[0] + 1
    _ID[0] += 1
    await ws.send(json.dumps({"id": ident, "method": "Accessibility.getFullAXTree"}))
    while True:
        m = json.loads(await ws.recv())
        if m.get("id") == ident:
            break
    out = []
    for n in m.get("result", {}).get("nodes", []):
        if n.get("ignored"):
            continue
        role = (n.get("role") or {}).get("value")
        name = (n.get("name") or {}).get("value") or ""
        if role in roles:
            out.append({"role": role, "name": name})
    return out


def read_settings(path: pathlib.Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


def v3_fields(s: dict) -> dict:
    return {
        "visual_fallback": s.get("visual_fallback"),
        "browser_authorized_domains": s.get("browser_authorized_domains"),
        "parallel_scheduling": s.get("parallel_scheduling"),
    }


def non_secret_summary(s: dict) -> dict:
    keys = ("backend", "provider", "model", "stt", "mode", "language", "theme",
            "onboarded", "start_in_background", "visual_fallback",
            "browser_authorized_domains", "parallel_scheduling")
    return {k: s.get(k) for k in keys if k in s}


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
    def __init__(self, tmp: pathlib.Path, language: str):
        self.tmp = tmp
        self.language = language
        suffix = f"{language}-{free_port()}"
        self.appdata = tmp / f"appdata-{suffix}"
        self.localappdata = tmp / f"localappdata-{suffix}"
        self.webview_data = tmp / f"webview2-{suffix}"
        self.settings_path = self.appdata / "Aivela" / "settings.json"
        self.log_path = tmp / f"app-{suffix}.log"
        self.cdp_port = free_port()
        self.mutex = "Local\\AivelaV3SettingsUi-" + uuid.uuid4().hex
        self.app = None
        self.log = None
        self.mgr = None
        self.prim = None

    def prepare(self):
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
            "onboarded": True,
            "start_in_background": True,
            "voice_replies": False,
            "live_speak": False,
            "theme": "light",
            "language": self.language,
            "reduced_motion": True,
        }
        self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    async def launch(self):
        self.prepare()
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


async def open_settings_and_advanced(sess: Session):
    source = sess.prim or sess.mgr
    await eval_js(source, "window.ipc.postMessage(JSON.stringify({cmd:'open_settings'})); true")
    deadline = time.time() + 10
    visible = False
    while time.time() < deadline:
        if app_window_visible(sess.app.pid, "Aivela"):
            visible = True
            break
        await asyncio.sleep(0.1)
    if not visible:
        raise AssertionError("settings window did not become visible")
    await asyncio.sleep(0.3)
    await eval_js(sess.mgr, "document.querySelector('#settingsNav [data-tab=\"advanced\"]').click(); true")
    ok = await wait_js(
        sess.mgr,
        "!!document.getElementById('stVisualFallback') && !!document.getElementById('stBrowserDomains') "
        "&& !!document.getElementById('stParallelScheduling')",
        6.0,
    )
    if not ok:
        raise AssertionError("Advanced pane V3 controls did not render")


async def scroll_to_v3_rows(sess: Session) -> dict:
    expr = r"""
    (() => {
      const ids = ['stVisualFallback', 'stBrowserDomains', 'stParallelScheduling'];
      const rows = ids.map((id) => {
        const el = document.getElementById(id);
        return el ? el.closest('.switch-row, .setting-row') : null;
      }).filter(Boolean);
      const cont = document.querySelector('.m-content');
      if (!cont || rows.length !== 3) return JSON.stringify({ok: false, rows: rows.length});
      const cr = cont.getBoundingClientRect();
      const r0 = rows.map((r) => r.getBoundingClientRect());
      const top = Math.min(...r0.map((r) => r.top));
      const bottom = Math.max(...r0.map((r) => r.bottom));
      const usableCenter = cr.top + (cr.height - 54) / 2;
      cont.scrollTop += ((top + bottom) / 2) - usableCenter;
      const after = rows.map((r) => {
        const b = r.getBoundingClientRect();
        return {top: Math.round(b.top), bottom: Math.round(b.bottom)};
      });
      return JSON.stringify({
        ok: true,
        scrollTop: Math.round(cont.scrollTop),
        innerHeight: window.innerHeight,
        rows: after,
        all_visible: after.every((r) => r.top >= 0 && r.bottom <= window.innerHeight - 44),
      });
    })()
    """
    raw = await eval_js(sess.mgr, expr)
    return json.loads(raw)


async def collect_ui(sess: Session) -> dict:
    expr = r"""
    JSON.stringify({
      title: (document.querySelector('#settingsMount h2') || {}).textContent || '',
      tab: (document.querySelector('#settingsNav .m-tab.active') || {}).dataset?.tab || '',
      visual: (() => {
        const el = document.getElementById('stVisualFallback');
        if (!el) return {exists: false};
        const row = el.closest('.switch-row');
        return {
          exists: true, checked: el.checked,
          label: (row && row.querySelector('b') ? row.querySelector('b').textContent : ''),
          desc: (row && row.querySelector('small') ? row.querySelector('small').textContent : ''),
        };
      })(),
      domains: (() => {
        const el = document.getElementById('stBrowserDomains');
        if (!el) return {exists: false};
        const row = el.closest('.setting-row');
        return {
          exists: true, value: el.value, placeholder: el.placeholder,
          label: (row && row.querySelector('b') ? row.querySelector('b').textContent : ''),
          desc: (row && row.querySelector('small') ? row.querySelector('small').textContent : ''),
        };
      })(),
      parallel: (() => {
        const el = document.getElementById('stParallelScheduling');
        if (!el) return {exists: false};
        const row = el.closest('.switch-row');
        return {
          exists: true, checked: el.checked,
          label: (row && row.querySelector('b') ? row.querySelector('b').textContent : ''),
          desc: (row && row.querySelector('small') ? row.querySelector('small').textContent : ''),
        };
      })(),
      snapshot_settings: {
        visual_fallback: S.settings.visual_fallback,
        browser_authorized_domains: S.settings.browser_authorized_domains,
        parallel_scheduling: S.settings.parallel_scheduling,
        language: S.settings.language,
      },
      snapshot_brain: {
        visual_fallback: S.brain && S.brain.visual_fallback,
        browser_authorized_domains: S.brain && S.brain.browser_authorized_domains,
        parallel_scheduling: S.brain && S.brain.parallel_scheduling,
      },
      savedIndicator: (document.getElementById('stSaved') || {}).textContent || '',
      toast: {
        text: (document.getElementById('managerToast') || {}).textContent || '',
        shown: !!(document.getElementById('managerToast') || {}).classList?.contains('show'),
      },
      error_entries: (S.entries || []).filter(e => e.role === 'error').slice(-5),
      invalid_error_visible_in_page_text: (document.body.innerText || '').includes('invalid browser domain'),
      client_domain_error_visible: /Invalid domains|域名无效/.test(document.body.innerText || ''),
      lang: document.documentElement.lang,
    })
    """
    return json.loads(await eval_js(sess.mgr, expr))


async def set_language(sess: Session, lang: str) -> None:
    await eval_js(sess.mgr, "document.querySelector('#settingsNav [data-tab=\"general\"]').click(); true")
    await wait_js(sess.mgr, "!!document.getElementById('stLanguage')", 5.0)
    await eval_js(
        sess.mgr,
        "(() => { const s = document.getElementById('stLanguage'); s.value = %s; "
        "s.dispatchEvent(new Event('change', {bubbles:true})); return true; })()" % json.dumps(lang),
    )
    want = "zh-CN" if lang == "zh-CN" else "en"
    ok = await wait_js(
        sess.mgr,
        f"S.settings.language === {json.dumps(want)} && document.documentElement.lang === {json.dumps(want)}",
        8.0,
    )
    if not ok:
        raise AssertionError(f"language did not switch to {lang}")
    await eval_js(sess.mgr, "document.querySelector('#settingsNav [data-tab=\"advanced\"]').click(); true")
    ok = await wait_js(sess.mgr, "!!document.getElementById('stVisualFallback')", 5.0)
    if not ok:
        raise AssertionError("Advanced pane did not render after language switch")


async def run() -> dict:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="aivela-v3-settings-ui-"))
    checks: list[dict] = []
    bugs: list[dict] = []
    snaps: dict = {}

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
        "kind": "v3-settings-ui-desktop-e2e",
        "executable": str(APP),
        "executable_sha256": None,
        "executable_mtime": None,
        "python": sys.version.split()[0],
        "command": " ".join(sys.argv),
        "screenshots": [],
        "checks": checks,
        "settings_snapshots": snaps,
        "bugs": bugs,
        "limitations": [
            "The brain child was not spawned: FREEFALL_BRAIN_URL points at a dead loopback endpoint so the "
            "settings UI can be tested without Python brain/OpenCode or any paid API call. The AIVELA_* env "
            "wiring in clients/windows-app/src/brain.rs is therefore not observed at the child process level; "
            "the UI snapshot's brain slice and persisted settings are checked instead.",
            "Screenshots are CDP Page.captureScreenshot of the app's own Settings page (not desktop captures), "
            "so no other windows or private desktop content are included. The Advanced pane is scrolled so the "
            "three V3 rows are in view; rows above/below may be outside the captured viewport.",
            "The invalid-domain attempt covers the desktop settings save path (Rust apply_settings + settings.json); "
            "it does not exercise the Python managed-browser adapter.",
        ],
        "environment": {
            "isolated_appdata": True,
            "isolated_localappdata": True,
            "webview2_user_data_folder": "isolated temp dir",
            "instance_mutex": "unique Local\\AivelaV3SettingsUi-<uuid>",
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
        try:
            evidence["git_head"] = subprocess.check_output(
                ["git", "rev-parse", "--short", "HEAD"], cwd=str(ROOT), text=True
            ).strip()
        except Exception:
            evidence["git_head"] = None

        if not APP.is_file():
            raise RuntimeError(f"release binary not found: {APP}")

        sess = Session(tmp, "en")
        try:
            await sess.launch()
            await open_settings_and_advanced(sess)
            ui0 = await collect_ui(sess)
            snaps["initial_en_ui"] = ui0
            snaps["initial_settings_json"] = non_secret_summary(read_settings(sess.settings_path))

            check(
                "advanced_pane_has_v3_controls",
                ui0["visual"].get("exists") and ui0["domains"].get("exists") and ui0["parallel"].get("exists")
                and ui0["tab"] == "advanced",
                {
                    "tab": ui0["tab"], "title": ui0["title"],
                    "labels": {k: ui0[k].get("label") for k in ("visual", "domains", "parallel")},
                },
            )
            check(
                "v3_defaults_off_and_empty",
                ui0["visual"].get("checked") is False
                and ui0["parallel"].get("checked") is False
                and ui0["domains"].get("value") == ""
                and ui0["snapshot_settings"]["visual_fallback"] is False
                and ui0["snapshot_settings"]["parallel_scheduling"] is False
                and ui0["snapshot_settings"]["browser_authorized_domains"] == "",
                {
                    "visual_checked": ui0["visual"].get("checked"),
                    "parallel_checked": ui0["parallel"].get("checked"),
                    "domains_value": ui0["domains"].get("value"),
                    "snapshot_settings": ui0["snapshot_settings"],
                },
            )
            check(
                "en_labels_and_placeholder",
                ui0["visual"].get("label") == "Visual fallback (local OCR)"
                and ui0["domains"].get("label") == "Authorized browser domains"
                and ui0["parallel"].get("label") == "Parallel resource scheduling (experimental)"
                and ui0["domains"].get("placeholder") == "example.com, docs.example.org",
                {
                    "visual_label": ui0["visual"].get("label"),
                    "domains_label": ui0["domains"].get("label"),
                    "parallel_label": ui0["parallel"].get("label"),
                    "placeholder": ui0["domains"].get("placeholder"),
                },
            )

            rect0 = await scroll_to_v3_rows(sess)
            await asyncio.sleep(0.25)
            p_default = await shot(sess.mgr, "v3-settings-advanced-default-en.png")
            evidence["screenshots"].append(p_default.name)
            snaps["en_default_viewport_rows"] = rect0

            # Accessibility names (data screen readers get) for the new controls.
            ax = await ax_names_roles(sess.mgr)
            v3_ax = {
                "checkboxes": [x for x in ax if x["role"] == "checkbox" and (
                    "Visual fallback" in x["name"] or "Parallel resource" in x["name"]
                    or "Desktop state" in x["name"] or "Task control" in x["name"]
                )],
                "textboxes": [x for x in ax if x["role"] == "textbox"],
            }
            snaps["accessibility_names"] = v3_ax

            # 1. Toggle visual fallback.
            await eval_js(sess.mgr, "document.getElementById('stVisualFallback').click(); true")
            ok_v = await wait_js(sess.mgr, "S.settings.visual_fallback === true", 6.0)
            check("visual_fallback_toggle_persists_snapshot", bool(ok_v),
                  {"snapshot_after_toggle": await eval_js(sess.mgr, "S.settings.visual_fallback")})

            # 2. Enter domains (mixed case + spaces) -> normalized.
            await eval_js(
                sess.mgr,
                "(() => { const el = document.getElementById('stBrowserDomains'); el.value = %s; "
                "el.dispatchEvent(new Event('input', {bubbles:true})); "
                "el.dispatchEvent(new Event('change', {bubbles:true})); return true; })()" % json.dumps(EXPECTED_DOMAINS_RAW),
            )
            ok_d = await wait_js(
                sess.mgr,
                f"S.settings.browser_authorized_domains === {json.dumps(EXPECTED_DOMAINS_NORM)}",
                6.0,
            )
            ui_dom = await collect_ui(sess)
            check(
                "browser_domains_normalized_in_ui",
                bool(ok_d) and "example.com,docs.example.org" in str(ui_dom["snapshot_settings"]),
                {"sent": EXPECTED_DOMAINS_RAW, "snapshot": ui_dom["snapshot_settings"],
                 "input_value_after": ui_dom["domains"].get("value")},
            )

            # 3. Toggle parallel scheduling, then explicit Save click.
            await eval_js(sess.mgr, "document.getElementById('stParallelScheduling').click(); true")
            ok_p = await wait_js(sess.mgr, "S.settings.parallel_scheduling === true", 6.0)
            await eval_js(sess.mgr, "document.getElementById('stSave').click(); true")
            await asyncio.sleep(0.4)
            saved = await wait_file(
                sess.settings_path,
                lambda s: s.get("visual_fallback") is True
                and s.get("browser_authorized_domains") == EXPECTED_DOMAINS_NORM
                and s.get("parallel_scheduling") is True,
                6.0,
            )
            snaps["after_save_settings_json"] = non_secret_summary(saved)
            snaps["after_save_v3"] = v3_fields(saved)
            check(
                "save_persists_all_v3_settings_to_settings_json",
                bool(ok_p) and saved.get("visual_fallback") is True
                and saved.get("browser_authorized_domains") == EXPECTED_DOMAINS_NORM
                and saved.get("parallel_scheduling") is True,
                {"settings_json_v3": v3_fields(saved), "file": str(sess.settings_path.name)},
            )

            ui1 = await collect_ui(sess)
            snaps["after_save_en_ui"] = {
                "visual_checked": ui1["visual"].get("checked"),
                "domains_value": ui1["domains"].get("value"),
                "parallel_checked": ui1["parallel"].get("checked"),
                "snapshot_settings": ui1["snapshot_settings"],
                "snapshot_brain": ui1["snapshot_brain"],
            }
            # The text field keeps the raw typed text until the pane re-renders;
            # the authoritative snapshot/settings.json carry the normalized value.
            check(
                "ui_reflects_persisted_v3_values",
                ui1["visual"].get("checked") is True
                and ui1["parallel"].get("checked") is True
                and ui1["snapshot_settings"]["visual_fallback"] is True
                and ui1["snapshot_settings"]["browser_authorized_domains"] == EXPECTED_DOMAINS_NORM
                and ui1["snapshot_settings"]["parallel_scheduling"] is True
                and ui1["snapshot_brain"]["visual_fallback"] is True
                and ui1["snapshot_brain"]["browser_authorized_domains"] == EXPECTED_DOMAINS_NORM
                and ui1["snapshot_brain"]["parallel_scheduling"] is True,
                snaps["after_save_en_ui"],
            )
            rect1 = await scroll_to_v3_rows(sess)
            await asyncio.sleep(0.25)
            p_saved = await shot(sess.mgr, "v3-settings-advanced-saved-en.png")
            evidence["screenshots"].append(p_saved.name)
            snaps["en_saved_viewport_rows"] = rect1

            # 4. zh-CN Advanced pane.
            await set_language(sess, "zh-CN")
            ui_zh = await collect_ui(sess)
            snaps["zh_ui"] = {
                "title": ui_zh["title"],
                "labels": {k: ui_zh[k].get("label") for k in ("visual", "domains", "parallel")},
                "visual_checked": ui_zh["visual"].get("checked"),
                "domains_value": ui_zh["domains"].get("value"),
                "parallel_checked": ui_zh["parallel"].get("checked"),
                "lang": ui_zh["lang"],
            }
            check(
                "zh_labels_render_for_v3_rows",
                ui_zh["title"] == "高级"
                and ui_zh["visual"].get("label") == "视觉兜底（本地 OCR）"
                and ui_zh["domains"].get("label") == "浏览器授权域名"
                and ui_zh["parallel"].get("label") == "并行资源调度（实验）"
                and ui_zh["domains"].get("value") == EXPECTED_DOMAINS_NORM,
                snaps["zh_ui"],
            )
            await scroll_to_v3_rows(sess)
            await asyncio.sleep(0.25)
            p_zh = await shot(sess.mgr, "v3-settings-advanced-zh.png")
            evidence["screenshots"].append(p_zh.name)

            # Back to EN for the invalid-domain checks.
            await set_language(sess, "en")

            # 5. Invalid domain: rejected, settings.json keeps previous values.
            before_invalid = v3_fields(read_settings(sess.settings_path))
            invalid_js = await eval_js(
                sess.mgr,
                "(() => { const el = document.getElementById('stBrowserDomains'); "
                "el.value = %s; el.dispatchEvent(new Event('change', {bubbles:true})); "
                "const saved = document.getElementById('stSaved'); "
                "return JSON.stringify({savedIndicatorImmediatelyAfterChange: saved ? saved.textContent : null}); })()"
                % json.dumps(INVALID_DOMAIN),
            )
            immediate = json.loads(invalid_js)
            got_err = await wait_js(
                sess.mgr,
                "S.entries && S.entries.some(e => e.role === 'error' && String(e.text||'').includes('invalid browser domain'))",
                6.0,
            )
            await asyncio.sleep(0.3)
            after_invalid_file = read_settings(sess.settings_path)
            ui_inv = await collect_ui(sess)
            snaps["invalid_domain"] = {
                "sent": INVALID_DOMAIN,
                "immediate_ui": immediate,
                "rust_error_in_snapshot_entries": (ui_inv["error_entries"] or [None])[-1],
                "file_before_v3": before_invalid,
                "file_after_v3": v3_fields(after_invalid_file),
                "ui_after": {
                    "domains_input_value": ui_inv["domains"].get("value"),
                    "visual_checked": ui_inv["visual"].get("checked"),
                    "parallel_checked": ui_inv["parallel"].get("checked"),
                    "saved_indicator": ui_inv["savedIndicator"],
                    "toast": ui_inv["toast"],
                    "error_visible_in_page_text": ui_inv["invalid_error_visible_in_page_text"],
                    "snapshot_error_entries": ui_inv["error_entries"],
                },
            }
            await scroll_to_v3_rows(sess)
            await asyncio.sleep(0.15)
            p_invalid = await shot(sess.mgr, "v3-settings-advanced-invalid-domain-en.png")
            evidence["screenshots"].append(p_invalid.name)
            file_kept = v3_fields(after_invalid_file) == before_invalid
            client_rejected = bool(ui_inv.get("client_domain_error_visible"))
            snaps["invalid_domain"]["rejection_side"] = "rust" if got_err else ("client" if client_rejected else "none")
            check(
                "invalid_domain_rejected_and_previous_settings_kept",
                (bool(got_err) or client_rejected) and file_kept
                and before_invalid.get("visual_fallback") is True
                and before_invalid.get("browser_authorized_domains") == EXPECTED_DOMAINS_NORM
                and before_invalid.get("parallel_scheduling") is True,
                snaps["invalid_domain"],
            )
            # Rejection feedback must be visible and the UI must not claim "Saved".
            feedback_visible = bool(ui_inv["invalid_error_visible_in_page_text"]) or client_rejected or bool(ui_inv["toast"]["shown"])
            check(
                "invalid_domain_feedback_visible_in_ui",
                feedback_visible and immediate.get("savedIndicatorImmediatelyAfterChange") != "Saved",
                {
                    "immediate_saved_indicator": immediate.get("savedIndicatorImmediatelyAfterChange"),
                    "error_visible_in_page_text": ui_inv["invalid_error_visible_in_page_text"],
                    "client_domain_error_visible": client_rejected,
                    "toast": ui_inv["toast"],
                    "rust_error_only_in_snapshot_entries": bool(got_err),
                },
                required=False,
            )
            if not feedback_visible:
                bugs.append({
                    "id": "invalid-domain-silent-rejection",
                    "severity": "medium",
                    "title": "Rejected settings save shows optimistic 'Saved' and no error; invalid domain silently reverts",
                    "observed": {
                        "sent": INVALID_DOMAIN,
                        "saved_indicator_immediately_after_change": immediate.get("savedIndicatorImmediatelyAfterChange"),
                        "rust_error_in_snapshot_entries": (ui_inv["error_entries"] or [None])[-1],
                        "error_visible_in_page_text": ui_inv["invalid_error_visible_in_page_text"],
                        "toast_shown": ui_inv["toast"]["shown"],
                        "domains_input_after_rerender": ui_inv["domains"].get("value"),
                    },
                    "cause_hint": "clients/windows-app/ui/js/settings.js saveSettings() sets #stSaved to Saved before "
                                  "Rust replies and never renders S.entries errors; main.rs apply_settings Err only adds a "
                                  "UiState entry that the manager UI does not display.",
                })

            # 6. Atomicity probe: in-memory settings mutate before the domain error,
            # while settings.json is not written. (Report only; do not edit source.)
            snap_before_probe = await collect_ui(sess)
            err_count_before = sum(
                1 for e in (snap_before_probe["error_entries"] or [])
                if "invalid browser domain" in str(e.get("text", ""))
            )
            file_before_probe = v3_fields(read_settings(sess.settings_path))
            await eval_js(
                sess.mgr,
                "(() => { const input = document.getElementById('stBrowserDomains'); "
                "input.value = %s; document.getElementById('stVisualFallback').click(); return true; })()"
                % json.dumps(INVALID_DOMAIN),
            )
            # Wait for a new invalid-domain error entry or the client-side inline error.
            await wait_js(
                sess.mgr,
                "((S.entries && S.entries.filter(e => e.role === 'error' && String(e.text||'').includes('invalid browser domain')).length > %d) "
                "|| /Invalid domains|域名无效/.test(document.body.innerText || ''))" % err_count_before,
                6.0,
            )
            await asyncio.sleep(0.35)
            file_after_probe = read_settings(sess.settings_path)
            ui_probe = await collect_ui(sess)
            probe = {
                "file_before_v3": file_before_probe,
                "file_after_v3": v3_fields(file_after_probe),
                "snapshot_after_v3": ui_probe["snapshot_settings"],
                "dom_switch_after": ui_probe["visual"].get("checked"),
                "domains_input_after": ui_probe["domains"].get("value"),
                "file_unchanged": v3_fields(file_after_probe) == file_before_probe,
                "memory_diverged_from_file": (
                    file_after_probe.get("visual_fallback") != ui_probe["snapshot_settings"]["visual_fallback"]
                ),
                "error_entries_after": ui_probe["error_entries"],
            }
            snaps["invalid_domain_atomicity_probe"] = probe
            if probe["memory_diverged_from_file"]:
                bugs.append({
                    "id": "apply-settings-partial-mutation-on-error",
                    "severity": "medium",
                    "title": "Rejected save partially mutates in-memory settings (visual_fallback) while settings.json stays old",
                    "observed": probe,
                    "cause_hint": "main.rs apply_settings assigns settings.visual_fallback before validating "
                                  "browser_authorized_domains with `?`; on Err the caller skips save(), leaving memory "
                                  "and disk out of sync and the UI switch displaying the unpersisted value.",
                })
            check(
                "invalid_domain_save_is_atomic",
                not probe["memory_diverged_from_file"],
                {
                    "file_unchanged": probe["file_unchanged"],
                    "snapshot_after_v3": probe["snapshot_after_v3"],
                    "dom_switch_after": probe["dom_switch_after"],
                },
                required=False,
            )

            # 7. Restore defaults from the UI and save.
            # Reconcile in-memory state first if the probe diverged: toggle back on.
            cur = await collect_ui(sess)
            if cur["visual"].get("checked") is False:
                await eval_js(sess.mgr, "document.getElementById('stVisualFallback').click(); true")
                await wait_js(sess.mgr, "S.settings.visual_fallback === true", 6.0)
            await eval_js(
                sess.mgr,
                "(() => { const el = document.getElementById('stBrowserDomains'); el.value = ''; "
                "el.dispatchEvent(new Event('input', {bubbles:true})); "
                "el.dispatchEvent(new Event('change', {bubbles:true})); return true; })()",
            )
            await wait_js(sess.mgr, "S.settings.browser_authorized_domains === ''", 6.0)
            cur = await collect_ui(sess)
            if cur["parallel"].get("checked") is True:
                await eval_js(sess.mgr, "document.getElementById('stParallelScheduling').click(); true")
                await wait_js(sess.mgr, "S.settings.parallel_scheduling === false", 6.0)
            cur = await collect_ui(sess)
            if cur["visual"].get("checked") is True:
                await eval_js(sess.mgr, "document.getElementById('stVisualFallback').click(); true")
                await wait_js(sess.mgr, "S.settings.visual_fallback === false", 6.0)
            await eval_js(sess.mgr, "document.getElementById('stSave').click(); true")
            final_file = await wait_file(
                sess.settings_path,
                lambda s: s.get("visual_fallback") is False
                and s.get("browser_authorized_domains") == ""
                and s.get("parallel_scheduling") is False,
                6.0,
            )
            await asyncio.sleep(0.3)
            ui_final = await collect_ui(sess)
            snaps["restored_defaults"] = {
                "file_v3": v3_fields(final_file),
                "snapshot_settings": ui_final["snapshot_settings"],
                "visual_checked": ui_final["visual"].get("checked"),
                "domains_value": ui_final["domains"].get("value"),
                "parallel_checked": ui_final["parallel"].get("checked"),
            }
            check(
                "restore_defaults_persisted_and_shown",
                final_file.get("visual_fallback") is False
                and final_file.get("browser_authorized_domains") == ""
                and final_file.get("parallel_scheduling") is False
                and ui_final["visual"].get("checked") is False
                and ui_final["domains"].get("value") == ""
                and ui_final["parallel"].get("checked") is False,
                snaps["restored_defaults"],
            )

            # 8. Clean close through the app's own quit IPC.
            close_info = await sess.close(clean=True)
            snaps["close"] = close_info
            check(
                "app_closed_cleanly_via_quit_ipc",
                close_info["clean_quit_ipc"] and not close_info["forced_terminate"],
                close_info,
            )
        finally:
            if sess.app is not None and sess.app.poll() is None:
                await sess.close(clean=False)
            try:
                sess.log.close()
            except Exception:
                pass
    finally:
        # WebView2 child processes can hold the isolated profile briefly after
        # the app exits; retry the temp tree cleanup instead of leaving it.
        for _ in range(12):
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
        "bugs_found": len(bugs),
    }
    evidence["temp_dir_cleaned"] = not tmp.exists()
    out = OUT_DIR / "evidence.json"
    out.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(evidence["summary"], ensure_ascii=False, indent=2))
    for c in checks:
        print(f"  [{'PASS' if c['status'] == 'pass' else 'FAIL'}] {c['name']}"
              + ("" if c["required"] else " (optional)"))
    if bugs:
        print(f"bugs found: {len(bugs)}")
        for b in bugs:
            print(f"  - {b['id']}: {b['title']}")
    print(f"screenshots: {', '.join(evidence['screenshots'])}")
    print(f"evidence: {out}")
    return {"status": overall, "evidence": str(out), "required_failures": required_failed, "bugs": bugs}


def main() -> int:
    try:
        res = asyncio.run(run())
    except Exception as exc:  # noqa: BLE001
        # Record a blocked/failed run rather than faking evidence.
        OUT_DIR.mkdir(parents=True, exist_ok=True)
        ev = {
            "schema_version": 1,
            "date": "2026-12-24",
            "kind": "v3-settings-ui-desktop-e2e",
            "status": "blocked",
            "error": f"{type(exc).__name__}: {exc}",
            "executable": str(APP),
            "command": " ".join(sys.argv),
            "screenshots": [],
            "checks": [],
            "settings_snapshots": {},
            "bugs": [],
            "limitations": ["Run aborted before/while driving the settings UI; see error."],
        }
        (OUT_DIR / "evidence.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"BLOCKED: {type(exc).__name__}: {exc}")
        return 1
    return 0 if res["status"] == "pass" else 1


if __name__ == "__main__":
    raise SystemExit(main())
