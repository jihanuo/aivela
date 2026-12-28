#!/usr/bin/env python3
"""V3.1 Aivie UI host smoke (real release app + WebView2 CDP, isolated profile).

Covers the new React presentation layer wired into the real Rust host:
  * new UI is the default engine and old Google Material / Apple Glass theme
    settings no longer render a theme selector;
  * old settings (ui_style=apple-glass, theme=dark, idle_visibility=icon) are
    honoured without losing the saved ui_style for the legacy fallback;
  * real settings writes from the Control Center update settings.json and the
    floating window through the existing snapshot push;
  * floating Idle Anchor -> compact bar switch, quick Command Bar open, scope
    menu, typed submit IPC, keyboard Esc close and focus/visibility;
  * legacy UI remains available under AIVELA_UI_ENGINE=legacy;
  * first-run onboarding renders and finishes through save_settings.

No Python brain, OpenCode, microphone or paid API is used (dead loopback brain
URL); this verifies the host/UI contract, not model execution.
"""
from __future__ import annotations

import asyncio
import datetime
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

HERE = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import v3_ui_styles_smoke as base  # noqa: E402  (shared CDP/eval helpers)

ROOT = HERE.parents[1]
APP = pathlib.Path(os.environ.get("AIVELA_APP") or (ROOT / "clients" / "target" / "release" / "aivela.exe"))
OUT_DIR = pathlib.Path(os.environ.get("AIVELA_UI_SMOKE_DIR") or ROOT / "docs" / "v3" / "runs" / "v3.3-ui") / "host"
OUT_DIR.mkdir(parents=True, exist_ok=True)
base.OUT_DIR = OUT_DIR

checks: list[dict] = []
screenshots: list[str] = []


def check(name: str, ok: bool, details=None, required: bool = True) -> None:
    checks.append({"name": name, "ok": bool(ok), "required": required, "details": details if details is not None else {}})
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}")


async def cdp(ws, method: str, params: dict | None = None):
    ident = base._ID[0] + 1
    base._ID[0] += 1
    await ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
    while True:
        msg = json.loads(await ws.recv())
        if msg.get("id") == ident:
            return msg.get("result", {})


async def press_key(ws, key: str, code: str, windows_vk: int, text: str = "") -> None:
    await cdp(ws, "Input.dispatchKeyEvent", {"type": "keyDown", "key": key, "code": code, "windowsVirtualKeyCode": windows_vk, "nativeVirtualKeyCode": windows_vk, "text": text})
    await cdp(ws, "Input.dispatchKeyEvent", {"type": "keyUp", "key": key, "code": code, "windowsVirtualKeyCode": windows_vk, "nativeVirtualKeyCode": windows_vk})


async def type_text(ws, text: str) -> None:
    await cdp(ws, "Input.insertText", {"text": text})


