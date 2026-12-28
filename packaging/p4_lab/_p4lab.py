"""Shared helpers for the P4 F lab. Standard library only, Windows-first.

Everything the lab prints or writes goes through :func:`scrub`: user names in
paths become ``%USERPROFILE%``-style placeholders and values of secret-looking
environment variables are replaced. The environment itself is never dumped.

P4.1 event lines (one JSON object per line, UTF-8) are produced through
:class:`EventStream`, which validates every line before it is written and
keeps ``seq`` unique per ``run_id`` for this producer.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import hashlib
import hmac
import json
import mmap
import os
import platform
import re
import secrets
import shutil
import socket
import struct
import subprocess
import sys
import time
from pathlib import Path, PurePath
from typing import Any

# ----------------------------------------------------------------- constants
PRODUCER = "F"
SCHEMA = "p4.1"
F_EVENTS = ("install.checked", "loopback.checked")
RESULTS = ("ok", "blocked", "failed", "timeout", "unknown")
SOURCES = ("physical", "synthetic", "replay", "process", "model", "oracle")
LEVELS = ("L1", "L2", "L3", "L4")

# Exit codes shared by every subcommand.
EXIT_OK = 0        # every required check ran and passed
EXIT_FAIL = 1      # a check ran and failed
EXIT_BLOCKED = 2   # not verified, blocked, not authorized or candidate only
EXIT_USAGE = 3     # bad arguments
EXIT_INTERNAL = 4  # the tool itself failed

LAB_DIR = Path(__file__).resolve().parent
REPO_ROOT = LAB_DIR.parents[1]
EVIDENCE_ROOT = REPO_ROOT / "build" / "v35" / "p4" / "F"
IS_WIN = sys.platform == "win32"
CREATE_NO_WINDOW = 0x0800_0000
FILE_ATTRIBUTE_REPARSE_POINT = 0x400
_REQUIRED = (
    "schema", "producer", "run_id", "session_id", "turn_id", "task_id", "attempt_id",
    "revision", "capture_epoch", "display_epoch", "seq", "event", "clock_id", "t_ns",
    "error_ns", "level", "source", "result",
)
_EVENT_RE = re.compile(r"^[a-z]+(\.[a-z0-9_]+)+$")


class LabError(RuntimeError):
    """A usage or environment problem; the message is safe to print."""


# ------------------------------------------------------------------ redaction
_SECRET_NAME = re.compile(r"(?i)(KEY|TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|AUTH)")
_SECRET_VALUE = re.compile(r"(?i)(sk-[a-z0-9]{20,}|AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_\-]{30,}|ghp_[A-Za-z0-9]{30,}|xox[abp]-[A-Za-z0-9\-]{10,})")


def _private_values() -> list[tuple[str, str]]:
    """Values that must never reach an output file, longest first."""
    pairs: list[tuple[str, str]] = []
    env = os.environ
    for name in ("LOCALAPPDATA", "APPDATA", "USERPROFILE", "HOME", "TEMP", "TMP", "ONEUSER", "PROGRAMDATA"):
        value = env.get(name, "")
        if value and len(value) >= 4:
            placeholder = "%" + name + "%"
            if value.rstrip("\\") != value:
                value = value.rstrip("\\")
            pairs.append((value, placeholder))
    user = env.get("USERNAME", "")
    if len(user) >= 3:
        pairs.append((user, "%USER%"))
    for name, value in env.items():
        if _SECRET_NAME.search(name) and value and len(value) >= 8:
            pairs.append((value, "<redacted>"))
    # Longest first so that a longer path is replaced before its parts.
    return sorted(pairs, key=lambda p: len(p[0]), reverse=True)


_PRIVATE: list[tuple[str, str]] = []


def scrub(text: Any) -> Any:
    """Replace user paths, the user name and secret values in ``text``.

    Non-string values are returned unchanged (callers scrub strings they
    build). The replacement table is built once per process.
    """
    global _PRIVATE
    if not isinstance(text, str):
        return text
    if not _PRIVATE:
        _PRIVATE = _private_values()
    for value, placeholder in _PRIVATE:
        if value in text:
            text = text.replace(value, placeholder)
    return _SECRET_VALUE.sub("<redacted>", text)


def has_secret(text: str) -> bool:
    """True when ``text`` carries a credential-shaped value."""
    return bool(_SECRET_VALUE.search(text))


def scrub_tree(value: Any) -> Any:
    """Apply :func:`scrub` to every string in a JSON-like structure and make it
    serializable (paths become strings, sets and tuples become lists)."""
    if isinstance(value, str):
        return scrub(value)
    if isinstance(value, PurePath):
        return scrub(str(value))
    if isinstance(value, bytes):
        return scrub(value.decode("utf-8", "replace"))
    if isinstance(value, dict):
        return {scrub(k) if isinstance(k, str) else str(k): scrub_tree(v) for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [scrub_tree(v) for v in value]
    return value


# -------------------------------------------------------------------- hashes
def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def dir_hash_id(install_dir: str | Path) -> str:
    """The firewall group id the official scripts derive from an install folder.

    Mirrors ``Loopback-Aivela.ps1``: full path without a trailing backslash,
    lower-cased, UTF-8, SHA-256, upper-case hex, first 24 characters.
    """
    full = os.path.normcase(os.path.normpath(str(install_dir))).rstrip("\\")
    return sha256_bytes(full.encode("utf-8"))[:24].upper()


# ------------------------------------------------------------- run directories
_RUN_DIR_RE = re.compile(r"^r(\d{3,})$")


def alloc_run_dir(root: Path = EVIDENCE_ROOT) -> Path:
    """Create ``<root>/rNNN`` with the next free number; never reuses one."""
    root.mkdir(parents=True, exist_ok=True)
    highest = 0
    for entry in root.iterdir():
        match = _RUN_DIR_RE.match(entry.name)
        if match and entry.is_dir():
            highest = max(highest, int(match.group(1)))
    for _ in range(1000):
        highest += 1
        candidate = root / f"r{highest:03d}"
        try:
            candidate.mkdir()
            return candidate
        except FileExistsError:
            continue
    raise LabError("could not allocate a run directory")


def new_run_id() -> str:
    return "f-" + dt.datetime.now().strftime("%Y%m%dT%H%M%S") + "-" + secrets.token_hex(2)


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(scrub_tree(payload), ensure_ascii=False, indent=2, sort_keys=False)
    path.write_text(text + "\n", encoding="utf-8", newline="\n")


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8-sig"))


def now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ------------------------------------------------------------------- P4.1 events
def validate_event(obj: Any, producer: str = PRODUCER) -> list[str]:
    """Reasons why ``obj`` is not a valid P4.1 line; empty when it is valid.

    Only the eighteen required fields are checked for type; unknown extra
    fields are allowed (the contract is append-only). ``producer`` restricts
    the ``event`` namespace to the events that producer may emit.
    """
    reasons: list[str] = []
    if not isinstance(obj, dict):
        return ["not an object"]
    for name in _REQUIRED:
        if name not in obj:
            reasons.append(f"missing field {name}")
    if reasons:
        return reasons
    if obj["schema"] != SCHEMA:
        reasons.append("schema must be p4.1")
    if not (isinstance(obj["producer"], str) and len(obj["producer"]) == 1 and "A" <= obj["producer"] <= "F"):
        reasons.append("producer must be one letter A-F")
    if not (isinstance(obj["run_id"], str) and obj["run_id"]):
        reasons.append("run_id must be a non-empty string")
    for name in ("session_id", "turn_id", "task_id", "attempt_id"):
        if obj[name] is not None and not isinstance(obj[name], str):
            reasons.append(f"{name} must be a string or null")
    if not _is_int(obj["revision"]) or obj["revision"] < 0:
        reasons.append("revision must be a non-negative integer")
    for name in ("capture_epoch", "display_epoch"):
        if obj[name] is not None and (not _is_int(obj[name]) or obj[name] < 0):
            reasons.append(f"{name} must be a non-negative integer or null")
    if not _is_int(obj["seq"]) or obj["seq"] < 1:
        reasons.append("seq must be a positive integer")
    event = obj["event"]
    if not (isinstance(event, str) and _EVENT_RE.match(event)):
        reasons.append("event must look like a dotted lowercase name")
    if not (isinstance(obj["clock_id"], str) and obj["clock_id"]):
        reasons.append("clock_id must be a non-empty string")
    if not _is_int(obj["t_ns"]) or obj["t_ns"] < 0:
        reasons.append("t_ns must be a non-negative integer")
    if obj["error_ns"] is not None and (not _is_int(obj["error_ns"]) or obj["error_ns"] < 0):
        reasons.append("error_ns must be a non-negative integer or null")
    if obj["level"] not in LEVELS:
        reasons.append("level must be L1-L4")
    if obj["source"] not in SOURCES:
        reasons.append("unknown source")
    if obj["result"] not in RESULTS:
        reasons.append("unknown result")
    if producer == PRODUCER and isinstance(event, str) and event not in F_EVENTS:
        reasons.append(f"{producer} may only emit {', '.join(F_EVENTS)}")
    return reasons


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def clock_id() -> str:
    """Stable, non-identifying id of this machine's monotonic clock."""
    return "h-" + sha256_bytes(socket.gethostname().encode("utf-8"))[:10]


