"""P4.1 event schema validation, anonymity guard, stream diagnostics and clock mapping.

This module is the entry point of the E-group read-only metrics tool (V3.5 P4.1).
It only reads P4.1 JSONL evidence and manifest files; it never writes product data.

Contract summary (00-并行总览与接口约定.md):
  * UTF-8 JSONL, one object per line, 18 required fields.
  * Unique key is (run_id, producer, seq); seq starts at 1 per stream; a restart
    uses a new run_id.
  * t_ns is a local monotonic nanosecond timestamp.  error_ns is a non-negative
    calibration error or null (uncalibrated).  Cross-clock comparison requires a
    calibration interval provided by the manifest; the error intervals are added.
  * source in {physical, synthetic, replay, process, model, oracle}
  * result in {ok, blocked, failed, timeout, unknown}
  * level in {L1, L2, L3, L4}
  * Each producer owns a namespace of events; main-line decision events are
    exclusive to producer MAIN.
  * Optional fields are append-only; unknown optional fields are accepted, but
    optional payload must never contain app content, transcript text, raw
    coordinates, audio or tokens.  Forbidden keys/values are rejected as
    illegal evidence (exit code 3).
  * Identically duplicated lines may be dropped; the same (run_id, producer, seq)
    with different content is an evidence conflict and an error.
"""

from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

EVENT_SCHEMA = "p4.1"
MANIFEST_SCHEMA = "aivela.p4-metrics-manifest/1"

LEVELS = ("L1", "L2", "L3", "L4")
SOURCES = ("physical", "synthetic", "replay", "process", "model", "oracle")
RESULTS = ("ok", "blocked", "failed", "timeout", "unknown")
PRODUCERS = ("A", "B", "C", "D", "E", "F", "MAIN")

REQUIRED_FIELDS = (
    "schema", "producer", "run_id", "session_id", "turn_id", "task_id",
    "attempt_id", "revision", "capture_epoch", "display_epoch", "seq", "event",
    "clock_id", "t_ns", "error_ns", "level", "source", "result",
)

PRODUCER_EVENTS = {
    "A": frozenset({"capture.changed", "capture.revoked", "timebase.sample"}),
    "B": frozenset({"partial.first", "transcript.final"}),
    "C": frozenset({"input.physical", "input.classified", "display.changed"}),
    "D": frozenset({"external.effect", "verify.end"}),
    "E": frozenset({"resource.sample"}),
    "F": frozenset({"install.checked", "loopback.checked"}),
}

# Main-line exclusive events from the V3.5 plan section 11.1 and the E-group
# metric table.  Additional main-line decision events may use the dotted
# lowercase pattern below; they may never reuse a producer-owned event name.
MAIN_EVENTS_KNOWN = frozenset({
    # section 11.1 chain + E-group metric needs
    "audio.onset", "speech.end", "vad.end", "word.rendered",
    "prefix.stable", "target.resolved", "preview.presented",
    "clause.confirmed", "action.admitted", "driver.begin",
    "revision.accepted", "new_target.presented",
    "local.blocked", "gateway.blocked", "writer.settled", "resume.checked",
    "frame.ready", "frame.sent", "model.event", "cursor.presented",
    # metric helpers (proposed for main-line instrumentation; see docs/v3/p4/E.md)
    "hotkey.begin", "ui.first_frame", "volume.indicator",
    "correction.onset", "correction.end",
    # monitor / incident helpers
    "network.offline", "network.online",
})
_RESERVED_BY_PRODUCERS = frozenset().union(*PRODUCER_EVENTS.values())
_MAIN_EVENT_RE = re.compile(r"^[a-z][a-z0-9_]*(\.[a-z][a-z0-9_]*)+$")

_SAFE_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,95}$")
_OPTIONAL_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]{0,63}$")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
_SECRET_RE = re.compile(
    r"(?i)(bearer\s+[a-z0-9._-]{8,}|sk-[a-z0-9]{8,}|ghp_[a-z0-9]{20,}|"
    r"AKIA[0-9A-Z]{16}|(?:password|passwd|secret|token|api[_-]?key)\s*[:=])"
)
_DRIVE_RE = re.compile(r"(?i)^[a-z]:")
_HAN_RE = re.compile(r"[\u3000-\u303f\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\uff00-\uffef]")

MAX_LINE_BYTES = 32768
MAX_STRING_LEN = 300
MAX_LIST_LEN = 128
MAX_DEPTH = 6
MAX_NODES = 512

# Content keys that must never appear in P4.1 evidence (privacy / raw payload).
FORBIDDEN_KEYS_EXACT = frozenset({
    "text", "transcript", "transcript_text", "final_text", "partial_text",
    "content", "raw", "audio", "pcm", "pcm_data", "wav", "wave", "samples",
    "sample_data", "words", "hypothesis", "coordinates", "coords", "x", "y",
    "xy", "point", "point_px", "pixels", "anchor", "bounds", "rect",
    "clipboard", "clipboard_text", "window_title", "title", "window", "hwnd",
    "command", "command_line", "cmdline", "argv", "args", "path", "file_path",
    "abs_path", "username", "user_name", "user", "real_name", "email",
    "secret", "password", "token", "access_token", "api_key",
    "private_key", "cookie", "key", "vk", "scan_code", "raw_input",
})
FORBIDDEN_KEY_PREFIXES = (
    "transcript", "raw_", "audio_", "pcm_", "clipboard", "window_title",
    "command_line", "cmdline", "argv", "username", "user_name", "password",
    "secret", "token", "api_key", "private_key", "coords", "coordinate",
    "point_", "pixel", "screenshot", "ocr", "content_",
)
# Keys whose whole value is a diagnostic code/identifier and therefore allowed
# even though they contain words such as "text" or "key".
FORBIDDEN_KEY_ALLOWLIST = frozenset({
    "text_chars", "key_prefix", "business_key", "keys_up", "keys_down",
    "buttons_up", "buttons_down", "modifiers", "input_bytes",
    "input_samples", "output_epoch", "input_epoch", "stream_serial",
})


def _is_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _is_number(v: Any) -> bool:
    return (isinstance(v, (int, float)) and not isinstance(v, bool)
            and math.isfinite(float(v)))


def _safe_id(v: Any) -> bool:
    if not isinstance(v, str) or not v:
        return False
    if not _SAFE_ID_RE.match(v) or ".." in v:
        return False
    return True


