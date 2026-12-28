"""CDP-independent Win32 launch checks, limited to our own offline process.

Does not exercise the WebView DOM, trigger global hotkeys or touch existing
Aivela instances. The isolated fixture is terminated on exit.
"""
import argparse
import ctypes
from ctypes import wintypes as wt
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
import uuid


def windows(pid):
    api = ctypes.windll.user32
    enum_proc = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    api.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    api.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
    api.IsWindowVisible.argtypes = [wt.HWND]
    api.IsHungAppWindow.argtypes = [wt.HWND]
    api.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
    api.GetWindowLongW.argtypes = [wt.HWND, ctypes.c_int]
    api.GetWindowDisplayAffinity.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
    result = {}

    @enum_proc
    def cb(hwnd, _):
        owner = wt.DWORD()
        api.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if owner.value != pid:
            return True
        label = ctypes.create_unicode_buffer(128)
        api.GetWindowTextW(hwnd, label, len(label))
        if label.value.startswith("Aivela"):
            rect = wt.RECT()
            api.GetWindowRect(hwnd, ctypes.byref(rect))
            result[label.value] = {
                "visible": bool(api.IsWindowVisible(hwnd)), "hung": bool(api.IsHungAppWindow(hwnd)),
                "width": rect.right - rect.left, "height": rect.bottom - rect.top,
            }
            if label.value == "Aivela Overlay":
                # The host may keep an empty, transparent overlay visible.
                # Verify its native protections instead of assuming hidden.
                style = api.GetWindowLongW(hwnd, -20)
                flags = 0x20 | 0x80000 | 0x8000000 | 0x80
                affinity = wt.DWORD()
                api.GetWindowDisplayAffinity(hwnd, ctypes.byref(affinity))
                result[label.value].update(
                    ex_style=hex(style & 0xffffffff),
                    transparent_layered_noactivate_toolwindow=(style & flags) == flags,
                    appwindow=bool(style & 0x40000),
                    affinity=affinity.value,
                )
        return True

    api.EnumWindows(cb, 0)
    return result


def launch(exe, engine, onboarded):
    with tempfile.TemporaryDirectory(prefix="aivela-v33-native-", ignore_cleanup_errors=True) as temp:
        root = Path(temp)
        settings = root / "roaming" / "Aivela" / "settings.json"
        settings.parent.mkdir(parents=True)
        settings.write_text(json.dumps({
            "backend": "native", "provider": "demo", "model": "demo", "stt": "off",
            "voice_replies": False, "live_speak": False, "mode": "dry-run", "idle_visibility": "icon",
            "onboarded": onboarded, "start_in_background": onboarded,
        }), encoding="utf-8")
        env = {k:v for k,v in os.environ.items() if not k.upper().startswith(("AIVELA_", "WEBVIEW2_", "FREEFALL_"))
               and not k.upper().endswith("_API_KEY")}
        env.update(APPDATA=str(settings.parents[1]), LOCALAPPDATA=str(root / "local"),
                   WEBVIEW2_USER_DATA_FOLDER=str(root / "webview"), AIVELA_UI_ENGINE=engine,
                   AIVELA_INSTANCE_MUTEX="Local\\AivelaV33Fixture-" + uuid.uuid4().hex,
                   FREEFALL_BRAIN_URL="ws://127.0.0.1:1/v1/session",
                   FREEFALL_OWNER_BRAIN="ws://127.0.0.1:1/v1/session", FREEFALL_OWNER_TOKEN="a" * 64)
        start = time.monotonic()
        proc = subprocess.Popen([str(exe)], cwd=root, env=env, stdout=subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL)
        try:
            expected = {"Aivela", "Aivela Overlay", "Aivela Confirmation", "Aivela Floating"}
            visible = "Aivela Floating" if onboarded else "Aivela"
            rows = {}
            visible_ms = None
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline and proc.poll() is None:
                rows = windows(proc.pid)
                if expected <= rows.keys() and rows[visible]["visible"]:
                    visible_ms = round((time.monotonic() - start) * 1000, 1)
                    time.sleep(0.6)
                    rows = windows(proc.pid)
                    break
                time.sleep(0.25)
            ok = (proc.poll() is None and expected <= rows.keys() and rows[visible]["visible"]
                  and not rows["Aivela Confirmation"]["visible"]
                  and (not rows["Aivela Overlay"]["visible"] or (
                      rows["Aivela Overlay"]["transparent_layered_noactivate_toolwindow"]
                      and not rows["Aivela Overlay"]["appwindow"]
                      and rows["Aivela Overlay"]["affinity"] == 0x11))
                  and not any(item["hung"] for item in rows.values()))
            return {"engine": engine, "onboarded": onboarded, "windows": rows, "ok": ok,
                    "first_visible_window_ms_poll_250ms": visible_ms}
        finally:
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=8)
            # WebView2's network process releases its profile files asynchronously.
            for _ in range(30):
                if not list((root / "webview").glob("EBWebView/Default/Network/*.tmp")):
                    break
                time.sleep(.1)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()
    app = args.app.resolve(strict=True)
    runs = [launch(app, "next", True), launch(app, "legacy", True), launch(app, "next", False)]
    args.out.mkdir(parents=True, exist_ok=True)
    ev = {"kind":"Visible native window launch only, no DOM or app IPC; isolated processes terminated",
          "sha256":hashlib.sha256(app.read_bytes()).hexdigest(), "runs": runs}
    (args.out / "evidence.json").write_text(json.dumps(ev, indent=2), encoding="utf-8")
    print(json.dumps(runs))
    raise SystemExit(int(any(not r["ok"] for r in runs)))
