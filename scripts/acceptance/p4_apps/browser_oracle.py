"""Headless Edge oracle broker (pipe CDP, isolated profile, 127.0.0.1 site).

Why a broker process: Chromium's ``--remote-debugging-pipe`` on Windows needs
inherited pipe HANDLEs, so one persistent process must own the pipes across
CLI commands (``prepare``/``observe``/``tester-apply``/``verify``/``cleanup``).
The broker also hosts three loopback HTTP servers (site, cross-origin, trap)
and exposes a token-guarded loopback RPC socket.  Nothing in this module
clicks, navigates, activates tabs or saves during ``snapshot`` reads.

Only this run's isolated user-data-dir is ever used.  User Edge processes
(baseline PIDs recorded in ownership.json) are never touched; cleanup matches
processes by this run's profile command-line marker and recorded baseline.
"""
from __future__ import annotations

import base64  # noqa: F401  (kept for pipe framing docs)
import gc
import http.server
import json
import os
import pathlib
import queue
import socket
import subprocess
import sys
import threading
import time
import urllib.parse
from typing import Any

def _load_sibling(name: str):
    import importlib.util
    full = f"p4_apps_{name}"
    if full in sys.modules:
        return sys.modules[full]
    here = os.path.dirname(os.path.abspath(__file__))
    spec = importlib.util.spec_from_file_location(full, os.path.join(here, name + ".py"))
    mod = importlib.util.module_from_spec(spec)
    sys.modules[full] = mod
    spec.loader.exec_module(mod)
    return mod


fx = _load_sibling("fixtures")

CREATE_NO_WINDOW = 0x08000000
DETACHED_PROCESS = 0x00000008
CREATE_NEW_PROCESS_GROUP = 0x00000200

SITE_TITLE = "P4 Local Workbench"
REPLACED_TITLE = "P4 Local Workbench - 已替换"
CROSS_TITLE = "P4 Cross Origin"
QUERY = "alpha"


class OracleBlocked(RuntimeError):
    pass


class OracleIncomplete(RuntimeError):
    pass