def clock_error_ns() -> int | None:
    resolution = time.get_clock_info("monotonic").resolution
    nano = int(round(resolution * 1e9))
    return nano if nano > 0 else None


class EventStream:
    """One writer for one JSONL file of P4.1 events.

    ``seq`` starts at 1 for a new ``run_id``; every line is validated before
    it is written, so an invalid line never reaches the file. A lock file
    guards against a second process appending to the same file.
    """

    def __init__(self, path: Path, run_id: str | None = None):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = self.path.with_suffix(self.path.suffix + ".lock")
        # Exclusive create: a concurrent writer would fail here.
        self.lock.write_text(f"{os.getpid()} {dt.datetime.now().isoformat()}\n", encoding="utf-8")
        self.run_id = run_id or new_run_id()
        self.clock = clock_id()
        self.error_ns = clock_error_ns()
        self.seq = 0
        self.counts: dict[str, int] = {r: 0 for r in RESULTS}
        self._handle = self.path.open("a", encoding="utf-8", newline="\n")

    def emit(self, event: str, result: str, *, level: str = "L1", source: str = "process", **extra: Any) -> dict:
        if result not in RESULTS:
            raise LabError(f"unknown result {result!r}")
        self.seq += 1
        record: dict[str, Any] = {
            "schema": SCHEMA,
            "producer": PRODUCER,
            "run_id": self.run_id,
            "session_id": None,
            "turn_id": None,
            "task_id": None,
            "attempt_id": None,
            "revision": 0,
            "capture_epoch": None,
            "display_epoch": None,
            "seq": self.seq,
            "event": event,
            "clock_id": self.clock,
            "t_ns": time.monotonic_ns(),
            "error_ns": self.error_ns,
            "level": level,
            "source": source,
            "result": result,
        }
        for key, value in extra.items():
            if key in record:
                raise LabError(f"{key} is a required field and is set by the stream")
            record[key] = value
        reasons = validate_event(record)
        if reasons:
            self.seq -= 1
            raise LabError("refusing to write an invalid event: " + "; ".join(reasons))
        line = json.dumps(scrub_tree(record), ensure_ascii=False, separators=(",", ":"))
        self._handle.write(line + "\n")
        self._handle.flush()
        self.counts[result] += 1
        return record

    def close(self) -> None:
        if not self._handle.closed:
            self._handle.close()
        try:
            self.lock.unlink()
        except OSError:
            pass