class HostSession:
    def __init__(self, tmp: pathlib.Path, onboarded: bool = True, settings_extra: dict | None = None, env_extra: dict | None = None, tag: str = "main"):
        self.tmp = tmp
        tag = f"{tag}-{uuid.uuid4().hex[:6]}"
        self.appdata = tmp / f"appdata-{tag}"
        self.localappdata = tmp / f"localappdata-{tag}"
        self.webview_data = tmp / f"webview-{tag}"
        self.settings_path = self.appdata / "Aivela" / "settings.json"
        self.log_path = tmp / f"app-{tag}.log"
        self.cdp_port = base.free_port()
        self.mutex = "Local\\AivelaV31Host-" + uuid.uuid4().hex
        self.onboarded = onboarded
        self.settings_extra = settings_extra or {}
        self.env_extra = env_extra or {}
        self.app = None
        self.log = None
        self.mgr = None
        self.prim = None

    def prepare(self) -> None:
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
            "idle_visibility": "icon",
            "onboarded": self.onboarded,
            "start_in_background": True,
            "voice_replies": False,
            "live_speak": False,
            "theme": "light",
            "language": "en",
            "reduced_motion": False,
        }
        settings.update(self.settings_extra)
        self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    async def launch(self, connect_quick: bool = False, *, bundled_brain: bool = False) -> "HostSession":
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
        env["AIVELA_INSTANCE_MUTEX"] = self.mutex
        if not bundled_brain:
            env["FREEFALL_BRAIN_URL"] = "ws://127.0.0.1:1/v1/session"
            env["FREEFALL_OWNER_BRAIN"] = "ws://127.0.0.1:1/v1/session"
            env["FREEFALL_OWNER_TOKEN"] = "a" * 64
        env.update(self.env_extra)
        self.log = open(self.log_path, "w", encoding="utf-8")
        self.app = subprocess.Popen([str(APP)], env=env, cwd=str(ROOT), stdout=self.log, stderr=subprocess.STDOUT)
        try:
            self.mgr = await asyncio.wait_for(base.connect_target(self.cdp_port, "Aivela", 160, 0.25), 40)
            if not self.mgr:
                raise AssertionError(f"Aivela manager page did not appear (exit={self.app.poll()})")
            self.prim = await asyncio.wait_for(base.connect_target(self.cdp_port, "Aivela Floating", 80, 0.25), 25)
        except BaseException:
            await self.close()
            raise
        return self

    async def close(self) -> dict:
        result = {"clean_quit_ipc": False, "exit_code": None}
        if self.mgr is not None:
            try:
                await base.eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'quit'})); true")
                result["clean_quit_ipc"] = True
            except Exception:
                pass
        if self.app is not None:
            try:
                result["exit_code"] = self.app.wait(timeout=8)
            except Exception:
                try:
                    self.app.terminate()
                    result["exit_code"] = self.app.wait(timeout=4)
                except Exception:
                    try:
                        self.app.kill()
                    except Exception:
                        pass
        if self.log is not None:
            try:
                self.log.close()
            except Exception:
                pass
        return result


