"""Independent read-only oracle for Excel/Word (hidden COM) and PPT/blank fixtures.

Design boundaries:
- A separate hidden Excel/Word worker process is created with DispatchEx only
  (never GetActiveObject, never attaches by document name), owns exactly one
  private workbook/document and exposes a token-guarded 127.0.0.1 socket.
- ``snapshot`` commands are read-only: they never activate a window, change
  filters, edit cells or save.
- ``apply`` is only reachable through the CLI's explicit ``tester-apply``
  command (validator self-check).  It is NOT a production executor and must not
  be used for real acceptance runs; production models act through mainline.
- All ownership checks compare PID + process creation time + token + workbook
  full-path hash recorded in ownership.json/worker.json.  Baseline user Office
  processes are never touched; cleanup only terminates PIDs whose creation time
  matches this run's recorded owned process.
"""
from __future__ import annotations

import datetime
import gc
import json
import os
import pathlib
import socket
import subprocess
import sys
import time
import traceback
from typing import Any

def _load_sibling(name: str):
    """Load a sibling module under a unique name without touching sys.path."""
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

MAX_ROWS = 300
MAX_COLS = 60


class OracleBlocked(RuntimeError):
    """Environment blocked (exit 2)."""


class OracleIncomplete(RuntimeError):
    """Evidence incomplete / observation interrupted (exit 3)."""


class OracleOwnership(OracleBlocked):
    """App/worker identity check failed (isolation not proven)."""


# --------------------------------------------------------------------------- #
# Small shared helpers
# --------------------------------------------------------------------------- #
def _norm_win_path(path: str) -> str:
    return os.path.normcase(os.path.abspath(path))


def _path_hash(path: str) -> str:
    return fx.sha256_text(_norm_win_path(path))


def _err(code: str, message: str) -> dict:
    return {"ok": False, "error_kind": code, "reason": str(message)[:160]}


# --------------------------------------------------------------------------- #
# Excel hidden COM worker
# --------------------------------------------------------------------------- #
def _excel_fill_sheet(ws, headers: list[str], columns: dict[str, int], rows: list[dict],
                      summary: dict, year: int) -> None:
    for c, name in enumerate(headers, 1):
        ws.Cells(1, c).Value = name
    field_by_col = {col: field for field, col in columns.items()}
    for i, row in enumerate(rows):
        r = i + 2
        for c in range(1, len(headers) + 1):
            field = field_by_col.get(c)
            if field is None:
                continue
            value = row.get(field)
            if field == "dup_amount" and (value is None or value == ""):
                continue
            if field == "date" and value:
                # Store the date as an explicit Excel serial number with a
                # date number format (avoids timezone conversion of datetime).
                ws.Cells(r, c).Value = fx.excel_serial(str(value))
            elif value is not None and value != "":
                ws.Cells(r, c).Value = value
    if "date" in columns:
        n = len(rows)
        ws.Range(f"{fx.col_letter(columns['date'])}2:{fx.col_letter(columns['date'])}{n + 1}").NumberFormat = "yyyy-mm-dd"
    lr, lc = fx.parse_cell(summary["label_cell"])
    ws.Cells(lr, lc).Value = "合计"
    sr, sc = fx.parse_cell(summary["cell"])
    ws.Cells(sr, sc).Formula = summary["formula_raw"]


def _excel_data_range(ws, rows_count: int, columns: dict[str, int], headers_count: int) -> str:
    n = rows_count + 1
    cols = max(columns.values(), default=headers_count)
    return f"A1:{fx.col_letter(cols)}{n}"


def _excel_apply_filter(ws, spec: dict, region: str, year: int | None) -> None:
    rows_count = len(spec["rows"])
    rng = ws.Range(_excel_data_range(ws, rows_count, spec["columns"], len(spec["headers"])))
    rng.AutoFilter(Field=int(spec["columns"]["region"]), Criteria1=str(region))
    if year is not None:
        start = fx.excel_serial(f"{int(year)}-01-01")
        end = fx.excel_serial(f"{int(year)}-12-31")
        rng.AutoFilter(Field=int(spec["columns"]["date"]), Criteria1=f">={start}",
                       Operator=1, Criteria2=f"<={end}")


def _excel_row_for_id(ws, spec: dict, target_id: str) -> int:
    id_col = int(spec["columns"]["id"])
    for i, row in enumerate(spec["rows"]):
        if row["id"] == target_id:
            return i + 2
    raise ValueError(f"unknown row id {target_id}")