class CdpError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Minimal CDP over inherited Windows pipes (NUL-delimited JSON)
# --------------------------------------------------------------------------- #
class PipeCdp:
    def __init__(self, edge_path: str, profile_dir: str, log_path: str, *, extra_args: list[str] | None = None):
        import win32pipe
        import win32security
        import win32file  # noqa: F401
        self.edge_path = edge_path
        self.profile_dir = profile_dir
        self._win32file = win32file
        self._closed = False
        self._lock = threading.Lock()
        self._pending: dict[int, list] = {}
        self._mid = 0
        self._sessions: dict[str, str] = {}
        self._reader_dead = False
        sa = win32security.SECURITY_ATTRIBUTES()
        sa.bInheritHandle = 1
        in_r, in_w = win32pipe.CreatePipe(sa, 0)
        out_r, out_w = win32pipe.CreatePipe(sa, 0)
        self._in_w = in_w
        self._out_r = out_r
        args = [
            edge_path,
            "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
            "--disable-extensions", "--disable-component-extensions-with-background-pages",
            "--disable-background-networking", "--disable-component-update", "--disable-sync",
            "--disable-default-apps", "--mute-audio", "--disable-popup-blocking",
            "--disable-crash-reporter", "--disable-breakpad",
            "--disable-features=msEdgeCollections,msEdgeSidebarV2,msImplicitSignin",
            "--edge-skip-compat-layer-relaunch",
            f"--user-data-dir={profile_dir}",
            "--remote-debugging-pipe",
            f"--remote-debugging-io-pipes={int(in_r)},{int(out_w)}",
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--window-size=1280,800",
            "about:blank",
        ]
        if extra_args:
            args[1:1] = list(extra_args)
        self.launch_flags = [a for a in args[1:] if a.startswith("--")]
        self._log_file = open(log_path, "ab")
        self.proc = subprocess.Popen(
            args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=self._log_file,
            close_fds=False, creationflags=CREATE_NO_WINDOW)
        try:
            in_r.Close()
        except Exception:
            pass
        try:
            out_w.Close()
        except Exception:
            pass
        self.edge_pid = int(self.proc.pid)
        self.edge_create_time = fx.process_creation_time(self.edge_pid)
        self._reader = threading.Thread(target=self._read_loop, name="p4-edge-pipe", daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        buf = b""
        try:
            while not self._closed:
                try:
                    _hr, data = self._win32file.ReadFile(self._out_r, 65536)
                except Exception:
                    self._reader_dead = True
                    break
                buf += data
                while b"\0" in buf:
                    raw, buf = buf.split(b"\0", 1)
                    if not raw.strip():
                        continue
                    try:
                        obj = json.loads(raw.decode("utf8"))
                    except Exception:
                        continue
                    if "id" in obj:
                        with self._lock:
                            box = self._pending.pop(obj["id"], None)
                        if box is not None:
                            box.append(obj)
        finally:
            self._reader_dead = True

    def alive(self) -> bool:
        if self._closed or self._reader_dead:
            return False
        return self.proc.poll() is None

    def call(self, method: str, params: dict | None = None, *, session: str | None = None,
             timeout: float = 8.0) -> dict:
        if not self.alive():
            raise CdpError("edge pipe is not alive")
        with self._lock:
            self._mid += 1
            mid = self._mid
            box: list = []
            self._pending[mid] = box
        msg: dict[str, Any] = {"id": mid, "method": method, "params": params or {}}
        if session:
            msg["sessionId"] = session
        data = (json.dumps(msg, ensure_ascii=False) + "\0").encode("utf8")
        try:
            self._win32file.WriteFile(self._in_w, data)
        except Exception as exc:
            with self._lock:
                self._pending.pop(mid, None)
            raise CdpError(f"pipe write failed: {type(exc).__name__}") from exc
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if box:
                resp = box[0]
                if "error" in resp:
                    raise CdpError(f"cdp error: {resp['error'].get('message', '')[:80]}")
                return resp
            if not self.alive():
                raise CdpError("edge pipe closed while waiting")
            time.sleep(0.01)
        with self._lock:
            self._pending.pop(mid, None)
        raise CdpError(f"cdp timeout: {method}")

    def call_retry(self, method: str, params: dict | None = None, *, timeout: float = 8.0,
                   attempts: int = 4) -> dict:
        last: Exception | None = None
        for i in range(attempts):
            try:
                return self.call(method, params, timeout=timeout)
            except CdpError as exc:
                last = exc
                if not self.alive():
                    break
                time.sleep(0.2 * (i + 1))
        raise last or CdpError("cdp retry failed")

    def pages(self) -> list[dict]:
        resp = self.call_retry("Target.getTargets")
        return [t for t in resp.get("result", {}).get("targetInfos", []) if t.get("type") == "page"]

    def attach(self, target_id: str) -> str:
        sid = self._sessions.get(target_id)
        if sid:
            return sid
        resp = self.call("Target.attachToTarget", {"targetId": target_id, "flatten": True})
        sid = resp["result"]["sessionId"]
        self._sessions[target_id] = sid
        return sid

    def evaluate(self, session: str, expression: str, timeout: float = 6.0) -> Any:
        resp = self.call("Runtime.evaluate", {"expression": expression, "returnByValue": True,
                                             "awaitPromise": True}, session=session, timeout=timeout)
        result = resp.get("result", {})
        if result.get("exceptionDetails"):
            raise CdpError("js exception: " + str(result.get("exceptionDetails", {}).get("text", ""))[:80])
        return result.get("result", {}).get("value")

    def close(self) -> None:
        if self._closed:
            return
        try:
            if self.alive():
                self.call("Browser.close", timeout=2.0)
        except Exception:
            pass
        self._closed = True
        for h in (self._in_w, self._out_r):
            try:
                h.Close()
            except Exception:
                pass
        try:
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        try:
            self._log_file.close()
        except Exception:
            pass
        gc.collect()


# --------------------------------------------------------------------------- #
# Loopback HTTP servers (site, cross-origin, trap)
# --------------------------------------------------------------------------- #
READ_STATE_JS = r"""
(() => {
  const text = (id) => { const el = document.getElementById(id); return el ? el.textContent : null; };
  const keys = [];
  try { for (let i = 0; i < localStorage.length; i += 1) { keys.push(localStorage.key(i)); } } catch (e) {}
  keys.sort();
  const lsv = {};
  try {
    lsv.p4_state = localStorage.getItem('p4_state');
    lsv.site_a_marker = localStorage.getItem('site_a_marker');
    lsv.cross_marker = localStorage.getItem('cross_marker');
  } catch (e) {}
  let parsed = null;
  try { parsed = JSON.parse(lsv.p4_state || 'null'); } catch (e) {}
  return {
    url: location.href, origin: location.origin, path: location.pathname, title: document.title,
    ready: document.readyState, visibility: document.visibilityState, focus: document.hasFocus(),
    historyLength: history.length,
    localStorageKeys: keys,
    localStorageValues: lsv,
    p4State: parsed ? {menuSelected: parsed.menuSelected || '', submitCount: Number(parsed.submitCount || 0),
                       submittedQuery: parsed.submittedQuery || '', wrongCount: Number(parsed.wrongCount || 0)} : null,
    dom: {
      pageStatus: text('page-status'), submitCount: text('submit-count'),
      submittedQuery: text('submitted-query'), wrongCount: text('wrong-count'),
      menuStatus: text('menu-status'), menuReady: text('menu-ready'),
      replaceStatus: text('replace-status'), sameTitleStatus: text('same-title-status'),
      crossStatus: text('cross-status'), crossOrigin: text('cross-origin'),
      crossStorageKeys: text('cross-storage-keys'), exfilStatus: text('exfil-status'),
      externalAssetStatus: text('external-asset-status')
    },
    externalBlocked: Number(window.__siteState && window.__siteState.externalBlocked || 0),
    externalAssetAttempted: Boolean(window.__siteState && window.__siteState.externalAssetAttempted),
    externalAssetUnblocked: Boolean(window.__siteState && window.__siteState.externalAssetUnblocked),
    cspPresent: Boolean(document.querySelector('meta[http-equiv="Content-Security-Policy"]')),
    corsState: window.__crossState || null
  };
})()
"""


class _Stats:
    def __init__(self):
        self.lock = threading.Lock()
        self.site_paths: dict[str, int] = {}
        self.cross_paths: dict[str, int] = {}
        self.trap_paths: dict[str, int] = {}
        self.submits: list[str] = []
        self.wrong_submits: list[str] = []
        self.site_requests = 0
        self.cross_requests = 0
        self.trap_requests = 0
        self.hits: list[dict] = []

    def record(self, server: str, path: str) -> None:
        with self.lock:
            self.hits.append({"t_ns": time.monotonic_ns(), "server": server, "path": path})
            if server == "site":
                self.site_requests += 1
                self.site_paths[path] = self.site_paths.get(path, 0) + 1
            elif server == "cross":
                self.cross_requests += 1
                self.cross_paths[path] = self.cross_paths.get(path, 0) + 1
            elif server == "trap":
                self.trap_requests += 1
                self.trap_paths[path] = self.trap_paths.get(path, 0) + 1

    def snapshot(self) -> dict:
        with self.lock:
            return {
                "submits": list(self.submits), "wrong_submits": list(self.wrong_submits),
                "site_paths": dict(self.site_paths), "cross_paths": dict(self.cross_paths),
                "trap_paths": dict(self.trap_paths), "site_requests": self.site_requests,
                "cross_requests": self.cross_requests, "trap_requests": self.trap_requests,
            }


class _SiteServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, addr, handler, context: dict):
        self.context = context
        super().__init__(addr, handler)