def _canonical(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


class _DuplicateKey(ValueError):
    pass


def _pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise _DuplicateKey(k)
        out[k] = v
    return out


def _bad_constant(token: str) -> Any:
    raise ValueError("non-finite JSON constant: %s" % token)


def parse_json_text(text: str) -> Any:
    """Strict JSON parser: rejects duplicate object keys and NaN/Infinity."""
    return json.loads(text, object_pairs_hook=_pairs_hook, parse_constant=_bad_constant)


def load_json_file(path: Path) -> Any:
    raw = path.read_bytes()
    if raw.startswith(b"\xef\xbb\xbf"):
        raw = raw[3:]
    return parse_json_text(raw.decode("utf-8"))


def canonical_event(obj: dict[str, Any]) -> str:
    return _canonical(obj)


# ---------------------------------------------------------------------------
# Privacy / anonymity guard
# ---------------------------------------------------------------------------

def _scan_string_value(value: str, where: str) -> str | None:
    """Return a generic reason code if a string value may leak private content."""
    if len(value) > MAX_STRING_LEN:
        return "string_too_long"
    if any(ord(ch) < 32 for ch in value):
        return "control_character"
    if "/" in value or "\\" in value:
        return "path_separator"
    if _DRIVE_RE.match(value):
        return "drive_path"
    if _EMAIL_RE.search(value):
        return "email_like"
    if _SECRET_RE.search(value):
        return "secret_like"
    if _HAN_RE.search(value):
        return "human_text_like"
    return None


def _check_key_name(key: str, *, where: str) -> str | None:
    if not isinstance(key, str) or not _OPTIONAL_KEY_RE.match(key):
        return "invalid_optional_key_name"
    low = key.lower()
    if low in FORBIDDEN_KEY_ALLOWLIST:
        return None
    if low in FORBIDDEN_KEYS_EXACT:
        return "forbidden_content_key"
    if any(low.startswith(p) for p in FORBIDDEN_KEY_PREFIXES):
        return "forbidden_content_key"
    return None


def _scan_optional_payload(obj: Any, *, where: str, depth: int = 0,
                           state: dict[str, Any] | None = None) -> list[dict[str, Any]]:
    """Recursively check optional payload for forbidden keys and private values."""
    if state is None:
        state = {"nodes": 0, "issues": []}
    state["nodes"] += 1
    if state["nodes"] > MAX_NODES:
        state["issues"].append({"code": "optional_payload_too_large",
                                "message": "optional payload exceeds node budget",
                                "field": where})
        return state["issues"]
    if depth > MAX_DEPTH:
        state["issues"].append({"code": "optional_payload_too_deep",
                                "message": "optional payload nesting too deep",
                                "field": where})
        return state["issues"]
    if obj is None or isinstance(obj, bool):
        return state["issues"]
    if isinstance(obj, int):
        return state["issues"]
    if isinstance(obj, float):
        if not math.isfinite(obj):
            state["issues"].append({"code": "non_finite_number",
                                    "message": "non-finite number in optional payload",
                                    "field": where})
        return state["issues"]
    if isinstance(obj, str):
        reason = _scan_string_value(obj, where)
        if reason:
            state["issues"].append({"code": "illegal_content_value",
                                    "message": "optional string rejected: %s" % reason,
                                    "field": where})
        return state["issues"]
    if isinstance(obj, list):
        if len(obj) > MAX_LIST_LEN:
            state["issues"].append({"code": "optional_list_too_long",
                                    "message": "optional list exceeds length budget",
                                    "field": where})
            return state["issues"]
        for i, item in enumerate(obj):
            _scan_optional_payload(item, where="%s[%d]" % (where, i), depth=depth + 1, state=state)
        return state["issues"]
    if isinstance(obj, dict):
        if len(obj) > MAX_LIST_LEN:
            state["issues"].append({"code": "optional_object_too_large",
                                    "message": "optional object exceeds key budget",
                                    "field": where})
            return state["issues"]
        for k, v in obj.items():
            reason = _check_key_name(k, where=where)
            if reason:
                state["issues"].append({"code": reason,
                                        "message": "optional key rejected: %s" % reason,
                                        "field": "%s.%s" % (where, k)})
                continue
            _scan_optional_payload(v, where="%s.%s" % (where, k), depth=depth + 1, state=state)
        return state["issues"]
    state["issues"].append({"code": "illegal_optional_type",
                            "message": "unsupported optional JSON type",
                            "field": where})
    return state["issues"]


def scan_manifest_anonymity(obj: Any, *, where: str = "manifest", depth: int = 0) -> list[dict[str, Any]]:
    """Manifest strings may be descriptive (e.g. notes) but never private paths/tokens."""
    issues: list[dict[str, Any]] = []
    if depth > 12:
        return issues
    if isinstance(obj, dict):
        for k, v in obj.items():
            if not isinstance(k, str) or "/" in k or "\\" in k:
                issues.append({"code": "manifest_invalid_key", "message": "manifest key rejected", "field": where})
                continue
            if k == "schema" and isinstance(v, str):
                continue  # version string like aivela.p4-metrics-manifest/1
            issues.extend(scan_manifest_anonymity(v, where="%s.%s" % (where, k), depth=depth + 1))
    elif isinstance(obj, list):
        for i, item in enumerate(obj):
            issues.extend(scan_manifest_anonymity(item, where="%s[%d]" % (where, i), depth=depth + 1))
    elif isinstance(obj, str):
        if len(obj) > 4096:
            issues.append({"code": "manifest_string_too_long", "message": "manifest string too long", "field": where})
        if any(ord(ch) < 32 and ch not in "\t\n\r" for ch in obj):
            issues.append({"code": "manifest_control_character", "message": "control character in manifest", "field": where})
        if "/" in obj or "\\" in obj or _DRIVE_RE.match(obj):
            issues.append({"code": "manifest_private_path", "message": "private path-like value in manifest", "field": where})
        if _SECRET_RE.search(obj):
            issues.append({"code": "manifest_secret_like", "message": "secret-like value in manifest", "field": where})
    return issues


# ---------------------------------------------------------------------------
# Issue / record containers
# ---------------------------------------------------------------------------

def issue(code: str, message: str, *, severity: str = "error", file: str | None = None,
          line: int | None = None, field: str | None = None, **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {"code": code, "message": message, "severity": severity}
    if file is not None:
        out["file"] = file
    if line is not None:
        out["line"] = line
    if field is not None:
        out["field"] = field
    out.update(extra)
    return out


@dataclass
class EventRecord:
    data: dict[str, Any]
    file: str
    line: int
    key: tuple[str, str, int]
    canonical: str

    def __getitem__(self, item: str) -> Any:
        return self.data[item]

    def get(self, item: str, default: Any = None) -> Any:
        return self.data.get(item, default)


@dataclass
class ValidationResult:
    events: list[EventRecord] = field(default_factory=list)
    errors: list[dict[str, Any]] = field(default_factory=list)
    warnings: list[dict[str, Any]] = field(default_factory=list)
    info: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)
    counts: dict[str, Any] = field(default_factory=dict)
    input_digests: list[dict[str, Any]] = field(default_factory=list)
    manifest_errors: list[dict[str, Any]] = field(default_factory=list)
    manifest_warnings: list[dict[str, Any]] = field(default_factory=list)
    manifest: dict[str, Any] | None = None
    calibration: dict[str, list["CalibrationInterval"]] = field(default_factory=dict)
    calibration_issues: list[dict[str, Any]] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors and not self.manifest_errors and not self.calibration_issues

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "counts": self.counts,
            "errors": self.errors,
            "warnings": self.warnings,
            "info": self.info,
            "diagnostics": self.diagnostics,
            "manifest_errors": self.manifest_errors,
            "manifest_warnings": self.manifest_warnings,
            "calibration_issues": self.calibration_issues,
            "input_digests": self.input_digests,
        }