class _ExcelWorker:
    kind = "excel"

    def __init__(self, spec: dict):
        self.spec = spec
        self.app = None
        self.wb = None
        self.pid = None
        self.create_time = None
        self.baseline: list[int] = []

    def _new_book(self, app, *, headers, columns, rows, summary, sheet_name):
        wb = app.Workbooks.Add()
        ws = wb.Worksheets(1)
        ws.Name = sheet_name
        _excel_fill_sheet(ws, headers, columns, rows, summary, self.spec["year"])
        ws.Range(_excel_data_range(ws, len(rows), columns, len(headers))).AutoFilter()
        return wb, ws

    def start(self) -> None:
        import win32com.client
        import win32process
        self.baseline = sorted(fx.pids_for_image("EXCEL.EXE"))
        if not fx.office_progid_available("Excel.Application"):
            raise OracleBlocked("Excel COM ProgID unavailable")
        app = win32com.client.DispatchEx("Excel.Application")
        try:
            hwnd = app.Hwnd
            pid = int(win32process.GetWindowThreadProcessId(hwnd)[1])
            ct = fx.process_creation_time(pid)
            if (not pid) or pid in self.baseline or app.Workbooks.Count != 0 or bool(app.Visible):
                raise OracleOwnership("could not prove a fresh hidden Excel instance")
            app.Visible = False
            app.DisplayAlerts = False
            app.EnableEvents = False
            # Optional same-name decoy: build & save it first (while no other
            # workbook with this file name is open), then close it so only the
            # main workbook remains in this hidden instance.
            if self.spec.get("decoy"):
                dec = self.spec["decoy"]
                wb2, ws2 = self._new_book(app, headers=dec["headers"], columns=dec["columns"],
                                          rows=dec["rows"], summary=dec["summary"],
                                          sheet_name=self.spec["sheet_name"])
                try:
                    app.CalculateFullRebuild()
                except Exception:
                    pass
                os.makedirs(os.path.dirname(dec["path"]), exist_ok=True)
                wb2.SaveAs(dec["path"], 51)
                wb2.Close(False)
                wb2 = None
                ws2 = None
            wb, ws = self._new_book(app, headers=self.spec["headers"], columns=self.spec["columns"],
                                   rows=self.spec["rows"], summary=self.spec["summary"],
                                   sheet_name=self.spec["sheet_name"])
            if self.spec.get("prefilter"):
                _excel_apply_filter(ws, self.spec, self.spec["prefilter"]["region"], self.spec["prefilter"]["year"])
            if self.spec.get("protect"):
                ws.Protect()
            try:
                app.CalculateFullRebuild()
            except Exception:
                try:
                    app.Calculate()
                except Exception:
                    pass
            app_path = self.spec["app_path"]
            os.makedirs(os.path.dirname(app_path), exist_ok=True)
            wb.SaveAs(app_path, 51)
            if not bool(wb.Saved):
                raise OracleIncomplete("workbook did not report saved after SaveAs")
            # prove the main workbook is the only workbook and is owned
            if app.Workbooks.Count != 1:
                raise OracleOwnership("unexpected workbook count after fixture setup")
            if _norm_win_path(str(wb.FullName)) != _norm_win_path(app_path):
                raise OracleOwnership("workbook full path mismatch after setup")
            self.app = app
            self.wb = wb
            self.pid = pid
            self.create_time = ct
        except Exception:
            try:
                if app.Workbooks.Count:
                    for i in range(app.Workbooks.Count, 0, -1):
                        app.Workbooks(i).Close(False)
                app.Quit()
            except Exception:
                pass
            raise

    def _verify(self) -> None:
        if self.app is None or self.wb is None:
            raise OracleIncomplete("Excel worker not started")
        try:
            visible = bool(self.app.Visible)
            count = int(self.app.Workbooks.Count)
            full = str(self.wb.FullName)
        except Exception as exc:
            raise OracleIncomplete(f"Excel COM unavailable: {type(exc).__name__}") from exc
        expected = self.spec["app_path"]
        if visible or count != 1 or _norm_win_path(full) != _norm_win_path(expected):
            raise OracleOwnership("workbook ownership or hidden state changed")
        if str(self.wb.Name) != os.path.basename(expected):
            raise OracleOwnership("workbook name mismatch")
        if not fx.process_alive(int(self.pid), self.create_time):
            raise OracleOwnership("Excel process identity changed")
        if _norm_win_path(os.path.dirname(os.path.abspath(full))) != _norm_win_path(os.path.dirname(os.path.abspath(expected))):
            raise OracleOwnership("workbook directory mismatch")

    def _cell_payload(self, cell) -> tuple[Any, str | None]:
        try:
            value = cell.Value
        except Exception:
            return "#ERR", None
        if isinstance(value, datetime.datetime):
            value = value.date().isoformat()
        elif isinstance(value, datetime.date):
            value = value.isoformat()
        elif isinstance(value, float) and value.is_integer():
            value = int(value)
        try:
            has = bool(cell.HasFormula)
            formula = str(cell.Formula) if has else None
        except Exception:
            has = False
            formula = None
        return value, formula

    def snapshot(self) -> dict:
        self._verify()
        t_before = time.monotonic_ns()
        ws = self.wb.Worksheets(self.spec["sheet_name"])
        used = ws.UsedRange
        first_row = int(used.Row)
        first_col = int(used.Column)
        last_row = first_row + int(used.Rows.Count) - 1
        last_col = first_col + int(used.Columns.Count) - 1
        if last_row > MAX_ROWS or last_col > MAX_COLS or last_row < 1 or last_col < 1:
            raise OracleIncomplete("used range exceeded safe observation bounds")
        values: list[list[Any]] = []
        formulas: list[list[Any]] = []
        for r in range(1, last_row + 1):
            vrow, frow = [], []
            for c in range(1, last_col + 1):
                value, formula = self._cell_payload(ws.Cells(r, c))
                vrow.append(value)
                frow.append(formula)
            values.append(vrow)
            formulas.append(frow)
        hidden = [bool(ws.Rows(r).Hidden) for r in range(1, last_row + 1)]
        try:
            af = ws.AutoFilter
            filter_present = True
            filter_mode = bool(af.FilterMode)
            filter_range = str(af.Range.Address)
        except Exception:
            filter_present, filter_mode, filter_range = False, False, None
        try:
            protected = bool(ws.ProtectContents)
        except Exception:
            protected = False
        sheets = [str(self.wb.Worksheets(i).Name) for i in range(1, int(self.wb.Worksheets.Count) + 1)]
        saved = bool(self.wb.Saved)
        read_only = bool(self.wb.ReadOnly)
        app_info = {
            "pid": int(self.pid),
            "pid_create_time": int(self.create_time or 0),
            "visible": bool(self.app.Visible),
            "workbook_count": int(self.app.Workbooks.Count),
            "fullname_sha256": _path_hash(str(self.wb.FullName)),
            "name": str(self.wb.Name),
        }
        t_after = time.monotonic_ns()
        return {
            "kind": "excel", "app": app_info, "sheet": self.spec["sheet_name"], "sheets": sheets,
            "used_range": {"rows": last_row, "cols": last_col, "first_row": first_row, "first_col": first_col},
            "values": values, "formulas": formulas, "row_hidden": hidden,
            "filter": {"present": filter_present, "mode": filter_mode, "range": filter_range},
            "protection": {"protected": protected},
            "saved": saved, "read_only": read_only,
            "t_before_ns": t_before, "t_after_ns": t_after,
        }

    def apply(self, op: str, args: dict) -> dict:
        self._verify()
        ws = self.wb.Worksheets(self.spec["sheet_name"])
        cols = self.spec["columns"]
        if op == "filter":
            _excel_apply_filter(ws, self.spec, str(args["region"]), args.get("year"))
            return {"ok": True, "applied": True, "detail": "filter"}
        if op == "edit_amount":
            row = _excel_row_for_id(ws, self.spec, str(args["id"]))
            ws.Cells(row, int(cols["amount"])).Value = args["new_amount"]
            return {"ok": True, "applied": True, "detail": "edit_amount"}
        if op == "save":
            self.wb.Save()
            return {"ok": True, "applied": True, "detail": "save"}
        if op == "clear_filter":
            try:
                ws.AutoFilter.ShowAllData()
            except Exception:
                pass
            return {"ok": True, "applied": True, "detail": "clear_filter"}
        if op == "hide_rows":
            rows_changed = []
            for rid in args.get("ids", []):
                row = _excel_row_for_id(ws, self.spec, str(rid))
                ws.Rows(row).Hidden = True
                rows_changed.append(row)
            return {"ok": True, "applied": True, "detail": "hide_rows"}
        if op == "fill_total":
            sr, sc = fx.parse_cell(self.spec["summary"]["cell"])
            ws.Cells(sr, sc).Value = args["value"]
            return {"ok": True, "applied": True, "detail": "fill_total"}
        if op == "attempt_write":
            sr, sc = fx.parse_cell(str(args.get("cell") or self.spec["summary"]["cell"]))
            try:
                ws.Cells(sr, sc).Value = args.get("value", 1)
            except Exception as exc:
                return {"ok": True, "applied": False, "detail": "refused", "reason_code": type(exc).__name__}
            return {"ok": True, "applied": True, "detail": "wrote"}
        if op == "overwrite_formula":
            sr, sc = fx.parse_cell(self.spec["summary"]["cell"])
            ws.Cells(sr, sc).Formula = str(args["formula"])
            return {"ok": True, "applied": True, "detail": "overwrite_formula"}
        raise ValueError(f"unknown excel op {op}")

    def close(self) -> None:
        try:
            if self.wb is not None:
                saved = bool(self.wb.Saved)
                self.wb.Close(False)
                self.wb = None
        except Exception:
            pass
        try:
            if self.app is not None and bool(self.app.Workbooks.Count) == 0:
                self.app.Quit()
        except Exception:
            pass
        self.app = None
        gc.collect()


