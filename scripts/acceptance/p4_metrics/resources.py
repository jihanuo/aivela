"""Read-only resource sampling and long-run analysis for the E-group monitor.

Windows implementation uses only ctypes Win32 APIs (no psutil/numpy):
  OpenProcess (limited query), GetProcessTimes, GetProcessMemoryInfo,
  GetProcessHandleCount, CreateToolhelp32Snapshot for the process tree.

Properties:
  * only authorized PIDs declared in manifest.monitor.processes (with expected
    creation time) and their descendants are examined;
  * no window enumeration, no command lines, no process memory contents;
  * PID reuse and restart are detected from process creation time;
  * sampling failures, missing processes and missing segments (gaps) are marked
    explicitly; missing samples are never filled with zero;
  * every sample can be emitted as a P4.1 `resource.sample` event (producer E).
"""

from __future__ import annotations

import ctypes
import hashlib
import json
import math
import sys
import time
from pathlib import Path
from typing import Any, Callable

try:
    from . import schema as S
except ImportError:  # run.py executed as a script
    import schema as S

RESOURCE_SCHEMA = "aivela.p4-resources/1"
TOOL_VERSION = "E-p4-metrics/1.0"

PROCESS_QUERY_INFORMATION = 0x0400
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
TH32CS_SNAPPROCESS = 0x00000002
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
FILETIME_UNIX_DELTA_100NS = 116444736000000000