# ------------------------------------------------------------------- processes
def run_command(argv: list[str], *, timeout: float = 60, cwd: Path | None = None,
                env: dict[str, str] | None = None, stdin_devnull: bool = True,
                max_chars: int = 4000, keep_raw: bool = False) -> dict:
    """Run a command to completion and return a JSON-safe record (output scrubbed).

    ``stdout``/``stderr`` keep at most ``max_chars`` characters (the tail).
    With ``keep_raw`` the unscrubbed text is also returned as ``stdout_raw`` /
    ``stderr_raw`` for callers that must match real paths; never write those to
    an output file (pass them through :func:`scrub` first).
    """
    started = time.monotonic()

    def text(raw: bytes | None) -> str:
        return scrub((raw or b"").decode("utf-8", "replace")[-max_chars:])

    def raw(of: bytes | None) -> str:
        return (of or b"").decode("utf-8", "replace")

    record: dict[str, Any] = {"argv": [scrub(str(a)) for a in argv], "timeout_s": timeout}
    try:
        done = subprocess.run(
            argv, cwd=str(cwd) if cwd else None, env=env, capture_output=True,
            timeout=timeout, check=False,
            stdin=subprocess.DEVNULL if stdin_devnull else None,
            creationflags=CREATE_NO_WINDOW if IS_WIN else 0,
        )
        record.update(exit_code=done.returncode, status="exited", stdout=text(done.stdout), stderr=text(done.stderr))
        if keep_raw:
            record.update(stdout_raw=raw(done.stdout), stderr_raw=raw(done.stderr))
    except subprocess.TimeoutExpired as exc:
        record.update(exit_code=None, status="timeout", stdout=text(exc.stdout), stderr=text(exc.stderr))
    except OSError as exc:
        record.update(exit_code=None, status="oserror", stdout="", stderr=scrub(str(exc)))
    record["elapsed_ms"] = round((time.monotonic() - started) * 1000)
    return record