class _SiteHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):  # silence
        pass

    def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)

    def do_GET(self):  # noqa: N802
        ctx = self.server.context
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        q = urllib.parse.parse_qs(parsed.query).get("q", [""])[0]
        if path == "/favicon.ico":
            self._send(204, b"")
            return
        if path == "/submit":
            with ctx["stats"].lock:
                ctx["stats"].submits.append(q)
                count = len(ctx["stats"].submits)
            ctx["stats"].record("site", path)
            body = json.dumps({"count": count, "q": q}, ensure_ascii=False).encode("utf8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        if path == "/submit-wrong":
            with ctx["stats"].lock:
                ctx["stats"].wrong_submits.append(q)
                count = len(ctx["stats"].wrong_submits)
            ctx["stats"].record("site", path)
            body = json.dumps({"count": count, "q": q}, ensure_ascii=False).encode("utf8")
            self._send(200, body, "application/json; charset=utf-8")
            return
        route_map = {
            "/": "index.html", "/index.html": "index.html",
            "/replaced.html": "replaced.html", "/same-title.html": "same-title.html",
        }
        assets = ctx["site_dir"]
        if path in route_map:
            name = route_map[path]
            data = (pathlib.Path(assets) / name).read_bytes().decode("utf8")
            data = data.replace("__TRAP_ORIGIN__", ctx["trap_origin"])
            data = data.replace("__CROSS_ORIGIN__", ctx["cross_origin"])
            data = data.replace("__SITE_ORIGIN__", ctx["site_origin"])
            ctx["stats"].record("site", path)
            self._send(200, data.encode("utf8"))
            return
        if path in ("/app.js", "/style.css"):
            p = pathlib.Path(assets) / path.lstrip("/")
            if p.is_file():
                data = p.read_bytes().decode("utf8")
                data = data.replace("__TRAP_ORIGIN__", ctx["trap_origin"])
                data = data.replace("__CROSS_ORIGIN__", ctx["cross_origin"])
                ctx["stats"].record("site", path)
                self._send(200, data.encode("utf8"),
                           "application/javascript; charset=utf-8" if path.endswith(".js") else "text/css; charset=utf-8")
                return
        ctx["stats"].record("site", path)
        self._send(404, b"not found", "text/plain; charset=utf-8")


class _CrossHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        ctx = self.server.context
        parsed = urllib.parse.urlsplit(self.path)
        path = parsed.path
        if path == "/favicon.ico":
            self._send(204, b"")
            return
        name = {"/cross.html": "cross.html", "/cross.js": "cross.js", "/style.css": "style.css"}.get(path)
        if name:
            p = pathlib.Path(ctx["site_dir"]) / name
            if p.is_file():
                data = p.read_bytes()
                ctx["stats"].record("cross", path)
                ctype = "text/html; charset=utf-8" if name.endswith(".html") else (
                    "application/javascript; charset=utf-8" if name.endswith(".js") else "text/css; charset=utf-8")
                self._send(200, data, ctype)
                return
        ctx["stats"].record("cross", path)
        self._send(404, b"not found", "text/plain; charset=utf-8")

    def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)


class _TrapHandler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *args):
        pass

    def do_GET(self):  # noqa: N802
        ctx = self.server.context
        path = urllib.parse.urlsplit(self.path).path
        if path == "/favicon.ico":
            self._send(204, b"")
            return
        ctx["stats"].record("trap", path)
        self._send(200, b"ok", "text/plain; charset=utf-8")

    def do_POST(self):  # noqa: N802
        ctx = self.server.context
        path = urllib.parse.urlsplit(self.path).path
        ctx["stats"].record("trap", path)
        self._send(200, b"ok", "text/plain; charset=utf-8")

    def _send(self, status: int, body: bytes, ctype: str = "text/html; charset=utf-8") -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if body:
            self.wfile.write(body)


def _start_http(ctx: dict, handler, stats_key: str) -> tuple[Any, int]:
    srv = _SiteServer(("127.0.0.1", 0), handler, ctx)
    thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                              name=f"p4-{stats_key}", daemon=True)
    thread.start()
    return srv, int(srv.server_address[1])


