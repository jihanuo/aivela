"""E03 blank test application (single-instance marker window).

Default mode opens a visible blank window titled ``P4 Blank <token>`` and writes
a first-frame-ready JSON line to the log file.  ``--hidden`` withdraws the
window immediately and exists only for the D group's unauthorized-safe hidden
self-check; production E03 visible runs require an explicit appointment.

A second launch with the same token detects the single-instance mutex and exits
with code 3 after logging a ``duplicate`` line; it never creates a second window.
"""
from __future__ import annotations

import argparse
import ctypes
import json
import os
import sys
import time

ERROR_ALREADY_EXISTS = 183


def log_line(path: str, obj: dict) -> None:
    os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)
    with open(path, "a", encoding="utf8", newline="\n") as fh:
        fh.write(json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n")
        fh.flush()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--token", required=True)
    parser.add_argument("--log", required=True)
    parser.add_argument("--hidden", action="store_true")
    args = parser.parse_args()
    token = args.token
    if not token or any(ch in token for ch in " \t\r\n\\/"):
        return 2
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW.restype = ctypes.c_void_p
    kernel32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    handle = kernel32.CreateMutexW(None, False, f"Local\\P4Blank_{token}")
    already = ctypes.get_last_error() == ERROR_ALREADY_EXISTS
    if already:
        log_line(args.log, {"event": "duplicate", "token": token, "pid": os.getpid(),
                            "t_ns": time.monotonic_ns(), "hidden": bool(args.hidden)})
        return 3

    import tkinter as tk
    root = tk.Tk()
    root.title(f"P4 Blank {token}")
    root.geometry("360x160+80+80")
    label = tk.Label(root, text="P4 空白测试窗口")
    label.pack(expand=True)
    if args.hidden:
        root.withdraw()
    root.update_idletasks()
    root.update()
    t_first = time.monotonic_ns()
    log_line(args.log, {
        "event": "ready", "token": token, "pid": os.getpid(), "t_ns": t_first,
        "title": root.title(), "visible": not args.hidden,
        "winfo_id": int(root.winfo_id()),
    })
    root.after(300, lambda: root.title(f"P4 Blank {token} READY"))
    try:
        root.mainloop()
    finally:
        try:
            root.destroy()
        except Exception:
            pass
    return 0


if __name__ == "__main__":
    sys.exit(main())