def same_path(left: str | Path, right: str | Path) -> bool:
    """Case-insensitive path equality (Windows semantics)."""
    return os.path.normcase(os.path.normpath(str(left))) == os.path.normcase(os.path.normpath(str(right)))


def powershell(script: str, *, timeout: float = 120, max_chars: int = 4_000_000) -> dict:
    """Run a PowerShell snippet in a hidden child and return the scrubbed result."""
    executable = shutil.which("powershell.exe") or shutil.which("pwsh.exe")
    if not executable:
        return {"exit_code": None, "status": "missing", "stdout": "", "stderr": "no powershell on PATH", "elapsed_ms": 0}
    return run_command([executable, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command", script],
                       timeout=timeout, max_chars=max_chars, keep_raw=True)


def authenticode_statuses(paths: list[Path], timeout: float = 180) -> dict[str, dict]:
    """Signature status of PE files through ``Get-AuthenticodeSignature`` (read-only).

    ``WinVerifyTrust`` answers TRUST_E_PROVIDER_UNKNOWN on this Windows build
    even for system files, so the cmdlet is the reliable reader. Status is one
    of Valid, NotSigned, HashMismatch, NotTrusted, NotSupportedFileFormat or
    UnknownError. The cmdlet may consult the certificate revocation cache.
    """
    if not IS_WIN or not paths:
        return {}
    quoted = ",".join("'" + str(p).replace("'", "''") + "'" for p in paths)
    script = (
        "$ErrorActionPreference='Continue'; "
        f"$s = Get-AuthenticodeSignature -LiteralPath @({quoted}); "
        "$o = @($s | ForEach-Object { [pscustomobject]@{ path=$_.Path; status=$_.Status.ToString(); "
        "signer=$_.SignerCertificate.Subject; thumbprint=$_.SignerCertificate.Thumbprint } }); "
        "ConvertTo-Json -InputObject $o -Compress"
    )
    done = powershell(script, timeout=timeout)
    if done["status"] != "exited" or done["exit_code"] != 0:
        return {str(p): {"status": "error", "detail": done["stderr"][-300:]} for p in paths}
    try:
        parsed = json.loads(done.get("stdout_raw") or "[]")
    except ValueError:
        return {str(p): {"status": "error", "detail": "unparseable output"} for p in paths}
    if isinstance(parsed, dict):
        parsed = [parsed]
    table = {}
    for wanted in paths:
        for item in parsed:
            if isinstance(item, dict) and item.get("path") and same_path(item["path"], wanted):
                table[scrub(str(wanted))] = {"status": item.get("status"), "signer": scrub(item.get("signer")),
                                             "thumbprint": item.get("thumbprint")}
                break
        else:
            table[scrub(str(wanted))] = {"status": "error", "detail": "not returned"}
    return table


def free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind((host, 0))
        return int(probe.getsockname()[1])


_NETSTAT_LINE = re.compile(r"^\s*TCP\s+(\S+)\s+(\S+)\s+LISTENING\s+(\d+)\s*$", re.IGNORECASE)


def netstat_listeners(timeout: float = 30) -> list[dict]:
    """Listening TCP sockets: local address, port and owning pid (locale independent)."""
    if not IS_WIN:
        return []
    result = run_command(["netstat", "-ano", "-p", "tcp"], timeout=timeout, max_chars=4_000_000)
    found: list[dict] = []
    for line in result.get("stdout", "").splitlines():
        match = _NETSTAT_LINE.match(line)
        if not match:
            continue
        host, port = match.group(1).rsplit(":", 1)
        found.append({"host": host, "port": int(port), "pid": int(match.group(3))})
    return found


def process_snapshot(names: tuple[str, ...] = ("python.exe", "opencode.exe", "Aivela.exe")) -> dict:
    """Processes with the given image names: pid, parent, image path (no command lines)."""
    if not IS_WIN:
        return {"status": "unsupported", "processes": []}
    # WQL filter: Name='a.exe' OR Name='b.exe'; only these image names are listed.
    wql = " OR ".join(f"Name='{name}'" for name in names)
    script = (
        "$ErrorActionPreference='Stop'; "
        f"$p = Get-CimInstance Win32_Process -Filter \"{wql}\"; "
        "$out = @($p | ForEach-Object { [pscustomobject]@{ pid=$_.ProcessId; parent=$_.ParentProcessId; "
        "name=$_.Name; path=$_.ExecutablePath } }); "
        "ConvertTo-Json -InputObject $out -Compress"
    )
    done = powershell(script)
    if done["status"] != "exited" or done["exit_code"] != 0:        return {"status": "failed", "processes": [], "detail": done}
    try:
        parsed = json.loads(done.get("stdout_raw") or "[]")
    except ValueError:
        return {"status": "failed", "processes": [], "detail": done["stderr"][-500:]}
    if isinstance(parsed, dict):
        parsed = [parsed]
    # Real paths are kept here so callers can match a stage prefix with
    # same_path(); scrub with scrub_tree() before writing them anywhere.
    return {"status": "ok", "processes": [p if isinstance(p, dict) else {} for p in parsed]}


def is_reparse(stat_result: os.stat_result) -> bool:
    return bool(getattr(stat_result, "st_file_attributes", 0) & FILE_ATTRIBUTE_REPARSE_POINT)


def tree_size(root: Path, *, limit_entries: int | None = None) -> tuple[int, int]:
    """(file count, total bytes) without following reparse points."""
    count = total = 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        info = entry.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if is_reparse(info):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        count += 1
                        total += info.st_size
                        if limit_entries and count >= limit_entries:
                            return count, total
        except OSError:
            continue
    return count, total


def memory_status() -> dict:
    """Physical memory and commit charge (GlobalMemoryStatusEx)."""
    if not IS_WIN:
        return {"status": "unsupported"}

    class MEMORYSTATUSEX(ctypes.Structure):
        _fields_ = [("dwLength", ctypes.c_ulong), ("dwMemoryLoad", ctypes.c_ulong),
                    ("ullTotalPhys", ctypes.c_ulonglong), ("ullAvailPhys", ctypes.c_ulonglong),
                    ("ullTotalPageFile", ctypes.c_ulonglong), ("ullAvailPageFile", ctypes.c_ulonglong),
                    ("ullTotalVirtual", ctypes.c_ulonglong), ("ullAvailVirtual", ctypes.c_ulonglong),
                    ("ullAvailExtendedVirtual", ctypes.c_ulonglong)]

    status = MEMORYSTATUSEX()
    status.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
    if not ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(status)):
        return {"status": "failed"}
    total_commit = status.ullTotalPageFile
    return {
        "status": "ok",
        "total_phys_gib": round(status.ullTotalPhys / 2**30, 2),
        "avail_phys_gib": round(status.ullAvailPhys / 2**30, 2),
        "commit_limit_gib": round(total_commit / 2**30, 2),
        "commit_available_gib": round(status.ullAvailPageFile / 2**30, 2),
        "commit_used_percent": round(100 * (1 - status.ullAvailPageFile / total_commit), 1) if total_commit else None,
        "memory_load_percent": int(status.dwMemoryLoad),
    }