# ---------------------------------------------------------------------------
# Clock calibration model
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class CalibrationInterval:
    clock_id: str
    offset_ns: int
    error_ns: int
    valid_from_ns: int
    valid_to_ns: int

    def covers(self, t_ns: int) -> bool:
        return self.valid_from_ns <= t_ns <= self.valid_to_ns


@dataclass(frozen=True)
class TimeInterval:
    """Time interval in one common scale.

    scale == a clock_id when all compared events share that clock (offset
    cancels); scale == "wall" when values were mapped through manifest
    calibrations (wall_ns = t_ns + offset_ns, error = error_ns + cal.error_ns).
    comparable is False when no defensible bound exists.
    """
    lo: int
    hi: int
    scale: str
    comparable: bool
    reason: str | None = None

    @property
    def center(self) -> int:
        return (self.lo + self.hi) // 2


def build_calibration(manifest: dict[str, Any] | None) -> tuple[dict[str, list[CalibrationInterval]], list[dict[str, Any]]]:
    """Build and validate calibration intervals from a manifest."""
    issues: list[dict[str, Any]] = []
    out: dict[str, list[CalibrationInterval]] = {}
    if not isinstance(manifest, dict):
        return out, issues
    entries = manifest.get("calibrations")
    if entries is None:
        return out, issues
    if not isinstance(entries, list):
        issues.append(issue("calibration_invalid", "calibrations must be a list", severity="error"))
        return out, issues
    for i, entry in enumerate(entries):
        where = "calibrations[%d]" % i
        if not isinstance(entry, dict):
            issues.append(issue("calibration_invalid", "calibration entry must be an object", field=where))
            continue
        clock_id = entry.get("clock_id")
        offset_ns = entry.get("offset_ns")
        error_ns = entry.get("error_ns")
        valid_from = entry.get("valid_from_ns")
        valid_to = entry.get("valid_to_ns")
        if not _safe_id(clock_id):
            issues.append(issue("calibration_invalid", "invalid clock_id", field=where + ".clock_id"))
            continue
        if not _is_int(offset_ns):
            issues.append(issue("calibration_invalid", "offset_ns must be an integer", field=where + ".offset_ns"))
            continue
        if not _is_int(error_ns) or error_ns < 0:
            issues.append(issue("calibration_invalid", "error_ns must be a non-negative integer",
                                field=where + ".error_ns"))
            continue
        if not _is_int(valid_from) or not _is_int(valid_to) or valid_from > valid_to:
            issues.append(issue("calibration_invalid", "valid_from_ns/valid_to_ns invalid", field=where))
            continue
        cal = CalibrationInterval(clock_id, offset_ns, error_ns, valid_from, valid_to)
        existing = out.setdefault(clock_id, [])
        overlap = [prev for prev in existing if prev.valid_from_ns <= cal.valid_to_ns and cal.valid_from_ns <= prev.valid_to_ns]
        if overlap:
            if any(prev.offset_ns != cal.offset_ns or prev.error_ns != cal.error_ns for prev in overlap):
                issues.append(issue("calibration_overlap", "overlapping calibration intervals disagree",
                                    field=where, clock_id=clock_id))
            continue
        existing.append(cal)
    for intervals in out.values():
        intervals.sort(key=lambda c: c.valid_from_ns)
    return out, issues


def _calibration_lookup(calibration: dict[str, list[CalibrationInterval]], clock_id: str, t_ns: int) -> CalibrationInterval | None:
    for cal in calibration.get(clock_id, []):
        if cal.covers(t_ns):
            return cal
    return None


def event_mapped_interval(event: dict[str, Any], calibration: dict[str, list[CalibrationInterval]]) -> TimeInterval:
    """Map one event to the wall reference timeline using a calibration interval."""
    t_ns = event["t_ns"]
    error_ns = event["error_ns"]
    clock_id = event["clock_id"]
    if error_ns is None:
        return TimeInterval(0, 0, "wall", False, "uncalibrated_error_null")
    cal = _calibration_lookup(calibration, clock_id, t_ns)
    if cal is None:
        return TimeInterval(0, 0, "wall", False, "no_calibration_interval")
    center = t_ns + cal.offset_ns
    err = error_ns + cal.error_ns
    return TimeInterval(center - err, center + err, "wall", True)


def event_direct_interval(event: dict[str, Any]) -> TimeInterval:
    """Same-clock interval (offset cancels).  error_ns null => not comparable."""
    error_ns = event["error_ns"]
    t_ns = event["t_ns"]
    clock_id = event["clock_id"]
    if error_ns is None:
        return TimeInterval(0, 0, clock_id, False, "uncalibrated_error_null")
    return TimeInterval(t_ns - error_ns, t_ns + error_ns, clock_id, True)


def comparable_intervals(events: list[dict[str, Any]],
                         calibration: dict[str, list[CalibrationInterval]]) -> list[TimeInterval]:
    """Intervals for one or more events in a single common scale.

    * All events on the same clock and all with error_ns => direct intervals in
      that clock's scale (offset cancels).
    * Otherwise every event must be mapped through a manifest calibration
      interval (same scale "wall"); errors accumulate (event error + cal error).
    """
    if not events:
        return []
    clocks = {ev["clock_id"] for ev in events}
    if len(clocks) == 1 and all(ev["error_ns"] is not None for ev in events):
        return [event_direct_interval(ev) for ev in events]
    return [event_mapped_interval(ev, calibration) for ev in events]


def combine_min_interval(intervals: list[TimeInterval]) -> TimeInterval:
    """Interval of min(true times) given individual intervals; unknown if any not comparable."""
    if not intervals or any(not iv.comparable for iv in intervals):
        return TimeInterval(0, 0, intervals[0].scale if intervals else "wall", False, "uncalibrated")
    scales = {iv.scale for iv in intervals}
    if len(scales) != 1:
        return TimeInterval(0, 0, "mixed", False, "mixed_clock_scale")
    return TimeInterval(min(iv.lo for iv in intervals), min(iv.hi for iv in intervals),
                        intervals[0].scale, True)


def combine_max_interval(intervals: list[TimeInterval]) -> TimeInterval:
    """Interval of max(true times) given individual intervals; unknown if any not comparable."""
    if not intervals or any(not iv.comparable for iv in intervals):
        return TimeInterval(0, 0, intervals[0].scale if intervals else "wall", False, "uncalibrated")
    scales = {iv.scale for iv in intervals}
    if len(scales) != 1:
        return TimeInterval(0, 0, "mixed", False, "mixed_clock_scale")
    return TimeInterval(max(iv.lo for iv in intervals), max(iv.hi for iv in intervals),
                        intervals[0].scale, True)