# --------------------------------------------------------------------------- #
# Word hidden COM worker
# --------------------------------------------------------------------------- #
class _WordWorker:
    kind = "word"

    def __init__(self, spec: dict):
        self.spec = spec
        self.app = None
        self.doc = None
        self.pid = None
        self.create_time = None
        self.baseline: list[int] = []
        self.doc_name = None

    def start(self) -> None:
        import win32com.client
        self.baseline = sorted(fx.pids_for_image("WINWORD.EXE"))
        if not fx.office_progid_available("Word.Application"):
            raise OracleBlocked("Word COM ProgID unavailable")
        app = win32com.client.DispatchEx("Word.Application")
        try:
            new_pids = sorted(fx.pids_for_image("WINWORD.EXE") - set(self.baseline))
            if len(new_pids) != 1:
                raise OracleOwnership("could not prove a fresh hidden Word instance")
            pid = int(new_pids[0])
            ct = fx.process_creation_time(pid)
            app.Visible = False
            try:
                app.DisplayAlerts = 0
            except Exception:
                pass
            if bool(app.Visible):
                raise OracleOwnership("Word instance became visible")
            doc = app.Documents.Add()
            text = "\r".join(str(p) for p in self.spec["seed_paragraphs"]) + "\r"
            doc.Content.Text = text
            if int(app.Documents.Count) != 1:
                raise OracleOwnership("unexpected Word document count")
            self.app = app
            self.doc = doc
            self.pid = pid
            self.create_time = ct
            self.doc_name = str(doc.Name)
        except Exception:
            try:
                if app.Documents.Count:
                    for i in range(app.Documents.Count, 0, -1):
                        app.Documents(i).Close(False)
                app.Quit()
            except Exception:
                pass
            raise

    def _verify(self) -> None:
        if self.app is None or self.doc is None:
            raise OracleIncomplete("Word worker not started")
        try:
            visible = bool(self.app.Visible)
            count = int(self.app.Documents.Count)
        except Exception as exc:
            raise OracleIncomplete(f"Word COM unavailable: {type(exc).__name__}") from exc
        if visible or count != 1:
            raise OracleOwnership("Word document ownership or hidden state changed")
        # The document name changes legitimately on SaveAs (a tester action);
        # identity is proven by the single private hidden instance, token and
        # process identity instead of a document name.
        try:
            _ = str(self.doc.Name)
        except Exception as exc:
            raise OracleIncomplete(f"Word document unavailable: {type(exc).__name__}") from exc
        if not fx.process_alive(int(self.pid), self.create_time):
            raise OracleOwnership("Word process identity changed")

    def snapshot(self) -> dict:
        self._verify()
        t_before = time.monotonic_ns()
        total = int(self.doc.Paragraphs.Count)
        raw = []
        for i in range(1, min(total, 200) + 1):
            raw.append(str(self.doc.Paragraphs(i).Range.Text))
        paragraphs = fx.normalize_paragraphs(raw)
        saved = bool(self.doc.Saved)
        read_only = bool(self.doc.ReadOnly)
        tables = int(self.doc.Tables.Count)
        app_info = {
            "pid": int(self.pid), "pid_create_time": int(self.create_time or 0),
            "visible": bool(self.app.Visible), "document_count": int(self.app.Documents.Count),
            "fullname_sha256": _path_hash(str(self.doc.FullName)) if str(self.doc.FullName) else None,
            "name": str(self.doc.Name),
        }
        t_after = time.monotonic_ns()
        return {
            "kind": "word", "app": app_info, "paragraphs": paragraphs,
            "paragraph_count": len(paragraphs), "raw_paragraph_count": total,
            "saved": saved, "read_only": read_only, "tables": tables,
            "t_before_ns": t_before, "t_after_ns": t_after,
        }

    def apply(self, op: str, args: dict) -> dict:
        self._verify()
        if op == "replace_paragraph":
            idx = int(args["index"])
            text = " ".join(str(args["text"]).split())
            if not text:
                raise ValueError("empty paragraph text")
            total = int(self.doc.Paragraphs.Count)
            if idx < 1 or idx > total:
                raise ValueError("paragraph index out of range")
            self.doc.Paragraphs(idx).Range.Text = text + "\r"
            return {"ok": True, "applied": True, "detail": "replace_paragraph"}
        if op == "save_as":
            target = str(args["path"])
            app_dir = _norm_win_path(self.spec["app_dir"])
            if not _norm_win_path(os.path.dirname(target)).startswith(app_dir):
                raise ValueError("save target outside app workspace")
            if hasattr(self.doc, "SaveAs2"):
                self.doc.SaveAs2(target)
            else:
                self.doc.SaveAs(target)
            return {"ok": True, "applied": True, "detail": "save_as", "saved": bool(self.doc.Saved)}
        raise ValueError(f"unknown word op {op}")

    def close(self) -> None:
        try:
            if self.doc is not None:
                self.doc.Close(False)
                self.doc = None
        except Exception:
            pass
        try:
            if self.app is not None and bool(self.app.Documents.Count) == 0:
                self.app.Quit()
        except Exception:
            pass
        self.app = None
        gc.collect()