class _KillJob:
    """A Job object with KILL_ON_JOB_CLOSE: whatever was assigned dies with this process."""

    def __init__(self) -> None:
        self._handle: int | None = None
        if not IS_WIN:
            return

        class BASIC_LIMIT(ctypes.Structure):
            _fields_ = [("PerProcessUserTimeLimit", ctypes.c_int64), ("PerJobUserTimeLimit", ctypes.c_int64),
                        ("LimitFlags", ctypes.c_ulong), ("MinimumWorkingSetSize", ctypes.c_size_t),
                        ("MaximumWorkingSetSize", ctypes.c_size_t), ("ActiveProcessLimit", ctypes.c_ulong),
                        ("Affinity", ctypes.c_size_t), ("PriorityClass", ctypes.c_ulong), ("SchedulingClass", ctypes.c_ulong)]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(n, ctypes.c_ulonglong) for n in ("r", "w", "o", "rb", "wb", "ob")]

        class EXTENDED(ctypes.Structure):
            _fields_ = [("BasicLimitInformation", BASIC_LIMIT), ("IoInfo", IO_COUNTERS),
                        ("ProcessMemoryLimit", ctypes.c_size_t), ("JobMemoryLimit", ctypes.c_size_t),
                        ("PeakProcessMemoryUsed", ctypes.c_size_t), ("PeakJobMemoryUsed", ctypes.c_size_t)]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = ctypes.c_void_p
        kernel32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_ulong]
        handle = kernel32.CreateJobObjectW(None, "Local\\AivelaP4Lab-" + secrets.token_hex(8))
        if not handle:
            raise LabError(f"CreateJobObjectW failed: {ctypes.get_last_error()}")
        info = EXTENDED()
        info.BasicLimitInformation.LimitFlags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if not kernel32.SetInformationJobObject(handle, 9, ctypes.byref(info), ctypes.sizeof(info)):
            ctypes.windll.kernel32.CloseHandle(handle)
            raise LabError(f"SetInformationJobObject failed: {ctypes.get_last_error()}")
        self._kernel32 = kernel32
        self._handle = handle

    def assign(self, proc: subprocess.Popen) -> None:
        if self._handle is None:
            return
        if not self._kernel32.AssignProcessToJobObject(ctypes.c_void_p(self._handle), ctypes.c_void_p(int(proc._handle))):
            proc.kill()
            proc.wait(timeout=10)
            raise LabError(f"AssignProcessToJobObject failed: {ctypes.get_last_error()}")

    def close(self) -> None:
        if self._handle is not None:
            self._kernel32.CloseHandle(ctypes.c_void_p(self._handle))
            self._handle = None