def compare_intervals(a: TimeInterval, b: TimeInterval) -> dict[str, Any]:
    """Compare two intervals in the same scale.

    Returns dict(relation = "before"|"after"|"overlap"|"unknown",
    nominal_ns = center(b)-center(a), error_ns = worst-case sum, lower_ns, upper_ns).
    Strict ordering requires the latest possible time of the earlier event to be
    strictly earlier than the earliest possible time of the later event.
    """
    if not a.comparable or not b.comparable:
        return {"relation": "unknown", "nominal_ns": None, "error_ns": None,
                "lower_ns": None, "upper_ns": None, "reason": a.reason or b.reason or "uncalibrated"}
    if a.scale != b.scale:
        return {"relation": "unknown", "nominal_ns": None, "error_ns": None,
                "lower_ns": None, "upper_ns": None, "reason": "mixed_clock_scale"}
    if a.hi < b.lo:
        relation = "before"
    elif b.hi < a.lo:
        relation = "after"
    else:
        relation = "overlap"
    nominal = b.center - a.center
    err_a = (a.hi - a.lo) / 2.0
    err_b = (b.hi - b.lo) / 2.0
    return {
        "relation": relation,
        "nominal_ns": nominal,
        "error_ns": int(math.ceil(err_a + err_b)),
        "lower_ns": b.lo - a.hi,
        "upper_ns": b.hi - a.lo,
    }


def compare_events(earlier_event: dict[str, Any], later_event: dict[str, Any],
                   calibration: dict[str, list[CalibrationInterval]]) -> dict[str, Any]:
    """Compare two events across clocks (same-clock uses direct intervals)."""
    ivs = comparable_intervals([earlier_event, later_event], calibration)
    return compare_intervals(ivs[0], ivs[1])


# ---------------------------------------------------------------------------
# Manifest validation
# ---------------------------------------------------------------------------

MANIFEST_REQUIRED = (
    "run_id", "case_id", "config_digest", "evidence_level", "device", "speaker",
    "thermal", "language", "model", "app", "expected_actions", "calibrations",
    "warmup_ns", "monitor",
)

KNOWN_METRICS = (
    "first_word", "correction_freeze", "correction_present", "early_A", "early_B",
    "short_command", "takeover", "resume", "anchor", "verify", "first_frame",
    "volume_indicator", "custom_latency",
)

MANIFEST_ITEM_STATUS = ("expected", "not_run", "not_applicable")
ATTEMPT_ROLES = ("first", "retry")
EARLY_CLASSES = ("A", "B")
RISKS = ("low", "medium", "high", "release")
ROLE_KEYS = ("start", "end", "early", "after", "measure")


def _manifest_str_ok(value: Any, *, allow_space: bool = False) -> bool:
    if not isinstance(value, str) or not value:
        return False
    if len(value) > 200:
        return False
    if "/" in value or "\\" in value or _DRIVE_RE.match(value):
        return False
    if _SECRET_RE.search(value):
        return False
    if any(ord(ch) < 32 for ch in value):
        return False
    if not allow_space and any(ch.isspace() for ch in value):
        return False
    return True


def _validate_role_spec(spec: Any, where: str, errors: list[dict[str, Any]]) -> None:
    if not isinstance(spec, dict):
        errors.append(issue("manifest_invalid", "role spec must be an object", file="manifest", field=where))
        return
    events = spec.get("events")
    event = spec.get("event")
    if events is not None:
        if not isinstance(events, list) or not events or not all(isinstance(e, str) and e for e in events):
            errors.append(issue("manifest_invalid", "role events must be a non-empty string list",
                                file="manifest", field=where + ".events"))
        if spec.get("mode", "max") not in ("max", "min"):
            errors.append(issue("manifest_invalid", "role mode must be max or min", file="manifest",
                                field=where + ".mode"))
    elif event is not None:
        if not isinstance(event, str) or not event:
            errors.append(issue("manifest_invalid", "role event must be a non-empty string",
                                file="manifest", field=where + ".event"))
    else:
        errors.append(issue("manifest_missing_event", "role spec needs event or events",
                            file="manifest", field=where))
    if "match" in spec and not isinstance(spec["match"], dict):
        errors.append(issue("manifest_invalid", "role match must be an object", file="manifest",
                            field=where + ".match"))
    if "filter" in spec and not isinstance(spec["filter"], dict):
        errors.append(issue("manifest_invalid", "role filter must be an object", file="manifest",
                            field=where + ".filter"))
    if "numeric_field" in spec and not isinstance(spec["numeric_field"], str):
        errors.append(issue("manifest_invalid", "numeric_field must be a string", file="manifest",
                            field=where + ".numeric_field"))