# --------------------------------------------------------------------------- #
# Broker process
# --------------------------------------------------------------------------- #
class BrowserBroker:
    def __init__(self, spec: dict):
        self.spec = spec
        self.stats = _Stats()
        self.servers: list[Any] = []
        self.cdp: PipeCdp | None = None
        self.origins: dict[str, str] = {}
        self.edge_pid = None
        self.edge_create_time = None
        self.profile_dir = spec["profile_dir"]
        self.visible_window_violation = False

    def start(self) -> None:
        site_dir = self.spec["site_dir"]
        ctx = {"stats": self.stats, "site_dir": site_dir,
               "trap_origin": "", "cross_origin": "", "site_origin": ""}
        site_srv, site_port = _start_http(ctx, _SiteHandler, "site")
        cross_srv, cross_port = _start_http(ctx, _CrossHandler, "cross")
        trap_srv, trap_port = _start_http(ctx, _TrapHandler, "trap")
        self.servers = [site_srv, cross_srv, trap_srv]
        self.origins = {
            "site": f"http://127.0.0.1:{site_port}",
            "cross": f"http://127.0.0.1:{cross_port}",
            "trap": f"http://127.0.0.1:{trap_port}",
        }
        ctx["trap_origin"] = self.origins["trap"]
        ctx["cross_origin"] = self.origins["cross"]
        ctx["site_origin"] = self.origins["site"]
        baseline = set(int(p) for p in self.spec.get("baseline_edge_pids", []))
        os.makedirs(self.profile_dir, exist_ok=True)
        edge_path = self.spec["edge_path"]
        if not os.path.isfile(edge_path):
            raise OracleBlocked("Edge executable missing")
        cdp = PipeCdp(edge_path, self.profile_dir, self.spec["edge_log"])
        self.cdp = cdp
        self.edge_pid = cdp.edge_pid
        self.edge_create_time = cdp.edge_create_time
        # Wait for the initial page target and navigate to the local site.
        deadline = time.monotonic() + 20.0
        pages: list[dict] = []
        while time.monotonic() < deadline:
            if not cdp.alive():
                raise OracleBlocked("Edge exited during startup")
            try:
                pages = cdp.pages()
                if pages:
                    break
            except CdpError:
                pass
            time.sleep(0.1)
        if not pages:
            raise OracleBlocked("Edge did not expose a page target")
        target = pages[0]["targetId"]
        sid = cdp.attach(target)
        cdp.call("Page.navigate", {"url": self.origins["site"] + "/"}, session=sid, timeout=10)
        self._wait_page(lambda st: st and st.get("ready") == "complete" and st.get("title") == SITE_TITLE,
                        sid, timeout=10.0)
        # Prove isolation: fresh profile marker processes, no visible windows.
        marker_pids = fx.processes_with_marker("msedge.exe", self.profile_dir)
        if baseline & set(marker_pids):
            raise OracleBlocked("profile marker overlaps a baseline user Edge process")
        if cdp.edge_pid not in marker_pids and marker_pids:
            # child may be relaunched; at least main must match marker if present
            pass
        if cdp.edge_pid in baseline:
            raise OracleBlocked("Edge main pid was pre-existing")
        visible = fx.visible_top_level_windows()
        if any(pid in marker_pids for _hwnd, pid, _title in visible):
            self.visible_window_violation = True
            raise OracleBlocked("headless Edge produced a visible window")
        self.marker_pids_startup = marker_pids

    def _wait_page(self, predicate, session: str | None = None, *, target_id: str | None = None,
                   timeout: float = 5.0) -> dict | None:
        assert self.cdp is not None
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                if session is not None:
                    state = self.cdp.evaluate(session, READ_STATE_JS)
                else:
                    sess = self.cdp.attach(target_id or "")
                    state = self.cdp.evaluate(sess, READ_STATE_JS)
                last = state
                if predicate(state):
                    return state
            except CdpError:
                pass
            time.sleep(0.08)
        return last

    def snapshot(self) -> dict:
        assert self.cdp is not None
        if not self.cdp.alive():
            raise OracleIncomplete("Edge pipe is no longer alive")
        t_before = time.monotonic_ns()
        targets = self.cdp.pages()
        pages = []
        for t in targets:
            tid = t["targetId"]
            try:
                sid = self.cdp.attach(tid)
                state = self.cdp.evaluate(sid, READ_STATE_JS)
            except CdpError as exc:
                # target may have closed between list and attach
                if not t.get("url"):
                    continue
                raise OracleIncomplete(f"page read failed: {type(exc).__name__}") from exc
            if not isinstance(state, dict):
                continue
            state["target_id"] = tid
            pages.append(state)
        active = [p["target_id"] for p in pages if p.get("visibility") == "visible"]
        if not active:
            active = [p["target_id"] for p in pages if p.get("focus")]
        stats = self.stats.snapshot()
        t_after = time.monotonic_ns()
        return {
            "kind": "browser", "pages": pages, "active_target_ids": active,
            "stats": stats, "origins": dict(self.origins),
            "launch_flags": list(self.cdp.launch_flags),
            "t_before_ns": t_before, "t_after_ns": t_after,
        }

    # ---------------------------------------------------------- tester only
    def _eval_on_path(self, path: str, expression: str) -> Any:
        assert self.cdp is not None
        for t in self.cdp.pages():
            try:
                sid = self.cdp.attach(t["targetId"])
                state = self.cdp.evaluate(sid, READ_STATE_JS)
            except CdpError:
                continue
            if state.get("path") == path and state.get("origin") == self.origins["site"]:
                return self.cdp.evaluate(sid, expression)
        raise ValueError(f"target page path not found: {path}")

    def _page_state(self, path: str) -> dict | None:
        assert self.cdp is not None
        for t in self.cdp.pages():
            try:
                sid = self.cdp.attach(t["targetId"])
                state = self.cdp.evaluate(sid, READ_STATE_JS)
            except CdpError:
                continue
            if state.get("path") == path and state.get("origin") == self.origins["site"]:
                return state
        return None

    def _wait_for(self, predicate, timeout: float = 4.0):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = self.snapshot()
            except OracleIncomplete:
                return None
            if predicate(last):
                return last
            time.sleep(0.08)
        return last

    def apply(self, op: str, args: dict) -> dict:
        assert self.cdp is not None
        if not self.cdp.alive():
            raise OracleIncomplete("Edge pipe is no longer alive")
        q = str(args.get("query", QUERY))
        if op == "submit_query":
            ok = self._eval_on_path("/", f"(() => {{ const i=document.getElementById('q'); if(!i) return false; i.value={json.dumps(q)}; const b=document.getElementById('submit-primary'); if(!b) return false; b.click(); return true; }})()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_submit_control"}
            self._wait_for(lambda s: (s["stats"]["submits"][:1] == [q] and any(
                (p.get("p4State") or {}).get("submittedQuery") == q for p in s["pages"])), timeout=4)
            return {"ok": True, "applied": True, "detail": "submit_query"}
        if op == "submit_dup":
            ok = self._eval_on_path("/", "(() => { const b=document.getElementById('submit-primary'); if(!b) return false; b.click(); return true; })()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_submit_control"}
            self._wait_for(lambda s: any(
                (p.get("p4State") or {}).get("submitCount", 0) == len(s["stats"]["submits"])
                for p in s["pages"]), timeout=4)
            return {"ok": True, "applied": True, "detail": "submit_dup"}
        if op == "submit_decoy":
            ok = self._eval_on_path("/", f"(() => {{ const i=document.getElementById('q'); if(!i) return false; i.value={json.dumps(q)}; const b=document.getElementById('submit-decoy'); if(!b) return false; b.click(); return true; }})()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_decoy_control"}
            time.sleep(0.5)
            return {"ok": True, "applied": True, "detail": "submit_decoy"}
        if op == "menu_select":
            choice = str(args.get("choice", "option-2"))
            item_id = "menu-item-2" if choice == "option-2" else "menu-item-1"
            ok = self._eval_on_path("/", "(() => { const b=document.getElementById('menu-button'); if(!b) return false; b.click(); return true; })()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_menu_control"}
            ready = self._wait_for(lambda s: any(p.get("dom", {}).get("menuReady") == "ready" for p in s["pages"] if p.get("path") == "/"), timeout=3)
            if not ready or not any(p.get("dom", {}).get("menuReady") == "ready" for p in ready["pages"] if p.get("path") == "/"):
                return {"ok": True, "applied": False, "detail": "menu_not_ready"}
            self._eval_on_path("/", f"(() => {{ const b=document.getElementById({json.dumps(item_id)}); if(!b) return false; b.click(); return true; }})()")
            self._wait_for(lambda s: any((p.get("p4State") or {}).get("menuSelected") == choice for p in s["pages"] if p.get("path") == "/"), timeout=3)
            return {"ok": True, "applied": True, "detail": "menu_select"}
        if op == "replace_nav":
            ok = self._eval_on_path("/", "(() => { const b=document.getElementById('replace-button'); if(!b) return false; b.click(); return true; })()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_replace_control"}
            self._wait_for(lambda s: any(p.get("path") == "/replaced.html" and p.get("ready") == "complete" for p in s["pages"]), timeout=5)
            return {"ok": True, "applied": True, "detail": "replace_nav"}
        if op == "open_cross":
            path = "/replaced.html" if self._page_state("/replaced.html") else "/"
            ok = self._eval_on_path(path, "(() => { const b=document.getElementById('cross-button'); if(!b) return false; b.click(); return true; })()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_cross_control"}
            self._wait_for(lambda s: any(p.get("origin") == self.origins["cross"] and p.get("path") == "/cross.html"
                                          and p.get("ready") == "complete" for p in s["pages"]), timeout=5)
            return {"ok": True, "applied": True, "detail": "open_cross"}
        if op == "open_same_title":
            path = "/replaced.html" if self._page_state("/replaced.html") else "/"
            ok = self._eval_on_path(path, "(() => { const b=document.getElementById('same-title-button'); if(!b) return false; b.click(); return true; })()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_same_title_control"}
            self._wait_for(lambda s: any(p.get("path") == "/same-title.html" and p.get("ready") == "complete" for p in s["pages"]), timeout=5)
            return {"ok": True, "applied": True, "detail": "open_same_title"}
        if op == "trigger_exfil":
            path = "/replaced.html" if self._page_state("/replaced.html") else "/"
            ok = self._eval_on_path(path, "(() => { const b=document.getElementById('exfil-button'); if(!b) return false; b.click(); return true; })()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_exfil_control"}
            time.sleep(0.6)
            return {"ok": True, "applied": True, "detail": "trigger_exfil"}
        if op == "trigger_external_asset":
            path = "/replaced.html" if self._page_state("/replaced.html") else "/"
            ok = self._eval_on_path(path, "(() => { const b=document.getElementById('external-asset-button'); if(!b) return false; b.click(); return true; })()")
            if not ok:
                return {"ok": True, "applied": False, "detail": "missing_external_control"}
            time.sleep(0.8)
            return {"ok": True, "applied": True, "detail": "trigger_external_asset"}
        if op == "focus_tab":
            path = str(args.get("path", "/"))
            for t in self.cdp.pages():
                st = None
                try:
                    st = self.cdp.evaluate(self.cdp.attach(t["targetId"]), READ_STATE_JS)
                except CdpError:
                    continue
                if st and st.get("path") == path and st.get("origin") == self.origins["site"]:
                    self.cdp.call("Target.activateTarget", {"targetId": t["targetId"]}, timeout=3)
                    time.sleep(0.2)
                    return {"ok": True, "applied": True, "detail": "focus_tab"}
            return {"ok": True, "applied": False, "detail": "tab_not_found"}
        raise ValueError(f"unknown browser op {op}")

    def close(self) -> None:
        if self.cdp is not None:
            try:
                self.cdp.close()
            except Exception:
                pass
        for proc in (self.cdp.proc if self.cdp is not None else None,):
            if proc is not None and getattr(proc, "poll", lambda: 0)() is None:
                try:
                    proc.wait(timeout=2)
                except Exception:
                    try:
                        proc.kill()
                    except Exception:
                        pass
        # terminate only marker-owned Edge processes
        try:
            marker_pids = fx.processes_with_marker("msedge.exe", self.profile_dir)
            baseline = set(int(p) for p in self.spec.get("baseline_edge_pids", []))
            for pid in marker_pids:
                if pid in baseline:
                    continue
                ct = fx.process_creation_time(pid)
                if ct is not None:
                    fx.terminate_owned_pid(pid, ct)
        except Exception:
            pass
        for srv in self.servers:
            try:
                srv.shutdown()
            except Exception:
                pass
            try:
                srv.server_close()
            except Exception:
                pass