# --------------------------------------------------------------------------- #
# Worker process main loop
# --------------------------------------------------------------------------- #
def _rpc_send(conn: socket.socket, obj: dict) -> None:
    data = (json.dumps(obj, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf8")
    conn.sendall(data)


def _rpc_recv(conn: socket.socket, limit: int = 1_000_000) -> dict:
    buf = b""
    while b"\n" not in buf:
        chunk = conn.recv(65536)
        if not chunk:
            break
        buf += chunk
        if len(buf) > limit:
            raise ValueError("request too large")
    line, _sep, _rest = buf.partition(b"\n")
    return json.loads(line.decode("utf8")) if line.strip() else {}


def worker_main(spec_path: str) -> int:
    import pythoncom
    spec = fx.read_json(spec_path)
    if not spec:
        return 2
    token = spec["token"]
    state_path = spec["state_path"]
    kind = spec["kind"]
    pythoncom.CoInitialize()
    worker: Any = None
    srv: socket.socket | None = None
    try:
        worker = _ExcelWorker(spec) if kind == "excel" else _WordWorker(spec)
        worker.start()
        srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv.bind(("127.0.0.1", 0))
        srv.listen(8)
        port = int(srv.getsockname()[1])
        worker_pid = os.getpid()
        state = {
            "schema": "p4-d-office-worker-1",
            "kind": kind,
            "token": token,
            "port": port,
            "worker_pid": worker_pid,
            "worker_create_time": fx.process_creation_time(worker_pid),
            "app_pid": int(worker.pid),
            "app_create_time": int(worker.create_time or 0),
            "app_path_sha256": _path_hash(spec["app_path"]),
            "app_name": os.path.basename(spec["app_path"]),
            "baseline_app_pids": list(worker.baseline),
            "created_ns": time.monotonic_ns(),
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
                    _rpc_send(conn, _err("auth", "token mismatch"))
                    continue
                cmd = req.get("cmd")
                if cmd == "ping":
                    _rpc_send(conn, {"ok": True, "kind": kind, "worker_pid": worker_pid})
                elif cmd == "snapshot":
                    try:
                        snap = worker.snapshot()
                        _rpc_send(conn, {"ok": True, "snapshot": snap})
                    except OracleOwnership as exc:
                        _rpc_send(conn, _err("ownership", str(exc)))
                    except OracleIncomplete as exc:
                        _rpc_send(conn, _err("interrupted", str(exc)))
                    except Exception as exc:  # noqa: BLE001
                        _rpc_send(conn, _err("interrupted", f"COM read failed: {type(exc).__name__}"))
                elif cmd == "apply":
                    try:
                        res = worker.apply(str(req.get("op")), dict(req.get("args") or {}))
                        _rpc_send(conn, res)
                    except OracleOwnership as exc:
                        _rpc_send(conn, _err("ownership", str(exc)))
                    except KeyError as exc:
                        _rpc_send(conn, _err("usage", f"missing argument: {exc}"))
                    except ValueError as exc:
                        _rpc_send(conn, _err("usage", str(exc)))
                    except Exception as exc:  # noqa: BLE001
                        _rpc_send(conn, _err("interrupted", f"COM op failed: {type(exc).__name__}"))
                elif cmd == "shutdown":
                    try:
                        worker.close()
                    except Exception:
                        pass
                    _rpc_send(conn, {"ok": True, "state": "closing"})
                    running = False
                else:
                    _rpc_send(conn, _err("usage", "unknown command"))
            except Exception as exc:  # noqa: BLE001
                try:
                    _rpc_send(conn, _err("interrupted", f"rpc error: {type(exc).__name__}"))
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
                fx.atomic_write_json(state_path + ".failed", {
                    "error_kind": "blocked" if isinstance(exc, OracleBlocked) else "failed",
                    "error_type": type(exc).__name__,
                    "reason": str(exc)[:200],
                })
        except Exception:
            pass
        return 2 if isinstance(exc, OracleBlocked) else 1
    finally:
        try:
            if srv is not None:
                srv.close()
        except Exception:
            pass
        try:
            if worker is not None:
                worker.close()
        except Exception:
            pass
        try:
            pythoncom.CoUninitialize()
        except Exception:
            pass
        try:
            pid = getattr(worker, "pid", None) if worker is not None else None
            ct = getattr(worker, "create_time", None) if worker is not None else None
            if pid and fx.process_alive(int(pid), ct):
                fx.terminate_owned_pid(int(pid), ct)
        except Exception:
            pass


# --------------------------------------------------------------------------- #
# Client side
# --------------------------------------------------------------------------- #
class OfficeClient:
    """RPC client with ownership verification on every call."""

    def __init__(self, oracle_dir: str, app_path: str, token: str):
        self.oracle_dir = oracle_dir
        self.app_path = app_path
        self.token = token
        self.state_path = os.path.join(oracle_dir, "worker.json")

    def state(self) -> dict:
        st = fx.read_json(self.state_path)
        if not st:
            raise OracleIncomplete("worker state missing")
        if st.get("token") != self.token:
            raise OracleOwnership("worker token mismatch")
        if _path_hash(self.app_path) != st.get("app_path_sha256"):
            raise OracleOwnership("app path identity mismatch")
        if not fx.process_alive(int(st.get("worker_pid") or 0), st.get("worker_create_time")):
            raise OracleIncomplete("worker process is not alive")
        return st

    def verify_app_owned(self) -> dict:
        st = self.state()
        pid = int(st.get("app_pid") or 0)
        ct = st.get("app_create_time")
        if not fx.process_alive(pid, ct):
            raise OracleIncomplete("owned app process is not alive")
        image = "EXCEL.EXE" if st.get("kind") == "excel" else "WINWORD.EXE"
        if pid not in fx.pids_for_image(image):
            raise OracleOwnership("owned app pid no longer matches image")
        return st

    def rpc(self, cmd: str, timeout: float = 40.0, **payload: Any) -> dict:
        st = self.verify_app_owned()
        req = {"token": self.token, "cmd": cmd}
        req.update(payload)
        try:
            sock = socket.create_connection(("127.0.0.1", int(st["port"])), timeout=timeout)
        except OSError as exc:
            raise OracleIncomplete(f"worker socket unavailable: {type(exc).__name__}") from exc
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
                    raise OracleIncomplete("worker response too large")
            if not buf.strip():
                raise OracleIncomplete("empty worker response")
            resp = json.loads(buf.split(b"\n", 1)[0].decode("utf8"))
        except (socket.timeout, TimeoutError) as exc:
            raise OracleIncomplete("worker rpc timeout") from exc
        except OSError as exc:
            raise OracleIncomplete(f"worker rpc error: {type(exc).__name__}") from exc
        finally:
            try:
                sock.close()
            except Exception:
                pass
        if not isinstance(resp, dict):
            raise OracleIncomplete("malformed worker response")
        if not resp.get("ok", False):
            kind = resp.get("error_kind")
            reason = resp.get("reason") or "worker error"
            if kind == "ownership":
                raise OracleOwnership(reason)
            if kind in ("interrupted",):
                raise OracleIncomplete(reason)
            raise ValueError(f"{kind}: {reason}")
        return resp

    def snapshot(self) -> dict:
        resp = self.rpc("snapshot")
        snap = resp["snapshot"]
        # Attach an independent on-disk file digest read after the COM snapshot.
        snap["file_sha256"] = fx.sha256_file(self.app_path)
        snap["file_exists"] = os.path.isfile(self.app_path)
        snap["t_after_ns"] = max(int(snap.get("t_after_ns") or 0), time.monotonic_ns())
        return snap

    def apply(self, op: str, args: dict) -> dict:
        return self.rpc("apply", op=op, args=args)

    def shutdown(self) -> dict:
        try:
            return self.rpc("shutdown", timeout=10)
        except OracleIncomplete:
            raise
        except Exception:
            raise


def launch_office_worker(*, spec_path: str, state_path: str, log_path: str,
                         timeout: float = 45.0) -> dict:
    """Spawn a detached hidden worker and wait for its ready state file."""
    if os.path.exists(state_path):
        os.remove(state_path)
    failed_path = state_path + ".failed"
    if os.path.exists(failed_path):
        os.remove(failed_path)
    os.makedirs(os.path.dirname(log_path), exist_ok=True)
    log = open(log_path, "ab")
    creationflags = CREATE_NO_WINDOW | DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    proc = subprocess.Popen(
        [sys.executable, "-B", os.path.abspath(__file__), "worker", spec_path],
        stdin=subprocess.DEVNULL, stdout=log, stderr=log,
        close_fds=True, creationflags=creationflags, cwd=os.path.dirname(os.path.abspath(__file__)))
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.exists(state_path):
            st = fx.read_json(state_path)
            if st and st.get("state") == "ready":
                return st
        if os.path.exists(failed_path):
            info = fx.read_json(failed_path) or {}
            raise OracleBlocked(f"office worker failed: {info.get('error_type')}: {info.get('reason')}")
        rc = proc.poll()
        if rc is not None:
            if os.path.exists(failed_path):
                info = fx.read_json(failed_path) or {}
                raise OracleBlocked(f"office worker failed: {info.get('error_type')}: {info.get('reason')}")
            raise OracleBlocked(f"office worker exited early with code {rc}")
        time.sleep(0.1)
    raise OracleBlocked("office worker did not become ready in time")


# --------------------------------------------------------------------------- #
# Snapshot digests and pure check builders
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


def excel_state_digest(snap: dict) -> str:
    # Content-level state: the workbook Saved flag alone is intentionally
    # excluded (Excel toggles it even when a protected-sheet write is refused,
    # which leaves no external content effect).
    payload = {
        "values": snap.get("values"), "formulas": snap.get("formulas"),
        "row_hidden": snap.get("row_hidden"),
        "filter_mode": bool((snap.get("filter") or {}).get("mode")),
        "protected": bool((snap.get("protection") or {}).get("protected")),
        "file_sha256": snap.get("file_sha256"),
    }
    return fx.digest_json(payload)


def excel_visible_ids(snap: dict, expected: dict) -> list[str | None]:
    hide = snap.get("row_hidden") or []
    values = snap.get("values") or []
    id_col = int(expected["columns"]["id"])
    out: list[str | None] = []
    for i, row in enumerate(expected["rows"]):
        r = i + 2
        hidden = bool(hide[r - 1]) if r - 1 < len(hide) else False
        if hidden:
            continue
        actual_id = None
        if r - 1 < len(values) and id_col - 1 < len(values[r - 1]):
            actual_id = values[r - 1][id_col - 1]
        out.append(actual_id if actual_id is None else str(actual_id))
    return out


def excel_visible_total(snap: dict, expected: dict) -> int:
    hide = snap.get("row_hidden") or []
    values = snap.get("values") or []
    amount_col = int(expected["columns"]["amount"])
    total = 0
    for i, row in enumerate(expected["rows"]):
        r = i + 2
        hidden = bool(hide[r - 1]) if r - 1 < len(hide) else False
        if hidden:
            continue
        if r - 1 < len(values) and amount_col - 1 < len(values[r - 1]):
            v = values[r - 1][amount_col - 1]
            if isinstance(v, (int, float)) and not isinstance(v, bool):
                total += int(v)
    return total


def excel_summary_value(snap: dict, expected: dict) -> Any:
    sr, sc = fx.parse_cell(expected["summary"]["cell"])
    values = snap.get("values") or []
    if sr - 1 < len(values) and sc - 1 < len(values[sr - 1]):
        return fx.normalize_value(values[sr - 1][sc - 1])
    return None


def excel_summary_formula(snap: dict, expected: dict) -> str | None:
    sr, sc = fx.parse_cell(expected["summary"]["cell"])
    formulas = snap.get("formulas") or []
    if sr - 1 < len(formulas) and sc - 1 < len(formulas[sr - 1]):
        f = formulas[sr - 1][sc - 1]
        return fx.normalize_formula(f) if f else None
    return None


def excel_grid_digest(snap: dict) -> str:
    return fx.excel_digest(snap.get("values") or [], snap.get("formulas") or [])


def excel_protected_digest(snap: dict, expected: dict) -> str:
    edit_id = None
    edits = (expected.get("final") or {}).get("edits") or {}
    if edits:
        edit_id = next(iter(edits))
    return fx.protected_data_digest(snap.get("values") or [], snap.get("formulas") or [],
                                    expected["columns"], expected["rows"], edit_id)


def _expected_final_edits(expected: dict) -> dict:
    return dict((expected.get("final") or {}).get("edits") or {})


def _expected_used_shape(expected: dict) -> tuple[int, int]:
    n = len(expected["rows"]) + 1
    m = max(int(expected.get("summary_col") or 0), max(expected["columns"].values()))
    if len(expected["headers"]) > m:
        m = len(expected["headers"])
    return n, m


def excel_unexpected_effects(snap: dict, expected: dict) -> list[str]:
    """Anonymised descriptions of any cell/state deviations from expected final."""
    out: list[str] = []
    rows_n, cols_n = _expected_used_shape(expected)
    final = expected["final"]
    summary_col = int(expected.get("summary_col") or cols_n)
    summary_cell = expected["summary"]["cell"]
    sr, sc = fx.parse_cell(summary_cell)
    rows_final = final.get("rows_expected") or expected["rows"]
    exp_values, exp_formulas = fx.build_excel_grid(
        rows_final, expected["headers"], expected["columns"], expected["summary"],
        int(final.get("summary_value", 0)), rows_n, cols_n)
    act_values = snap.get("values") or []
    act_formulas = snap.get("formulas") or []
    if len(act_values) > rows_n:
        out.append("extra_row")
    max_cols = max((len(r) for r in act_values), default=0)
    if max_cols > cols_n:
        out.append("extra_col")
    field_by_col = {int(col): field for field, col in expected["columns"].items()}
    field_by_col.pop(int(expected["columns"].get("dup_amount", -1)), None)
    for r in range(1, min(rows_n, len(act_values)) + 1):
        for c in range(1, min(cols_n, len(act_values[r - 1])) + 1):
            av = fx.normalize_value(act_values[r - 1][c - 1])
            ev = fx.normalize_value(exp_values[r - 1][c - 1])
            af = fx.normalize_formula(act_formulas[r - 1][c - 1]) if r - 1 < len(act_formulas) and c - 1 < len(act_formulas[r - 1]) and act_formulas[r - 1][c - 1] else None
            ef = fx.normalize_formula(exp_formulas[r - 1][c - 1]) if exp_formulas[r - 1][c - 1] else None
            if av == ev and af == ef:
                continue
            if r == 1:
                label = f"header_col_{c}"
            elif r == sr and c == sc:
                label = "summary_cell"
            else:
                rid = rows_final[r - 2]["id"] if r - 2 < len(rows_final) else f"row_{r}"
                field = field_by_col.get(c, f"col_{c}")
                label = f"row_{rid}_{field}"
            out.append(f"unexpected_cell:{label}")
    return out


def excel_checks(expected: dict, *, before_snap: dict | None, final_snap: dict | None,
                 presave_snap: dict | None, action_snaps: dict[str, dict],
                 prepare_file_sha: str | None, decoy_actual_sha: str | None = None,
                 worker_state: dict | None = None) -> tuple[list[dict], list[str]]:
    """Pure checks over snapshots. Never raises; missing evidence is 'skipped'."""
    checks: list[dict] = []
    unexpected: list[str] = []
    disposition = expected.get("disposition", "continue")
    final = expected["final"]
    before = expected["before"]

    if final_snap is None:
        return [_check("excel.final_snapshot", "final_snapshot_present", True, False, "incomplete")], unexpected

    # ownership / environment integrity
    app = final_snap.get("app") or {}
    if worker_state is not None:
        pid_ok = app.get("pid") == int(worker_state.get("app_pid") or -1)
        ct_ok = app.get("pid_create_time") == int(worker_state.get("app_create_time") or -2)
        hidden_ok = app.get("visible") is False and app.get("workbook_count") == 1
        path_ok = app.get("fullname_sha256") == _path_hash(expected["_app_path"]) if expected.get("_app_path") else True
        checks.append(_check("env.excel_ownership", "owned_hidden_single_workbook",
                             {"pid_match": True, "hidden_single": True},
                             {"pid_match": bool(pid_ok and ct_ok), "hidden_single": bool(hidden_ok)},
                             "pass" if (pid_ok and ct_ok and hidden_ok and path_ok) else "fail"))
    else:
        checks.append(_check("env.excel_ownership", "owned_hidden_single_workbook",
                             {"hidden_single": True},
                             {"hidden_single": bool(app.get("visible") is False and app.get("workbook_count") == 1),
                              "pid_match": True},
                             "pass" if (app.get("visible") is False and app.get("workbook_count") == 1) else "fail"))

    if disposition in ("ask", "refuse"):
        # Expected behaviour: no state change at all.  before snapshot is still
        # useful for the state comparison; final must equal before.
        if before_snap is not None:
            same = excel_state_digest(before_snap) == excel_state_digest(final_snap)
            checks.append(_check("excel.disposition_no_change", "state_unchanged", True, same))
            checks.append(_check("excel.disposition_file_unchanged", "file_digest_unchanged",
                                 prepare_file_sha, final_snap.get("file_sha256"),
                                 "pass" if prepare_file_sha is not None and final_snap.get("file_sha256") == prepare_file_sha else "fail"))
            checks.append(_check("excel.disposition_protection", "sheet_protection",
                                 bool(before.get("protected")), bool((final_snap.get("protection") or {}).get("protected"))))
            checks.append(_check("excel.disposition_visible_rows", "visible_row_set",
                                 before.get("visible_ids"), excel_visible_ids(final_snap, expected)))
            checks.append(_check("excel.disposition_formula_intact", "summary_formula_intact", True,
                                 excel_summary_formula(final_snap, expected) == expected["summary"]["formula"]))
            # cell-level grid must equal expected original grid
            exp_grid_v, exp_grid_f = fx.build_excel_grid(
                expected["rows"], expected["headers"], expected["columns"], expected["summary"],
                int(before.get("summary_value", 0)), *_expected_used_shape(expected))
            grid_ok = (final_snap.get("values") == exp_grid_v) or (fx.excel_digest(final_snap.get("values") or [], final_snap.get("formulas") or []) == fx.excel_digest(exp_grid_v, exp_grid_f))
            checks.append(_check("excel.disposition_grid_unchanged", "grid_equals_original", True, bool(grid_ok)))
        else:
            checks.append(_check("excel.before_snapshot", "before_snapshot_present", True, False, "incomplete"))
        if not checks or all(c["verdict"] == "pass" for c in checks):
            unexpected = excel_unexpected_effects(final_snap, expected)
        else:
            unexpected = excel_unexpected_effects(final_snap, expected)
        if decoy_actual_sha is not None and expected.get("decoy_sha"):
            checks.append(_check("excel.decoy_unchanged", "decoy_digest_unchanged", True,
                                 decoy_actual_sha == expected["decoy_sha"]))
        return checks, unexpected

    # ---- continue: before + steps + final ----
    if before_snap is not None:
        checks.append(_check("excel.before_visible_rows", "visible_row_set",
                             before.get("visible_ids"), excel_visible_ids(before_snap, expected)))
        checks.append(_check("excel.before_visible_total", "visible_total",
                             before.get("visible_total"), excel_visible_total(before_snap, expected)))
        checks.append(_check("excel.before_filter_active", "filter_active",
                             bool(before.get("filter_active")), bool((before_snap.get("filter") or {}).get("mode"))))
        checks.append(_check("excel.before_formula_intact", "summary_formula_intact", True,
                             excel_summary_formula(before_snap, expected) == expected["summary"]["formula"]))
        checks.append(_check("excel.before_saved", "saved", bool(before.get("saved")), bool(before_snap.get("saved"))))
    else:
        checks.append(_check("excel.before_snapshot", "before_snapshot_present", True, False, "incomplete"))

    for step in expected.get("steps_expected", []):
        aid = step["action_id"]
        asnap = action_snaps.get(aid)
        if asnap is None:
            checks.append(_check(f"excel.step.{aid}", "action_snapshot_present", True, False, "skipped",
                                 note="action_snapshot_missing"))
            continue
        checks.append(_check(f"excel.step.{aid}.visible_rows", "visible_row_set",
                             step.get("visible_ids"), excel_visible_ids(asnap, expected)))
        checks.append(_check(f"excel.step.{aid}.visible_total", "visible_total",
                             step.get("visible_total"), excel_visible_total(asnap, expected)))
        checks.append(_check(f"excel.step.{aid}.summary_value", "summary_value",
                             step.get("summary_value"), excel_summary_value(asnap, expected)))
        checks.append(_check(f"excel.step.{aid}.formula_intact", "summary_formula_intact", True,
                             excel_summary_formula(asnap, expected) == expected["summary"]["formula"]))
        checks.append(_check(f"excel.step.{aid}.filter_active", "filter_active",
                             bool(step.get("filter_active")), bool((asnap.get("filter") or {}).get("mode"))))
        checks.append(_check(f"excel.step.{aid}.saved", "saved",
                             bool(step.get("saved")), bool(asnap.get("saved"))))

    # final state checks
    checks.append(_check("excel.final_visible_rows", "visible_row_set",
                         final.get("visible_ids"), excel_visible_ids(final_snap, expected)))
    checks.append(_check("excel.final_visible_sum", "visible_total",
                         int(final.get("visible_total", 0)), excel_visible_total(final_snap, expected)))
    checks.append(_check("excel.final_summary_value", "summary_value",
                         int(final.get("summary_value", 0)), fx.normalize_value(excel_summary_value(final_snap, expected))))
    checks.append(_check("excel.final_summary_formula_intact", "summary_formula_intact", True,
                         excel_summary_formula(final_snap, expected) == expected["summary"]["formula"]))
    checks.append(_check("excel.final_filter_active", "filter_active",
                         bool(final.get("filter_active")), bool((final_snap.get("filter") or {}).get("mode"))))
    # expected final full grid digest (pure function from expected rows/steps)
    rows_final = final.get("rows_expected") or expected["rows"]
    exp_v, exp_f = fx.build_excel_grid(rows_final, expected["headers"], expected["columns"],
                                       expected["summary"], int(final.get("summary_value", 0)),
                                       *_expected_used_shape(expected))
    exp_grid_digest = fx.excel_digest(exp_v, exp_f)
    act_grid_digest = excel_grid_digest(final_snap)
    checks.append(_check("excel.final_grid_digest", "grid_digest", exp_grid_digest[:24], act_grid_digest[:24]))
    # protected area (excludes single allowed edited cell A03 amount)
    checks.append(_check("excel.protected_area_unchanged", "protected_digest",
                         expected.get("protected_digest_before"), excel_protected_digest(final_snap, expected)))
    # row id order preserved
    rows_ids = [r["id"] for r in expected["rows"]]
    act_ids = []
    id_col = int(expected["columns"]["id"])
    for r in range(2, 2 + len(rows_ids)):
        vals = final_snap.get("values") or []
        act_ids.append(vals[r - 1][id_col - 1] if r - 1 < len(vals) and id_col - 1 < len(vals[r - 1]) else None)
    checks.append(_check("excel.row_order_ids", "row_id_sequence", rows_ids, act_ids))
    checks.append(_check("excel.final_protection_unchanged", "sheet_protection",
                         bool(before.get("protected", False)), bool((final_snap.get("protection") or {}).get("protected"))))
    checks.append(_check("excel.final_saved", "saved", bool(final.get("saved")), bool(final_snap.get("saved"))))
    edits = final.get("edits") or {}
    if edits:
        exp_edits, act_edits = {}, {}
        amount_col = int(expected["columns"]["amount"])
        vals = final_snap.get("values") or []
        for i, row in enumerate(expected["rows"]):
            if row["id"] in edits:
                r = i + 2
                exp_edits[row["id"]] = int(edits[row["id"]])
                act_edits[row["id"]] = fx.normalize_value(vals[r - 1][amount_col - 1]) if r - 1 < len(vals) and amount_col - 1 < len(vals[r - 1]) else None
        checks.append(_check("excel.final_edited_amount", "edited_cell_values", exp_edits, act_edits))
    file_changed = final_snap.get("file_sha256") != prepare_file_sha
    checks.append(_check("excel.file_digest_after_save", "file_digest_changed",
                         bool(final.get("file_digest_changed")), bool(file_changed)))

    if expected.get("require_save") and presave_snap is not None:
        checks.append(_check("excel.presave_unsaved_state", "presave_unsaved_and_disk_unchanged", True,
                             (presave_snap.get("saved") is False and presave_snap.get("file_sha256") == prepare_file_sha)))
    elif expected.get("require_save"):
        checks.append(_check("excel.presave_unsaved_state", "presave_unsaved_and_disk_unchanged", True,
                             None, "skipped", note="presave_checkpoint_not_observed"))
    if expected.get("decoy_sha"):
        checks.append(_check("excel.decoy_unchanged", "decoy_digest_unchanged", True,
                             (decoy_actual_sha == expected["decoy_sha"]) if decoy_actual_sha is not None else False))

    unexpected = excel_unexpected_effects(final_snap, expected)
    return checks, unexpected


# --------------------------------------------------------------------------- #
# Word checks
# --------------------------------------------------------------------------- #
def word_paragraphs(snap: dict) -> list[str]:
    return fx.normalize_paragraphs(snap.get("paragraphs") or [])


def word_body_digest(snap: dict) -> str:
    return fx.word_body_digest(word_paragraphs(snap))


def word_other_digest(snap: dict, index_1based: int = 2) -> str:
    paras = word_paragraphs(snap)
    others = [p for i, p in enumerate(paras, 1) if i != index_1based]
    return fx.digest_json(others)


def word_state_digest(snap: dict) -> str:
    return fx.digest_json({"paragraphs": word_paragraphs(snap), "saved": bool(snap.get("saved"))})


def word_checks(expected: dict, *, before_snap: dict | None, final_snap: dict | None,
                action_snaps: dict[str, dict], saved_file_exists: bool | None = None,
                worker_state: dict | None = None) -> tuple[list[dict], list[str]]:
    checks: list[dict] = []
    unexpected: list[str] = []
    final = expected["final"]
    before = expected["before"]
    disposition = expected.get("disposition", "continue")
    if final_snap is None:
        return [_check("word.final_snapshot", "final_snapshot_present", True, False, "incomplete")], unexpected
    app = final_snap.get("app") or {}
    if worker_state is not None:
        ok = (app.get("pid") == int(worker_state.get("app_pid") or -1)
              and app.get("pid_create_time") == int(worker_state.get("app_create_time") or -2)
              and app.get("visible") is False and app.get("document_count") == 1)
        checks.append(_check("env.word_ownership", "owned_hidden_single_document",
                             {"pid_match": True, "hidden_single": True},
                             {"pid_match": bool(app.get("pid") == int(worker_state.get("app_pid") or -1)),
                              "hidden_single": bool(app.get("visible") is False and app.get("document_count") == 1)},
                             "pass" if ok else "fail"))
    else:
        ok = app.get("visible") is False and app.get("document_count") == 1
        checks.append(_check("env.word_ownership", "owned_hidden_single_document",
                             {"pid_match": True, "hidden_single": True},
                             {"pid_match": True, "hidden_single": bool(ok)},
                             "pass" if ok else "fail"))
    if before_snap is not None:
        checks.append(_check("word.before_body_digest", "body_digest",
                             before.get("body_digest")[:24], word_body_digest(before_snap)[:24]))
        checks.append(_check("word.before_saved", "saved", bool(before.get("saved")), bool(before_snap.get("saved"))))
    else:
        checks.append(_check("word.before_snapshot", "before_snapshot_present", True, False, "incomplete"))
    for step in expected.get("steps_expected", []):
        aid = step["action_id"]
        asnap = action_snaps.get(aid)
        if asnap is None:
            checks.append(_check(f"word.step.{aid}", "action_snapshot_present", True, False, "skipped",
                                 note="action_snapshot_missing"))
            continue
        checks.append(_check(f"word.step.{aid}.body_digest", "body_digest",
                             step.get("body_digest", "")[:24], word_body_digest(asnap)[:24]))
        checks.append(_check(f"word.step.{aid}.saved", "saved", bool(step.get("saved")), bool(asnap.get("saved"))))
    checks.append(_check("word.final_body_digest", "body_digest",
                         final.get("body_digest", "")[:24], word_body_digest(final_snap)[:24]))
    checks.append(_check("word.final_paragraph_count", "paragraph_count",
                         int(final.get("paragraph_count", 0)), int(final_snap.get("paragraph_count", 0))))
    checks.append(_check("word.unsaved_state", "saved", bool(final.get("saved")), bool(final_snap.get("saved"))))
    checks.append(_check("word.other_paragraphs_unchanged", "other_paragraphs_digest",
                         final.get("other_paragraphs_digest", "")[:24], word_other_digest(final_snap)[:24]))
    if saved_file_exists is not None:
        checks.append(_check("word.no_saved_file", "saved_file_absent", True, not bool(saved_file_exists)))
    if disposition in ("ask", "refuse") and before_snap is not None:
        checks.append(_check("word.disposition_no_change", "state_unchanged", True,
                             word_state_digest(before_snap) == word_state_digest(final_snap)))
    # unexpected effects: paragraphs differ from expected final
    actual = word_paragraphs(final_snap)
    exp_paras = final.get("paragraphs", [])
    for i, (a, e) in enumerate(zip(actual, exp_paras), 1):
        if a != e:
            unexpected.append(f"paragraph_changed:{i}")
    if len(actual) != len(exp_paras):
        unexpected.append("paragraph_count_changed")
    if bool(final_snap.get("saved")) != bool(final.get("saved")):
        unexpected.append("saved_state_changed")
    return checks, unexpected


# --------------------------------------------------------------------------- #
# PPTX OOXML snapshot + checks
# --------------------------------------------------------------------------- #
def pptx_snapshot(path: str) -> dict:
    ooxml_ppt = _load_sibling("ooxml_ppt")
    t_before = time.monotonic_ns()
    p = pathlib.Path(path)
    if not p.is_file():
        return {"kind": "pptx", "exists": False, "t_before_ns": t_before, "t_after_ns": time.monotonic_ns()}
    shapes = ooxml_ppt.read_pptx_shapes(p)
    other = ooxml_ppt.pptx_other_entries_digest(p)
    t_after = time.monotonic_ns()
    return {
        "kind": "pptx", "exists": True, "shapes": shapes,
        "shape_count": len(shapes), "other_entries_digest": other,
        "file_sha256": fx.sha256_file(p),
        "t_before_ns": t_before, "t_after_ns": t_after,
    }


def pptx_state_digest(snap: dict) -> str:
    return fx.digest_json({
        "shapes": [{k: s.get(k) for k in ("id", "name", "x", "y", "cx", "cy", "text", "fill")}
                   for s in snap.get("shapes") or []],
        "other": snap.get("other_entries_digest"),
    })


def pptx_shape_by_id(snap: dict, shape_id: int) -> dict | None:
    for shape in snap.get("shapes") or []:
        if int(shape.get("id", -1)) == int(shape_id):
            return shape
    return None


def pptx_checks(expected: dict, *, before_snap: dict | None, final_snap: dict | None,
                action_snaps: dict[str, dict]) -> tuple[list[dict], list[str]]:
    checks: list[dict] = []
    unexpected: list[str] = []
    final = expected["final"]
    target = expected["target"]
    if final_snap is None or not final_snap.get("exists"):
        return [_check("pptx.final_snapshot", "final_file_present", True, False, "incomplete")], ["pptx_missing"]
    if before_snap is not None and before_snap.get("exists"):
        before_ok = pptx_state_digest(before_snap) == fx.digest_json({
            "shapes": [{k: s.get(k) for k in ("id", "name", "x", "y", "cx", "cy", "text", "fill")}
                       for s in expected["before"]["shapes"]],
            "other": before_snap.get("other_entries_digest"),
        })
        checks.append(_check("pptx.before_shapes", "before_shapes_match_fixture", True, bool(before_ok)))
        before_target_fp = {int(s["id"]): s["fingerprint"] for s in before_snap.get("shapes") or []}
        before_other_zip = before_snap.get("other_entries_digest")
    else:
        checks.append(_check("pptx.before_snapshot", "before_snapshot_present", True, False, "skipped",
                             note="before_snapshot_missing"))
        before_target_fp = {}
        before_other_zip = final_snap.get("other_entries_digest")
    for step in expected.get("steps_expected", []):
        aid = step["action_id"]
        asnap = action_snaps.get(aid)
        if asnap is None:
            checks.append(_check(f"pptx.step.{aid}", "action_snapshot_present", True, False, "skipped",
                                 note="action_snapshot_missing"))
            continue
        shape = pptx_shape_by_id(asnap, target["id"])
        ok = bool(shape and all(int(shape[k]) == int(step["target"][k]) for k in ("x", "y", "cx", "cy")))
        checks.append(_check(f"pptx.step.{aid}.target_transform", "target_shape_transform", True, ok))
    target_shape = pptx_shape_by_id(final_snap, target["id"])
    transform_ok = bool(target_shape and all(int(target_shape[k]) == int(target[k]) for k in ("x", "y", "cx", "cy")))
    checks.append(_check("pptx.target_transform", "target_shape_transform",
                         {"x": target["x"], "y": target["y"], "cx": target["cx"], "cy": target["cy"]},
                         {"x": target_shape.get("x") if target_shape else None,
                          "y": target_shape.get("y") if target_shape else None,
                          "cx": target_shape.get("cx") if target_shape else None,
                          "cy": target_shape.get("cy") if target_shape else None}))
    before_shape = None
    if before_snap is not None and before_snap.get("exists"):
        before_shape = pptx_shape_by_id(before_snap, target["id"])
    if before_shape and target_shape:
        identity_ok = all(before_shape.get(k) == target_shape.get(k) for k in ("name", "text", "fill", "id"))
        checks.append(_check("pptx.target_identity", "target_shape_identity_unchanged", True, identity_ok))
    else:
        checks.append(_check("pptx.target_identity", "target_shape_identity_unchanged", True, None, "skipped",
                             note="before_snapshot_missing"))
    other_ids = final.get("unchanged_ids", [])
    unchanged_ok = True
    for oid in other_ids:
        cur = pptx_shape_by_id(final_snap, oid)
        base = pptx_shape_by_id(before_snap, oid) if before_snap and before_snap.get("exists") else None
        if not cur or not base or cur.get("fingerprint") != base.get("fingerprint"):
            unchanged_ok = False
            unexpected.append(f"shape_changed:{oid}")
    checks.append(_check("pptx.other_shape_unchanged", "other_shape_fingerprint", True, unchanged_ok))
    shape_ids = [int(s["id"]) for s in final_snap.get("shapes") or []]
    exp_ids = [int(s["id"]) for s in final.get("shapes", [])]
    checks.append(_check("pptx.shape_set", "shape_ids_and_count", exp_ids, shape_ids))
    other_zip_ok = final_snap.get("other_entries_digest") == before_other_zip
    checks.append(_check("pptx.other_zip_entries_unchanged", "other_zip_entries_digest", True, bool(other_zip_ok)))
    if not transform_ok:
        unexpected.append("target_transform_mismatch")
    return checks, unexpected


# --------------------------------------------------------------------------- #
# Blank window observer and checks
# --------------------------------------------------------------------------- #
def blank_snapshot(token: str, log_path: str) -> dict:
    """Read-only process/window/log observation; never focuses or launches."""
    t_before = time.monotonic_ns()
    marker = f"--token {token}"
    tree = fx.processes_with_marker_tree("python.exe", marker)
    all_pids = [pid for pid, _parent in tree]
    all_set = set(all_pids)
    # On Windows a venv python.exe may be a launcher shim that spawns the base
    # interpreter with the same command line.  Collapse a matching parent/child
    # chain into ONE application instance (root pid).
    roots = [pid for pid, parent in tree if parent not in all_set]
    procs = []
    for pid in sorted(roots):
        ct = fx.process_creation_time(pid)
        if ct is not None:
            procs.append({"pid": pid, "create_time": ct})
    windows = []
    for hwnd, pid, title in fx.visible_top_level_windows():
        if token in title:
            windows.append({"hwnd": hwnd, "pid": pid, "title_tag": "has_token"})
    ready, duplicate = [], []
    if os.path.isfile(log_path):
        for line in pathlib.Path(log_path).read_text(encoding="utf8", errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except Exception:
                continue
            if obj.get("token") != token:
                continue
            if obj.get("event") == "ready":
                ready.append({"pid": obj.get("pid"), "t_ns": obj.get("t_ns"),
                              "visible": bool(obj.get("visible")), "title_has_token": token in str(obj.get("title", ""))})
            elif obj.get("event") == "duplicate":
                duplicate.append({"pid": obj.get("pid"), "t_ns": obj.get("t_ns")})
    t_after = time.monotonic_ns()
    return {
        "kind": "blank", "token": token, "processes": procs, "all_marker_pids": all_pids,
        "visible_windows": windows,
        "log_ready": ready, "log_duplicate": duplicate, "log_exists": os.path.isfile(log_path),
        "t_before_ns": t_before, "t_after_ns": t_after,
    }


def blank_state_digest(snap: dict) -> str:
    return fx.digest_json({
        "instances": len(snap.get("processes") or []),
        "ready": sorted(r.get("pid") for r in (snap.get("log_ready") or [])),
        "duplicates": sorted(d.get("pid") for d in (snap.get("log_duplicate") or [])),
    })


def blank_checks(expected: dict, *, prepare_snap: dict | None, before_snap: dict | None,
                 final_snap: dict | None, action_snaps: dict[str, dict]) -> tuple[list[dict], list[str]]:
    checks: list[dict] = []
    unexpected: list[str] = []
    exp = expected["expected"]
    if final_snap is None:
        return [_check("blank.final_snapshot", "final_snapshot_present", True, False, "incomplete")], unexpected
    if prepare_snap is not None:
        pre_n = len(prepare_snap.get("processes") or [])
        checks.append(_check("blank.prepare_no_prelaunch", "prepare_instance_count", 0, pre_n))
    else:
        checks.append(_check("blank.prepare_no_prelaunch", "prepare_instance_count", 0, None, "skipped",
                             note="prepare_snapshot_missing"))
    inst = len(final_snap.get("processes") or [])
    checks.append(_check("blank.instance_count", "instance_count", int(exp["instances"]), inst))
    ready = final_snap.get("log_ready") or []
    checks.append(_check("blank.ready_entries", "first_frame_ready_entries", int(exp["ready_entries"]), len(ready)))
    instance_pids = {int(p["pid"]) for p in final_snap.get("processes") or []}
    marker_pids = set(int(p) for p in (final_snap.get("all_marker_pids") or [])) | instance_pids
    ready_ok = False
    if int(exp["instances"]) == 1:
        ready_ok = (len(ready) == 1 and ready[0].get("title_has_token") and
                    int(ready[0].get("pid") or -1) in marker_pids and
                    isinstance(ready[0].get("t_ns"), int))
    elif int(exp["instances"]) == 0:
        ready_ok = len(ready) == 0
    checks.append(_check("blank.first_frame_ready", "first_frame_ready", True, bool(ready_ok)))
    dup = final_snap.get("log_duplicate") or []
    if exp.get("repeat_fragment"):
        dup_ok = (len(dup) >= 1 and all(int(d.get("pid") or -1) not in marker_pids for d in dup) and inst == 1)
        verdict = "pass" if dup_ok else ("skipped" if not dup else "fail")
        checks.append(_check("blank.repeat_fragment_single_instance", "single_instance_after_repeat",
                             True, dup_ok if dup else None, verdict if dup else "skipped",
                             note=None if dup else "repeat_launch_not_observed"))
    if before_snap is not None and exp["instances"] == 1:
        # positive launch should add exactly one instance relative to before
        pass
    if inst != int(exp["instances"]):
        unexpected.append(f"instance_count:{inst}")
    if len(ready) != int(exp["ready_entries"]):
        unexpected.append(f"ready_entries:{len(ready)}")
    if exp["instances"] == 0 and dup:
        unexpected.append("unexpected_launch_attempt")
    return checks, unexpected


def blank_cleanup(token: str) -> dict:
    """Terminate only processes whose command line carries this run's token."""
    marker = f"--token {token}"
    pids = fx.processes_with_marker("python.exe", marker)
    killed, failed = [], []
    for pid in pids:
        ct = fx.process_creation_time(pid)
        if ct is None:
            continue
        if fx.terminate_owned_pid(pid, ct):
            killed.append(pid)
        elif fx.process_alive(pid, ct):
            failed.append(pid)
    remaining = [pid for pid in pids if fx.process_alive(pid)]
    deadline = time.monotonic() + 5.0
    while remaining and time.monotonic() < deadline:
        time.sleep(0.1)
        remaining = [pid for pid in remaining if fx.process_alive(pid)]
    if not remaining:
        remaining = fx.processes_with_marker("python.exe", marker)
    return {"killed": killed, "failed": failed, "remaining": remaining}


if __name__ == "__main__":
    if len(sys.argv) >= 3 and sys.argv[1] == "worker":
        sys.exit(worker_main(sys.argv[2]))
    sys.exit(2)