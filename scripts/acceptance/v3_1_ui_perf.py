#!/usr/bin/env python3
"""V3.1 UI performance comparison: legacy V3.0 binary vs V3.1 React UI.

Same machine, isolated APPDATA/WebView2 profile, dead loopback brain URL.
Measures cold start to first UI-ready, idle process-tree working set / private
memory / process count / CPU over 3 s, and warm IPC `open_quick` -> quick window
visible P95. Global hotkey-to-visible and real-task Stop ack are documented as
not measured here (synthetic keyboard input is not delivered to the global hook
in this environment; no paid/model task is run).
"""
from __future__ import annotations

import asyncio
import ctypes
import ctypes.wintypes as wt
import json
import os
import pathlib
import shutil
import socket
import statistics
import subprocess
import sys
import tempfile
import time
import urllib.request
import uuid

try:
    from websockets.asyncio.client import connect as wsconnect
except Exception as exc:  # pragma: no cover
    print(f"missing websockets: {exc}")
    sys.exit(2)

ROOT = pathlib.Path(__file__).resolve().parents[2]
NEW_APP = pathlib.Path(os.environ.get("AIVELA_APP") or (ROOT / "clients" / "target" / "release" / "aivela.exe"))
BASE_APP = pathlib.Path(os.environ.get("AIVELA_BASELINE_APP") or "D:/tools/aivela-baseline/aivela.exe")
OUT_DIR = ROOT / "docs" / "v3" / "runs" / "v3.1-ui-2026-12-25"
OUT_DIR.mkdir(parents=True, exist_ok=True)
RUNS = 3
QUICK_TRIALS = 5

# ---------------------------------------------------------------------------
# Win32 helpers (process tree memory/CPU + window visibility)
# ---------------------------------------------------------------------------
kernel32 = ctypes.windll.kernel32
user32 = ctypes.windll.user32
psapi = ctypes.windll.psapi

TH32CS_SNAPPROCESS = 0x00000002
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400


class PROCESSENTRY32W(ctypes.Structure):
    _fields_ = [
        ("dwSize", wt.DWORD),
        ("cntUsage", wt.DWORD),
        ("th32ProcessID", wt.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", wt.DWORD),
        ("cntThreads", wt.DWORD),
        ("th32ParentProcessID", wt.DWORD),
        ("pcPriClassBase", ctypes.c_long),
        ("dwFlags", wt.DWORD),
        ("szExeFile", wt.WCHAR * 260),
    ]


class PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
    _fields_ = [
        ("cb", wt.DWORD),
        ("PageFaultCount", wt.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t),
        ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
        ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t),
        ("PeakPagefileUsage", ctypes.c_size_t),
        ("PrivateUsage", ctypes.c_size_t),
    ]


class FILETIME(ctypes.Structure):
    _fields_ = [("dwLowDateTime", wt.DWORD), ("dwHighDateTime", wt.DWORD)]


def filetime_seconds(ft: FILETIME) -> float:
    return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) / 1e7

kernel32.OpenProcess.restype = wt.HANDLE
kernel32.OpenProcess.argtypes = [wt.DWORD, wt.BOOL, wt.DWORD]
kernel32.CloseHandle.argtypes = [wt.HANDLE]
kernel32.GetProcessTimes.argtypes = [wt.HANDLE, ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME), ctypes.POINTER(FILETIME)]
kernel32.GetProcessTimes.restype = wt.BOOL
psapi.GetProcessMemoryInfo.argtypes = [wt.HANDLE, ctypes.c_void_p, wt.DWORD]
psapi.GetProcessMemoryInfo.restype = wt.BOOL
kernel32.CreateToolhelp32Snapshot.restype = wt.HANDLE
kernel32.CreateToolhelp32Snapshot.argtypes = [wt.DWORD, wt.DWORD]
kernel32.Process32FirstW.argtypes = [wt.HANDLE, ctypes.c_void_p]
kernel32.Process32FirstW.restype = wt.BOOL
kernel32.Process32NextW.argtypes = [wt.HANDLE, ctypes.c_void_p]
kernel32.Process32NextW.restype = wt.BOOL



def process_table() -> dict[int, tuple[int, str]]:
    snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if snap == -1:
        return {}
    out: dict[int, tuple[int, str]] = {}
    pe = PROCESSENTRY32W()
    pe.dwSize = ctypes.sizeof(PROCESSENTRY32W)
    try:
        if kernel32.Process32FirstW(snap, ctypes.byref(pe)):
            while True:
                out[int(pe.th32ProcessID)] = (int(pe.th32ParentProcessID), pe.szExeFile)
                if not kernel32.Process32NextW(snap, ctypes.byref(pe)):
                    break
    finally:
        kernel32.CloseHandle(snap)
    return out