def validate_manifest(manifest: Any) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    if not isinstance(manifest, dict):
        return [issue("manifest_invalid", "manifest must be a JSON object", file="manifest")], warnings
    sch = manifest.get("schema")
    if sch is not None and sch != MANIFEST_SCHEMA:
        errors.append(issue("manifest_invalid", "unsupported manifest schema", file="manifest", field="schema"))
    for key in MANIFEST_REQUIRED:
        if key not in manifest:
            errors.append(issue("manifest_missing_field", "missing required manifest field", file="manifest", field=key))
    run_id = manifest.get("run_id")
    if not _safe_id(run_id):
        errors.append(issue("manifest_invalid", "run_id must be a safe anonymous id", file="manifest", field="run_id"))
    if not _manifest_str_ok(manifest.get("case_id"), allow_space=False):
        errors.append(issue("manifest_invalid", "case_id invalid", file="manifest", field="case_id"))
    cfg = manifest.get("config_digest")
    if not isinstance(cfg, str) or not cfg or len(cfg) > 200 or any(ord(c) < 32 for c in cfg):
        errors.append(issue("manifest_invalid", "config_digest invalid", file="manifest", field="config_digest"))
    if manifest.get("evidence_level") not in LEVELS:
        errors.append(issue("manifest_invalid", "evidence_level must be L1..L4", file="manifest", field="evidence_level"))
    for dev_key in ("device", "speaker"):
        entry = manifest.get(dev_key)
        if isinstance(entry, dict):
            if not _safe_id(entry.get("id")) and not _manifest_str_ok(entry.get("id")):
                errors.append(issue("manifest_invalid", "%s.id must be an anonymous id" % dev_key,
                                    file="manifest", field=dev_key + ".id"))
        elif not _manifest_str_ok(entry):
            errors.append(issue("manifest_invalid", "%s must be an object with id or a string" % dev_key,
                                file="manifest", field=dev_key))
    if manifest.get("thermal") not in ("warm", "cold"):
        errors.append(issue("manifest_invalid", "thermal must be warm or cold", file="manifest", field="thermal"))
    for key in ("language", "model", "app"):
        if not _manifest_str_ok(manifest.get(key), allow_space=True):
            errors.append(issue("manifest_invalid", "%s invalid" % key, file="manifest", field=key))
    warmup = manifest.get("warmup_ns")
    if not _is_int(warmup) or warmup < 0:
        errors.append(issue("manifest_invalid", "warmup_ns must be a non-negative integer",
                            file="manifest", field="warmup_ns"))
    actions = manifest.get("expected_actions")
    if not isinstance(actions, list):
        errors.append(issue("manifest_invalid", "expected_actions must be a list",
                            file="manifest", field="expected_actions"))
        actions = []
    seen_triggers: dict[tuple, int] = {}
    for i, item in enumerate(actions):
        where = "expected_actions[%d]" % i
        if not isinstance(item, dict):
            errors.append(issue("manifest_invalid", "expected action must be an object",
                                file="manifest", field=where))
            continue
        trig = item.get("trigger_id")
        if not _safe_id(trig):
            errors.append(issue("manifest_invalid", "trigger_id must be a safe anonymous id",
                                file="manifest", field=where + ".trigger_id"))
        metric = item.get("metric")
        if not isinstance(metric, str) or not metric:
            errors.append(issue("manifest_invalid", "metric must be a non-empty string",
                                file="manifest", field=where + ".metric"))
        elif metric not in KNOWN_METRICS:
            errors.append(issue("manifest_unknown_metric", "metric is not in the E-group registry",
                                file="manifest", field=where + ".metric"))
        trig_scope = (trig, metric, item.get("attempt_id"), item.get("action_id"))
        if isinstance(trig, str) and trig_scope in seen_triggers:
            errors.append(issue("manifest_duplicate_trigger", "duplicate trigger/action attempt",
                                file="manifest", field=where + ".trigger_id"))
        elif isinstance(trig, str):
            seen_triggers[trig_scope] = i
        status = item.get("status", "expected")
        if status not in MANIFEST_ITEM_STATUS:
            errors.append(issue("manifest_invalid", "status invalid", file="manifest", field=where + ".status"))
        role = item.get("attempt_role")
        if role is not None and role not in ATTEMPT_ROLES:
            errors.append(issue("manifest_invalid", "attempt_role invalid", file="manifest",
                                field=where + ".attempt_role"))
        if item.get("early_class") not in (None, "A", "B"):
            errors.append(issue("manifest_invalid", "early_class invalid", file="manifest",
                                field=where + ".early_class"))
        if item.get("risk") not in (None,) + RISKS:
            errors.append(issue("manifest_invalid", "risk invalid", file="manifest", field=where + ".risk"))
        for idf in ("session_id", "turn_id", "task_id", "attempt_id", "action_id"):
            if idf in item and item[idf] is not None and not _safe_id(item[idf]):
                errors.append(issue("manifest_invalid", "%s must be null or a safe id" % idf,
                                    file="manifest", field=where + "." + idf))
        for intf in ("revision", "capture_epoch", "display_epoch"):
            if intf in item and item[intf] is not None and (not _is_int(item[intf]) or item[intf] < 0):
                errors.append(issue("manifest_invalid", "%s must be null or a non-negative integer" % intf,
                                    file="manifest", field=where + "." + intf))
        if "timeout_ns" in item and item["timeout_ns"] is not None:
            if not _is_int(item["timeout_ns"]) or item["timeout_ns"] < 0:
                errors.append(issue("manifest_invalid", "timeout_ns must be null or non-negative integer",
                                    file="manifest", field=where + ".timeout_ns"))
        for rk in ROLE_KEYS:
            if rk in item:
                _validate_role_spec(item[rk], where + "." + rk, errors)
        if "stages" in item and not isinstance(item["stages"], dict):
            errors.append(issue("manifest_invalid", "stages must be an object",
                                file="manifest", field=where + ".stages"))
        if "group" in item and not isinstance(item["group"], dict):
            errors.append(issue("manifest_invalid", "group override must be an object",
                                file="manifest", field=where + ".group"))
    revmap = manifest.get("revision_map", [])
    if not isinstance(revmap, list):
        errors.append(issue("manifest_invalid", "revision_map must be a list", file="manifest", field="revision_map"))
        revmap = []
    for i, entry in enumerate(revmap):
        where = "revision_map[%d]" % i
        if not isinstance(entry, dict):
            errors.append(issue("manifest_invalid", "revision_map entry must be an object",
                                file="manifest", field=where))
            continue
        if not _safe_id(entry.get("task_id")):
            errors.append(issue("manifest_invalid", "revision_map.task_id invalid",
                                file="manifest", field=where + ".task_id"))
        for key in ("from_revision", "to_revision"):
            if not _is_int(entry.get(key)) or entry.get(key) < 0:
                errors.append(issue("manifest_invalid", "revision_map.%s invalid" % key,
                                    file="manifest", field=where + "." + key))
        for listf in ("superseded_action_ids", "new_action_ids"):
            val = entry.get(listf, [])
            if not isinstance(val, list) or not all(_safe_id(x) for x in val):
                errors.append(issue("manifest_invalid", "revision_map.%s must be id list" % listf,
                                    file="manifest", field=where + "." + listf))
    cals = manifest.get("calibrations")
    if not isinstance(cals, list):
        errors.append(issue("manifest_invalid", "calibrations must be a list",
                            file="manifest", field="calibrations"))
    mon = manifest.get("monitor")
    if not isinstance(mon, dict):
        errors.append(issue("manifest_invalid", "monitor must be an object", file="manifest", field="monitor"))
    else:
        procs = mon.get("processes")
        if not isinstance(procs, list) or not procs:
            errors.append(issue("manifest_invalid", "monitor.processes must be a non-empty list",
                                file="manifest", field="monitor.processes"))
        else:
            for i, proc in enumerate(procs):
                where = "monitor.processes[%d]" % i
                if not isinstance(proc, dict):
                    errors.append(issue("manifest_invalid", "process entry must be an object",
                                        file="manifest", field=where))
                    continue
                if not _is_int(proc.get("pid")) or proc["pid"] <= 0:
                    errors.append(issue("manifest_invalid", "pid must be a positive integer",
                                        file="manifest", field=where + ".pid"))
                if not _is_int(proc.get("create_time_ns")) or proc["create_time_ns"] < 0:
                    errors.append(issue("manifest_invalid", "create_time_ns must be a non-negative integer",
                                        file="manifest", field=where + ".create_time_ns"))
                if not _manifest_str_ok(proc.get("role"), allow_space=False):
                    errors.append(issue("manifest_invalid", "role invalid",
                                        file="manifest", field=where + ".role"))
    # expected_absences (optional negative checks)
    absences = manifest.get("expected_absences", [])
    if not isinstance(absences, list):
        errors.append(issue("manifest_invalid", "expected_absences must be a list",
                            file="manifest", field="expected_absences"))
        absences = []
    for i, entry in enumerate(absences):
        where = "expected_absences[%d]" % i
        if not isinstance(entry, dict):
            errors.append(issue("manifest_invalid", "absence entry must be an object",
                                file="manifest", field=where))
            continue
        if not _safe_id(entry.get("id")):
            errors.append(issue("manifest_invalid", "absence id invalid", file="manifest", field=where + ".id"))
        if not isinstance(entry.get("event"), str) or not entry.get("event"):
            errors.append(issue("manifest_invalid", "absence event invalid", file="manifest",
                                field=where + ".event"))
        if entry.get("match") is not None and not isinstance(entry.get("match"), dict):
            errors.append(issue("manifest_invalid", "absence match must be object", file="manifest",
                                field=where + ".match"))
        if entry.get("filter") is not None and not isinstance(entry.get("filter"), dict):
            errors.append(issue("manifest_invalid", "absence filter must be object", file="manifest",
                                field=where + ".filter"))
    cov = manifest.get("coverage")
    if cov is not None:
        if not isinstance(cov, dict):
            errors.append(issue("manifest_invalid", "coverage must be an object", file="manifest", field="coverage"))
        else:
            if "default_min_samples" in cov and (not _is_int(cov["default_min_samples"]) or cov["default_min_samples"] < 1):
                errors.append(issue("manifest_invalid", "default_min_samples must be >= 1",
                                    file="manifest", field="coverage.default_min_samples"))
            if "metrics" in cov and not isinstance(cov["metrics"], dict):
                errors.append(issue("manifest_invalid", "coverage.metrics must be an object",
                                    file="manifest", field="coverage.metrics"))
    errors.extend(scan_manifest_anonymity(manifest))
    # de-duplicate deterministic
    errors = _dedupe_issues(errors)
    warnings = _dedupe_issues(warnings)
    return errors, warnings