class _WinApi:
    """Lazily bound Win32 calls; only constructed on Windows."""

    def __init__(self) -> None:
        from ctypes import wintypes
        self.wintypes = wintypes
        self.kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self.psapi = None
        k = self.kernel32
        k.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        k.OpenProcess.restype = wintypes.HANDLE
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        k.CloseHandle.restype = wintypes.BOOL
        k.GetProcessTimes.argtypes = [wintypes.HANDLE, ctypes.POINTER(self._FILETIME),
                                      ctypes.POINTER(self._FILETIME), ctypes.POINTER(self._FILETIME),
                                      ctypes.POINTER(self._FILETIME)]
        k.GetProcessTimes.restype = wintypes.BOOL
        k.GetProcessHandleCount.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
        k.GetProcessHandleCount.restype = wintypes.BOOL
        k.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        k.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        k.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(self._PROCESSENTRY32W)]
        k.Process32FirstW.restype = wintypes.BOOL
        k.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(self._PROCESSENTRY32W)]
        k.Process32NextW.restype = wintypes.BOOL
        self._mem = None
        try:
            fn = k.K32GetProcessMemoryInfo
            self._mem = fn
        except AttributeError:
            self.psapi = ctypes.WinDLL("psapi", use_last_error=True)
            self._mem = self.psapi.GetProcessMemoryInfo
        self._mem.argtypes = [wintypes.HANDLE, ctypes.POINTER(self._PROCESS_MEMORY_COUNTERS_EX),
                              wintypes.DWORD]
        self._mem.restype = wintypes.BOOL

    class _FILETIME(ctypes.Structure):
        _fields_ = [("dwLowDateTime", ctypes.c_uint32), ("dwHighDateTime", ctypes.c_uint32)]

    class _PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_uint32),
            ("cntUsage", ctypes.c_uint32),
            ("th32ProcessID", ctypes.c_uint32),
            ("th32DefaultHeapID", ctypes.c_size_t),
            ("th32ModuleID", ctypes.c_uint32),
            ("cntThreads", ctypes.c_uint32),
            ("th32ParentProcessID", ctypes.c_uint32),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_uint32),
            ("szExeFile", ctypes.c_wchar * 260),
        ]

    class _PROCESS_MEMORY_COUNTERS_EX(ctypes.Structure):
        _fields_ = [
            ("cb", ctypes.c_uint32),
            ("PageFaultCount", ctypes.c_uint32),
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

    @staticmethod
    def _ft_to_ns(ft: Any) -> int:
        ticks = (int(ft.dwHighDateTime) << 32) | int(ft.dwLowDateTime)
        return ticks * 100

    def snapshot(self) -> dict[int, dict[str, Any]]:
        w = self.wintypes
        h = self.kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if not h or h == INVALID_HANDLE_VALUE:
            return {}
        out: dict[int, dict[str, Any]] = {}
        try:
            entry = self._PROCESSENTRY32W()
            entry.dwSize = ctypes.sizeof(self._PROCESSENTRY32W)
            ok = self.kernel32.Process32FirstW(h, ctypes.byref(entry))
            while ok:
                pid = int(entry.th32ProcessID)
                out[pid] = {
                    "ppid": int(entry.th32ParentProcessID),
                    "threads": int(entry.cntThreads),
                }
                ok = self.kernel32.Process32NextW(h, ctypes.byref(entry))
        finally:
            self.kernel32.CloseHandle(h)
        return out

    def open_process(self, pid: int) -> tuple[Any, int]:
        h = self.kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not h:
            err = ctypes.get_last_error()
            h = self.kernel32.OpenProcess(PROCESS_QUERY_INFORMATION, False, pid)
            if not h:
                return None, err or ctypes.get_last_error()
        return h, 0

    def close(self, handle: Any) -> None:
        if handle:
            self.kernel32.CloseHandle(handle)

    def process_times(self, handle: Any) -> dict[str, int] | None:
        creation, exit_, kernel, user = (self._FILETIME() for _ in range(4))
        ok = self.kernel32.GetProcessTimes(handle, ctypes.byref(creation), ctypes.byref(exit_),
                                           ctypes.byref(kernel), ctypes.byref(user))
        if not ok:
            return None
        create_ns = self._ft_to_ns(creation) - FILETIME_UNIX_DELTA_100NS * 100
        return {
            "create_time_ns": create_ns,
            "kernel_ns": self._ft_to_ns(kernel),
            "user_ns": self._ft_to_ns(user),
            "cpu_ns": self._ft_to_ns(kernel) + self._ft_to_ns(user),
        }

    def memory(self, handle: Any) -> dict[str, int] | None:
        mc = self._PROCESS_MEMORY_COUNTERS_EX()
        mc.cb = ctypes.sizeof(self._PROCESS_MEMORY_COUNTERS_EX)
        ok = self._mem(handle, ctypes.byref(mc), mc.cb)
        if not ok:
            return None
        return {
            "working_set_bytes": int(mc.WorkingSetSize),
            "private_bytes": int(mc.PrivateUsage),
            "pagefile_bytes": int(mc.PagefileUsage),
        }

    def handle_count(self, handle: Any) -> int | None:
        w = self.wintypes
        cnt = w.DWORD(0)
        ok = self.kernel32.GetProcessHandleCount(handle, ctypes.byref(cnt))
        if not ok:
            return None
        return int(cnt.value)


_WIN: _WinApi | None = None


def _win() -> _WinApi:
    global _WIN
    if _WIN is None:
        if sys.platform != "win32":
            raise RuntimeError("Win32 resource sampling is only available on Windows")
        _WIN = _WinApi()
    return _WIN


# ---------------------------------------------------------------------------
# Single process probing helpers (read-only)
# ---------------------------------------------------------------------------

def process_create_time_ns(pid: int) -> int | None:
    """Unix-epoch nanoseconds creation time (matches manifest create_time_ns)."""
    api = _win()
    h, _err = api.open_process(pid)
    if not h:
        return None
    try:
        times = api.process_times(h)
        return times["create_time_ns"] if times else None
    finally:
        api.close(h)


def process_exists(pid: int) -> bool:
    api = _win()
    return pid in api.snapshot()


def _probe_process(api: _WinApi, pid: int, snap: dict[int, dict[str, Any]]) -> dict[str, Any]:
    """Read-only metrics for one PID (no children).  Missing fields are None."""
    out: dict[str, Any] = {
        "pid": pid, "found": pid in snap, "opened": False,
        "status": "missing", "error_code": None,
        "create_time_ns": None, "cpu_ns": None, "kernel_ns": None, "user_ns": None,
        "private_bytes": None, "working_set_bytes": None, "handle_count": None,
        "thread_count": snap.get(pid, {}).get("threads"),
    }
    if not out["found"]:
        return out
    h, err = api.open_process(pid)
    if not h:
        out["status"] = "sample_failed"
        out["error_code"] = int(err) if err else None
        return out
    out["opened"] = True
    try:
        times = api.process_times(h)
        if times is None:
            out["status"] = "sample_failed"
            out["error_code"] = ctypes.get_last_error() or None
            return out
        out["create_time_ns"] = times["create_time_ns"]
        out["cpu_ns"] = times["cpu_ns"]
        out["kernel_ns"] = times["kernel_ns"]
        out["user_ns"] = times["user_ns"]
        mem = api.memory(h)
        if mem is not None:
            out["private_bytes"] = mem["private_bytes"]
            out["working_set_bytes"] = mem["working_set_bytes"]
        out["handle_count"] = api.handle_count(h)
        if mem is not None and out["handle_count"] is not None:
            out["status"] = "ok"
        else:
            out["status"] = "partial"
            if mem is None:
                out["error_code"] = ctypes.get_last_error() or None
        return out
    finally:
        api.close(h)


def _descendants(pid: int, snap: dict[int, dict[str, Any]]) -> list[int]:
    children_map: dict[int, list[int]] = {}
    for child, info in snap.items():
        children_map.setdefault(info["ppid"], []).append(child)
    out: list[int] = []
    seen: set[int] = set()
    stack = list(children_map.get(pid, []))
    while stack:
        cur = stack.pop()
        if cur in seen or cur == pid or cur == 0:
            continue
        seen.add(cur)
        out.append(cur)
        stack.extend(children_map.get(cur, []))
    out.sort()
    return out


# ---------------------------------------------------------------------------
# Sampling state and one sample
# ---------------------------------------------------------------------------

class MonitorState:
    def __init__(self) -> None:
        self.root_last_status: dict[str, str] = {}
        self.root_last_cpu: dict[str, int | None] = {}
        self.child_birth: dict[int, int] = {}
        self.last_wall_ns: int | None = None


def _sample_overall_status(root_statuses: list[str]) -> str:
    if not root_statuses:
        return "sample_failed"
    if all(s == "ok" for s in root_statuses):
        return "ok"
    # preserve strongest marker for P4.1 result mapping
    for marker in ("pid_reused", "restarted", "missing", "sample_failed", "partial"):
        if marker in root_statuses:
            return marker
    return "partial"


def collect_sample(expected_processes: list[dict[str, Any]], state: MonitorState,
                   *, wall_ns: int | None, interval_ns: int,
                   frame_ctx: dict[str, Any] | None = None) -> dict[str, Any]:
    """Collect one read-only sample of the authorized process forest."""
    api = _win()
    snap = api.snapshot()
    sample: dict[str, Any] = {
        "sample_index": None,
        "t_wall_ns": wall_ns,
        "t_mono_ns": time.monotonic_ns(),
        "status": "ok",
        "tree_complete": True,
        "processes": [],
        "child_count": 0,
        "tree_cpu_ns": None,
        "tree_private_bytes": None,
        "tree_working_set_bytes": None,
        "tree_handle_count": None,
        "tree_thread_count": None,
        "cpu_delta_ns": None,
        "cpu_percent": None,
        "pid_reused": False,
        "restarted": False,
        "sample_failed": False,
        "missing": False,
        "gap_before": None,
        "frame_age_ns": None,
        "backlog": None,
        "cost_usd": None,
        "notes": [],
    }
    root_statuses: list[str] = []
    totals = {"cpu": 0, "private": 0, "working": 0, "handles": 0, "threads": 0}
    totals_complete = True
    any_root_values = False
    for spec in expected_processes:
        role = spec["role"]
        pid = spec["pid"]
        expected_create = spec["create_time_ns"]
        probed = _probe_process(api, pid, snap)
        entry: dict[str, Any] = {
            "role": role, "pid": pid, "expected_create_time_ns": expected_create,
            "found": probed["found"], "opened": probed["opened"],
            "status": probed["status"], "error_code": probed["error_code"],
            "create_time_ns": probed["create_time_ns"],
            "pid_reused": False, "restarted": False,
            "cpu_ns": None, "kernel_ns": None, "user_ns": None,
            "private_bytes": None, "working_set_bytes": None,
            "handle_count": None, "thread_count": probed["thread_count"],
            "children": [], "child_count": 0,
        }
        prev_status = state.root_last_status.get(role)
        if probed["status"] == "missing":
            entry["status"] = "missing"
            if prev_status == "ok":
                sample["notes"].append("root_missing_after_ok:%s" % role)
            state.root_last_status[role] = "missing"
            state.root_last_cpu[role] = None
            root_statuses.append("missing")
            sample["missing"] = True
            totals_complete = False
        else:
            created = probed["create_time_ns"]
            mismatch = created is not None and created != expected_create
            if mismatch:
                if prev_status == "missing":
                    entry["status"] = "restarted"
                    entry["restarted"] = True
                    entry["pid_reused"] = True
                    state.root_last_status[role] = "restarted"
                    sample["restarted"] = True
                    sample["notes"].append("root_restarted:%s" % role)
                else:
                    entry["status"] = "pid_reused"
                    entry["pid_reused"] = True
                    state.root_last_status[role] = "pid_reused"
                    sample["notes"].append("root_pid_reused:%s" % role)
                sample["pid_reused"] = True
                state.root_last_cpu[role] = None
                root_statuses.append(entry["status"])
                totals_complete = False
            elif probed["status"] != "ok":
                entry["status"] = probed["status"]
                entry["error_code"] = probed["error_code"]
                if not probed["opened"]:
                    sample["sample_failed"] = True
                state.root_last_status[role] = probed["status"]
                state.root_last_cpu[role] = None
                root_statuses.append("sample_failed" if not probed["opened"] else "partial")
                totals_complete = False
                if not probed["opened"]:
                    sample["notes"].append("root_open_failed:%s" % role)
            else:
                # verify children first
                child_pids = _descendants(pid, snap)
                children: list[dict[str, Any]] = []
                child_ok = True
                for cpid in child_pids:
                    cprobed = _probe_process(api, cpid, snap)
                    centry: dict[str, Any] = {
                        "pid": cpid, "status": cprobed["status"],
                        "found": cprobed["found"], "opened": cprobed["opened"],
                        "error_code": cprobed["error_code"],
                        "create_time_ns": cprobed["create_time_ns"],
                        "pid_reused": False,
                        "cpu_ns": cprobed["cpu_ns"],
                        "private_bytes": cprobed["private_bytes"],
                        "working_set_bytes": cprobed["working_set_bytes"],
                        "handle_count": cprobed["handle_count"],
                        "thread_count": cprobed["thread_count"],
                    }
                    if cprobed["status"] == "missing":
                        # disappeared between snapshot and probe: treat as transient sample partial,
                        # mark missing and do not zero-fill totals
                        centry["status"] = "missing"
                        centry["cpu_ns"] = None
                        centry["private_bytes"] = None
                        centry["working_set_bytes"] = None
                        centry["handle_count"] = None
                        child_ok = False
                    elif cprobed["status"] == "sample_failed":
                        centry["cpu_ns"] = centry["private_bytes"] = centry["working_set_bytes"] = None
                        centry["handle_count"] = None
                        child_ok = False
                    elif cprobed["status"] == "partial":
                        child_ok = False
                    if cprobed["create_time_ns"] is not None:
                        prev_birth = state.child_birth.get(cpid)
                        if prev_birth is not None and prev_birth != cprobed["create_time_ns"]:
                            centry["pid_reused"] = True
                            centry["status"] = "pid_reused"
                            centry["cpu_ns"] = None
                            centry["private_bytes"] = None
                            centry["working_set_bytes"] = None
                            centry["handle_count"] = None
                            child_ok = False
                            sample["pid_reused"] = True
                            sample["notes"].append("child_pid_reused:%d" % cpid)
                        else:
                            state.child_birth[cpid] = cprobed["create_time_ns"]
                    children.append(centry)
                children.sort(key=lambda c: c["pid"])
                entry["children"] = children
                entry["child_count"] = len(children)
                entry["cpu_ns"] = probed["cpu_ns"]
                entry["kernel_ns"] = probed["kernel_ns"]
                entry["user_ns"] = probed["user_ns"]
                entry["private_bytes"] = probed["private_bytes"]
                entry["working_set_bytes"] = probed["working_set_bytes"]
                entry["handle_count"] = probed["handle_count"]
                if child_ok and entry["handle_count"] is not None and entry["private_bytes"] is not None:
                    entry["status"] = "ok"
                else:
                    entry["status"] = "partial"
                    totals_complete = False
                state.root_last_status[role] = entry["status"]
                state.root_last_cpu[role] = probed["cpu_ns"]
                root_statuses.append(entry["status"])
                if entry["status"] == "partial":
                    sample["notes"].append("root_partial:%s" % role)
                # accumulate
                any_root_values = True
                if entry["cpu_ns"] is not None:
                    totals["cpu"] += entry["cpu_ns"]
                if entry["private_bytes"] is not None:
                    totals["private"] += entry["private_bytes"]
                if entry["working_set_bytes"] is not None:
                    totals["working"] += entry["working_set_bytes"]
                if entry["handle_count"] is not None:
                    totals["handles"] += entry["handle_count"]
                if entry["thread_count"] is not None:
                    totals["threads"] += entry["thread_count"]
                for c in children:
                    if c["status"] == "ok":
                        totals["cpu"] += c["cpu_ns"] or 0
                        totals["private"] += c["private_bytes"] or 0
                        totals["working"] += c["working_set_bytes"] or 0
                        totals["handles"] += c["handle_count"] or 0
                        totals["threads"] += c["thread_count"] or 0
        sample["processes"].append(entry)
        sample["child_count"] += entry["child_count"]
    sample["status"] = _sample_overall_status(root_statuses)
    if sample["status"] == "ok" and not totals_complete:
        sample["status"] = "partial"
    if sample["sample_failed"] is False and any(
            p["status"] == "sample_failed" for p in sample["processes"]):
        sample["sample_failed"] = True
    if sample["status"] == "partial":
        sample["sample_failed"] = True
    sample["tree_complete"] = bool(totals_complete and sample["status"] == "ok")
    if sample["tree_complete"] and any_root_values:
        sample["tree_cpu_ns"] = totals["cpu"]
        sample["tree_private_bytes"] = totals["private"]
        sample["tree_working_set_bytes"] = totals["working"]
        sample["tree_handle_count"] = totals["handles"]
        sample["tree_thread_count"] = totals["threads"]
    sample["_tree_cpu_raw"] = totals["cpu"] if (totals_complete and sample["tree_complete"]) else None
    if frame_ctx is not None:
        sample.update(_frame_backlog_cost(frame_ctx, wall_ns))
    return sample


def _frame_backlog_cost(ctx: dict[str, Any], wall_ns: int | None) -> dict[str, Any]:
    out: dict[str, Any] = {"frame_age_ns": None, "backlog": None, "cost_usd": None}
    if not ctx.get("available"):
        return out
    best_frame: tuple[int, int] | None = None
    best_backlog: tuple[int, Any] | None = None
    best_cost: tuple[int, Any] | None = None
    frame_names = ctx.get("frame_names") or set()
    backlog_fields = ctx.get("backlog_fields") or ()
    calmap = ctx.get("cal_map") or {}
    for ev in ctx.get("events", []):
        if not isinstance(ev, dict):
            continue
        t_ns = ev.get("t_ns")
        clock = ev.get("clock_id")
        err = ev.get("error_ns")
        if not isinstance(t_ns, int) or not isinstance(clock, str):
            continue
        center = None
        if isinstance(err, int) and err >= 0:
            iv = S.event_mapped_interval({"t_ns": t_ns, "error_ns": err, "clock_id": clock}, calmap)
            if iv.comparable:
                center = iv.center
        name = ev.get("event")
        if name in frame_names:
            cand_center = center if center is not None else t_ns
            if best_frame is None or cand_center > best_frame[0]:
                best_frame = (cand_center, t_ns)
        for field in backlog_fields:
            val = ev.get(field)
            if isinstance(val, (int, float)) and not isinstance(val, bool) and math.isfinite(float(val)):
                key = center if center is not None else t_ns
                if best_backlog is None or key > best_backlog[0]:
                    best_backlog = (key, val)
                break
        valc = ev.get("cost_usd")
        if isinstance(valc, (int, float)) and not isinstance(valc, bool) and math.isfinite(float(valc)):
            key = center if center is not None else t_ns
            if best_cost is None or key > best_cost[0]:
                best_cost = (key, valc)
    if best_frame is not None and wall_ns is not None:
        age = wall_ns - best_frame[0]
        if age >= 0:
            out["frame_age_ns"] = int(age)
    if best_backlog is not None:
        out["backlog"] = best_backlog[1]
    if best_cost is not None:
        out["cost_usd"] = float(best_cost[1])
        out["cost_estimated"] = False
    elif isinstance(ctx.get("cost_rate_per_hour"), (int, float)) and wall_ns is not None and ctx.get("start_wall_ns") is not None:
        hours = max(0.0, (wall_ns - ctx["start_wall_ns"]) / 3.6e12)
        out["cost_usd"] = round(float(ctx["cost_rate_per_hour"]) * hours, 6)
        out["cost_estimated"] = True
    return out


# ---------------------------------------------------------------------------
# Events scanning for frame age / backlog / cost / incidents
# ---------------------------------------------------------------------------

FRAME_EVENT_NAMES = {"frame.ready", "frame.presented", "frame.sent", "preview.presented",
                     "ui.first_frame", "cursor.presented"}
BACKLOG_FIELDS = ("backlog", "queue_depth", "pending", "pending_blocks", "pending_high_water")


def scan_events(manifest: dict[str, Any], events_dir: str | Path | None) -> dict[str, Any]:
    """Light read-only scan of P4.1 events for monitor context and incidents."""
    info: dict[str, Any] = {
        "available": False, "files": [], "event_count": 0, "events": [],
        "reconnects": [], "offline_periods": [], "calibration": {},
        "cal_map": S.build_calibration(manifest)[0],
    }
    if events_dir is None:
        return info
    files = S.collect_event_files([events_dir])
    if not files:
        return info
    info["available"] = True
    events: list[dict[str, Any]] = []
    for path in files:
        h = hashlib.sha256()
        try:
            raw = path.read_bytes()
        except OSError:
            continue
        h.update(raw)
        info["files"].append({"name": path.name, "sha256": h.hexdigest(), "bytes": len(raw)})
        if raw.startswith(b"\xef\xbb\xbf"):
            raw = raw[3:]
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        for line in text.splitlines():
            if not line.strip():
                continue
            try:
                obj = S.parse_json_text(line)
            except Exception:
                continue
            if isinstance(obj, dict) and obj.get("schema") == "p4.1":
                events.append(obj)
    info["event_count"] = len(events)
    info["events"] = events
    info["cal_map"] = S.build_calibration(manifest)[0]
    # incidents
    reconnects: list[dict[str, Any]] = []
    offline_periods: list[dict[str, Any]] = []
    offline_open: dict[str, Any] | None = None
    # chronological-ish order: by t_ns raw per clock not cross-comparable; keep stream order
    for ev in events:
        name = ev.get("event")
        if name == "capture.changed" and isinstance(ev.get("reason"), str) and \
                any(k in ev["reason"] for k in ("device", "reconnect", "restart")):
            reconnects.append({"kind": "capture.changed", "key": [ev.get("run_id"), ev.get("producer"), ev.get("seq")],
                               "reason": ev.get("reason"), "t_ns": ev.get("t_ns"), "clock_id": ev.get("clock_id")})
        elif name == "capture.revoked" and ev.get("reason") == "device_changed":
            reconnects.append({"kind": "capture.revoked", "key": [ev.get("run_id"), ev.get("producer"), ev.get("seq")],
                               "reason": ev.get("reason"), "t_ns": ev.get("t_ns"), "clock_id": ev.get("clock_id")})
        elif name == "network.offline":
            if offline_open is None:
                offline_open = {"from_key": [ev.get("run_id"), ev.get("producer"), ev.get("seq")],
                                "from_t_ns": ev.get("t_ns"), "from_clock_id": ev.get("clock_id")}
        elif name == "network.online":
            if offline_open is not None:
                offline_open["to_key"] = [ev.get("run_id"), ev.get("producer"), ev.get("seq")]
                offline_open["to_t_ns"] = ev.get("t_ns")
                offline_open["to_clock_id"] = ev.get("clock_id")
                offline_periods.append(offline_open)
                offline_open = None
    if offline_open is not None:
        offline_open["to_key"] = None
        offline_open["open_at_end"] = True
        offline_periods.append(offline_open)
    info["reconnects"] = reconnects
    info["offline_periods"] = offline_periods
    return info


# ---------------------------------------------------------------------------
# Long-run analysis (E21)
# ---------------------------------------------------------------------------

TEN_MINUTES_NS = 10 * 60 * 1_000_000_000


def _median(vals: list[float]) -> float | None:
    if not vals:
        return None
    s = sorted(vals)
    n = len(s)
    mid = n // 2
    if n % 2:
        return float(s[mid])
    return (float(s[mid - 1]) + float(s[mid])) / 2.0


def _linear_slope_per_hour(points: list[tuple[int, float]]) -> float | None:
    if len(points) < 2:
        return None
    n = len(points)
    xs = [(t - points[0][0]) / 3.6e12 for t, _ in points]  # hours from start
    ys = [v for _, v in points]
    mean_x = sum(xs) / n
    mean_y = sum(ys) / n
    denom = sum((x - mean_x) ** 2 for x in xs)
    if denom == 0:
        return None
    num = sum((xs[i] - mean_x) * (ys[i] - mean_y) for i in range(n))
    return num / denom


def _window_medians(samples: list[dict[str, Any]], field: str, warmup_ns: int,
                    window_ns: int = TEN_MINUTES_NS) -> dict[str, Any]:
    if not samples:
        return {"available": False, "reason": "no_samples"}
    t0 = samples[0]["t_wall_ns"]
    last = samples[-1]["t_wall_ns"]
    post_start = t0 + warmup_ns
    post = [s for s in samples if s.get("t_wall_ns") is not None and s["t_wall_ns"] >= post_start]
    duration_after = last - post_start
    res: dict[str, Any] = {
        "available": False, "field": field, "warmup_ns": warmup_ns,
        "post_warmup_duration_ns": duration_after,
        "window_ns": window_ns, "first_median": None, "last_median": None,
        "growth_pct": None, "first_n": 0, "last_n": 0,
        "post_n": len(post),
    }
    if not post:
        res["reason"] = "no_post_warmup_samples"
        return res
    if duration_after < 2 * window_ns:
        res["reason"] = "insufficient_post_warmup_duration"
        # still report available windows if any, but do not compute growth verdict
        first_win = [s for s in post if s["t_wall_ns"] < post_start + window_ns]
        last_win = [s for s in post if s["t_wall_ns"] >= max(post_start, last - window_ns + 1)]
        fv = [float(s[field]) for s in first_win if isinstance(s.get(field), (int, float))]
        lv = [float(s[field]) for s in last_win if isinstance(s.get(field), (int, float))]
        res["first_n"], res["last_n"] = len(fv), len(lv)
        if fv and lv:
            res["first_median"] = _median(fv)
            res["last_median"] = _median(lv)
            if res["first_median"]:
                res["growth_pct"] = round((res["last_median"] - res["first_median"]) / res["first_median"] * 100.0, 4)
        return res
    first_win = [s for s in post if s["t_wall_ns"] < post_start + window_ns]
    last_win = [s for s in post if s["t_wall_ns"] >= last - window_ns + 1]
    fv = [float(s[field]) for s in first_win if isinstance(s.get(field), (int, float))]
    lv = [float(s[field]) for s in last_win if isinstance(s.get(field), (int, float))]
    res["first_n"], res["last_n"] = len(fv), len(lv)
    if not fv or not lv:
        res["reason"] = "missing_samples_window"
        return res
    fm, lm = _median(fv), _median(lv)
    res["first_median"], res["last_median"] = fm, lm
    res["available"] = True
    if fm == 0:
        res["reason"] = "baseline_zero_needs_review"
        return res
    res["growth_pct"] = round((lm - fm) / fm * 100.0, 4)
    res["reason"] = None
    return res


def _trend(samples: list[dict[str, Any]], field: str, warmup_ns: int) -> dict[str, Any]:
    if not samples:
        return {"available": False}
    t0 = samples[0]["t_wall_ns"]
    pts: list[tuple[int, float]] = []
    for s in samples:
        if s.get("t_wall_ns") is None or s["t_wall_ns"] < t0 + warmup_ns:
            continue
        val = s.get(field)
        if isinstance(val, (int, float)):
            pts.append((s["t_wall_ns"], float(val)))
    if len(pts) < 2:
        return {"available": False, "points": len(pts)}
    slope = _linear_slope_per_hour(pts)
    deltas = [pts[i][1] - pts[i - 1][1] for i in range(1, len(pts))]
    pos = sum(1 for d in deltas if d > 0)
    ratio = pos / len(deltas) if deltas else None
    return {
        "available": True, "points": len(pts),
        "slope_per_hour": round(slope, 4) if slope is not None else None,
        "positive_delta_ratio": round(ratio, 4) if ratio is not None else None,
        "sustained_rise": bool(slope is not None and slope > 0 and ratio is not None and ratio >= 0.9),
        "first_value": pts[0][1], "last_value": pts[-1][1],
    }


def analyze_long_run(samples: list[dict[str, Any]], manifest: dict[str, Any], *,
                     self_test: bool, gaps: list[dict[str, Any]],
                     events_info: dict[str, Any], interval_s: float) -> dict[str, Any]:
    warmup_ns = manifest.get("warmup_ns", 0) if isinstance(manifest.get("warmup_ns"), int) else 0
    anomalies: list[dict[str, Any]] = []
    for s in samples:
        for p in s.get("processes", []):
            if p.get("status") == "missing":
                anomalies.append({"code": "process_missing", "sample_index": s.get("sample_index"),
                                  "role": p.get("role"), "pid": p.get("pid")})
            elif p.get("pid_reused"):
                anomalies.append({"code": "pid_reused", "sample_index": s.get("sample_index"),
                                  "role": p.get("role"), "pid": p.get("pid")})
            elif p.get("restarted"):
                anomalies.append({"code": "restarted", "sample_index": s.get("sample_index"),
                                  "role": p.get("role"), "pid": p.get("pid")})
            elif p.get("status") == "sample_failed":
                anomalies.append({"code": "sample_failed", "sample_index": s.get("sample_index"),
                                  "role": p.get("role"), "pid": p.get("pid"),
                                  "error_code": p.get("error_code")})
            elif p.get("status") == "partial":
                anomalies.append({"code": "partial_sample", "sample_index": s.get("sample_index"),
                                  "role": p.get("role"), "pid": p.get("pid")})
            for ch in p.get("children", []):
                if ch.get("pid_reused"):
                    anomalies.append({"code": "child_pid_reused", "sample_index": s.get("sample_index"),
                                      "role": p.get("role"), "pid": ch.get("pid")})
    # crash: root missing in final sample or transitioned ok->missing and not recovered
    crash = any(a["code"] == "process_missing" for a in anomalies)
    memory_field = "tree_private_bytes"
    samples_with_private = sum(1 for s in samples if s.get("tree_private_bytes") is not None)
    samples_with_working = sum(1 for s in samples if s.get("tree_working_set_bytes") is not None)
    memory_analysis: dict[str, Any]
    if samples_with_private > 0 or samples_with_working == 0:
        memory_field = "tree_private_bytes"
    else:
        memory_field = "tree_working_set_bytes"
    mem_win = _window_medians(samples, memory_field, warmup_ns)
    working_win = _window_medians(samples, "tree_working_set_bytes", warmup_ns)
    handles_win = _window_medians(samples, "tree_handle_count", warmup_ns)
    mem_trend = _trend(samples, memory_field, warmup_ns)
    handles_trend = _trend(samples, "tree_handle_count", warmup_ns)
    cpu_trend = _trend(samples, "cpu_percent", warmup_ns)
    backlog_values = [s["backlog"] for s in samples if isinstance(s.get("backlog"), (int, float))]
    max_backlog = max(backlog_values) if backlog_values else None
    frame_age_values = [s["frame_age_ns"] for s in samples if isinstance(s.get("frame_age_ns"), int)]
    gaps_list = list(gaps)
    missing_sample_count = sum(1 for s in samples if s.get("status") not in ("ok",))

    growth_issues: list[str] = []
    growth_coverage: list[str] = []
    needs_review = False
    for name, win in (("memory", mem_win), ("handles", handles_win)):
        if self_test:
            continue
        if not win.get("available"):
            reason = win.get("reason")
            if reason == "baseline_zero_needs_review":
                needs_review = True
            else:
                growth_coverage.append("%s_%s" % (name, reason or "unavailable"))
        else:
            if win.get("reason") == "baseline_zero_needs_review":
                needs_review = True
                continue
            g = win.get("growth_pct")
            if g is None:
                growth_coverage.append("%s_growth_unavailable" % name)
            elif g > 15.0:
                growth_issues.append("%s_growth_%s_pct_gt_15" % (name, g))

    last_sample = samples[-1] if samples else None
    residual_children = []
    if last_sample:
        for p in last_sample.get("processes", []):
            for ch in p.get("children", []):
                residual_children.append({"pid": ch.get("pid"), "status": ch.get("status")})
    reconnects = events_info.get("reconnects", []) if events_info.get("available") else []
    offline = events_info.get("offline_periods", []) if events_info.get("available") else []

    issues: list[dict[str, Any]] = []
    if anomalies:
        issues.append({"code": "sampling_anomalies", "count": len(anomalies), "details": anomalies[:50]})
    if crash:
        issues.append({"code": "crash_or_process_missing"})
    if needs_review:
        issues.append({"code": "baseline_zero_needs_review", "field": memory_field if mem_win.get("reason") == "baseline_zero_needs_review" else "handles"})
    for g in growth_issues:
        issues.append({"code": "long_run_growth", "detail": g})
    if gaps_list:
        issues.append({"code": "missing_segments", "count": len(gaps_list)})

    if self_test:
        status = "self_test_failed" if anomalies else ("self_test_gap" if gaps_list else "self_test_ok")
        pass_flag: bool | None = None if status == "self_test_ok" else False
        if anomalies:
            exit_code = 1
        elif gaps_list:
            exit_code = 2
        else:
            exit_code = 0
    else:
        fail = bool(anomalies or crash or needs_review or growth_issues)
        coverage_issue = bool(gaps_list or growth_coverage)
        if fail:
            status = "fail"
            exit_code = 1
        elif coverage_issue:
            status = "insufficient"
            exit_code = 2
        else:
            status = "pass"
            exit_code = 0
        pass_flag = status == "pass"

    analysis = {
        "self_test": self_test,
        "warmup_ns": warmup_ns,
        "window_ns": TEN_MINUTES_NS,
        "total_samples": len(samples),
        "duration_s": round(((samples[-1]["t_wall_ns"] - samples[0]["t_wall_ns"]) / 1e9)
                            if samples and samples[0].get("t_wall_ns") is not None and samples[-1].get("t_wall_ns") is not None else 0.0, 3),
        "interval_s": interval_s,
        "memory_field": memory_field,
        "memory": mem_win,
        "working_set": working_win,
        "handles": handles_win,
        "trend": {"memory": mem_trend, "handles": handles_trend, "cpu_percent": cpu_trend},
        "max_backlog": max_backlog,
        "backlog_available": max_backlog is not None,
        "frame_age_max_ns": max(frame_age_values) if frame_age_values else None,
        "frame_age_available": bool(frame_age_values),
        "crash": crash,
        "residual_children": residual_children,
        "anomalies": anomalies,
        "gaps": gaps_list,
        "gaps_count": len(gaps_list),
        "missing_or_partial_samples": missing_sample_count,
        "reconnects": reconnects,
        "offline_periods": offline,
        "incidents_available": bool(events_info.get("available")),
        "long_run_pass": pass_flag,
        "issues": issues,
        "rule": {
            "growth_max_pct": 15.0,
            "compare": "median(last 10 min after warmup) vs median(first 10 min after warmup)",
            "baseline_zero": "needs_review",
        },
    }
    verdict = {
        "status": status,
        "exit_code": exit_code,
        "pass": pass_flag,
        "issues": issues,
        "gaps": gaps_list,
        "anomalies_count": len(anomalies),
    }
    return {"analysis": analysis, "verdict": verdict}


# ---------------------------------------------------------------------------
# Monitor loop
# ---------------------------------------------------------------------------

DEFAULT_FRAME_NAMES = FRAME_EVENT_NAMES


def run_monitor(manifest: dict[str, Any], out_dir: str | Path, *,
                interval: float = 60.0, minutes: float = 120.0,
                events_dir: str | Path | None = None,
                self_test: bool = False, max_samples: int | None = None,
                hooks: dict[str, Callable[..., Any]] | None = None,
                manifest_digest: str | None = None) -> dict[str, Any]:
    """Sample the authorized process tree and write resources.json / monitor.md.

    hooks (for deterministic L1 tests only):
      wall_ns() -> int, mono_ns() -> int, sleep(seconds), collect(...) -> sample
    """
    if not (interval > 0) or not (minutes > 0):
        raise ValueError("interval and minutes must be positive")
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    hooks = hooks or {}
    wall_ns_fn = hooks.get("wall_ns", time.time_ns)
    mono_ns_fn = hooks.get("mono_ns", time.monotonic_ns)
    sleep_fn = hooks.get("sleep", time.sleep)
    collect_fn = hooks.get("collect")

    interval_ns = int(round(interval * 1e9))
    planned = max(1, int(math.ceil((minutes * 60.0) / interval)))
    if max_samples is not None:
        planned = max(1, min(planned, max_samples))

    monitor_cfg = manifest.get("monitor") if isinstance(manifest.get("monitor"), dict) else {}
    processes = monitor_cfg.get("processes") or []
    clock_id = monitor_cfg.get("clock_id", "hostmono")
    timebase_err = monitor_cfg.get("clock_error_ns", 0)
    if not isinstance(timebase_err, int) or timebase_err < 0:
        timebase_err = 0

    events_info = scan_events(manifest, events_dir)
    ctx = {
        "available": events_info.get("available", False),
        "events": events_info.get("events", []),
        "cal_map": events_info.get("cal_map", {}),
        "frame_names": DEFAULT_FRAME_NAMES,
        "backlog_fields": BACKLOG_FIELDS,
        "cost_rate_per_hour": monitor_cfg.get("cost_rate_per_hour_usd"),
    }

    state = MonitorState()
    samples: list[dict[str, Any]] = []
    gaps: list[dict[str, Any]] = []
    prev_wall: int | None = None
    prev_cpu: int | None = None
    start_wall = wall_ns_fn()
    ctx["start_wall_ns"] = start_wall
    gap_threshold_ns = int(interval_ns * 1.5 + 0.1e9)

    for idx in range(planned):
        now_wall = wall_ns_fn()
        now_mono = mono_ns_fn()
        gap = None
        if prev_wall is not None and (now_wall - prev_wall) > gap_threshold_ns:
            elapsed = now_wall - prev_wall
            gap = {
                "after_sample_index": idx - 1,
                "from_wall_ns": prev_wall,
                "to_wall_ns": now_wall,
                "elapsed_ns": elapsed,
                "interval_ns": interval_ns,
                "missing_estimated": max(0, int(round(elapsed / interval_ns)) - 1),
            }
            gaps.append(gap)
        if collect_fn is not None:
            sample = collect_fn(expected_processes=processes, state=state,
                                wall_ns=now_wall, interval_ns=interval_ns,
                                frame_ctx=ctx)
        else:
            sample = collect_sample(processes, state, wall_ns=now_wall,
                                    interval_ns=interval_ns, frame_ctx=ctx)
        sample["sample_index"] = idx
        sample["t_wall_ns"] = now_wall
        sample["t_mono_ns"] = now_mono
        sample["gap_before"] = gap
        raw_cpu = sample.pop("_tree_cpu_raw", None)
        if sample.get("tree_complete") and raw_cpu is not None:
            sample["tree_cpu_ns"] = raw_cpu
            if prev_cpu is not None and prev_wall is not None and now_wall > prev_wall:
                delta = max(0, raw_cpu - prev_cpu)
                sample["cpu_delta_ns"] = delta
                sample["cpu_percent"] = round(delta / (now_wall - prev_wall) * 100.0, 3)
            prev_cpu = raw_cpu
        else:
            prev_cpu = None
        prev_wall = now_wall
        samples.append(sample)
        if idx + 1 < planned:
            sleep_fn(interval)

    analysis_bundle = analyze_long_run(samples, manifest, self_test=self_test, gaps=gaps,
                                       events_info=events_info, interval_s=interval)
    analysis = analysis_bundle["analysis"]
    verdict = analysis_bundle["verdict"]

    # P4.1 resource.sample events (producer E)
    events_emitted: list[dict[str, Any]] = []
    result_map = {"ok": "ok", "pid_reused": "blocked", "restarted": "blocked",
                  "missing": "failed", "sample_failed": "failed", "partial": "unknown"}
    for i, s in enumerate(samples):
        result = result_map.get(s.get("status"), "unknown")
        ev = {
            "schema": "p4.1", "producer": "E",
            "run_id": manifest.get("run_id"),
            "session_id": manifest.get("session_id"),
            "turn_id": None, "task_id": None, "attempt_id": None,
            "revision": 0, "capture_epoch": None, "display_epoch": None,
            "seq": i + 1, "event": "resource.sample",
            "clock_id": clock_id, "t_ns": s.get("t_mono_ns"),
            "error_ns": timebase_err,
            "level": manifest.get("evidence_level", "L1"),
            "source": "process", "result": result,
            "sample_id": "smp-%03d" % (i + 1),
            "status": s.get("status"),
            "process_count": len(s.get("processes", [])),
            "child_count": s.get("child_count"),
            "tree_complete": bool(s.get("tree_complete")),
            "tree_private_bytes": s.get("tree_private_bytes"),
            "tree_working_set_bytes": s.get("tree_working_set_bytes"),
            "tree_handle_count": s.get("tree_handle_count"),
            "tree_thread_count": s.get("tree_thread_count"),
            "cpu_percent": s.get("cpu_percent"),
            "frame_age_ns": s.get("frame_age_ns"),
            "backlog": s.get("backlog"),
            "cost_usd": s.get("cost_usd"),
            "gap_before": bool(s.get("gap_before")),
            "pid_reused": bool(s.get("pid_reused")),
            "restarted": bool(s.get("restarted")),
            "sample_failed": bool(s.get("sample_failed")),
            "missing": bool(s.get("missing")),
        }
        events_emitted.append(ev)

    outputs = {
        "schema": RESOURCE_SCHEMA,
        "tool": {"name": "E-p4-metrics", "version": TOOL_VERSION, "contract": "P4.1"},
        "run_id": manifest.get("run_id"),
        "case_id": manifest.get("case_id"),
        "evidence_level": manifest.get("evidence_level"),
        "self_test": self_test,
        "config": {
            "interval_s": interval,
            "minutes": minutes,
            "samples_planned": planned,
            "samples_taken": len(samples),
            "warmup_ns": manifest.get("warmup_ns"),
            "processes_authorized": [{"role": p.get("role"), "pid": p.get("pid"),
                                      "create_time_ns": p.get("create_time_ns")} for p in processes],
            "clock_id": clock_id,
        },
        "samples": samples,
        "gaps": gaps,
        "analysis": analysis,
        "verdict": verdict,
        "events_scan": {
            "available": events_info.get("available"),
            "files": events_info.get("files", []),
            "event_count": events_info.get("event_count", 0),
            "reconnects": events_info.get("reconnects", []),
            "offline_periods": events_info.get("offline_periods", []),
        },
        "input_digests": {"manifest_sha256": manifest_digest, "events": events_info.get("files", [])},
    }
    (out / "resources.json").write_text(json.dumps(outputs, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
                                        encoding="utf-8")
    (out / "events.jsonl").write_text(
        "".join(json.dumps(ev, sort_keys=True, ensure_ascii=False) + "\n" for ev in events_emitted),
        encoding="utf-8")
    (out / "monitor.md").write_text(_render_monitor_md(outputs), encoding="utf-8")
    return outputs


def _render_monitor_md(outputs: dict[str, Any]) -> str:
    a = outputs["analysis"]
    v = outputs["verdict"]
    cfg = outputs["config"]
    lines: list[str] = []
    add = lines.append
    add("# P4.1 E-group 长稳资源监测报告")
    add("")
    add("- run_id: `%s`；自检: `%s`；采样对象: %s；计划 %s 次 / 实际 %s 次；间隔 %ss；总时长 %ss" % (
        outputs.get("run_id"), outputs.get("self_test"), cfg["processes_authorized"],
        cfg["samples_planned"], cfg["samples_taken"], cfg["interval_s"], a["duration_s"]))
    add("- 判定: **%s**，退出码 **%s**" % (v["status"], v["exit_code"]))
    add("- 规则: %s" % a["rule"])
    add("")
    add("## 长稳指标")
    add("")
    for label, key in (("内存(私有)", "memory"), ("工作集", "working_set"), ("句柄", "handles")):
        w = a[key]
        add("- %s: 可用=%s 首10min中位=%s (n=%s) 末10min中位=%s (n=%s) 增长=%s%% 原因=%s" % (
            label, w.get("available"), w.get("first_median"), w.get("first_n"),
            w.get("last_median"), w.get("last_n"), w.get("growth_pct"), w.get("reason")))
    add("- 趋势: memory=%s handles=%s cpu=%s" % (
        json.dumps(a["trend"]["memory"], sort_keys=True),
        json.dumps(a["trend"]["handles"], sort_keys=True),
        json.dumps(a["trend"]["cpu_percent"], sort_keys=True)))
    add("- 最大积压: %s（可用=%s）；最大帧龄: %s ns（可用=%s）" % (
        a["max_backlog"], a["backlog_available"], a["frame_age_max_ns"], a["frame_age_available"]))
    add("- 崩溃: %s；缺段: %s；缺失/部分样本: %s；异常: %s" % (
        a["crash"], a["gaps_count"], a["missing_or_partial_samples"], len(a["anomalies"])))
    add("- 残留子进程(末样本): %s" % (a["residual_children"] or "无"))
    if a["incidents_available"]:
        add("- 设备重连事件: %s；断网时段: %s" % (len(a["reconnects"]), len(a["offline_periods"])))
        for r in a["reconnects"]:
            add("  - reconnect: %s" % json.dumps(r, sort_keys=True))
        for o in a["offline_periods"]:
            add("  - offline: %s" % json.dumps(o, sort_keys=True))
    else:
        add("- 设备重连/断网: 未提供事件目录（未观测，不作零值推断）")
    add("")
    add("## 异常与缺段")
    add("")
    if not a["anomalies"] and not a["gaps"]:
        add("- 无")
    for an in a["anomalies"][:50]:
        add("- 异常: %s" % json.dumps(an, sort_keys=True))
    for g in a["gaps"]:
        add("- 缺段: %s" % json.dumps(g, sort_keys=True))
    for issue in v["issues"]:
        add("- 问题: %s" % json.dumps(issue, sort_keys=True, ensure_ascii=False))
    add("")
    return "\n".join(lines) + "\n"