def descendants(root_pid: int) -> list[int]:
    table = process_table()
    children: dict[int, list[int]] = {}
    for pid, (ppid, _name) in table.items():
        children.setdefault(ppid, []).append(pid)
    seen: list[int] = []
    stack = [root_pid]
    while stack:
        pid = stack.pop()
        if pid in seen or pid not in table:
            continue
        seen.append(pid)
        stack.extend(children.get(pid, []))
    return seen


def mem_and_cpu(pids: list[int]) -> tuple[float, float, float]:
    """Return (total working set MB, total private MB, total cpu seconds)."""
    ws = private = cpu = 0.0
    for pid in pids:
        h = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION | PROCESS_VM_READ, False, pid)
        if not h:
            continue
        try:
            counters = PROCESS_MEMORY_COUNTERS_EX()
            counters.cb = ctypes.sizeof(counters)
            if psapi.GetProcessMemoryInfo(h, ctypes.byref(counters), counters.cb):
                ws += counters.WorkingSetSize
                private += counters.PrivateUsage
            c, e, k, u = FILETIME(), FILETIME(), FILETIME(), FILETIME()
            if kernel32.GetProcessTimes(h, ctypes.byref(c), ctypes.byref(e), ctypes.byref(k), ctypes.byref(u)):
                cpu += filetime_seconds(k) + filetime_seconds(u)
        finally:
            kernel32.CloseHandle(h)
    return ws / (1024 * 1024), private / (1024 * 1024), cpu


def window_visible(pid: int, title: str) -> bool:
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, wt.HWND, wt.LPARAM)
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


# ---------------------------------------------------------------------------
# CDP helpers
# ---------------------------------------------------------------------------
_ids = [100]


async def send_cdp(ws, method: str, params: dict | None = None):
    _ids[0] += 1
    ident = _ids[0]
    await ws.send(json.dumps({"id": ident, "method": method, "params": params or {}}))
    while True:
        msg = json.loads(await ws.recv())
        if msg.get("id") == ident:
            return msg.get("result", {})


async def eval_js(ws, expr: str):
    res = await send_cdp(ws, "Runtime.evaluate", {"expression": expr, "returnByValue": True, "awaitPromise": True})
    return res.get("result", {}).get("value")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def fetch_targets(port: int):
    def fetch():
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=1) as r:
            return json.loads(r.read().decode())
    return await asyncio.to_thread(fetch)


async def wait_target(port: int, title: str, timeout_s: float = 20.0):
    deadline = time.perf_counter() + timeout_s
    while time.perf_counter() < deadline:
        try:
            for t in await fetch_targets(port):
                if t.get("type") == "page" and t.get("title") == title:
                    return await wsconnect(t["webSocketDebuggerUrl"], max_size=16 << 20, proxy=None)
        except Exception:
            pass
        await asyncio.sleep(0.03)
    return None