# ---------------------------------------------------------------------- PE files
_MACHINE = {0x8664: "x64", 0x14C: "x86", 0xAA64: "arm64", 0x1C4: "arm"}


def parse_pe(path: Path) -> dict:
    """Static facts about a PE file: machine, imports, delay imports, version resource.

    Nothing is executed. ``authenticode_bytes`` is the size of the embedded
    signature block (0 = unsigned); whether the signature is trusted is a
    separate, opt-in question (:func:`authenticode_statuses`).
    """
    size = path.stat().st_size
    with path.open("rb") as handle, mmap.mmap(handle.fileno(), 0, access=mmap.ACCESS_READ) as data:
        if data[:2] != b"MZ":
            raise ValueError("not a PE file (no MZ)")
        pe_offset = struct.unpack_from("<I", data, 0x3C)[0]
        if data[pe_offset:pe_offset + 4] != b"PE\0\0":
            raise ValueError("not a PE file (no PE signature)")
        machine, sections_count = struct.unpack_from("<HH", data, pe_offset + 4)
        optional_size = struct.unpack_from("<H", data, pe_offset + 20)[0]
        optional = pe_offset + 24
        magic = struct.unpack_from("<H", data, optional)[0]
        dirs_count = struct.unpack_from("<I", data, optional + (92 if magic == 0x10B else 108))[0]
        dirs_offset = optional + (96 if magic == 0x10B else 112)
        directories = [struct.unpack_from("<II", data, dirs_offset + 8 * i) for i in range(min(dirs_count, 16))]
        image_base = struct.unpack_from("<Q" if magic == 0x20B else "<I", data, optional + (24 if magic == 0x20B else 28))[0]
        table = optional + optional_size
        sections = []
        for i in range(sections_count):
            _name, vsize, vaddr, rsize, raddr = struct.unpack_from("<8sIIII", data, table + 40 * i)
            sections.append((vaddr, max(vsize, rsize), raddr))

        def offset(rva: int) -> int:
            for vaddr, span, raddr in sections:
                if vaddr <= rva < vaddr + span:
                    return rva - vaddr + raddr
            return -1

        def cstring(at: int) -> str:
            if at < 0:
                return ""
            end = data.find(b"\0", at, at + 512)
            return data[at:end if end >= 0 else at + 512].decode("ascii", "replace")

        imports: list[str] = []
        if len(directories) > 1 and directories[1][0]:
            cursor = offset(directories[1][0])
            while cursor >= 0 and cursor + 20 <= len(data):
                first, _stamp, _chain, name_rva, thunk = struct.unpack_from("<IIIII", data, cursor)
                if not (first or name_rva or thunk):
                    break
                imports.append(cstring(offset(name_rva)))
                cursor += 20
        delay: list[str] = []
        if len(directories) > 13 and directories[13][0]:
            cursor = offset(directories[13][0])
            while cursor >= 0 and cursor + 32 <= len(data):
                attrs, name = struct.unpack_from("<II", data, cursor)
                rest = struct.unpack_from("<IIIIII", data, cursor + 8)
                if not (attrs or name) and not any(rest):
                    break
                if not attrs & 1:  # old format: a virtual address, not an RVA
                    name = (name - image_base) & 0xFFFFFFFF
                delay.append(cstring(offset(name)))
                cursor += 32
        version = _pe_version(data, offset, directories) if len(directories) > 2 and directories[2][0] else {}
        security_size = directories[4][1] if len(directories) > 4 else 0
    return {
        "size": size,
        "machine": _MACHINE.get(machine, hex(machine)),
        "is_64": magic == 0x20B,
        "imports": sorted(set(n for n in imports if n), key=str.lower),
        "delay_imports": sorted(set(n for n in delay if n), key=str.lower),
        "version": version,
        "authenticode_bytes": security_size,
    }