def _dedupe_issues(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for it in items:
        key = _canonical(it)
        if key not in seen:
            seen.add(key)
            out.append(it)
    return out


# ---------------------------------------------------------------------------
# Event line validation
# ---------------------------------------------------------------------------

def validate_event_object(
    obj: Any,
    *,
    file: str | None = None,
    line: int | None = None,
    compat_null_revision: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Validate one decoded JSON object against P4.1.

    Returns (errors, warnings); errors are field-level and never echo raw values.
    """
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    def err(code: str, message: str, field: str | None = None, **extra: Any) -> None:
        errors.append(issue(code, message, severity="error", file=file, line=line, field=field, **extra))

    if not isinstance(obj, dict):
        err("not_object", "event line must be a JSON object")
        return errors, warnings
    for key in REQUIRED_FIELDS:
        if key not in obj:
            err("missing_field", "missing required field", field=key)
    if obj.get("schema") != EVENT_SCHEMA:
        err("invalid_schema", "schema must be p4.1", field="schema")
    producer = obj.get("producer")
    if producer not in PRODUCERS:
        err("invalid_producer", "producer not in A..F or MAIN", field="producer")
    if not _safe_id(obj.get("run_id")):
        err("invalid_run_id", "run_id must be a safe anonymous id", field="run_id")
    for key in ("session_id", "turn_id", "task_id", "attempt_id"):
        val = obj.get(key)
        if val is not None and not _safe_id(val):
            err("invalid_id", "%s must be null or a safe id" % key, field=key)
    rev = obj.get("revision")
    if rev is None:
        if compat_null_revision:
            warnings.append(issue("compat_null_revision", "revision=null accepted under compatibility mode",
                                  severity="warning", file=file, line=line, field="revision"))
        else:
            err("invalid_revision", "revision must be a non-negative integer (null needs --compat-null-revision)",
                field="revision")
    elif not _is_int(rev) or rev < 0:
        err("invalid_revision", "revision must be a non-negative integer", field="revision")
    for key in ("capture_epoch", "display_epoch"):
        val = obj.get(key)
        if val is not None and (not _is_int(val) or val < 0):
            err("invalid_epoch", "%s must be null or a non-negative integer" % key, field=key)
    seq = obj.get("seq")
    if not _is_int(seq) or seq < 1:
        err("invalid_seq", "seq must be an integer >= 1", field="seq")
    event_name = obj.get("event")
    if not isinstance(event_name, str) or not event_name:
        err("invalid_event", "event must be a non-empty string", field="event")
    else:
        if producer in PRODUCER_EVENTS:
            if event_name not in PRODUCER_EVENTS[producer]:
                err("event_namespace", "event is outside producer %s namespace" % producer,
                    field="event", event=event_name)
        elif producer == "MAIN":
            if event_name in _RESERVED_BY_PRODUCERS:
                err("event_namespace", "MAIN may not emit a producer-owned event",
                    field="event", event=event_name)
            elif event_name not in MAIN_EVENTS_KNOWN and not _MAIN_EVENT_RE.match(event_name):
                err("unknown_event", "MAIN event must be dotted lowercase", field="event")
    if not _safe_id(obj.get("clock_id")):
        err("invalid_clock_id", "clock_id must be a safe anonymous id", field="clock_id")
    if not _is_int(obj.get("t_ns")):
        err("invalid_t_ns", "t_ns must be an integer", field="t_ns")
    err_ns = obj.get("error_ns")
    if err_ns is not None and (not _is_int(err_ns) or err_ns < 0):
        err("invalid_error_ns", "error_ns must be null or a non-negative integer", field="error_ns")
    if obj.get("level") not in LEVELS:
        err("invalid_level", "level must be L1..L4", field="level")
    if obj.get("source") not in SOURCES:
        err("invalid_source", "source invalid", field="source")
    if obj.get("result") not in RESULTS:
        err("invalid_result", "result invalid", field="result")

    # Optional named identifiers
    for idf in ("action_id", "sample_id"):
        if idf in obj:
            val = obj[idf]
            # action_id / sample_id may be a safe string id or a non-negative integer
            # (C group emits numeric action_id; accepted as opaque anonymous identifier).
            if val is not None and not (_safe_id(val) or (_is_int(val) and val >= 0)):
                err("invalid_id", "%s must be null, a safe id or a non-negative integer" % idf, field=idf)
    if event_name == "resource.sample" and obj.get("sample_id") is None:
        err("missing_sample_id", "resource.sample requires sample_id", field="sample_id")

    # Optional payload anonymity / shape checks (keys and values)
    optional_keys = [k for k in obj.keys() if k not in REQUIRED_FIELDS]
    state: dict[str, Any] = {"nodes": 0, "issues": []}
    # top-level required fields may include human strings? they are validated as ids/enums;
    # still scan top-level string values for path/content leakage (not optional-payload rules).
    for key in REQUIRED_FIELDS:
        val = obj.get(key)
        if isinstance(val, str):
            reason = _scan_string_value(val, key)
            if reason and key not in ("event",):
                # event names contain dots only; safe.  Diagnostics strings like clock_id
                # are safe ids.  Reject paths/private content anywhere.
                err("illegal_content_value", "required string rejected: %s" % reason, field=key)
    for key in optional_keys:
        if key in ("action_id", "sample_id"):
            continue  # checked as safe ids above; optional scan will also check value
        reason = _check_key_name(key, where=key)
        if reason:
            err(reason, "optional key rejected: %s" % reason, field=key)
            continue
        _scan_optional_payload(obj[key], where=key, depth=0, state=state)
    for it in state["issues"]:
        err(it["code"], it["message"], field=it.get("field"))
    return errors, warnings


def collect_event_files(paths: Iterable[str | Path]) -> list[Path]:
    files: list[Path] = []
    for raw in paths:
        p = Path(raw)
        if p.is_dir():
            files.extend(sorted(x for x in p.iterdir() if x.is_file() and x.suffix.lower() == ".jsonl"))
        elif p.is_file():
            files.append(p)
    # deterministic, de-dup
    seen: set[str] = set()
    unique: list[Path] = []
    for f in files:
        k = str(f.resolve())
        if k not in seen:
            seen.add(k)
            unique.append(f)
    unique.sort(key=lambda x: str(x))
    return unique


def display_file_name(path: Path) -> str:
    """Anonymised display label for reports (basename; never a private absolute path)."""
    return path.name


def _sha256_file(path: Path) -> tuple[str, int]:
    h = hashlib.sha256()
    total = 0
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
            total += len(chunk)
    return h.hexdigest(), total


def validate_events(
    manifest: dict[str, Any] | None,
    event_paths: Iterable[str | Path],
    *,
    compat_null_revision: bool = False,
) -> ValidationResult:
    """Validate a set of P4.1 JSONL files against the manifest and P4.1 contract.

    Identical duplicate lines are dropped; same (run_id, producer, seq) with
    different content is an evidence conflict error (illegal evidence).
    """
    result = ValidationResult()
    manifest_errors: list[dict[str, Any]] = []
    if manifest is not None:
        manifest_errors, manifest_warnings = validate_manifest(manifest)
        result.manifest_errors = manifest_errors
        result.manifest_warnings = manifest_warnings
        result.manifest = manifest
        result.calibration, result.calibration_issues = build_calibration(manifest)
    else:
        result.manifest_errors.append(issue("manifest_missing", "manifest required", file="manifest"))

    declared = _manifest_declarations(manifest) if manifest is not None else None

    files = collect_event_files(event_paths)
    result.counts = {
        "files": len(files), "lines_total": 0, "lines_valid": 0, "lines_invalid": 0,
        "records_kept": 0, "duplicates_dropped": 0, "errors": 0, "warnings": 0,
    }
    if not files:
        result.errors.append(issue("no_event_files", "no .jsonl event files found", severity="error"))
    raw_records: list[EventRecord] = []
    compat_count = 0
    for path in files:
        digest, size = _sha256_file(path)
        result.input_digests.append({"name": display_file_name(path), "sha256": digest, "bytes": size})
        try:
            raw_bytes = path.read_bytes()
        except OSError as exc:
            result.errors.append(issue("unreadable_file", "cannot read event file: %s" % type(exc).__name__,
                                       file=display_file_name(path)))
            continue
        if raw_bytes.startswith(b"\xef\xbb\xbf"):
            raw_bytes = raw_bytes[3:]
        try:
            text = raw_bytes.decode("utf-8")
        except UnicodeDecodeError:
            result.errors.append(issue("invalid_utf8", "event file is not valid UTF-8", file=display_file_name(path)))
            continue
        for lineno, line in enumerate(text.splitlines(), start=1):
            if not line.strip():
                continue
            result.counts["lines_total"] += 1
            fname = display_file_name(path)
            if len(line.encode("utf-8")) > MAX_LINE_BYTES:
                result.counts["lines_invalid"] += 1
                result.errors.append(issue("line_too_long", "event line exceeds byte budget",
                                           file=fname, line=lineno))
                continue
            try:
                obj = parse_json_text(line)
            except _DuplicateKey:
                result.counts["lines_invalid"] += 1
                result.errors.append(issue("duplicate_json_key", "duplicate JSON object key",
                                           file=fname, line=lineno))
                continue
            except (ValueError, json.JSONDecodeError) as exc:
                result.counts["lines_invalid"] += 1
                reason = "non_finite_constant" if "non-finite" in str(exc) else "invalid_json"
                result.errors.append(issue(reason, "line is not valid JSON", file=fname, line=lineno))
                continue
            errs, warns = validate_event_object(obj, file=fname, line=lineno,
                                                compat_null_revision=compat_null_revision)
            if obj.get("revision") is None and isinstance(obj, dict) and compat_null_revision:
                compat_count += 1
            if warns:
                result.warnings.extend(warns)
            if errs:
                result.counts["lines_invalid"] += 1
                result.errors.extend(errs)
                continue
            result.counts["lines_valid"] += 1
            rec = EventRecord(data=obj, file=fname, line=lineno,
                              key=(obj["run_id"], obj["producer"], obj["seq"]),
                              canonical=_canonical(obj))
            raw_records.append(rec)

    # ---- De-duplication and key conflicts ----
    by_key: dict[tuple[str, str, int], EventRecord] = {}
    duplicates: list[dict[str, Any]] = []
    conflicts: list[dict[str, Any]] = []
    kept: list[EventRecord] = []
    for rec in raw_records:
        prev = by_key.get(rec.key)
        if prev is None:
            by_key[rec.key] = rec
            kept.append(rec)
            continue
        if prev.canonical == rec.canonical:
            duplicates.append({"key": list(rec.key), "file": rec.file, "line": rec.line,
                               "duplicate_of": {"file": prev.file, "line": prev.line},
                               "action": "dropped_identical"})
            result.counts["duplicates_dropped"] += 1
            result.info.append(issue("duplicate_identical", "identical duplicate line dropped",
                                     severity="info", file=rec.file, line=rec.line,
                                     key=list(rec.key)))
        else:
            sha_prev = hashlib.sha256(prev.canonical.encode("utf-8")).hexdigest()[:12]
            sha_cur = hashlib.sha256(rec.canonical.encode("utf-8")).hexdigest()[:12]
            entry = {"key": list(rec.key), "first": {"file": prev.file, "line": prev.line},
                     "conflict": {"file": rec.file, "line": rec.line},
                     "first_digest": sha_prev, "conflict_digest": sha_cur, "action": "rejected_conflict"}
            conflicts.append(entry)
            result.errors.append(issue("key_conflict", "same (run_id, producer, seq) has different content",
                                       file=rec.file, line=rec.line, key=list(rec.key)))

    # Deterministic analysis order: run_id, producer order, seq.
    producer_rank = {p: i for i, p in enumerate(PRODUCERS)}
    kept.sort(key=lambda r: (r.data["run_id"], producer_rank.get(r.data["producer"], 99),
                             r.data["seq"], r.key))
    result.events = kept
    result.counts["records_kept"] = len(kept)

    # ---- Stream diagnostics ----
    out_of_order: list[dict[str, Any]] = []
    non_mono: list[dict[str, Any]] = []
    stale_gen: list[dict[str, Any]] = []
    missing_seq: list[dict[str, Any]] = []
    orphans: list[dict[str, Any]] = []
    unassociated = 0

    # (file, run_id, producer) order check as lines were parsed
    last_in_file: dict[tuple[str, str, str], int] = {}
    for rec in raw_records:  # raw parse order is file order
        d = rec.data
        fk = (rec.file, d["run_id"], d["producer"])
        prev_seq = last_in_file.get(fk)
        if prev_seq is not None and d["seq"] < prev_seq:
            out_of_order.append({"file": rec.file, "line": rec.line, "key": list(rec.key),
                                 "previous_seq": prev_seq})
            result.warnings.append(issue("out_of_order", "seq decreases within file order",
                                         severity="warning", file=rec.file, line=rec.line,
                                         key=list(rec.key)))
        last_in_file[fk] = d["seq"]

    streams: dict[tuple[str, str], list[EventRecord]] = {}
    for rec in kept:
        streams.setdefault((rec.data["run_id"], rec.data["producer"]), []).append(rec)

    stream_summary: dict[str, Any] = {}
    for (run_id, producer), recs in sorted(streams.items()):
        seqs = sorted(r.data["seq"] for r in recs)
        present = set(seqs)
        max_seq = seqs[-1]
        missing = [s for s in range(1, max_seq + 1) if s not in present]
        if missing:
            missing_seq.append({"run_id": run_id, "producer": producer, "max_seq": max_seq,
                                "missing_count": len(missing), "missing": missing[:200]})
            result.warnings.append(issue("missing_seq", "seq gap in stream",
                                         severity="warning", run_id=run_id, producer=producer,
                                         missing_count=len(missing)))
        # monotonic t_ns per clock in seq order
        last_t: dict[str, tuple[int, int]] = {}
        cap_max: int | None = None
        disp_max: int | None = None
        for rec in sorted(recs, key=lambda r: r.data["seq"]):
            d = rec.data
            clk = d["clock_id"]
            if clk in last_t:
                prev_t, prev_seq = last_t[clk]
                if d["t_ns"] < prev_t:
                    entry = {"run_id": run_id, "producer": producer, "seq": d["seq"],
                             "previous_seq": prev_seq, "clock_id": clk, "event": d["event"]}
                    non_mono.append(entry)
                    result.errors.append(issue("non_monotonic_t_ns", "t_ns decreases in seq order",
                                               file=rec.file, line=rec.line, key=list(rec.key)))
            last_t[clk] = (d["t_ns"], d["seq"])
            for ekey, ecur in (("capture_epoch", d["capture_epoch"]), ("display_epoch", d["display_epoch"])):
                if ecur is None:
                    continue
                if ekey == "capture_epoch":
                    prev_max = cap_max
                else:
                    prev_max = disp_max
                if prev_max is not None and ecur < prev_max:
                    entry = {"run_id": run_id, "producer": producer, "seq": d["seq"],
                             "event": d["event"], "epoch_type": ekey,
                             "value": ecur, "max_seen": prev_max}
                    stale_gen.append(entry)
                    result.warnings.append(issue("stale_generation", "event reports an older generation",
                                                 severity="warning", file=rec.file, line=rec.line,
                                                 field=ekey, key=list(rec.key)))
                else:
                    if ekey == "capture_epoch":
                        cap_max = ecur if cap_max is None else max(cap_max, ecur)
                    else:
                        disp_max = ecur if disp_max is None else max(disp_max, ecur)
        stream_summary["%s/%s" % (run_id, producer)] = {
            "count": len(recs), "max_seq": max_seq, "missing_count": len(missing),
            "events": _count_by(r.data["event"] for r in recs),
            "results": _count_by(r.data["result"] for r in recs),
            "levels": _count_by(r.data["level"] for r in recs),
            "sources": _count_by(r.data["source"] for r in recs),
            "clocks": sorted({r.data["clock_id"] for r in recs}),
        }

    # orphan / unassociated diagnostics
    for rec in kept:
        d = rec.data
        if d["session_id"] is None:
            unassociated += 1
        if declared is not None and declared["active"]:
            for field_name, decl_key in (("session_id", "sessions"), ("turn_id", "turns"),
                                         ("task_id", "tasks"), ("attempt_id", "attempts")):
                val = d.get(field_name)
                if val is not None and val not in declared[decl_key]:
                    entry = {"key": list(rec.key), "field": field_name, "value": val,
                             "event": d["event"]}
                    orphans.append(entry)
                    result.warnings.append(issue("orphan_event", "event references an undeclared %s" % field_name,
                                                 severity="warning", file=rec.file, line=rec.line,
                                                 field=field_name, key=list(rec.key)))
            action_id = d.get("action_id")
            if action_id is not None and action_id not in declared["actions"]:
                entry = {"key": list(rec.key), "field": "action_id", "value": action_id,
                         "event": d["event"]}
                orphans.append(entry)
                result.warnings.append(issue("orphan_event", "event references an undeclared action_id",
                                             severity="warning", file=rec.file, line=rec.line,
                                             field="action_id", key=list(rec.key)))

    result.errors = _dedupe_issues(result.errors)
    result.warnings = _dedupe_issues(result.warnings)
    result.counts["errors"] = len(result.errors)
    result.counts["warnings"] = len(result.warnings)
    result.diagnostics = {
        "duplicates_dropped": len(duplicates),
        "duplicates": duplicates,
        "conflicts": conflicts,
        "out_of_order": out_of_order,
        "missing_seq": missing_seq,
        "non_monotonic_t_ns": non_mono,
        "stale_generation": stale_gen,
        "orphans": orphans,
        "unassociated_events": unassociated,
        "compat_null_revision": compat_count,
        "streams": stream_summary,
        "events_by_name": _count_by(r.data["event"] for r in kept),
        "results_by_value": _count_by(r.data["result"] for r in kept),
        "levels_by_value": _count_by(r.data["level"] for r in kept),
        "sources_by_value": _count_by(r.data["source"] for r in kept),
        "errors_by_code": _count_by(e["code"] for e in result.errors),
        "warnings_by_code": _count_by(w["code"] for w in result.warnings),
    }
    return result


def _count_by(values: Iterable[str]) -> dict[str, int]:
    out: dict[str, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return dict(sorted(out.items()))


def _manifest_declarations(manifest: dict[str, Any] | None) -> dict[str, Any] | None:
    if not isinstance(manifest, dict):
        return None
    actions = manifest.get("expected_actions")
    if not isinstance(actions, list) or not actions:
        return None
    sets: dict[str, set[str]] = {"sessions": set(), "turns": set(), "tasks": set(),
                                 "attempts": set(), "actions": set()}
    for item in actions:
        if not isinstance(item, dict):
            continue
        for field_name, decl_key in (("session_id", "sessions"), ("turn_id", "turns"),
                                     ("task_id", "tasks"), ("attempt_id", "attempts"),
                                     ("action_id", "actions")):
            val = item.get(field_name)
            if isinstance(val, str) and val:
                sets[decl_key].add(val)
    return {"active": True, **sets}


def manifest_declarations(manifest: dict[str, Any]) -> dict[str, set[str]]:
    """Public helper used by timeline for orphan/association reporting."""
    out = _manifest_declarations(manifest) or {}
    return {k: set(v) for k, v in out.items() if k in ("sessions", "turns", "tasks", "attempts", "actions")}