class Run:
    def __init__(self, app: pathlib.Path, engine: str, tmp: pathlib.Path):
        self.app = app
        self.engine = engine
        self.tmp = tmp
        self.tag = f"{engine}-{uuid.uuid4().hex[:6]}"
        self.appdata = tmp / f"appdata-{self.tag}"
        self.localappdata = tmp / f"localappdata-{self.tag}"
        self.webview = tmp / f"webview-{self.tag}"
        self.settings_path = self.appdata / "Aivela" / "settings.json"
        self.cdp_port = free_port()
        self.mutex = "Local\\AivelaV31Perf-" + uuid.uuid4().hex
        self.proc: subprocess.Popen | None = None
        self.mgr = None
        self.quick_ws = None

    def prepare(self):
        (self.appdata / "Aivela").mkdir(parents=True, exist_ok=True)
        self.localappdata.mkdir(parents=True, exist_ok=True)
        self.webview.mkdir(parents=True, exist_ok=True)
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
            "language": "en",
            "reduced_motion": True,
        }
        self.settings_path.write_text(json.dumps(settings, indent=2), encoding="utf-8")

    async def cold_start(self) -> float:
        self.prepare()
        env = dict(os.environ)
        for k in list(env):
            ku = k.upper()
            if ku.startswith("FREEFALL_") or ku.startswith("AIVELA_") or ku.endswith("_API_KEY"):
                env.pop(k, None)
        env["APPDATA"] = str(self.appdata)
        env["LOCALAPPDATA"] = str(self.localappdata)
        env["WEBVIEW2_USER_DATA_FOLDER"] = str(self.webview)
        env["WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS"] = f"--remote-debugging-port={self.cdp_port}"
        env["AIVELA_INSTANCE_MUTEX"] = self.mutex
        env["FREEFALL_BRAIN_URL"] = "ws://127.0.0.1:1/v1/session"
        env["FREEFALL_OWNER_BRAIN"] = "ws://127.0.0.1:1/v1/session"
        env["FREEFALL_OWNER_TOKEN"] = "a" * 64
        log = open(self.tmp / f"app-{self.tag}.log", "w", encoding="utf-8")
        t0 = time.perf_counter()
        self.proc = subprocess.Popen([str(self.app)], env=env, cwd=str(ROOT), stdout=log, stderr=subprocess.STDOUT)
        self.mgr = await wait_target(self.cdp_port, "Aivela", 20.0)
        if not self.mgr:
            raise RuntimeError(f"manager target missing for {self.engine}")
        cond = (
            "!!(document.querySelector('[data-testid=center-app]') && document.querySelector('[data-testid=center-page] h1'))"
            if self.engine == "next"
            else "typeof window.__ff === 'object' && typeof S === 'object' && !!(S && S.settings) && !!document.getElementById('settingsNav')"
        )
        deadline = t0 + 15.0
        while time.perf_counter() < deadline:
            try:
                if await eval_js(self.mgr, cond):
                    return (time.perf_counter() - t0) * 1000.0
            except Exception:
                pass
            await asyncio.sleep(0.025)
        raise RuntimeError(f"UI did not become ready for {self.engine}")

    async def idle_metrics(self, settle_s: float = 2.5) -> dict:
        await asyncio.sleep(settle_s)
        pids = descendants(self.proc.pid)
        ws1, priv1, cpu1 = mem_and_cpu(pids)
        t1 = time.perf_counter()
        await asyncio.sleep(3.0)
        pids2 = descendants(self.proc.pid)
        ws2, priv2, cpu2 = mem_and_cpu(pids2)
        elapsed = time.perf_counter() - t1
        table = process_table()
        webviews = sum(1 for pid in pids2 if pid in table and table[pid][1].lower() == "msedgewebview2.exe")
        return {
            "working_set_mb": round((ws1 + ws2) / 2, 1),
            "private_mb": round((priv1 + priv2) / 2, 1),
            "processes": len(pids2),
            "webview_processes": webviews,
            "cpu_percent_one_core": round(max(0.0, cpu2 - cpu1) / elapsed * 100.0, 2),
        }

    async def quick_open_trials(self, trials: int) -> list[float]:
        # Warm-up creates the quick window and connects CDP once.
        await eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true")
        self.quick_ws = await wait_target(self.cdp_port, "Aivela Floating Quick", 8.0)
        if not self.quick_ws:
            raise RuntimeError(f"quick target missing for {self.engine}")
        # Wait until visible, then hide and wait hidden.
        for _ in range(200):
            if window_visible(self.proc.pid, "Aivela Floating Quick"):
                break
            await asyncio.sleep(0.01)
        await eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'hide_quick'})); true")
        for _ in range(200):
            if not window_visible(self.proc.pid, "Aivela Floating Quick"):
                break
            await asyncio.sleep(0.01)
        times: list[float] = []
        for _ in range(trials):
            t0 = time.perf_counter()
            await eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'open_quick'})); true")
            visible = False
            while time.perf_counter() - t0 < 3.0:
                if window_visible(self.proc.pid, "Aivela Floating Quick"):
                    visible = True
                    break
                await asyncio.sleep(0.003)
            dt = (time.perf_counter() - t0) * 1000.0
            if not visible:
                raise RuntimeError(f"quick window did not become visible for {self.engine}")
            times.append(round(dt, 1))
            await eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'hide_quick'})); true")
            for _ in range(200):
                if not window_visible(self.proc.pid, "Aivela Floating Quick"):
                    break
                await asyncio.sleep(0.005)
            await asyncio.sleep(0.05)
        return times

    async def close(self):
        try:
            if self.mgr:
                await eval_js(self.mgr, "window.ipc.postMessage(JSON.stringify({cmd:'quit'})); true")
        except Exception:
            pass
        if self.proc:
            try:
                self.proc.wait(timeout=6)
            except Exception:
                try:
                    self.proc.terminate()
                    self.proc.wait(timeout=3)
                except Exception:
                    try:
                        self.proc.kill()
                    except Exception:
                        pass
        try:
            if self.mgr:
                await self.mgr.close()
            if self.quick_ws:
                await self.quick_ws.close()
        except Exception:
            pass