def _pe_version(data: mmap.mmap, offset, directories) -> dict:
    """FileVersion / ProductVersion / CompanyName from the RT_VERSION resource."""
    base = offset(directories[2][0])  # resource offsets are relative to this section
    if base < 0:
        return {}

    def entries(at: int) -> list[tuple[int, int]]:
        named, ids = struct.unpack_from("<HH", data, at + 12)
        return [struct.unpack_from("<II", data, at + 16 + 8 * i) for i in range(named + ids)]

    try:
        types = {name: target for name, target in entries(base)}
        if 16 not in types:  # RT_VERSION
            return {}
        _name, lang_dir = entries(base + (types[16] & 0x7FFFFFFF))[0]
        _lang, data_entry = entries(base + (lang_dir & 0x7FFFFFFF))[0]
        rva, _size = struct.unpack_from("<II", data, base + data_entry)  # OffsetToData is a plain RVA
        return _vs_version_info(data, offset(rva))
    except (struct.error, IndexError):
        return {}


def _vs_version_info(data: mmap.mmap, start: int) -> dict:
    """Walk VS_VERSIONINFO: nodes with a binary value carry children after it."""
    info: dict[str, str] = {}

    def align4(at: int) -> int:
        return (at + 3) & ~3

    def string(at: int) -> tuple[str, int]:
        end = at
        while end + 1 < len(data) and data[end:end + 2] != b"\0\0":
            end += 2
        return data[at:end].decode("utf-16-le", "replace"), end + 2

    def walk(at: int, end: int) -> None:
        while at + 6 <= end:
            length, value_length, value_type = struct.unpack_from("<HHH", data, at)
            if length == 0 or at + length > end + 3:
                return
            block_end = at + length
            key, after = string(at + 6)
            value_at = align4(after)
            if key == "VS_VERSION_INFO":
                # VS_FIXEDFILEINFO: signature, then the four version DWORDs.
                try:
                    if struct.unpack_from("<I", data, value_at)[0] == 0xFEEF04BD:
                        ms_file, ls_file, ms_prod, ls_prod = struct.unpack_from("<IIII", data, value_at + 8)
                        parts = lambda ms, ls: f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
                        info["FixedFileVersion"] = parts(ms_file, ls_file)
                        info["FixedProductVersion"] = parts(ms_prod, ls_prod)
                except (struct.error, IndexError):
                    pass
            if value_length == 0:
                walk(value_at, block_end)             # container node
            elif value_type == 0:
                walk(align4(value_at + value_length), block_end)  # binary value, children follow
            else:
                value, _ = string(value_at)            # string leaf
                info[key] = value
            at = block_end

    try:
        walk(start, start + struct.unpack_from("<H", data, start)[0])
    except (struct.error, IndexError):
        pass
    return info


def win_version() -> dict:
    version = sys.getwindowsversion() if IS_WIN else None
    if version is None:
        return {"status": "unsupported"}
    build = {"major": version.major, "minor": version.minor, "build": version.build}
    try:
        import winreg  # Windows only; the import stays inside the function
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows NT\CurrentVersion") as key:
            for name in ("ProductName", "DisplayVersion", "UBR", "CurrentBuildNumber"):
                try:
                    build[name] = winreg.QueryValueEx(key, name)[0]
                except OSError:
                    pass
    except OSError:
        pass
    build["edition"] = platform.release()
    return {"status": "ok", **build}