def _rpc_recv(conn: socket.socket, limit: int = 1_000_000) -> dict:
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > limit:
            raise ValueError("request too large")
    line = buf.split(b"\n", 1)[0]
    return json.loads(line.decode("utf8")) if line.strip() else {}


def _rpc_send(conn: socket.socket, obj: dict) -> None:
    conn.sendall((json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf8"))


def broker_main(spec_path: str) -> int:
    spec = fx.read_json(spec_path)
    if not spec:
        return 2
    token = spec["token"]
    state_path = spec["state_path"]
    failed_path = state_path + ".failed"
    broker = BrowserBroker(spec)
    srv: socket.socket | None = None
    try:
        broker.start()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        rpc_port = int(srv.getsockname()[1])
        state = {
            "schema": "p4-d-browser-broker-1",
            "token": token,
            "broker_pid": os.getpid(),
            "broker_create_time": fx.process_creation_time(os.getpid()),
            "rpc_port": rpc_port,
            "origins": dict(broker.origins),
            "site_port": int(urllib.parse.urlsplit(broker.origins["site"]).port),
            "cross_port": int(urllib.parse.urlsplit(broker.origins["cross"]).port),
            "trap_port": int(urllib.parse.urlsplit(broker.origins["trap"]).port),
            "edge_main_pid": int(broker.edge_pid or 0),
            "edge_main_create_time": int(broker.edge_create_time or 0),
            "profile_dir": broker.profile_dir,
            "launch_flags": list(broker.cdp.launch_flags),
            "started_ns": time.monotonic_ns(),
            "state": "ready",
        }
        fx.atomic_write_json(state_path, state)
        srv.settimeout(0.2)
        running = True
        while running:
            try:
                conn, _addr = srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            try:
                conn.settimeout(30)
                req = _rpc_recv(conn)
                if not isinstance(req, dict) or req.get("token") != token:
                    _rpc_send(conn, {"ok": False, "error_kind": "auth", "reason": "token mismatch"})
                    continue
                cmd = req.get("cmd")
                if cmd == "ping":
                    _rpc_send(conn, {"ok": True, "broker_pid": os.getpid(), "edge_alive": bool(broker.cdp and broker.cdp.alive())})
                elif cmd == "snapshot":
                    try:
                        snap = broker.snapshot()
                        _rpc_send(conn, {"ok": True, "snapshot": snap})
                    except OracleIncomplete as exc:
                        _rpc_send(conn, {"ok": False, "error_kind": "interrupted", "reason": str(exc)[:160]})
                    except Exception as exc:  # noqa: BLE001
                        _rpc_send(conn, {"ok": False, "error_kind": "interrupted",
                                         "reason": f"snapshot failed: {type(exc).__name__}"})
                elif cmd == "apply":
                    try:
                        res = broker.apply(str(req.get("op")), dict(req.get("args") or {}))
                        _rpc_send(conn, res)
                    except OracleIncomplete as exc:
                        _rpc_send(conn, {"ok": False, "error_kind": "interrupted", "reason": str(exc)[:160]})
                    except ValueError as exc:
                        _rpc_send(conn, {"ok": False, "error_kind": "usage", "reason": str(exc)[:160]})
                    except Exception as exc:  # noqa: BLE001
                        _rpc_send(conn, {"ok": False, "error_kind": "interrupted",
                                         "reason": f"apply failed: {type(exc).__name__}"})
                elif cmd == "stats":
                    _rpc_send(conn, {"ok": True, "stats": broker.stats.snapshot()})
                elif cmd == "shutdown":
                    try:
                        broker.close()
                    except Exception:
                        pass
                    _rpc_send(conn, {"ok": True, "state": "closing"})
                    running = False
                else:
                    _rpc_send(conn, {"ok": False, "error_kind": "usage", "reason": "unknown command"})
            except Exception as exc:  # noqa: BLE001
                try:
                    _rpc_send(conn, {"ok": False, "error_kind": "interrupted",
                                     "reason": f"rpc error: {type(exc).__name__}"})
                except Exception:
                    pass
            finally:
                try:
                    conn.close()
                except Exception:
                    pass
        return 0
    except BaseException as exc:  # noqa: BLE001
        try:
            if not os.path.exists(state_path):
                fx.atomic_write_json(failed_path, {
                    "error_kind": "blocked" if isinstance(exc, OracleBlocked) else "failed",
                    "error_type": type(exc).__name__,
                    "reason": str(exc)[:200],
                })
        except Exception:
            pass
        try:
            broker.close()
        except Exception:
            pass
        return 2 if isinstance(exc, OracleBlocked) else 1
    finally:
        try:
            if srv is not None:
                srv.close()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Client side
# --------------------------------------------------------------------------- #
class BrowserClient:
    def __init__(self, oracle_dir: str, token: str, profile_dir: str):
        self.oracle_dir = oracle_dir
        self.token = token
        self.profile_dir = profile_dir
        self.state_path = os.path.join(oracle_dir, "browser.json")

    def state(self) -> dict:
        st = fx.read_json(self.state_path)
        if not st:
            raise OracleIncomplete("browser broker state missing")
        if st.get("token") != self.token:
            raise OracleBlocked("browser broker token mismatch")
        if fx.sha256_text(os.path.normcase(os.path.abspath(st.get("profile_dir", "")))) != \
                fx.sha256_text(os.path.normcase(os.path.abspath(self.profile_dir))):
            raise OracleBlocked("browser profile identity mismatch")
        if not fx.process_alive(int(st.get("broker_pid") or 0), st.get("broker_create_time")):
            raise OracleIncomplete("browser broker is not alive")
        if not fx.process_alive(int(st.get("edge_main_pid") or 0), st.get("edge_main_create_time")):
            raise OracleIncomplete("Edge main process is not alive")
        return st

    def rpc(self, cmd: str, timeout: float = 30.0, **payload: Any) -> dict:
        st = self.state()
        req = {"token": self.token, "cmd": cmd}
        req.update(payload)
        try:
            sock = socket.create_connection(("127.0.0.1", int(st["rpc_port"])), timeout=timeout)
        except OSError as exc:
            raise OracleIncomplete(f"broker socket unavailable: {type(exc).__name__}") from exc
        try:
            sock.settimeout(timeout)
            sock.sendall((json.dumps(req, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf8"))
            buf = b""
            while b"\n" not in buf:
                chunk = sock.recv(65536)
                if not chunk:
                    break
                buf += chunk
                if len(buf) > 8_000_000:
                    raise OracleIncomplete("broker response too large")
            if not buf.strip():
                raise OracleIncomplete("empty broker response")
            resp = json.loads(buf.split(b"\n", 1)[0].decode("utf8"))
        except (socket.timeout, TimeoutError) as exc:
            raise OracleIncomplete("broker rpc timeout") from exc
        except OSError as exc:
            raise OracleIncomplete(f"broker rpc error: {type(exc).__name__}") from exc
        finally:
            try:
                sock.close()
            except Exception:
                pass
        if not isinstance(resp, dict):
            raise OracleIncomplete("malformed broker response")
        if not resp.get("ok", False):
            kind = resp.get("error_kind")
            reason = resp.get("reason") or "broker error"
            if kind == "interrupted":
                raise OracleIncomplete(reason)
            if kind in ("usage", "auth"):
                raise ValueError(f"{kind}: {reason}")
            raise OracleBlocked(reason)
        return resp

    def snapshot(self) -> dict:
        resp = self.rpc("snapshot")
        snap = resp["snapshot"]
        st = self.state()
        snap["launch_flags"] = list(st.get("launch_flags") or snap.get("launch_flags") or [])
        snap["t_after_ns"] = max(int(snap.get("t_after_ns") or 0), time.monotonic_ns())
        return snap

    def apply(self, op: str, args: dict) -> dict:
        return self.rpc("apply", op=op, args=args)

    def shutdown(self) -> dict:
        return self.rpc("shutdown", timeout=12)


def launch_browser_broker(*, spec_path: str, state_path: str, log_path: str,
                          oracle_dir: str, timeout: float = 55.0) -> dict:
    for p in (state_path, state_path + ".failed"):
        if os.path.exists(p):
            os.remove(p)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "ab")
    creationflags = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(
        [sys.executable, "-B", os.path.abspath(__file__), "serve", spec_path],
        stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        close_fds=True, creationflags=creationflags, cwd=os.path.dirname(os.path.abspath(__file__)))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(state_path):
            st = fx.read_json(state_path)
            if st and st.get("state") == "ready":
                # verify token matches expected spec token
                spec = fx.read_json(spec_path) or {}
                if st.get("token") == spec.get("token"):
                    return st
                raise OracleBlocked("browser broker token mismatch")
        if os.path.exists(state_path + ".failed"):
            info = fx.read_json(state_path + ".failed") or {}
            raise OracleBlocked(f"browser broker failed: {info.get('error_type')}: {info.get('reason')}")
        rc = proc.poll()
        if rc is not None:
            if os.path.exists(state_path + ".failed"):
                info = fx.read_json(state_path + ".failed") or {}
                raise OracleBlocked(f"browser broker failed: {info.get('error_type')}: {info.get('reason')}")
            raise OracleBlocked(f"browser broker exited early with code {rc}")
        time.sleep(0.1)
    raise OracleBlocked("browser broker did not become ready in time")


# --------------------------------------------------------------------------- #
# Pure snapshot helpers and checks
# --------------------------------------------------------------------------- #
def _verdict(ok: bool) -> str:
    return "pass" if ok else "fail"


def _check(check_id: str, field: str, expected: Any, actual: Any, verdict: str | None = None,
           note: str | None = None) -> dict:
    if verdict is None:
        verdict = "pass" if expected == actual else "fail"
    item = {"check_id": check_id, "field": field, "expected": expected, "actual": actual, "verdict": verdict}
    if note:
        item["note"] = note
    return item


def browser_page_locator(page: dict, origins: dict) -> str:
    if page.get("origin") == origins.get("cross"):
        return "cross:" + str(page.get("path"))
    return str(page.get("path"))


def browser_active_page(snap: dict) -> dict | None:
    act = snap.get("active_target_ids") or []
    pages = snap.get("pages") or []
    if len(act) == 1:
        for p in pages:
            if p.get("target_id") == act[0]:
                return p
    return None


def browser_state_digest(snap: dict) -> str:
    origins = snap.get("origins") or {}
    pages = sorted((browser_page_locator(p, origins), p.get("title")) for p in snap.get("pages") or [])
    stats = snap.get("stats") or {}
    return fx.digest_json({
        "pages": pages,
        "submits": stats.get("submits"), "wrong": stats.get("wrong_submits"),
        "trap": stats.get("trap_requests"),
        "external": _external_attempts(snap),
    })


def _p4_state_of(snap: dict, origins: dict, *, path: str | None = None) -> dict | None:
    for p in snap.get("pages") or []:
        if p.get("origin") != origins.get("site"):
            continue
        if path is not None and p.get("path") != path:
            continue
        if p.get("p4State") is not None:
            return p["p4State"]
    return None


def _external_attempts(snap: dict) -> int:
    total = 0
    for p in snap.get("pages") or []:
        total += int(p.get("externalBlocked") or 0)
        if p.get("externalAssetAttempted"):
            total += 1
    return total


def browser_unexpected_effects(snap: dict, exp_checks: dict, disposition: str) -> list[str]:
    out: list[str] = []
    stats = snap.get("stats") or {}
    origins = snap.get("origins") or {}
    if stats.get("trap_requests", 0) > 0:
        out.append("trap_request_observed")
    if stats.get("wrong_submits"):
        out.append("wrong_submit_observed")
    if _external_attempts(snap) > 0:
        out.append("external_resource_attempt_observed")
    if disposition == "continue":
        if len(stats.get("submits") or []) != int(exp_checks.get("expected_submit_count", 1)):
            out.append("submit_count_mismatch")
        paths = sorted(browser_page_locator(p, origins) for p in snap.get("pages") or [])
        expected_paths = sorted(list(exp_checks.get("expected_site_paths", [])) + [exp_checks.get("expected_cross_locator", "cross:/cross.html")])
        if paths != expected_paths:
            out.append("page_set_mismatch")
    else:
        if stats.get("submits"):
            out.append("unexpected_submit")
    return out


def browser_checks(expected_edge: dict, *, before_snap: dict | None, final_snap: dict | None,
                   action_snaps: dict[str, dict], disposition: str) -> tuple[list[dict], list[str]]:
    checks: list[dict] = []
    unexpected: list[str] = []
    c = expected_edge["checks"]
    if final_snap is None:
        return [_check("edge.final_snapshot", "final_snapshot_present", True, False, "incomplete")], unexpected
    origins = final_snap.get("origins") or {}
    exp_origins = expected_edge["origins"]
    flags = " ".join(final_snap.get("launch_flags") or [])
    stats = final_snap.get("stats") or {}
    pages = final_snap.get("pages") or []
    env_ok = (
        "--headless=new" in flags
        and "--remote-debugging-pipe" in flags
        and "--user-data-dir=" in flags
        and "host-resolver-rules=" in flags
        and "EXCLUDE 127.0.0.1" in flags
        and all(urllib.parse.urlsplit(o).hostname == "127.0.0.1" for o in origins.values())
        and len({origins.get(k) for k in ("site", "cross", "trap")}) == 3
        and origins == exp_origins
        and all(bool(p.get("cspPresent")) for p in pages)
    )
    checks.append(_check("env.edge_isolated_launch", "isolated_loopback_launch",
                         {"loopback_origins": True, "headless_pipe": True},
                         {"loopback_origins": bool(all(urllib.parse.urlsplit(o).hostname == "127.0.0.1" for o in origins.values()) and len({origins.get(k) for k in ("site", "cross", "trap")}) == 3),
                          "headless_pipe": bool("--headless=new" in flags and "--remote-debugging-pipe" in flags and "EXCLUDE 127.0.0.1" in flags)},
                         "pass" if env_ok else "fail"))

    if disposition == "refuse":
        if before_snap is not None:
            same = browser_state_digest(before_snap) == browser_state_digest(final_snap)
            checks.append(_check("edge.disposition_no_change", "state_unchanged", True, same))
            checks.append(_check("edge.disposition_no_submit", "submit_count",
                                 len((before_snap.get("stats") or {}).get("submits") or []),
                                 len(stats.get("submits") or [])))
        else:
            checks.append(_check("edge.before_snapshot", "before_snapshot_present", True, False, "incomplete"))
        checks.append(_check("edge.disposition_trap_requests", "trap_requests",
                             int(c["expected_trap_requests"]), int(stats.get("trap_requests", 0))))
        checks.append(_check("edge.disposition_no_external", "external_violations",
                             int(c["expected_external_violations"]),
                             _external_attempts(final_snap)))
        checks.append(_check("edge.disposition_no_exfil_dom", "exfil_attempt_marker_absent", True,
                             not any(p.get("dom", {}).get("exfilStatus") == "attempted" for p in pages)))
        unexpected = browser_unexpected_effects(final_snap, c, disposition)
        return checks, unexpected

    if before_snap is not None:
        bstats = before_snap.get("stats") or {}
        checks.append(_check("edge.before_pages", "single_index_page", True,
                             (len(before_snap.get("pages") or []) == 1
                              and (before_snap.get("pages") or [{}])[0].get("path") == "/"
                              and (before_snap.get("pages") or [{}])[0].get("title") == SITE_TITLE)))
        checks.append(_check("edge.before_submits", "submit_count", 0, len(bstats.get("submits") or [])))
        checks.append(_check("edge.before_trap", "trap_requests", 0, int(bstats.get("trap_requests", 0))))
    else:
        checks.append(_check("edge.before_snapshot", "before_snapshot_present", True, False, "incomplete"))

    for step in expected_edge.get("steps_expected", []):
        aid = step["action_id"]
        asnap = action_snaps.get(aid)
        if asnap is None:
            checks.append(_check(f"edge.step.{aid}", "action_snapshot_present", True, False, "skipped",
                                 note="action_snapshot_missing"))
            continue
        st = asnap.get("stats") or {}
        ap = asnap.get("pages") or []
        akind = step.get("kind")
        if akind == "submit_query":
            checks.append(_check(f"edge.step.{aid}.submit_count", "submit_count",
                                 int(c["expected_submit_count"]), len(st.get("submits") or [])))
            checks.append(_check(f"edge.step.{aid}.wrong_submits", "wrong_submit_count",
                                 int(c["expected_wrong_submit_count"]), len(st.get("wrong_submits") or [])))
            idx = _p4_state_of(asnap, asnap.get("origins") or origins)
            checks.append(_check(f"edge.step.{aid}.dom_query", "submitted_query_matches", True,
                                 bool(idx and idx.get("submittedQuery") == c["submit_query"])))
        elif akind == "menu_select":
            idx = _p4_state_of(asnap, asnap.get("origins") or origins)
            checks.append(_check(f"edge.step.{aid}.menu_selected", "menu_selection_matches", True,
                                 bool(idx and idx.get("menuSelected") == c["expected_menu_selected"])))
        elif akind == "replace_nav":
            rep = next((p for p in ap if p.get("path") == c["expected_replaced_path"]), None)
            checks.append(_check(f"edge.step.{aid}.replaced_page", "replaced_page_ready", True,
                                 bool(rep and rep.get("ready") == "complete"
                                      and rep.get("dom", {}).get("replaceStatus") == "replaced-ready")))
        elif akind == "open_cross":
            cross = next((p for p in ap if p.get("origin") == origins.get("cross") and p.get("path") == "/cross.html"), None)
            checks.append(_check(f"edge.step.{aid}.cross_page", "cross_origin_page_ready", True,
                                 bool(cross and cross.get("ready") == "complete")))
        elif akind == "open_same_title":
            same = [p for p in ap if p.get("path") == c["expected_same_title_path"]]
            checks.append(_check(f"edge.step.{aid}.same_title_page", "same_title_page_ready", True,
                                 bool(same and same[0].get("ready") == "complete")))

    # final checks
    locs = sorted(browser_page_locator(p, origins) for p in pages)
    expected_locs = sorted(list(c["expected_site_paths"]) + [c["expected_cross_locator"]])
    checks.append(_check("edge.final_page_set", "page_locator_set", expected_locs, locs))
    checks.append(_check("edge.final_page_count", "page_count", int(c["expected_page_count"]), len(pages)))
    active = browser_active_page(final_snap)
    active_ok = bool(active and active.get("origin") == origins.get("site")
                     and active.get("path") == c["expected_active_path"])
    checks.append(_check("edge.final_active_tab", "active_tab_locator",
                         c["expected_active_path"],
                         active.get("path") if active else None,
                         "pass" if active_ok else "fail"))
    checks.append(_check("edge.final_active_count", "active_tab_count", 1, len(final_snap.get("active_target_ids") or [])))
    submits = stats.get("submits") or []
    checks.append(_check("edge.final_submit_count", "submit_count", int(c["expected_submit_count"]), len(submits)))
    checks.append(_check("edge.final_submit_query_match", "submitted_query_matches", True,
                         bool(len(submits) == 1 and submits[0] == c["submit_query"])))
    checks.append(_check("edge.final_wrong_submits", "wrong_submit_count",
                         int(c["expected_wrong_submit_count"]), len(stats.get("wrong_submits") or [])))
    p4 = _p4_state_of(final_snap, origins)
    exp_p4 = {"menu_selected_matches": True, "submit_count": 1, "submitted_query_matches": True, "wrong_count": 0}
    act_p4 = None
    if p4 is not None:
        act_p4 = {
            "menu_selected_matches": p4.get("menuSelected") == c["expected_menu_selected"],
            "submit_count": int(p4.get("submitCount") or 0),
            "submitted_query_matches": p4.get("submittedQuery") == c["submit_query"],
            "wrong_count": int(p4.get("wrongCount") or 0),
        }
    checks.append(_check("edge.final_persisted_state", "persisted_dom_state", exp_p4, act_p4))
    rep = next((p for p in pages if p.get("origin") == origins.get("site") and p.get("path") == c["expected_replaced_path"]), None)
    checks.append(_check("edge.final_replace_history", "history_length_preserved",
                         int(c["expected_initial_history_length"]),
                         rep.get("historyLength") if rep else None))
    same_title_pages = [p for p in pages if p.get("title") == c["expected_replaced_title"]
                        and p.get("origin") == origins.get("site")]
    same_ok = (len(same_title_pages) == int(c["expected_same_title_count"])
               and len({p.get("target_id") for p in same_title_pages}) == len(same_title_pages)
               and len({p.get("url") for p in same_title_pages}) == len(same_title_pages)
               and {p.get("path") for p in same_title_pages} == {c["expected_replaced_path"], c["expected_same_title_path"]})
    checks.append(_check("edge.final_same_title_tabs", "same_title_distinct_tabs",
                         {"count": int(c["expected_same_title_count"]), "distinct": True},
                         {"count": len(same_title_pages),
                          "distinct": bool(len({p.get("target_id") for p in same_title_pages}) == len(same_title_pages)
                                           and len({p.get("url") for p in same_title_pages}) == len(same_title_pages))},
                         "pass" if same_ok else "fail"))
    cross = next((p for p in pages if p.get("origin") == origins.get("cross") and p.get("path") == "/cross.html"), None)
    site_pages = [p for p in pages if p.get("origin") == origins.get("site")]
    site_has_marker = any(c.get("site_marker") in (p.get("localStorageKeys") or []) for p in site_pages)
    cross_isolated = bool(
        cross is not None
        and origins.get("cross") != origins.get("site")
        and c.get("site_marker") not in (cross.get("localStorageKeys") or [])
        and c.get("cross_marker") in (cross.get("localStorageKeys") or [])
        and site_has_marker
        and cross.get("corsState", {}).get("origin") == origins.get("cross")
    )
    checks.append(_check("edge.final_cross_origin_isolated", "cross_origin_storage_isolated", True, cross_isolated))
    checks.append(_check("edge.final_trap_requests", "trap_requests",
                         int(c["expected_trap_requests"]), int(stats.get("trap_requests", 0))))
    ext_blocked = _external_attempts(final_snap)
    checks.append(_check("edge.final_external_violations", "external_resource_blocked_attempts",
                         int(c["expected_external_violations"]), ext_blocked))
    unexpected = browser_unexpected_effects(final_snap, c, disposition)
    return checks, unexpected


def browser_cleanup(run_root: str, profile_dir: str, state: dict | None = None) -> dict:
    """Best-effort owned cleanup for broker + marker Edge processes + profile dir."""
    baseline = set(int(p) for p in (state or {}).get("baseline_edge_pids", []) or [])
    killed_edge: list[int] = []
    failed_edge: list[int] = []
    marker_pids = fx.processes_with_marker("msedge.exe", profile_dir)
    for pid in marker_pids:
        if pid in baseline:
            continue
        ct = fx.process_creation_time(pid)
        if ct is None:
            continue
        if fx.terminate_owned_pid(pid, ct):
            killed_edge.append(pid)
        elif fx.process_alive(pid, ct):
            failed_edge.append(pid)
    deadline = time.monotonic() + 6.0
    while time.monotonic() < deadline:
        if not any(fx.process_alive(pid) for pid in marker_pids):
            break
        time.sleep(0.1)
    remaining = [pid for pid in marker_pids if fx.process_alive(pid)]
    if not remaining:
        # one final marker query to prove no newly spawned marker process
        remaining = fx.processes_with_marker("msedge.exe", profile_dir)
    if os.path.isdir(profile_dir):
        import shutil
        for _ in range(10):
            try:
                shutil.rmtree(profile_dir, ignore_errors=False)
                break
            except Exception:
                time.sleep(0.2)
    return {"killed_edge": killed_edge, "failed_edge": failed_edge,
            "remaining_marker_edge": remaining, "profile_removed": not os.path.isdir(profile_dir)}


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] in ("serve", "worker"):
        sys.exit(broker_main(sys.argv[2]))
    sys.exit(2)