async def measure(app: pathlib.Path, engine: str) -> dict:
    runs = []
    for i in range(RUNS):
        tmp = pathlib.Path(tempfile.mkdtemp(prefix=f"aivela-v31-perf-{engine}-"))
        run = Run(app, engine, tmp)
        try:
            start_ms = await run.cold_start()
            idle = await run.idle_metrics()
            quick = await run.quick_open_trials(QUICK_TRIALS)
            runs.append({"cold_start_ms": round(start_ms, 1), **idle, "quick_open_ms": quick})
            print(f"{engine} run {i + 1}: start {start_ms:.0f} ms, ws {idle['working_set_mb']} MB, private {idle['private_mb']} MB, procs {idle['processes']}, cpu {idle['cpu_percent_one_core']}%, quick {quick}")
        finally:
            await run.close()
            shutil.rmtree(tmp, ignore_errors=True)
    quick_all = sorted(v for r in runs for v in r["quick_open_ms"])
    p95_idx = max(0, math_ceil(len(quick_all) * 0.95) - 1)
    return {
        "engine": engine,
        "runs": runs,
        "summary": {
            "cold_start_ms_median": round(statistics.median(r["cold_start_ms"] for r in runs), 1),
            "working_set_mb_median": round(statistics.median(r["working_set_mb"] for r in runs), 1),
            "private_mb_median": round(statistics.median(r["private_mb"] for r in runs), 1),
            "processes_median": statistics.median(r["processes"] for r in runs),
            "webview_processes_median": statistics.median(r["webview_processes"] for r in runs),
            "cpu_percent_one_core_median": round(statistics.median(r["cpu_percent_one_core"] for r in runs), 2),
            "quick_open_ms_median": round(statistics.median(quick_all), 1),
            "quick_open_ms_p95": quick_all[p95_idx],
            "quick_open_ms_max": quick_all[-1],
        },
    }


def math_ceil(v: float) -> int:
    import math
    return math.ceil(v)


async def main() -> int:
    if not NEW_APP.is_file():
        print(f"missing new app: {NEW_APP}")
        return 2
    if not BASE_APP.is_file():
        print(f"missing baseline app: {BASE_APP}")
        return 2
    base = await measure(BASE_APP, "legacy")
    new = await measure(NEW_APP, "next")
    bs, ns = base["summary"], new["summary"]

    def pct(a, b):
        return round((b - a) / a * 100.0, 1) if a else None

    comparison = {
        "cold_start_pct": pct(bs["cold_start_ms_median"], ns["cold_start_ms_median"]),
        "working_set_pct": pct(bs["working_set_mb_median"], ns["working_set_mb_median"]),
        "private_pct": pct(bs["private_mb_median"], ns["private_mb_median"]),
        "processes_delta": ns["processes_median"] - bs["processes_median"],
        "quick_open_median_pct": pct(bs["quick_open_ms_median"], ns["quick_open_ms_median"]),
        "quick_open_p95_pct": pct(bs["quick_open_ms_p95"], ns["quick_open_ms_p95"]),
        "within_10_percent_goal": bool(
            ns["cold_start_ms_median"] <= bs["cold_start_ms_median"] * 1.10
            and ns["working_set_mb_median"] <= bs["working_set_mb_median"] * 1.10
            and ns["private_mb_median"] <= bs["private_mb_median"] * 1.10
        ),
        "quick_p95_within_150ms_goal": ns["quick_open_ms_p95"] <= 150.0,
    }
    ev = {
        "schema_version": 1,
        "date": "2026-12-25",
        "kind": "v3.1-ui-performance",
        "baseline_app": str(BASE_APP),
        "new_app": str(NEW_APP),
        "new_app_sha256": __import__("hashlib").sha256(NEW_APP.read_bytes()).hexdigest(),
        "runs_per_binary": RUNS,
        "quick_trials_per_run": QUICK_TRIALS,
        "legacy": base,
        "next": new,
        "comparison": comparison,
        "not_measured": {
            "hotkey_to_visible": "Synthetic keyboard input is not delivered to the global low-level hook in this controlled environment; IPC open_quick -> native window visible is measured instead.",
            "stop_ack_latency": "No real model/OpenCode task is started in this offline UI perf harness; the stop IPC path is unchanged and covered by existing Rust/Python tests and preview pending-state tests.",
            "expand_frame_time": "Window expand latency is represented by warm quick-open visible time; per-frame composition timing is not instrumented in WebView2.",
        },
        "conditions": "Same machine/user session, isolated APPDATA/LOCALAPPDATA/WebView2 profile per run, dead loopback brain URL, backend=native/demo, reduced_motion=true, light theme, idle_visibility=bar, 3 cold runs and 5 warm quick-open trials per run.",
    }
    (OUT_DIR / "perf.json").write_text(json.dumps(ev, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("comparison:", json.dumps(comparison))
    print("baseline:", json.dumps(bs))
    print("next:", json.dumps(ns))
    print("evidence:", OUT_DIR / "perf.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