def write_evidence(status: str, summaries: list[dict], extra: dict | None = None) -> None:
    ev = {
        "schema_version": 1,
        "date": datetime.date.today().isoformat(),
        "kind": "v3.3-ui-host-smoke",
        "status": status,
        "executable": str(APP),
        "executable_sha256": hashlib.sha256(APP.read_bytes()).hexdigest() if APP.is_file() else None,
        "command": " ".join(sys.argv),
        "checks": checks,
        "screenshots": screenshots,
        "sessions": summaries,
        "limitations": [
            "Dead loopback FREEFALL_BRAIN_URL: no Python brain, OpenCode or model API runs; task/voice state in this smoke is limited to what the host exposes with the engine offline.",
            "Only the app's own WebView pages are driven/screenshotted; trusted confirmation, overlay and native materials are covered by separate Rust tests/preview evidence.",
            "Quick-window IME composition is exercised in the Playwright preview/component tests; this host smoke verifies real keyboard Esc and submit IPC.",
        ],
    }
    if extra:
        ev.update(extra)
    (OUT_DIR / "evidence.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


async def main() -> int:
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="aivela-v31-host-"))
    session_summaries: list[dict] = []
    try:
        # ------------------------------------------------------------------
        # 1. New UI default + real settings write + floating/quick flows.
        # ------------------------------------------------------------------
        sess = HostSession(
            tmp,
            onboarded=True,
            settings_extra={"theme": "dark", "ui_style": "apple-glass", "idle_visibility": "icon"},
            tag="next",
        )
        await sess.launch()
        try:
            ok_home = await base.wait_js(sess.mgr, "!!document.querySelector('[data-testid=center-app]')", 10.0)
            info = json.loads(await base.eval_js(sess.mgr, """JSON.stringify({
              title: document.title,
              engine: document.documentElement.dataset.uiEngine,
              oldNav: !!document.getElementById('settingsNav'),
              navButtons: document.querySelectorAll('[data-sidebar=menu-button]').length,
              dark: document.documentElement.classList.contains('dark'),
              heading: (document.querySelector('[data-testid=center-page] h1')||{}).textContent || '',
              materialThemeUi: document.body.innerText.includes('Google Material') || document.body.innerText.includes('Apple Glass')
            })"""))
            check(
                "new_ui_is_default_and_renders_center",
                ok_home and info["engine"] == "next" and info["title"] == "Aivela" and info["oldNav"] is False and info["navButtons"] >= 8 and info["heading"] == "Home",
                info,
            )
            check(
                "old_style_settings_migrate_without_theme_selector",
                info["dark"] is True and info["materialThemeUi"] is False and base.read_settings(sess.settings_path).get("ui_style") == "apple-glass",
                {"dark": info["dark"], "ui_style": base.read_settings(sess.settings_path).get("ui_style")},
            )
            screenshots.append((await base.shot(sess.mgr, "center-home-dark.png")).name)

            prim = json.loads(await base.eval_js(sess.prim, """JSON.stringify({
              title: document.title, stage: !!document.querySelector('[data-testid=floating-stage]'),
              anchor: !!document.querySelector('[data-testid=idle-anchor]'), dark: document.documentElement.classList.contains('dark')
            })"""))
            check("floating_idle_anchor_dark_theme", prim["title"] == "Aivela Floating" and prim["stage"] and prim["anchor"] and prim["dark"], prim)
            screenshots.append((await base.shot(sess.prim, "floating-idle-dark.png")).name)

            # Control Center -> Appearance -> real settings writes.
            await base.eval_js(sess.mgr, """(() => {
              const b = Array.from(document.querySelectorAll('[data-sidebar=menu-button]')).find(x => x.textContent.includes('Appearance'));
              b.click(); return true;
            })()""")
            ok_app = await base.wait_js(sess.mgr, "(document.querySelector('[data-testid=center-page] h1')||{}).textContent === 'Appearance'", 5.0)
            await asyncio.sleep(0.25)
            screenshots.append((await base.shot(sess.mgr, "center-appearance-dark.png")).name)

            await base.eval_js(sess.mgr, "document.querySelector('button[role=switch][aria-label=\"Reduce motion\"]').click(); true")
            reduced = await base.wait_file(sess.settings_path, lambda s: s.get("reduced_motion") is True, 5.0)
            reduced_dom = await base.wait_js(sess.mgr, "document.documentElement.dataset.reducedMotion === 'true'", 4.0)
            check("center_switch_writes_settings_and_applies_reduced_motion", ok_app and reduced.get("reduced_motion") is True and reduced_dom is True, {"settings": base.read_settings(sess.settings_path).get("reduced_motion"), "dom": reduced_dom})
            await base.eval_js(sess.mgr, "document.querySelector('button[role=switch][aria-label=\"Reduce motion\"]').click(); true")
            await base.wait_file(sess.settings_path, lambda s: s.get("reduced_motion") is False, 5.0)
            check("reduce_motion_restores", base.read_settings(sess.settings_path).get("reduced_motion") is False, {})

            # Entry style cards drive the real floating window through snapshots.
            await base.eval_js(sess.mgr, "document.querySelector('[data-entry=bar]').click(); true")
            bar_saved = await base.wait_file(sess.settings_path, lambda s: s.get("idle_visibility") == "bar", 5.0)
            bar_shown = await base.wait_js(sess.prim, "!!document.querySelector('[data-testid=idle-bar]') && !document.querySelector('[data-testid=idle-anchor]')", 6.0)
            check("appearance_entry_style_updates_floating_window", bar_saved.get("idle_visibility") == "bar" and bar_shown is True, {"file": bar_saved.get("idle_visibility"), "dom": bar_shown})
            # The floating window may render the bar before the center has
            # acknowledged the pending save. A click on a disabled button is lost.
            assert await base.wait_js(sess.mgr, """document.querySelector('[data-entry=bar]').getAttribute('aria-pressed')==='true'
                && !document.querySelector('[data-entry=icon]').disabled""", 6)
            await base.eval_js(sess.mgr, "document.querySelector('[data-entry=icon]').click(); true")
            icon_saved = await base.wait_file(sess.settings_path, lambda s: s.get("idle_visibility") == "icon", 5.0)
            icon_shown = await base.wait_js(sess.prim, "!!document.querySelector('[data-testid=idle-anchor]')", 6.0)
            check("appearance_returns_to_idle_anchor", icon_saved.get("idle_visibility") == "icon" and icon_shown is True, {"file": icon_saved.get("idle_visibility")})

            # Open the focusable quick window and drive the Command Bar.
            await base.eval_js(sess.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true")
            quick = await base.connect_target(sess.cdp_port, "Aivela Floating Quick", 60, 0.25)
            ok_quick = bool(quick) and bool(await base.wait_js(quick, "!!document.querySelector('[data-testid=command-bar]')", 6.0))
            placeholder = await base.eval_js(quick, "document.querySelector('[data-testid=command-textarea]').placeholder") if quick else ""
            check("quick_command_bar_opens_with_snapshot", ok_quick and placeholder == "Ask Aivie to do something…", {"placeholder": placeholder, "title": await base.eval_js(quick, "document.title") if quick else None})
            screenshots.append((await base.shot(quick, "quick-empty-dark.png")).name)

            await base.eval_js(quick, "document.querySelector('[data-testid=command-textarea]').focus(); true")
            await type_text(quick, "Check the latest report")
            await asyncio.sleep(0.25)
            send_enabled = await base.eval_js(quick, "!document.querySelector('[data-testid=send-button]').disabled")
            await base.eval_js(quick, "document.querySelector('[data-testid=scope-button]').click(); true")
            scope_open = await base.wait_js(quick, "!!document.querySelector('[data-testid=scope-panel]')", 3.0)
            scope_text = await base.eval_js(quick, "document.querySelector('[data-testid=scope-panel]').innerText") if scope_open else ""
            await press_key(quick, "Escape", "Escape", 27)
            scope_closed = await base.wait_js(quick, "!document.querySelector('[data-testid=scope-panel]')", 3.0)
            still_shown = base.app_window_visible(sess.app.pid, "Aivela Floating Quick")
            check(
                "quick_typing_scope_menu_and_escape_layering",
                send_enabled is True and scope_open is True and "Preview only" in scope_text and "Control PC" in scope_text and scope_closed is True and still_shown is True,
                {"send_enabled": send_enabled, "scope_open": scope_open, "scope_closed": scope_closed, "still_shown": still_shown},
            )
            screenshots.append((await base.shot(quick, "quick-typed-dark.png")).name)

            # A second real keyboard Esc (no scope open) closes the quick panel.
            await base.eval_js(quick, "document.querySelector('[data-testid=command-textarea]').focus(); true")
            await press_key(quick, "Escape", "Escape", 27)
            esc_hidden = False
            for _ in range(30):
                if not base.app_window_visible(sess.app.pid, "Aivela Floating Quick"):
                    esc_hidden = True
                    break
                await asyncio.sleep(0.1)
            check("quick_escape_closes_panel", esc_hidden is True, {"hidden": esc_hidden})

            # Reopen the quick window and submit through the send button.
            await base.eval_js(sess.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true")
            ok_reopen = await base.wait_js(quick, "!!document.querySelector('[data-testid=command-textarea]') && !document.querySelector('[data-testid=command-textarea]').disabled", 6.0)
            for _ in range(30):
                if base.app_window_visible(sess.app.pid, "Aivela Floating Quick"):
                    break
                await asyncio.sleep(0.1)
            await asyncio.sleep(0.35)
            dbg_focus = await base.eval_js(quick, "JSON.stringify({hasFocus: document.hasFocus(), active: document.activeElement && document.activeElement.tagName})")
            await base.eval_js(quick, "document.querySelector('[data-testid=command-textarea]').focus(); true")
            await base.wait_js(quick, "document.activeElement && document.activeElement.tagName === 'TEXTAREA'", 2.0)
            draft = await base.eval_js(quick, "document.querySelector('[data-testid=command-textarea]').value")
            check("quick_preserves_hidden_draft", draft == "Check the latest report")
            await asyncio.sleep(0.3)
            dbg_before = await base.eval_js(quick, "JSON.stringify({val: document.querySelector('[data-testid=command-textarea]').value, taDisabled: document.querySelector('[data-testid=command-textarea]').disabled, sendDisabled: document.querySelector('[data-testid=send-button]').disabled, hasFocus: document.hasFocus(), active: document.activeElement && document.activeElement.tagName})")
            if not json.loads(dbg_before).get("val"):
                await base.eval_js(quick, """(() => {
                  const t = document.querySelector('[data-testid=command-textarea]');
                  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value').set;
                  setter.call(t, 'Check the latest report');
                  t.dispatchEvent(new Event('input', { bubbles: true }));
                  return true;
                })()""")
                await asyncio.sleep(0.25)
                dbg_before = await base.eval_js(quick, "JSON.stringify({val: document.querySelector('[data-testid=command-textarea]').value, taDisabled: document.querySelector('[data-testid=command-textarea]').disabled, sendDisabled: document.querySelector('[data-testid=send-button]').disabled, hasFocus: document.hasFocus(), active: document.activeElement && document.activeElement.tagName, fallback: true})")
            await base.eval_js(quick, "document.querySelector('[data-testid=send-button]').click(); true")
            await asyncio.sleep(0.3)
            quick_hidden = False
            for _ in range(30):
                if not base.app_window_visible(sess.app.pid, "Aivela Floating Quick"):
                    quick_hidden = True
                    break
                await asyncio.sleep(0.1)
            screenshots.append((await base.shot(sess.prim, "floating-after-submit.png")).name)

            # The host records a receipt, never the submitted text.
            await base.eval_js(sess.mgr, """(() => {
              const b = Array.from(document.querySelectorAll('[data-sidebar=menu-button]')).find(x => x.textContent.includes('Advanced'));
              b.click(); return true;
            })()""")
            ok_adv = await base.wait_js(sess.mgr, "(document.querySelector('[data-testid=center-page] h1')||{}).textContent === 'Advanced'", 5.0)
            await asyncio.sleep(0.35)
            in_logs = await base.wait_js(sess.mgr, "document.body.innerText.includes('Request received')", 3.0)
            leaked = await base.eval_js(sess.mgr, "document.body.innerText.includes('Check the latest report')")
            check("quick_user_text_excluded_from_diagnostics", ok_adv and bool(in_logs) and leaked is False)
            check(
                "quick_reopen_submit_via_button_reaches_host",
                bool(ok_reopen) and quick_hidden is True and bool(ok_adv) and bool(in_logs),
                {"reopened": bool(ok_reopen), "quick_hidden": quick_hidden, "advanced": bool(ok_adv), "receipt": bool(in_logs), "focus": dbg_focus, "before": {k:v for k,v in json.loads(dbg_before).items() if k!="val"}},
            )
            screenshots.append((await base.shot(sess.mgr, "center-advanced-after-submit.png")).name)

            # History tab + Activity tab in the Control Center.
            await base.eval_js(sess.mgr, """(() => {
              const b = Array.from(document.querySelectorAll('[data-sidebar=menu-button]')).find(x => x.textContent.includes('History'));
              b.click(); return true;
            })()""")
            ok_hist = await base.wait_js(sess.mgr, "(document.querySelector('[data-testid=center-page] h1')||{}).textContent === 'History'", 5.0)
            await asyncio.sleep(0.25)
            screenshots.append((await base.shot(sess.mgr, "center-history-dark.png")).name)
            check("control_center_history_renders", bool(ok_hist), {"ok": ok_hist})
        finally:
            close1 = await sess.close()
        session_summaries.append({"session": "next-default", "close": close1})

        # ------------------------------------------------------------------
        # 2. Legacy UI fallback via AIVELA_UI_ENGINE=legacy.
        # ------------------------------------------------------------------
        legacy = HostSession(
            tmp, onboarded=True, settings_extra={"idle_visibility": "bar"},
            env_extra={"AIVELA_UI_ENGINE": "legacy"}, tag="legacy",
        )
        await legacy.launch()
        try:
            ok_old = await base.wait_js(legacy.mgr, "!!document.querySelector('#settingsNav .m-tab') && typeof window.__ff === 'object'", 8.0)
            tabs = await base.eval_js(legacy.mgr, "document.querySelectorAll('#settingsNav .m-tab').length")
            check("legacy_ui_fallback_available", bool(ok_old) and tabs == 6, {"legacy_tabs": tabs})
        finally:
            close2 = await legacy.close()
        session_summaries.append({"session": "legacy-fallback", "close": close2})

        # ------------------------------------------------------------------
        # 3. First-run onboarding with the built-in Demo provider (no key).
        # ------------------------------------------------------------------
        onb = HostSession(tmp, onboarded=False, settings_extra={"provider": "demo", "model": "demo"}, tag="onboarding")
        await onb.launch()
        try:
            ok_onb = await base.wait_js(onb.mgr, "!!document.querySelector('[data-testid=onboarding]')", 10.0)
            scenes = await base.eval_js(onb.mgr, "document.querySelectorAll('[data-testid=onboarding] [data-scene]').length")
            await base.eval_js(onb.mgr, """(() => {
              const b = Array.from(document.querySelectorAll('[data-testid=onboarding] button')).find(x => x.textContent.includes('Get started'));
              b.click(); return true;
            })()""")
            step2 = await base.wait_js(onb.mgr, "!!document.querySelector('[data-provider=demo]')", 4.0)
            await base.eval_js(onb.mgr, "document.querySelector('[data-provider=demo]').click(); true")
            await asyncio.sleep(0.2)
            model_val = await base.eval_js(onb.mgr, "document.getElementById('onb-model').value")
            await base.eval_js(onb.mgr, """(() => {
              const b = Array.from(document.querySelectorAll('[data-testid=onboarding] button')).find(x => x.textContent.trim() === 'Continue');
              b.click(); return true;
            })()""")
            step3 = await base.wait_js(onb.mgr, "!!document.querySelector('[data-testid=onboarding] [role=checkbox]')", 4.0)
            await base.eval_js(onb.mgr, "document.querySelector('[data-testid=onboarding] [role=checkbox]').click(); true")
            await asyncio.sleep(0.2)
            await base.eval_js(onb.mgr, """(() => {
              const b = Array.from(document.querySelectorAll('[data-testid=onboarding] button')).find(x => x.textContent.includes('Start Aivela'));
              b.click(); return true;
            })()""")
            onboarded = await base.wait_file(onb.settings_path, lambda s: s.get("onboarded") is True, 6.0)
            screenshots.append((await base.shot(onb.mgr, "onboarding-finish.png")).name)
            check(
                "onboarding_renders_and_finishes_through_settings_ipc",
                bool(ok_onb) and scenes == 4 and bool(step2) and model_val == "demo" and bool(step3) and onboarded.get("onboarded") is True,
                {"scenes": scenes, "step2": bool(step2), "model": model_val, "step3": bool(step3), "onboarded": onboarded.get("onboarded")},
            )
        finally:
            close3 = await onb.close()
        session_summaries.append({"session": "onboarding", "close": close3})

        failed = [c["name"] for c in checks if c["required"] and not c["ok"]]
        status = "pass" if not failed else "fail"
        write_evidence(status, session_summaries)
        print("screenshots:", ", ".join(screenshots))
        print("evidence:", OUT_DIR / "evidence.json")
        return 0 if status == "pass" else 1
    except Exception as exc:  # noqa: BLE001
        write_evidence("blocked", session_summaries, {"error": f"{type(exc).__name__}: {exc}"})
        print(f"BLOCKED: {type(exc).__name__}: {exc}")
        return 1
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
