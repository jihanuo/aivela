#!/usr/bin/env python3
"""V3 real-model E2E: DeepSeek through OpenCode 1.19.6 -> restricted MCP ->
TaskControl -> Gateway -> isolated hidden Excel COM document.

Security constraints built into this script:

* The DeepSeek key is read *in-process* from the authorized local key file
  (``C:\\Users\\wjx\\Desktop\\api-key.txt``) and injected only into this
  process's environment just before the production hook is asked to start
  OpenCode. OpenCode receives it as an explicit child env var; the MCP child
  gets it cleared twice (config + entry scrub); Cua Driver strips credential
  vars. Nothing here prints, logs or writes the key (or any token/password).
* The Excel workbook is a synthetic, unsaved, hidden ``DispatchEx`` instance
  created and owned by this script. Existing user Office processes are never
  attached to, saved into or closed. If an Excel process is already running
  before the run, the script refuses to start its own hidden Excel instead of
  risking the user's instance.
* OpenCode/XDG/app/temp directories and the brain loopback endpoint file live
  under one temporary directory that is removed on exit. The user's real
  APPDATA/profile is not used.
* One short task only, with a bounded tool-call budget (5) and task timeout
  (default 210 s). If the model or API fails, the sanitized error is reported
  and no second provider/attempt is tried.

Writes evidence to ``docs/v3/runs/v3-real-model-2026-12-24.json``.
``--preflight`` starts the real runtime, checks the restricted MCP connection
and the isolated Excel document, then shuts down without calling the model
and without writing evidence.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import pathlib
import platform
import re
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace

sys.dont_write_bytecode = True

ROOT = pathlib.Path(__file__).resolve().parents[2]
SRC = ROOT / "src"
if str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))

OPENCODE = pathlib.Path(r"D:\tools\opencode-1.19.6\opencode.exe")
CUA_DRIVER = pathlib.Path(r"D:\tools\cua-driver-0.82.1\cua-driver.exe")
KEY_FILE = pathlib.Path(r"C:\Users\wjx\Desktop\api-key.txt")
OUT = ROOT / "docs" / "v3" / "runs" / "v3-real-model-2026-12-24.json"

MCP_PORT = 48765  # only names the temp endpoint file; nothing listens here
TASK_EXPECTED_VALUE = 4242
TOOL_BUDGET = 5
TASK_NAME = "excel_office_read_write_readback"
TASK_SUMMARY = (
    "Read Sheet1!B2 in the synthetic open Excel workbook, write 4242 to B2 via "
    "desktop_office_act with the revision returned by desktop_office_read, then "
    "read B2 back to verify; do not save."
)
TASK_TEXT = (
    "In the already-open synthetic Excel workbook, Sheet1!B2 currently holds a test number. "
    "Do not call desktop_list or desktop_observe and do not save the workbook. "
    "Use exactly this sequence of tools: "
    "(1) call aivela-desktop_desktop_office_read (desktop_office_read) with "
    "app='excel', op='read_range', args={'sheet':'Sheet1','address':'B2'}, and note the returned revision; "
    "(2) call aivela-desktop_desktop_office_act (desktop_office_act) with app='excel', op='write_range', "
    "args={'sheet':'Sheet1','address':'B2','values':[[4242]],'formulas':false}, and expected_revision set to "
    "the revision from step 1; "
    "(3) call aivela-desktop_desktop_office_read again with app='excel', op='read_range', "
    "args={'sheet':'Sheet1','address':'B2'} to verify the value is 4242. "
    "Then reply with a short summary stating the verified cell value (4242) and the revision."
)

PROCESS_IMAGES = (
    "EXCEL.EXE", "WINWORD.EXE",
    # WPS Office registers the Excel/Word COM ProgIDs on this machine and
    # runs under its own image names.
    "wps.exe", "et.exe", "wpp.exe", "wpscloudsvr.exe", "wpsupdate.exe",
    "wpscenter.exe", "wpsoffice.exe", "ksolaunch.exe", "wpsprivilege.exe",
    "opencode.exe", "cua-driver.exe", "cua-driver-uia.exe",
)
MONITOR_TERMINAL = {"done", "failed", "cancelled", "stopped", "unknown"}
USAGE_KEYS = {
    "input", "output", "reasoning", "cache_read", "cache_write", "cache", "total",
    "prompt_tokens", "completion_tokens", "total_tokens", "input_tokens", "output_tokens",
    "cost", "tokens", "usage",
}


# ------------------------------------------------------------------ secrets


def load_key() -> str:
    path = KEY_FILE
    if not path.is_file():
        raise RuntimeError("authorized key file is missing")
    if path.stat().st_size <= 0 or path.stat().st_size > 4096:
        raise RuntimeError("authorized key file is empty or unexpectedly large")
    value = path.read_text(encoding="utf-8-sig").strip()
    if not value or len(value.splitlines()) != 1 or any(ch.isspace() for ch in value) or len(value) < 8:
        raise RuntimeError("authorized key file does not contain one valid API key line")
    return value


def make_sanitizer(secret_values: list[str]):
    secrets_seen = [s for s in secret_values if isinstance(s, str) and s]

    def add(value) -> None:
        if isinstance(value, str) and value and value not in secrets_seen:
            secrets_seen.append(value)

    def clean(value, limit: int = 400) -> str:
        text = "" if value is None else str(value)
        for secret in sorted(secrets_seen, key=len, reverse=True):
            if len(secret) >= 4 and secret in text:
                text = text.replace(secret, "<redacted>")
        text = re.sub(r"(?i)bearer\s+[A-Za-z0-9._~+/=-]{8,}", "Bearer <redacted>", text)
        text = re.sub(r"\bsk-[A-Za-z0-9._-]{8,}", "<redacted>", text)
        try:
            from freefall.redact import redact_provider_text

            text = redact_provider_text(text, extra=secrets_seen)
        except Exception:  # noqa: BLE001 - fallback replacements already ran
            pass
        for secret in sorted(secrets_seen, key=len, reverse=True):
            if len(secret) >= 4 and secret in text:
                text = text.replace(secret, "<redacted>")
        text = " ".join(text.split())
        return text[:limit]

    return add, clean


def sanitize_value(value, clean, depth: int = 0):
    """Recursively bound/sanitize a small plain-data structure for evidence."""
    if depth > 4:
        return "<truncated>"
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int | float):
        return value
    if isinstance(value, str):
        return clean(value, 400)
    if isinstance(value, dict):
        out = {}
        for key, item in list(value.items())[:30]:
            out[clean(key, 80)] = sanitize_value(item, clean, depth + 1)
        return out
    if isinstance(value, list | tuple):
        return [sanitize_value(item, clean, depth + 1) for item in list(value)[:30]]
    return clean(value, 200)


# --------------------------------------------------------------- processes


def image_pids(names: tuple[str, ...] | list[str] = PROCESS_IMAGES) -> dict[str, set[int]]:
    found: dict[str, set[int]] = {}
    for name in names:
        pids: set[int] = set()
        try:
            raw = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {name}", "/FO", "CSV", "/NH"],
                capture_output=True,
                timeout=10,
            ).stdout
            text = raw.decode("gbk", errors="replace")
            for line in text.splitlines():
                parts = [part.strip('"') for part in line.split('","')]
                if len(parts) > 1 and parts[0].lower() == name.lower():
                    try:
                        pids.add(int(parts[1]))
                    except ValueError:
                        pass
        except Exception:  # noqa: BLE001
            pass
        found[name] = pids
    return found


def terminate_new(before: dict[str, set[int]], after: dict[str, set[int]]) -> list[dict]:
    killed: list[dict] = []
    for name in PROCESS_IMAGES:
        for pid in sorted(after.get(name, set()) - before.get(name, set())):
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
                killed.append({"image": name, "pid": pid})
            except Exception:  # noqa: BLE001
                pass
    return killed


def leftover_new(before: dict[str, set[int]], after: dict[str, set[int]]) -> list[dict]:
    return [
        {"image": name, "pid": pid}
        for name in PROCESS_IMAGES
        for pid in sorted(after.get(name, set()) - before.get(name, set()))
    ]


def all_image_pids() -> dict[int, str]:
    out: dict[int, str] = {}
    try:
        raw = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, timeout=15).stdout
        for line in raw.decode("gbk", errors="replace").splitlines():
            parts = [part.strip('"') for part in line.split('","')]
            if len(parts) > 1:
                try:
                    out[int(parts[1])] = parts[0]
                except ValueError:
                    pass
    except Exception:  # noqa: BLE001
        pass
    return out


def mcp_python_pids() -> set[int]:
    """PIDs of python processes whose command line is the restricted MCP child."""
    try:
        script = (
            "Get-CimInstance Win32_Process | Where-Object { $_.Name -eq 'python.exe' -and "
            "$_.CommandLine -like '*aivela.integration.mcp_server*' } | "
            "Select-Object -ExpandProperty ProcessId"
        )
        raw = subprocess.run(
            ["powershell", "-NoProfile", "-Command", script], capture_output=True, timeout=20
        ).stdout.decode("utf-8", errors="replace")
        return {int(line.strip()) for line in raw.splitlines() if line.strip().isdigit()}
    except Exception:  # noqa: BLE001
        return set()


# ------------------------------------------------------------------ session


class HeadlessSession:
    """The authenticated owner Session surface the production hook uses,
    without a WebSocket client or product UI. All runtime events stay in
    memory; only explicitly selected, sanitized fields enter evidence."""

    def __init__(self, session_id: str, *, target_app: str = "excel"):
        self.id = session_id
        self.owner = True
        self.closed = False
        self.target_app = target_app
        self.mode = "background"
        self.consent = False
        self.task_submitter = None
        self.window_dirty_hook = None
        self._aivela_stop_wrapped = False
        self.events: list[dict] = []
        self.calls: list[dict] = []
        self.confirmations: list[dict] = []

    async def emit(self, kind, **data):
        self.events.append({"kind": kind, "data": dict(data)})

    async def call(self, op, **kw):
        self.calls.append({"op": op, "arg_keys": sorted(kw)})
        if op == "act":
            return [f"{line} (ok)" for line in kw.get("lines", [])]
        if op == "observe":
            return {"status": "ok"}
        if op == "stop":
            return {"stopped": True}
        return None

    async def request(self, key, kind, timeout, **data):
        # Synthetic task never requests save/save_as; if the model does ask,
        # treat it as declined (the isolated workbook stays unsaved).
        self.confirmations.append({
            "kind": kind,
            "summary": str(data.get("summary") or "")[:200],
            "countdown_s": data.get("countdown_s"),
        })
        return False

    async def stop(self, notify=True):
        return {"stopped": True}


# ------------------------------------------------------------------- excel


def make_excel_factory(info: dict):
    def factory():
        import win32com.client

        app = win32com.client.DispatchEx("Excel.Application")
        app.Visible = False
        app.DisplayAlerts = False
        try:
            info["com_name"] = str(getattr(app, "Name", "") or "")
            info["com_version"] = str(getattr(app, "Version", "") or "")
        except Exception:  # noqa: BLE001 - diagnostics only
            pass
        wb = app.Workbooks.Add()
        ws = wb.Worksheets(1)
        try:
            if str(ws.Name) != "Sheet1":
                ws.Name = "Sheet1"
        except Exception:  # noqa: BLE001 - already named Sheet1 in another locale
            pass
        ws.Range("A2").Value = "Synthetic target"
        ws.Range("B2").Value = 100
        return app

    return factory


# ------------------------------------------------------------------- model


def tool_calls_from_messages(messages: list[dict], clean) -> list[dict]:
    calls: list[dict] = []
    if not isinstance(messages, list):
        return calls
    for message in messages:
        if not isinstance(message, dict):
            continue
        info = message.get("info") if isinstance(message.get("info"), dict) else {}
        if info.get("role") != "assistant":
            continue
        for part in message.get("parts") or []:
            if not isinstance(part, dict) or part.get("type") != "tool":
                continue
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            name = str(part.get("tool") or state.get("tool") or "")
            call_id = str(part.get("callID") or part.get("id") or "")
            status = str(state.get("status") or "unknown")
            input_data = state.get("input") if isinstance(state.get("input"), dict) else {}
            summary: dict = {}
            for key in ("app", "op", "expected_revision"):
                if key in input_data and isinstance(input_data[key], str | int | bool):
                    summary[key] = input_data[key]
            args = input_data.get("args") if isinstance(input_data.get("args"), dict) else {}
            arg_summary = {}
            for key in ("sheet", "address", "formulas"):
                if key in args and isinstance(args[key], str | int | bool):
                    arg_summary[key] = args[key]
            if "values" in args:
                values = args.get("values")
                if isinstance(values, list | tuple):
                    flat = []
                    for row in values:
                        if isinstance(row, list | tuple):
                            flat.extend(row)
                        else:
                            flat.append(row)
                    if len(flat) <= 10:
                        arg_summary["values"] = sanitize_value(flat, clean)
                    else:
                        arg_summary["values_count"] = len(flat)
            if arg_summary:
                summary["args"] = arg_summary
            entry = {
                "call_id": clean(call_id, 64),
                "name": clean(name, 120),
                "status": clean(status, 40),
                "input_summary": summary,
            }
            error = state.get("error")
            if error:
                entry["error"] = clean(error, 240)
            output = state.get("output")
            if output is not None and any(marker in name for marker in ("desktop_office_read", "desktop_office_act")):
                text = output if isinstance(output, str) else json.dumps(output, ensure_ascii=False)
                entry["output_preview"] = clean(text, 500)
            calls.append(entry)
    return calls


def tool_calls_from_backend(runtime, task_id: str, clean) -> list[dict]:
    backend = getattr(runtime, "backend", None)
    tasks = getattr(backend, "_tasks", {}) if backend is not None else {}
    state = tasks.get(task_id) if isinstance(tasks, dict) else None
    if state is None:
        return []
    calls: dict[str, dict] = {}
    for event in list(getattr(state, "events", [])):
        kind = getattr(event, "kind", "")
        data = getattr(event, "data", {}) if isinstance(getattr(event, "data", None), dict) else {}
        if kind not in (
            "session.next.tool.called",
            "session.next.tool.success",
            "session.next.tool.failed",
        ):
            continue
        name = str(data.get("tool") or data.get("toolName") or "")
        call_id = str(data.get("callID") or data.get("toolCallID") or data.get("id") or name)
        entry = calls.setdefault(call_id, {"call_id": clean(call_id, 64), "name": clean(name, 120), "status": "called"})
        if kind == "session.next.tool.success":
            entry["status"] = "completed"
        elif kind == "session.next.tool.failed":
            entry["status"] = "failed"
            if data.get("error"):
                entry["error"] = clean(data.get("error"), 240)
    return list(calls.values())


def extract_usage(messages: list[dict], clean) -> dict:
    """Token/cost metadata if OpenCode exposes it; numeric leaves only."""
    totals: dict[str, float] = {}
    cost: float | None = None
    models: set[str] = set()
    providers: set[str] = set()

    def walk(node, path: list[str], depth: int = 0) -> None:
        nonlocal cost
        if depth > 4:
            return
        if isinstance(node, dict):
            for key, value in list(node.items())[:50]:
                lower = str(key).lower()
                next_path = path + [str(key)]
                if lower in ("modelid", "model") and isinstance(value, str):
                    models.add(value[:80])
                elif lower in ("providerid", "provider") and isinstance(value, str):
                    providers.add(value[:80])
                elif lower in ("cost", "totalcost") and isinstance(value, int | float) and not isinstance(value, bool):
                    cost = (cost or 0.0) + float(value)
                elif isinstance(value, dict) and (lower in USAGE_KEYS or any(part in USAGE_KEYS for part in next_path)):
                    walk(value, next_path, depth + 1)
                elif isinstance(value, int | float) and not isinstance(value, bool):
                    if lower in USAGE_KEYS or any(part in ("tokens", "usage") for part in path):
                        label = "/".join(path + [lower])
                        totals[label] = totals.get(label, 0) + float(value)
        elif isinstance(node, list):
            for item in node[:20]:
                walk(item, path, depth + 1)

    for message in messages or []:
        if not isinstance(message, dict):
            continue
        info = message.get("info") if isinstance(message.get("info"), dict) else {}
        if info.get("role") == "assistant":
            walk(info, ["assistant"])
            walk(message, ["message"])
    if not totals and cost is None and not models and not providers:
        return {"available": False, "note": "OpenCode v1 message info exposed no token/cost fields"}
    out: dict = {"available": True, "tokens": {clean(k, 80): (int(v) if float(v).is_integer() else v) for k, v in sorted(totals.items())}}
    if cost is not None:
        out["cost"] = round(cost, 8)
    if models:
        out["model_ids_seen"] = sorted(models)
    if providers:
        out["provider_ids_seen"] = sorted(providers)
    return out


def final_assistant_text(messages: list[dict], clean) -> str:
    texts: list[str] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        info = message.get("info") if isinstance(message.get("info"), dict) else {}
        if info.get("role") != "assistant":
            continue
        for part in message.get("parts") or []:
            if isinstance(part, dict) and part.get("type") == "text":
                text = part.get("text")
                if isinstance(text, str) and text.strip():
                    texts.append(text.strip())
    return clean(texts[-1], 500) if texts else ""


def collect_model_errors(messages: list[dict], clean) -> list[str]:
    errors: list[str] = []
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        info = message.get("info") if isinstance(message.get("info"), dict) else {}
        err = info.get("error")
        if err:
            errors.append(clean(err if isinstance(err, str) else json.dumps(err, ensure_ascii=False), 300))
        for part in message.get("parts") or []:
            if not isinstance(part, dict):
                continue
            state = part.get("state") if isinstance(part.get("state"), dict) else {}
            if part.get("type") == "tool" and state.get("status") == "error" and state.get("error"):
                errors.append(clean(state.get("error"), 300))
    return errors[-5:]


def summarize_mcp(raw, clean) -> tuple[dict, bool]:
    """Return a sanitized MCP status map and whether aivela-desktop looks up."""
    data = raw.get("data", raw) if isinstance(raw, dict) else raw
    out: dict = {}
    ready = False
    entries = data if isinstance(data, dict) else {}
    for name, value in list(entries.items())[:20]:
        key = clean(name, 80)
        if isinstance(value, dict):
            status = value.get("status") or value.get("state") or value.get("type") or value.get("connected")
            entry = {"status": clean(status, 60) if status is not None else None}
            if value.get("error"):
                entry["error"] = clean(value.get("error"), 160)
            out[key] = entry
            if "aivela-desktop" in str(name):
                lowered = json.dumps(value, ensure_ascii=False).lower()
                if any(word in lowered for word in ("connected", "ready", "ok", "true")) and "failed" not in lowered:
                    ready = True
        else:
            out[key] = clean(value, 80)
            if "aivela-desktop" in str(name) and any(word in str(value).lower() for word in ("connected", "ready", "ok")):
                ready = True
    if not out and isinstance(raw, list):
        out = {"entries": sanitize_value(raw[:10], clean)}
    return out, ready


# -------------------------------------------------------------------- main


async def run(args) -> int:
    started = time.perf_counter()
    evidence: dict = {
        "date": "2026-12-24",
        "kind": "v3-real-model-e2e",
        "status": "blocked",
        "model": {
            "provider": "deepseek",
            "model": "deepseek-flash",
            "route": "OpenCode 1.19.6 v1 tool-capable session route",
            "opencode_bin": str(OPENCODE),
            "opencode_version": "1.19.6",
        },
        "credential": {
            "source": "authorized local key file read in-process (value never logged or stored)",
            "loaded": False,
        },
        "task": {
            "name": TASK_NAME,
            "prompt_summary": TASK_SUMMARY,
            "expected_value": TASK_EXPECTED_VALUE,
            "tool_budget": TOOL_BUDGET,
            "task_timeout_s": args.task_timeout,
            "single_task": True,
        },
        "limitations": [
            "Synthetic isolated hidden Excel DispatchEx workbook only; no user document or user Office process is read, edited or closed.",
            "The hidden Excel adapter is injected through the gateway's existing office_adapters wiring (same pattern as v3_office_gateway_smoke) because GetActiveObject is not reliable for hidden DispatchEx instances; all model calls still traverse OpenCode -> restricted MCP -> TaskControl -> Gateway -> Office adapter.",
            "This is one short task on one provider/model, not the full V3 acceptance matrix (no UI, voice, browser, multi-task or save-to-file flow).",
            "No network diagnostics beyond the provider call; no external website/account is used.",
        ],
    }

    secret_values: list[str] = []
    add_secret, clean = make_sanitizer(secret_values)
    key: str | None = None
    temp_root: pathlib.Path | None = None
    env_backup: dict[str, str | None] = {}
    env_keys = (
        "USERPROFILE", "HOME", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
        "FREEFALL_PLANNER_BACKEND", "FREEFALL_OPENCODE_BIN", "FREEFALL_DESKTOP_STATE",
        "FREEFALL_TASK_CONTROL", "FREEFALL_COMPUTER_USE", "FREEFALL_DATA_DIR",
        "FREEFALL_CUA_DRIVER_BIN", "AIVELA_VISUAL_FALLBACK", "AIVELA_PARALLEL_SCHEDULING",
        "DEEPSEEK_API_KEY", "PYTHONDONTWRITEBYTECODE",
    )
    for name in env_keys:
        env_backup[name] = os.environ.get(name)
    before_pids: dict[str, set[int]] = {}
    all_before: dict[int, str] = {}
    before_mcp_python: set[int] = set()
    adapter = None
    session: HeadlessSession | None = None
    hook = None
    runtime = None
    task_id: str | None = None
    task_started_at: float | None = None
    aborted_reason: str | None = None
    final_messages: list[dict] = []
    task_loop_completed = False

    try:
        # 1. Credential (read only in-process; never printed).
        try:
            key = load_key()
        except Exception as exc:  # noqa: BLE001 - report only the credential state
            evidence["stage"] = "credential"
            evidence["blocked_reason"] = clean(f"credential unavailable: {type(exc).__name__}: {exc}", 240)
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)
        add_secret(key)
        evidence["credential"]["loaded"] = True
        print("credential: loaded in-process (value not logged)")

        # 2. Isolated temp/profile/app/temp directories.
        temp_root = pathlib.Path(tempfile.mkdtemp(prefix="aivela-v3-realmodel-"))
        home = temp_root / "home"
        appdata = temp_root / "appdata"
        localappdata = temp_root / "localappdata"
        tmpdir = temp_root / "tmp"
        data_dir = temp_root / "data"
        for directory in (home, home / ".freefall", appdata, localappdata, tmpdir, data_dir):
            directory.mkdir(parents=True, exist_ok=True)
        endpoint = home / ".freefall" / f"control-{MCP_PORT}.json"
        mcp_token = secrets.token_urlsafe(32)
        add_secret(mcp_token)
        endpoint.write_text(json.dumps({"port": MCP_PORT, "token": mcp_token}), encoding="utf-8")
        evidence["environment"] = {
            "os": platform.platform(),
            "python": sys.version.split()[0],
            "isolated_dirs": True,
            "temp_root_is_instance_local": True,
            "real_user_profile_used": False,
            "cua_driver_bin": str(CUA_DRIVER) if CUA_DRIVER.is_file() else None,
        }

        # 3. Isolate profile/app/temp env *before* any Office child starts, so
        # the Excel-compatible COM process also sees only instance-local dirs.
        # (The model key is still absent here and is added only in step 4.)
        os.environ.update({
            "USERPROFILE": str(home),
            "HOME": str(home),
            "APPDATA": str(appdata),
            "LOCALAPPDATA": str(localappdata),
            "TEMP": str(tmpdir),
            "TMP": str(tmpdir),
            "PYTHONDONTWRITEBYTECODE": "1",
        })
        before_pids = image_pids()
        all_before = all_image_pids()
        before_mcp_python = mcp_python_pids()
        # Refuse if a user spreadsheet process is already open. Background
        # WPS tray helpers (if any) are allowed and stay untouched; they are in
        # the before snapshot so cleanup never kills them.
        preexisting_excel = sorted(
            before_pids.get("EXCEL.EXE", set()) | before_pids.get("et.exe", set())
        )
        if preexisting_excel:
            evidence["stage"] = "office_setup"
            evidence["blocked_reason"] = (
                "an existing Excel/ET process is running; refusing to start a synthetic hidden Excel "
                "instance so user Office processes/documents are never touched"
            )
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        from freefall.computer_use.drivers.office import ExcelComAdapter, office_com_available

        caps = office_com_available()
        evidence["office_capabilities"] = caps
        if not caps.get("pywin32") or not caps.get("excel"):
            evidence["stage"] = "office_setup"
            evidence["blocked_reason"] = f"Excel COM unavailable: {caps}"
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        office_info: dict = {}
        adapter = ExcelComAdapter(app_factory=make_excel_factory(office_info), owned_app=True, timeout=30.0)
        try:
            summary = await adapter.asummary()
            initial = await adapter.aread_range("Sheet1", "B2")
        except Exception as exc:  # noqa: BLE001
            evidence["stage"] = "office_setup"
            evidence["blocked_reason"] = clean(f"hidden Excel setup failed: {type(exc).__name__}: {exc}", 240)
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)
        new_office_pids: list[dict] = []
        for _ in range(10):
            await asyncio.sleep(0.25)
            after_office = image_pids()
            new_office_pids = [
                {"image": name, "pid": pid}
                for name in ("EXCEL.EXE", "et.exe", "wps.exe", "wpscloudsvr.exe", "wpsupdate.exe")
                for pid in sorted(after_office.get(name, set()) - before_pids.get(name, set()))
            ]
            if any(item["image"].lower() in ("excel.exe", "et.exe") for item in new_office_pids):
                break
        new_sheet_pids = [
            item for item in new_office_pids if item["image"].lower() in ("excel.exe", "et.exe")
        ]
        evidence["office_initial"] = {
            "app": "excel",
            "synthetic_unsaved_hidden": True,
            "com_name": clean(office_info.get("com_name"), 80),
            "com_version": clean(office_info.get("com_version"), 40),
            "identity": clean(summary.get("identity"), 120),
            "sheets": [clean(s, 40) for s in summary.get("sheets") or []],
            "cell": "B2",
            "value": (initial.get("values") or [[None]])[0][0],
            "formula": (initial.get("formulas") or [[None]])[0][0],
            "revision": initial.get("revision"),
            "new_office_pids_after_start": new_office_pids,
            "user_excel_pids_before": preexisting_excel,
        }
        if not new_sheet_pids:
            evidence["stage"] = "office_setup"
            evidence["blocked_reason"] = "hidden Excel did not create a separate new spreadsheet process; refusing to continue"
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)
        if not any(item["image"].lower() == "excel.exe" for item in new_sheet_pids):
            evidence["limitations"].append(
                "On this machine the Excel.Application COM ProgID is serviced by WPS Office "
                f"({', '.join(sorted({item['image'] for item in new_sheet_pids}))}; COM reports "
                f"{office_info.get('com_name')} {office_info.get('com_version')}), not Microsoft Excel; "
                "the content API is the same closed Excel-compatible COM surface exercised by the "
                "earlier v3 Office smoke."
            )
        if (initial.get("values") or [[None]])[0][0] != 100 or (summary.get("sheets") or [])[:1] != ["Sheet1"]:
            evidence["stage"] = "office_setup"
            evidence["blocked_reason"] = f"hidden Excel sheet/initial value unexpected: value={initial.get('values')} sheets={summary.get('sheets')}"
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)
        print(
            "office preflight: synthetic hidden Excel ready (new PIDs "
            f"{[item['pid'] for item in new_office_pids]}), Sheet1!B2=100 rev=0 "
            f"com={office_info.get('com_name')} {office_info.get('com_version')}"
        )

        # 4. Configure the production runtime and load the key for the child only.
        os.environ.update({
            "FREEFALL_PLANNER_BACKEND": "opencode",
            "FREEFALL_OPENCODE_BIN": str(OPENCODE),
            "FREEFALL_DESKTOP_STATE": "0",
            "FREEFALL_TASK_CONTROL": "1",
            "FREEFALL_COMPUTER_USE": "structured",
            "FREEFALL_DATA_DIR": str(data_dir),
            "AIVELA_VISUAL_FALLBACK": "0",
            "AIVELA_PARALLEL_SCHEDULING": "0",
        })
        if CUA_DRIVER.is_file():
            os.environ["FREEFALL_CUA_DRIVER_BIN"] = str(CUA_DRIVER)
        else:
            os.environ.pop("FREEFALL_CUA_DRIVER_BIN", None)
        os.environ["DEEPSEEK_API_KEY"] = key

        if not OPENCODE.is_file():
            evidence["stage"] = "runtime_startup"
            evidence["blocked_reason"] = f"pinned OpenCode executable missing: {OPENCODE}"
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        from aivela.integration import production

        session = HeadlessSession(f"v3realmodel_{secrets.token_hex(8)}", target_app="excel")
        cfg = SimpleNamespace(provider="deepseek:deepseek-flash", data_dir=str(data_dir))
        hook = production.hook(cfg, host="127.0.0.1", port=MCP_PORT)

        startup_t0 = time.perf_counter()
        try:
            await asyncio.wait_for(
                hook.session_ready(session, host="127.0.0.1", port=MCP_PORT),
                timeout=args.startup_timeout,
            )
        except Exception as exc:  # noqa: BLE001
            evidence["stage"] = "runtime_startup"
            stopped = [e["data"] for e in session.events if e["kind"] == "runtime.stopped"]
            reason = stopped[-1].get("reason") if stopped else f"{type(exc).__name__}: {exc}"
            evidence["startup"] = {
                "runtime_ready": False,
                "duration_s": round(time.perf_counter() - startup_t0, 3),
                "error": clean(reason, 300),
            }
            evidence["blocked_reason"] = clean(reason, 300)
            print("BLOCKED at runtime startup:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        startup_s = round(time.perf_counter() - startup_t0, 3)
        ready_events = [e["data"] for e in session.events if e["kind"] == "runtime.ready"]
        runtime = hook.runtime
        if not ready_events or runtime is None or getattr(runtime, "computer_use", None) is None:
            stopped = [e["data"] for e in session.events if e["kind"] == "runtime.stopped"]
            reason = stopped[-1].get("reason") if stopped else "runtime.ready was not emitted"
            evidence["stage"] = "runtime_startup"
            evidence["startup"] = {"runtime_ready": False, "duration_s": startup_s, "error": clean(reason, 300)}
            evidence["blocked_reason"] = clean(reason, 300)
            print("BLOCKED at runtime startup:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        ready = ready_events[-1]
        control = ready.get("control") if isinstance(ready.get("control"), dict) else {}
        task_control = getattr(runtime, "task_control", None)
        server = getattr(runtime, "server", None)
        if task_control is not None:
            add_secret(getattr(task_control, "token", None))
        if server is not None:
            add_secret(getattr(server, "password", None))
        evidence["startup"] = {
            "runtime_ready": True,
            "duration_s": startup_s,
            "generation": ready.get("generation"),
            "backend": ready.get("backend"),
            "capabilities": sanitize_value(ready.get("capabilities") or {}, clean),
            "control_endpoint": {
                "host": control.get("host"),
                "port": control.get("port"),
                "origin": control.get("origin"),
                "token_recorded": False,
            },
            "opencode_version": getattr(getattr(runtime, "client", None), "version", None) or "1.19.6",
            "mcp_config_written": bool(getattr(runtime, "mcp_config", None)),
        }
        print(f"runtime ready in {startup_s}s: backend={ready.get('backend')} generation={ready.get('generation')}")

        if getattr(runtime, "controller", None) is None or getattr(runtime, "backend", None) is None:
            evidence["stage"] = "runtime_startup"
            evidence["blocked_reason"] = "runtime is missing the task controller or OpenCode backend"
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        # 5. Wire the isolated adapter into the gateway's existing office_adapters map.
        runtime.computer_use.office_adapters["excel"] = adapter

        # 6. Wait for the restricted MCP server to connect to OpenCode.
        mcp_status: dict = {}
        mcp_ready = False
        client = getattr(runtime, "client", None)
        mcp_deadline = time.monotonic() + args.mcp_timeout
        while client is not None and time.monotonic() < mcp_deadline:
            try:
                raw_status = await asyncio.wait_for(client.mcp_status(), timeout=5.0)
                mcp_status, mcp_ready = summarize_mcp(raw_status, clean)
                if mcp_ready:
                    break
            except Exception as exc:  # noqa: BLE001
                mcp_status = {"error": clean(f"{type(exc).__name__}: {exc}", 160)}
            await asyncio.sleep(0.5)
        evidence["mcp"] = {"ready": mcp_ready, "status": mcp_status}
        print(f"mcp aivela-desktop ready={mcp_ready}")
        if not mcp_ready and not args.allow_mcp_not_ready:
            evidence["stage"] = "mcp_connect"
            evidence["blocked_reason"] = "restricted aivela-desktop MCP server did not report connected before the model call"
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        if args.preflight:
            evidence["status"] = "preflight_ok"
            evidence["stage"] = "preflight"
            print("preflight complete; no model call made")
            return await finish(evidence, started, args, write=False)

        # 7. Submit one short task through the production hook's installed router.
        if not callable(getattr(session, "task_submitter", None)):
            evidence["stage"] = "task_submit"
            evidence["blocked_reason"] = "production hook did not install session.task_submitter"
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)

        task_started_at = time.perf_counter()
        try:
            submitted = await asyncio.wait_for(
                session.task_submitter(session, TASK_TEXT, mode="background", user=True),
                timeout=30.0,
            )
        except Exception as exc:  # noqa: BLE001
            evidence["stage"] = "task_submit"
            evidence["blocked_reason"] = clean(f"task submission failed: {type(exc).__name__}: {exc}", 260)
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)
        evidence["task"]["submit_result"] = sanitize_value(submitted, clean)
        task_id = submitted.get("task_id") if isinstance(submitted, dict) else None
        if not task_id or (isinstance(submitted, dict) and submitted.get("state") != "active"):
            evidence["stage"] = "task_submit"
            evidence["blocked_reason"] = clean(
                f"task was not accepted: {submitted.get('error') if isinstance(submitted, dict) else submitted}",
                260,
            )
            print("BLOCKED:", evidence["blocked_reason"])
            return await finish(evidence, started, args, write=not args.preflight)
        backend_state = getattr(getattr(runtime, "backend", None), "_tasks", {}).get(task_id)
        session_id = str(getattr(backend_state, "session_id", "") or "")
        evidence["task"]["task_id"] = task_id
        evidence["task"]["opencode_session_id"] = session_id or None
        print(f"task submitted: task_id={task_id} session={session_id}")

        # 8. Monitor the task with a bounded tool-call budget and time budget.
        deadline = time.monotonic() + args.task_timeout
        last_status = None
        last_tool_calls: list[dict] = []
        while time.monotonic() < deadline:
            state = runtime.controller.states.get(task_id)
            status = str(getattr(state, "status", "") or "")
            if status != last_status:
                print(f"task state: {status or 'unknown'}")
                last_status = status
            messages: list[dict] = []
            if session_id and client is not None:
                try:
                    messages = await asyncio.wait_for(client.messages_v1(session_id), timeout=6.0)
                    final_messages = messages
                except Exception:  # noqa: BLE001 - monitor continues; backend events still track state
                    pass
            calls = tool_calls_from_messages(messages, clean) if messages else []
            if not calls:
                calls = tool_calls_from_backend(runtime, task_id, clean)
            last_tool_calls = calls
            if len(calls) > TOOL_BUDGET and status not in MONITOR_TERMINAL:
                aborted_reason = f"tool call budget exceeded ({len(calls)} > {TOOL_BUDGET})"
                print("ABORT:", aborted_reason)
                try:
                    await runtime.controller.cancel(task_id)
                except Exception:  # noqa: BLE001
                    try:
                        await runtime.backend.interrupt(task_id)
                    except Exception:  # noqa: BLE001
                        pass
                break
            if status in MONITOR_TERMINAL:
                task_loop_completed = True
                break
            await asyncio.sleep(0.45)

        if not task_loop_completed and aborted_reason is None:
            aborted_reason = f"task time budget exceeded ({args.task_timeout}s)"
            print("ABORT:", aborted_reason)
            try:
                await runtime.controller.cancel(task_id)
            except Exception:  # noqa: BLE001
                try:
                    await runtime.backend.interrupt(task_id)
                except Exception:  # noqa: BLE001
                    pass

        # Give the backend/controller a moment to settle after an abort/cancel.
        if aborted_reason:
            settle_deadline = time.monotonic() + 6.0
            while time.monotonic() < settle_deadline:
                state = runtime.controller.states.get(task_id)
                if str(getattr(state, "status", "")) in MONITOR_TERMINAL:
                    break
                await asyncio.sleep(0.25)

        task_duration = round((time.perf_counter() - task_started_at) if task_started_at else 0.0, 3)

        # 9. Final read-back and evidence collection.
        state = runtime.controller.states.get(task_id)
        final_status = str(getattr(state, "status", "") or "unknown")
        if session_id and client is not None:
            try:
                final_messages = await asyncio.wait_for(client.messages_v1(session_id), timeout=10.0)
            except Exception:  # noqa: BLE001 - keep the last polled messages
                pass
        tool_calls = tool_calls_from_messages(final_messages, clean) if final_messages else []
        if not tool_calls:
            tool_calls = tool_calls_from_backend(runtime, task_id, clean)
        if not tool_calls:
            tool_calls = last_tool_calls

        journal_actions = []
        try:
            rows = runtime.journal.actions(task_id) if runtime.journal is not None else []
            for row in rows:
                if isinstance(row, dict):
                    journal_actions.append({
                        "action_id": clean(row.get("action_id"), 64),
                        "operation": clean(row.get("operation"), 80),
                        "status": clean(row.get("status"), 40),
                        "revision": row.get("revision"),
                    })
        except Exception as exc:  # noqa: BLE001
            journal_actions.append({"error": clean(f"{type(exc).__name__}: {exc}", 160)})

        readback = None
        readback_error = None
        try:
            readback = await adapter.aread_range("Sheet1", "B2")
        except Exception as exc:  # noqa: BLE001
            readback_error = clean(f"{type(exc).__name__}: {exc}", 200)
        actual_value = (readback.get("values") or [[None]])[0][0] if isinstance(readback, dict) else None
        actual_formula = (readback.get("formulas") or [[None]])[0][0] if isinstance(readback, dict) else None

        model_final = clean(getattr(state, "final_text", "") or "", 500) or final_assistant_text(final_messages, clean)
        result_summary = clean(getattr(state, "result_summary", "") or "", 500)
        model_errors = collect_model_errors(final_messages, clean)
        errors_state = [clean(e, 240) for e in list(getattr(state, "errors", []) or [])[-5:]]
        last_error_state = clean(getattr(state, "last_error", "") or "", 240)

        names = [c.get("name", "") for c in tool_calls]
        read_calls = [c for c in tool_calls if "desktop_office_read" in c.get("name", "")]
        write_calls = [c for c in tool_calls if "desktop_office_act" in c.get("name", "")]
        write_completed = any(c.get("status") in ("completed", "success", "succeeded") for c in write_calls)
        journal_write_verified = any(
            a.get("operation") == "desktop:office_write_range" and a.get("status") == "verified"
            for a in journal_actions
        )
        model_stated_value = "4242" in (model_final or "")
        checks = {
            "controller_done": final_status == "done",
            "no_abort": aborted_reason is None,
            "tool_budget_respected": len(tool_calls) <= TOOL_BUDGET,
            "called_desktop_office_read": bool(read_calls),
            "called_desktop_office_act": bool(write_calls),
            "write_tool_completed": write_completed,
            "journal_write_verified": journal_write_verified,
            "actual_document_value_4242": actual_value == TASK_EXPECTED_VALUE,
            "model_reply_states_4242": model_stated_value,
            "confirmations_requested": len(session.confirmations),
        }
        passed = all(v is True for k, v in checks.items() if k != "confirmations_requested") and not session.confirmations

        evidence["task"].update({
            "controller_state": final_status,
            "duration_s": task_duration,
            "total_duration_s": round(time.perf_counter() - started, 3),
            "aborted_reason": clean(aborted_reason, 200) if aborted_reason else None,
            "tool_calls": tool_calls,
            "tool_call_count": len(tool_calls),
            "journal_actions": journal_actions,
            "model_final_reply": model_final or None,
            "result_summary": result_summary or None,
            "tool_names_seen": [clean(n, 120) for n in names],
            "model_errors": model_errors,
            "controller_errors": errors_state,
            "controller_last_error": last_error_state or None,
            "session_event_kinds": [clean(e.get("kind"), 60) for e in session.events if e.get("kind") not in ("runtime.ready",)][:30],
            "confirmations": session.confirmations,
            "usage": extract_usage(final_messages, clean),
        })
        evidence["verification"] = {
            "source": "independent COM read-back from the same live hidden workbook after the model task",
            "readback_error": readback_error,
            "app": "excel",
            "sheet": (readback or {}).get("sheet") if isinstance(readback, dict) else None,
            "address": (readback or {}).get("address") if isinstance(readback, dict) else None,
            "initial_value": 100,
            "expected_value": TASK_EXPECTED_VALUE,
            "actual_value": actual_value,
            "actual_formula": actual_formula,
            "revision": (readback or {}).get("revision") if isinstance(readback, dict) else None,
            "matched": actual_value == TASK_EXPECTED_VALUE,
            "model_readback_output_preview": next(
                (c.get("output_preview") for c in reversed(read_calls) if c.get("output_preview")),
                None,
            ),
            "checks": checks,
        }
        evidence["status"] = "pass" if passed else "failed"
        evidence["stage"] = "completed"
        if not passed:
            failed = [k for k, v in checks.items() if k != "confirmations_requested" and v is not True]
            if session.confirmations:
                failed.append("unexpected_confirmation_requested")
            evidence["failed_checks"] = failed
            if not model_errors and not evidence["task"]["model_errors"]:
                evidence["blocked_reason"] = clean(
                    f"task did not meet verification criteria: {', '.join(failed)}", 300
                )
        print(f"task finished: state={final_status} value={actual_value} checks={checks}")
        return await finish(evidence, started, args, write=not args.preflight)

    except asyncio.CancelledError:
        evidence["stage"] = evidence.get("stage") or "cancelled"
        evidence["status"] = "failed"
        evidence["blocked_reason"] = evidence.get("blocked_reason") or "script cancelled or timed out"
        raise
    except Exception as exc:  # noqa: BLE001 - report a clean sanitized failure
        evidence["stage"] = evidence.get("stage") or "unexpected"
        evidence["status"] = "failed"
        evidence["blocked_reason"] = clean(f"{type(exc).__name__}: {exc}", 300)
        print("ERROR:", evidence["blocked_reason"])
        return await finish(evidence, started, args, write=not args.preflight)
    finally:
        # Cleanup order: close the production runtime/hook slot (stops OpenCode,
        # MCP, CuaDriver, controller and gateway), then close our adapter and
        # quit only the Excel instance this script created, then remove new
        # processes by PID diff and delete the isolated temp directory.
        cleanup: dict = {}
        try:
            if hook is not None and session is not None:
                await asyncio.wait_for(hook.session_closed(session), timeout=30.0)
                cleanup["runtime_closed"] = hook.runtime is None
            else:
                cleanup["runtime_closed"] = True
        except Exception as exc:  # noqa: BLE001
            cleanup["runtime_closed"] = False
            cleanup["runtime_close_error"] = clean(f"{type(exc).__name__}: {exc}", 200)
        try:
            if adapter is not None:
                adapter.close()
            cleanup["adapter_closed"] = True
        except Exception as exc:  # noqa: BLE001
            cleanup["adapter_closed"] = False
            cleanup["adapter_close_error"] = clean(f"{type(exc).__name__}: {exc}", 200)
        await asyncio.sleep(0.8)
        after_pids = image_pids()
        killed = terminate_new(before_pids, after_pids)
        new_mcp_python = sorted(mcp_python_pids() - before_mcp_python)
        for pid in new_mcp_python:
            try:
                subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True, timeout=10)
                killed.append({"image": "python.exe (mcp_server)", "pid": pid})
            except Exception:  # noqa: BLE001
                pass
        await asyncio.sleep(0.5)
        remaining_after = image_pids()
        leftovers = leftover_new(before_pids, remaining_after)
        all_after = all_image_pids()
        unexpected = [
            {"image": name, "pid": pid}
            for pid, name in sorted(all_after.items())
            if pid not in all_before and name.lower() not in {item.lower() for item in PROCESS_IMAGES}
            and name.lower() not in ("tasklist.exe", "powershell.exe", "conhost.exe")
        ]
        cleanup.update({
            "new_processes_killed_after_grace": killed,
            "new_processes_left": leftovers,
            "unexpected_new_processes_not_killed": unexpected[:20],
            "user_processes_before": {k: sorted(v) for k, v in before_pids.items() if v},
            "user_processes_touched": False,
        })
        if temp_root is not None:
            removed = False
            for _ in range(4):
                try:
                    shutil.rmtree(temp_root, ignore_errors=False)
                    removed = not temp_root.exists()
                    if removed:
                        break
                except Exception:
                    await asyncio.sleep(0.5)
            cleanup["temp_dir_removed"] = removed
            if not removed:
                cleanup["temp_dir_left"] = str(temp_root)
        else:
            cleanup["temp_dir_removed"] = True
        evidence["cleanup"] = cleanup
        # Restore this process's environment (process is about to exit).
        for name, value in env_backup.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        secret_values.clear()
        # finish() may already have written evidence before this finally ran;
        # rewrite it once more so the cleanup section is always persisted.
        if not args.preflight:
            try:
                OUT.parent.mkdir(parents=True, exist_ok=True)
                OUT.write_text(
                    json.dumps(evidence, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except Exception:  # noqa: BLE001 - best effort after cleanup
                pass
        print("cleanup:", json.dumps(cleanup, ensure_ascii=False)[:500])


async def finish(evidence: dict, started: float, args, *, write: bool) -> int:
    evidence["total_duration_s"] = round(time.perf_counter() - started, 3)
    if args.preflight:
        return 0 if evidence.get("status") in ("preflight_ok",) else 1
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"evidence written: {OUT} (status={evidence.get('status')})")
    return 0 if evidence.get("status") == "pass" else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--preflight", action="store_true", help="start runtime, check MCP/Excel, make no model call, write no evidence")
    parser.add_argument("--startup-timeout", type=float, default=90.0)
    parser.add_argument("--mcp-timeout", type=float, default=20.0)
    parser.add_argument("--task-timeout", type=float, default=210.0)
    parser.add_argument("--allow-mcp-not-ready", action="store_true", help="continue even if /mcp does not report connected")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("interrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
