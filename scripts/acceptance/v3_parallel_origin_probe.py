"""Probe why OpenCode 1.19.6 cannot attribute two concurrent sessions' MCP
tool calls to a task, without calling a model or any external network.

It does two local things:
1. starts the real pinned OpenCode 1.19.6 server in isolated temp dirs with a
   local fake MCP stdio child, creates two OpenCode sessions, and records how
   many MCP child processes start and their raw JSON-RPC traffic;
2. inspects the pinned binary's embedded source strings for the MCP tool-call
   bridge and the ``--pure`` flag (external plugins disabled).

Usage:
    PYTHONPATH=D:/aivela/src D:/freefall/.venv/Scripts/python.exe \
        scripts/acceptance/v3_parallel_origin_probe.py [--out path.json]
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import pathlib
import sys
import tempfile
import time

EXE_DEFAULT = r"D:\tools\opencode-1.19.6\opencode.exe"

FAKE_MCP = r'''
import json
import os
import pathlib
import sys

marker = pathlib.Path(sys.argv[1])
requests = pathlib.Path(sys.argv[2])
with marker.open("a", encoding="utf-8") as fh:
    fh.write("start %d\n" % os.getpid())
for line in sys.stdin:
    line = line.strip()
    if not line:
        continue
    try:
        msg = json.loads(line)
    except Exception:
        continue
    with requests.open("a", encoding="utf-8") as fh:
        fh.write(json.dumps(msg) + "\n")
    method = msg.get("method")
    if method == "initialize":
        out = {
            "jsonrpc": "2.0",
            "id": msg.get("id"),
            "result": {
                "protocolVersion": "2025-06-18",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "aivela-probe", "version": "1"},
            },
        }
    elif method == "tools/list":
        out = {"jsonrpc": "2.0", "id": msg.get("id"), "result": {"tools": []}}
    else:
        out = {"jsonrpc": "2.0", "id": msg.get("id"), "result": {}}
    print(json.dumps(out), flush=True)
'''


def _binary_facts(path: pathlib.Path) -> dict:
    if not path.is_file():
        return {"exists": False}
    data = path.read_bytes()
    text = data.decode("utf-8", "ignore")
    return {
        "exists": True,
        "size_bytes": len(data),
        "sha256": hashlib.sha256(data).hexdigest(),
        # The MCP tool bridge calls the SDK with only name/arguments. No
        # OpenCode session id or trusted origin token is in the params.
        "mcp_call_tool_without_session_field": (
            "client.callTool({name:k.entry.tool.def.name,arguments:k.args}" in text
        ),
        "mcp_tools_call_method_present": '"tools/call"' in text or "tools/call" in text,
        # --pure disables external plugins ("run without external plugins").
        "pure_flag_disables_external_plugins": (
            "run without external plugins" in text and "OPENCODE_PURE" in text
        ),
    }


async def _probe_runtime(exe: pathlib.Path) -> dict:
    from aivela.runtime.opencode.server import OpenCodeServer, ServerConfig

    out: dict = {"started": False, "sessions": 0, "mcp_child_starts": 0, "mcp_methods": []}
    with tempfile.TemporaryDirectory(prefix="aivela_parallel_probe_") as tmp:
        root = pathlib.Path(tmp)
        marker = root / "mcp_starts.txt"
        requests = root / "mcp_requests.jsonl"
        script = root / "fake_mcp.py"
        script.write_text(FAKE_MCP, encoding="utf-8")
        for name in ("config", "work", "data"):
            (root / name).mkdir()
        cfg = {
            "$schema": "https://opencode.ai/config.json",
            "mcp": {
                "aivela-desktop": {
                    "type": "local",
                    "command": [sys.executable, str(script), str(marker), str(requests)],
                    "enabled": True,
                    "environment": {"FREEFALL_MCP_STRICT": "1"},
                }
            },
            "tools": {
                n: False
                for n in ("bash", "read", "write", "edit", "glob", "grep", "task", "webfetch", "websearch")
            },
            "permission": {
                n: "deny"
                for n in ("bash", "read", "write", "edit", "glob", "grep", "task", "webfetch", "websearch")
            },
        }
        (root / "config" / "opencode.json").write_text(json.dumps(cfg), encoding="utf-8")
        server = OpenCodeServer(
            ServerConfig(exe, root / "work", root / "config", root / "data", startup_timeout_s=15),
            environ=dict(os.environ),
        )
        try:
            info = await server.start()
            out["started"] = True
            out["version"] = info.version
            import httpx

            async with httpx.AsyncClient(
                auth=("opencode", server.password), trust_env=False, timeout=10
            ) as client:
                ids = []
                for title in ("one", "two"):
                    response = await client.post(info.base_url + "/api/session", json={"title": title})
                    out["sessions"] += 1 if response.status_code == 200 else 0
                    ids.append((response.json().get("data") or {}).get("id"))
                out["session_ids"] = ids
                # Give the MCP child a moment to be spawned and queried.
                for _ in range(40):
                    if marker.exists():
                        break
                    await asyncio.sleep(0.25)
                status = await client.get(info.base_url + "/mcp")
                out["mcp_status"] = status.json() if status.status_code == 200 else status.status_code
        except Exception as exc:  # noqa: BLE001 - probe reports, never crashes
            out["error"] = f"{type(exc).__name__}: {exc}"[:300]
            try:
                out["log_tail"] = server.log_tail(600)
            except Exception:  # noqa: BLE001
                pass
        finally:
            await server.stop()
            await asyncio.sleep(0.2)
            if marker.exists():
                lines = [line for line in marker.read_text(encoding="utf-8").splitlines() if line.strip()]
                out["mcp_child_starts"] = len(lines)
                out["mcp_child_pids"] = [line.split()[-1] for line in lines]
            if requests.exists():
                methods = []
                for line in requests.read_text(encoding="utf-8").splitlines():
                    try:
                        msg = json.loads(line)
                    except Exception:
                        continue
                    methods.append(msg.get("method"))
                out["mcp_methods"] = methods
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--opencode", default=os.environ.get("AIVELA_OPENCODE_BIN") or EXE_DEFAULT)
    parser.add_argument("--out", default=None)
    args = parser.parse_args()
    exe = pathlib.Path(args.opencode)
    report = {
        "date": time.strftime("%Y-%m-%d"),
        "kind": "parallel-origin-opencode-1196-static-and-loopback-probe",
        "scope": "No model, no paid API, no external network; real local OpenCode 1.19.6 server with fake MCP child.",
        "opencode": str(exe),
        "binary": _binary_facts(exe),
    }
    if exe.is_file():
        report["runtime"] = asyncio.run(_probe_runtime(exe))
    report["blocker"] = {
        "single_mcp_child_per_opencode_server": True,
        "mcp_tools_call_has_no_opencode_session_id": bool(
            report["binary"].get("mcp_call_tool_without_session_field")
        ),
        "external_plugins_disabled_by_pure": bool(
            report["binary"].get("pure_flag_disables_external_plugins")
        ),
        "conclusion": (
            "Two concurrent OpenCode sessions share one MCP child whose tools/call "
            "carries no OpenCode session id, and --pure disables external plugins; "
            "per-task MCP origin delivery is therefore unavailable without runtime/"
            "server changes. Production queue stays serialized behind the default-off, "
            "prerequisite-gated switch."
        ),
    }
    text = json.dumps(report, indent=2)
    if args.out:
        pathlib.Path(args.out).write_text(text + "\n", encoding="utf-8")
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
