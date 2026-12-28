"""P4.1 producer B - engine and per-turn stream (host-only adapter).

The call pattern is owned by the mainline (``RuntimeHook.live_capture_factory``)::

    engine = AsrEngine(config)                              # or AsrEngine(decoder=..., config=...)
    await engine.warmup(config)                             # loads weights once; idempotent
    stream = engine.open(session_id, turn_id, capture_epoch)   # synchronous, one per turn
    text = await stream.preview_local(cumulative_pcm)       # cumulative mode (mainline default)
    final = await stream.transcribe_local(utterance_pcm)
    await stream.cancel("revoked")                          # only when the turn is withdrawn
    await stream.close()                                    # always; idempotent
    await engine.close()

Contracts implemented here (all covered by ``tests/p4_asr``):

* Input is 24 kHz mono PCM16LE. Cumulative inputs are checked byte for byte
  against the accepted prefix; only new samples are decoded. A prefix that
  shrinks or changes is rejected for previews and decoded from scratch on a
  fresh stream for the final - never spliced. Push mode takes exactly one
  480-sample frame per call with a continuous u32 ``seq`` (wrap allowed); a gap
  breaks the stream and everything after it is refused.
* One mode per turn: the first input decides between ``push`` and cumulative;
  mixing is refused so nothing is fed twice.
* The final always covers the complete input, is idempotent for the same bytes
  and never reuses a partial. Silence (measured on the input) is ``""``; a
  decoder failure is an exception (``AsrFailed``), never an empty string.
* After ``cancel``/``close``/revoke no text leaves the stream and a late decode
  result is discarded. At most one valid final exists per turn.
* Text post-processing only strips non-speech noise tags; negations, numbers,
  correction words, units and pronouns are preserved and their loss is refused.
* Diagnostics (P4.1 JSONL events ``partial.first`` / ``transcript.final``) never
  contain transcript text, audio, tokens, user names or private paths.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time
from collections import Counter
from dataclasses import dataclass
from typing import Any, Callable

from freefall.audio.utterance import clean_transcript, heard_speech

from .decoder import (
    FRAME_BYTES, FRAME_SAMPLES, INPUT_RATE, U32_MASK, ContractDecoder, DecodeOutcome, Decoder,
    DecoderError, DecoderStream, DecoderUnavailable, SherpaDecoder,
)
from .pool import DecodePool, Job, JobDiscarded, PoolOverflow, PoolRejected

SCHEMA = "p4.1"
PRODUCER = "B"
EVENT_PARTIAL_FIRST = "partial.first"
EVENT_FINAL = "transcript.final"
REQUIRED_EVENT_FIELDS = (
    "schema", "producer", "run_id", "session_id", "turn_id", "task_id", "attempt_id", "revision",
    "capture_epoch", "display_epoch", "seq", "event", "clock_id", "t_ns", "error_ns", "level",
    "source", "result",
)
RESULTS = ("ok", "blocked", "failed", "timeout", "unknown")
LEVELS = ("L1", "L2", "L3", "L4")
SOURCES = ("physical", "synthetic", "replay", "process", "model", "oracle")
_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_RUN_ID_RE = re.compile(r"[a-z0-9][a-z0-9_-]{0,31}")
_CLOCK_RE = re.compile(r"[a-z0-9][a-z0-9._-]{0,31}")
_EXTRA_CODE_RE = re.compile(r"[A-Za-z0-9_.:-]{0,64}")


# ------------------------------------------------------------------ errors


class AsrError(RuntimeError):
    """Base class. ``code`` is a stable short code for the diagnostic side channel."""

    code = "asr_error"

    def __init__(self, detail: str = "", *, code: str | None = None):
        super().__init__(detail or code or self.code)
        if code:
            self.code = code
        self.detail = detail


class AsrRejected(AsrError):
    """Input refused before anything was fed (validation, identity, mode, state)."""

    code = "rejected"


class AsrFailed(AsrError):
    """Recognition failure. Must not be reported or treated as silence."""

    code = "failed"


class AsrTimeout(AsrFailed):
    code = "timeout"


class AsrUnavailable(AsrError):
    """The offline runtime or its weights are missing; nothing was downloaded."""

    code = "unavailable"

    def __init__(self, detail: str = "", *, missing: tuple[str, ...] = ()):
        super().__init__(detail or "local ASR unavailable", code="unavailable")
        self.missing = tuple(missing)


# ------------------------------------------------------------------ config


@dataclass(frozen=True)
class AsrConfig:
    """Host-supplied configuration. Only 24 kHz mono PCM16LE is accepted.

    ``hotwords_file`` is the only vocabulary input: a file the host or the user
    supplies. This package never generates one and never reads worksheets,
    answer keys or model output to build one.
    """

    sample_rate: int = INPUT_RATE
    frame_samples: int = FRAME_SAMPLES
    max_utterance_s: float = 20.0
    workers: int = 1
    max_pending: int = 64
    max_text_chars: int = 4000
    preview_timeout_s: float | None = None      # applied inside the adapter only when set
    final_timeout_s: float | None = None
    model_dir: str | None = None
    extra_model_roots: tuple[str, ...] = ()
    model_rate: int = 16000
    num_threads: int = 2
    provider: str = "cpu"
    greedy: bool = True
    hotwords_file: str | None = None
    hotwords_score: float = 1.5
    model_sha256: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if self.sample_rate != INPUT_RATE:
            raise ValueError("only 24 kHz mono PCM16LE input is supported")
        if self.frame_samples != FRAME_SAMPLES:
            raise ValueError("push frames are 480 samples (20 ms at 24 kHz)")
        if not 0 < self.max_utterance_s <= 120:
            raise ValueError("max_utterance_s must be in (0, 120]")
        if self.workers < 1 or self.max_pending < 1 or self.max_text_chars < 1:
            raise ValueError("workers, max_pending and max_text_chars must be >= 1")
        if self.model_rate <= 0:
            raise ValueError("model_rate must be positive")

    @property
    def max_utterance_bytes(self) -> int:
        return int(self.max_utterance_s * self.sample_rate) * 2


# ------------------------------------------------------------------ events


class EventSink:
    """P4.1 JSONL writer, one file per producer run. UTF-8, one object per line.

    Extra keyword arguments are B-only optional fields and must be short codes or
    numbers: strings that look like paths or long text are refused, so a transcript
    can never leak into the event stream by accident.
    """

    def __init__(self, run_id: str, *, path: str | os.PathLike | None = None, clock_id: str = "local",
                 level: str = "L1", source: str = "synthetic", error_ns: int | None = None,
                 producer: str = PRODUCER):
        if not _RUN_ID_RE.fullmatch(run_id or ""):
            raise ValueError("run_id must match [a-z0-9][a-z0-9_-]{0,31}")
        if not _CLOCK_RE.fullmatch(clock_id or ""):
            raise ValueError("clock_id must be a short anonymous label")
        if level not in LEVELS or source not in SOURCES:
            raise ValueError("invalid level or source")
        if error_ns is not None and (type(error_ns) is not int or error_ns < 0):
            raise ValueError("error_ns must be a non-negative int or None")
        self.run_id = run_id
        self.clock_id = clock_id
        self.level = level
        self.source = source
        self.error_ns = error_ns
        self.producer = producer
        self.lines: list[dict[str, Any]] = []
        self.seq = 0
        self._lock = threading.Lock()
        self._fh = None
        if path is not None:
            # Exclusive creation: a second producer can never append to the same file.
            self._fh = open(os.fspath(path), "x", encoding="utf-8", newline="\n")
        self._opened = self._fh is not None

    def emit(self, *, session_id: str | None, turn_id: str | None, capture_epoch: int | None, event: str,
             result: str = "ok", level: str | None = None, source: str | None = None,
             ids: dict[str, Any] | None = None, **extra: Any) -> dict[str, Any]:
        if result not in RESULTS:
            raise ValueError("invalid result")
        for key, value in extra.items():
            if key in REQUIRED_EVENT_FIELDS or key in ("action_id", "sample_id"):
                raise ValueError(f"{key} is a P4.1 field, not an extra")
            if isinstance(value, str) and not _EXTRA_CODE_RE.fullmatch(value):
                # Structural privacy rule: an extra may only be a short ASCII code. Any
                # transcript (Chinese, spaces, punctuation), path or long text is refused.
                raise ValueError(f"event extra {key!r} must be a short ASCII code, not text or a path")
        ids = ids or {}
        revision = ids.get("revision")
        if revision is None:
            revision = 0            # P4.1: revision is a required int; unbound means revision 0
        elif type(revision) is not int or revision < 0:
            raise ValueError("revision must be a non-negative int (defaults to 0)")
        with self._lock:
            self.seq += 1
            record: dict[str, Any] = {
                "schema": SCHEMA, "producer": self.producer, "run_id": self.run_id,
                "session_id": session_id, "turn_id": turn_id,
                "task_id": ids.get("task_id"), "attempt_id": ids.get("attempt_id"),
                "revision": revision,
                "capture_epoch": capture_epoch, "display_epoch": ids.get("display_epoch"),
                "seq": self.seq, "event": event, "clock_id": self.clock_id,
                "t_ns": time.monotonic_ns(), "error_ns": self.error_ns,
                "level": level or self.level, "source": source or self.source, "result": result,
            }
            record.update(extra)
            self.lines.append(record)
            if self._fh is not None:
                self._fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
                self._fh.flush()
        return record

    @property
    def closed(self) -> bool:
        """True once ``close()`` released the file (an in-memory sink has nothing to release)."""
        return self._opened and self._fh is None

    def close(self) -> None:
        with self._lock:
            if self._fh is not None:
                self._fh.close()
                self._fh = None

    def __enter__(self) -> "EventSink":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ------------------------------------------------------- text protection


_PROTECTED = (
    # negation
    "不", "别", "没", "未", "无", "非", "勿", "莫", "no", "not", "never", "don't", "do not", "stop", "cancel",
    # correction words
    "不对", "不是", "而是", "改为", "改成", "换成", "算了", "重新", "更正", "等等", "等一下", "说错", "instead",
    "actually", "rather",
    # pronouns and deixis
    "这个", "那个", "这里", "那里", "这儿", "那儿", "这", "那", "它", "他们", "她们", "它们", "他", "她",
    "this", "that", "here", "there", "it", "them",
    # units
    "元", "块", "万", "千", "百", "十", "亿", "个", "条", "行", "列", "年", "月", "日", "号", "点", "%", "％",
    "kg", "cm", "mm", "km", "min", "ms", "小时", "分钟", "秒",
)
NUMBER_RE = re.compile(r"\d+(?:\.\d+)?|[零一二三四五六七八九十百千万亿两点]{1,}")
_ASCII_PROTECTED = tuple(t for t in _PROTECTED if t.isascii())
_CJK_PROTECTED = tuple(t for t in _PROTECTED if not t.isascii())
_ASCII_PROTECTED_RE = re.compile(r"(?<![a-z0-9'])(" + "|".join(re.escape(t) for t in sorted(_ASCII_PROTECTED, key=len, reverse=True)) + r")(?![a-z0-9'])")


def protected_tokens(text: str) -> Counter:
    """Negations, numbers, correction words, pronouns and units found in ``text`` (lower-cased).

    Latin words count as whole words ("no" is not matched inside "noise"); CJK tokens
    are counted as substrings, as Chinese has no word boundaries.
    """
    low = text.lower()
    counts = Counter(m.group(0) for m in NUMBER_RE.finditer(low))
    counts.update(m.group(1) for m in _ASCII_PROTECTED_RE.finditer(low))
    for token in _CJK_PROTECTED:
        n = low.count(token)
        if n:
            counts[token] += n
    return counts


def has_valid_word(text: str) -> bool:
    """A word other than a filler: used for the "first valid word" latency metric."""
    words = re.findall(r"[\u4e00-\u9fff]+|[A-Za-z0-9]+", text or "")
    fillers = {"嗯", "呃", "啊", "哦", "唉", "呃嗯", "嗯嗯", "uh", "um", "hmm", "er"}
    return any(w.lower() not in fillers for w in words)


def postprocess(raw: str, *, max_chars: int = 4000) -> str:
    """The only text rewriting this package does.

    Strips non-speech noise tags ("[BLANK_AUDIO]", "(coughing)"), trims and collapses
    whitespace. It never drops, reorders or normalises negations, numbers, correction
    words, units, pronouns, digit script (一万 stays 一万, 10000 stays 10000), letter
    case (A03 stays A03) or punctuation. A result that would lose a protected token,
    or exceed ``max_chars``, is refused (raised), never truncated: a cut-off "不要"
    turns a refusal into a command.
    """
    if not isinstance(raw, str):
        raise AsrFailed("decoder returned a non-string", code="non_text")
    text = " ".join(clean_transcript(raw).split())
    if len(text) > max_chars:
        raise AsrFailed(f"transcript of {len(text)} chars exceeds the {max_chars} limit", code="text_too_long")
    lost = protected_tokens(raw) - protected_tokens(text)
    if lost:
        raise AsrFailed("post-processing would drop protected tokens: " + ",".join(sorted(lost)),
                        code="text_protection")
    return text


def _common_prefix(a: str, b: str) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


_CODE_CLEAN = re.compile(r"[^A-Za-z0-9_.-]+")


def event_code(value: Any, default: str = "unknown") -> str:
    """Turn a host-supplied reason into a short code an event may carry (no paths, no text)."""
    text = _CODE_CLEAN.sub("_", str(value or "")).strip("._")[:32]
    return text or default


class _Hypotheses:
    """Tracks how the partial hypothesis evolved (diagnostics only, no decisions)."""

    def __init__(self) -> None:
        self.last = ""
        self.changes = 0
        self.retractions = 0
        self.stable_prefix = 0

    def update(self, text: str) -> None:
        if not text or text == self.last:
            return
        if not self.last:
            self.changes += 1
            self.stable_prefix = 0
        elif text.startswith(self.last):
            self.changes += 1
            self.stable_prefix = len(self.last)
        else:
            self.changes += 1
            self.retractions += 1
            self.stable_prefix = _common_prefix(self.last, text)
        self.last = text


# ------------------------------------------------------------------ stream


class AsrStream:
    """One utterance. Created by ``AsrEngine.open``; never constructed directly.

    All public methods are coroutines except ``confirmed_segment``, ``bind``,
    ``check_identity`` and ``diagnostics``. ``cancel`` and ``close`` are idempotent
    and either may follow the other.
    """

    def __init__(self, engine: "AsrEngine", session_id: str, turn_id: str, capture_epoch: int | None, serial: int):
        self.engine = engine
        self.session_id = session_id
        self.turn_id = turn_id
        self.capture_epoch = capture_epoch
        self.key = (id(engine), serial)
        self.opened_ns = time.monotonic_ns()
        self._config = engine.config
        self._hint = f"{session_id}/{turn_id}"
        self._decoder_stream: DecoderStream | None = None   # worker thread only
        self._rebuild = False                                # written on the loop, read on the worker
        self._accepted = b""                                 # last accepted cumulative PCM
        self._pushed: list[bytes] = []
        self._pushed_bytes = 0
        self._expected_seq: int | None = None
        self._mode: str | None = None
        self._audible = False
        self._scanned = 0                                    # accepted bytes whose audibility is known
        self._decoded_upto = 0                               # accepted bytes a completed decode already covers
        self._final_pcm: bytes | None = None
        self._final_text: str | None = None
        self._final_job: Job | None = None
        self._final_count = 0
        self._hyp = _Hypotheses()
        self._first_text_ns: int | None = None
        self._span: tuple[int, int] | None = None
        self._cancelled = False
        self._closed = False
        self._withdrawn = False
        self._broken = False
        self._broken_reason = ""
        self._reason = ""
        self._generation = 0
        self._ids: dict[str, Any] = {"task_id": None, "attempt_id": None, "revision": 0, "display_epoch": None}
        self.decode_seq = 0
        self.rebuilds = 0
        self.previews_requested = 0
        self.previews_decoded = 0
        self.previews_skipped = 0
        self.diag: dict[str, Any] = {}

    # ----------------------------------------------------------- views
    @property
    def mode(self) -> str | None:
        return self._mode

    @property
    def cancelled(self) -> bool:
        return self._cancelled

    @property
    def closed(self) -> bool:
        return self._closed

    @property
    def broken(self) -> bool:
        return self._broken

    @property
    def final_count(self) -> int:
        """Valid finals delivered for this turn: 0 or 1."""
        return self._final_count

    @property
    def final_text(self) -> str | None:
        return self._final_text

    @property
    def accepted_bytes(self) -> int:
        return self._pushed_bytes if self._mode == "push" else len(self._accepted)

    def diagnostics(self) -> dict[str, Any]:
        """Text-free diagnostic snapshot (sample ranges are input samples, half-open)."""
        d = dict(self.diag)
        d.update(mode=self._mode, accepted_bytes=self.accepted_bytes, accepted_samples=self.accepted_bytes // 2,
                 cancelled=self._cancelled, closed=self._closed, broken=self._broken, broken_reason=self._broken_reason,
                 final_count=self._final_count, previews_requested=self.previews_requested,
                 previews_decoded=self.previews_decoded, previews_skipped=self.previews_skipped, rebuilds=self.rebuilds,
                 hypothesis_changes=self._hyp.changes, retractions=self._hyp.retractions,
                 stable_prefix_chars=self._hyp.stable_prefix, is_double=self.engine.is_double)
        return d

    def bind(self, *, task_id: str | None = None, attempt_id: str | None = None, revision: int | None = None,
             display_epoch: int | None = None) -> None:
        """Attach upstream identifiers the host already knows. Nothing is guessed or inherited.

        ``revision`` is a required P4.1 int: an unbound stream (or ``revision=None``) uses 0.
        ``task_id``, ``attempt_id`` and ``display_epoch`` stay null until bound.
        """
        for name, value in (("task_id", task_id), ("attempt_id", attempt_id)):
            if value is not None and not _ID_RE.fullmatch(value):
                raise AsrRejected(f"invalid {name}", code="identity")
        if revision is None:
            revision = 0
        if type(revision) is not int or revision < 0:
            raise AsrRejected("invalid revision", code="identity")
        if display_epoch is not None and (type(display_epoch) is not int or display_epoch < 0):
            raise AsrRejected("invalid display_epoch", code="identity")
        self._ids.update(task_id=task_id, attempt_id=attempt_id, revision=revision, display_epoch=display_epoch)

    # ----------------------------------------------------------- checks
    def _require_live(self) -> None:
        if self._closed:
            raise AsrRejected("stream closed", code="closed")
        if self._cancelled:
            raise AsrRejected(f"stream cancelled ({self._reason})", code="cancelled")
        if self._broken:
            raise AsrRejected(f"stream broken ({self._broken_reason})", code="broken")

    def check_identity(self, *, session_id: str | None = None, capture_epoch: int | None = None) -> None:
        """Refuse input for another session or capture epoch (a stream is bound at ``open``)."""
        if session_id is not None and session_id != self.session_id:
            raise AsrRejected("session identity mismatch", code="identity")
        if capture_epoch is not None and capture_epoch != self.capture_epoch:
            raise AsrRejected("capture epoch mismatch", code="identity")
        if self.engine.is_revoked(self.capture_epoch):
            raise AsrRejected("capture epoch was revoked", code="identity")

    def _require_mode(self, mode: str) -> None:
        if self._mode is None:
            self._mode = mode
        elif self._mode != mode:
            raise AsrRejected(f"turn already fed in {self._mode} mode", code="mode_conflict")

    def _validate(self, pcm: Any, *, frame: bool = False) -> bytes:
        if isinstance(pcm, (bytes, bytearray, memoryview)):
            data = bytes(pcm)
        else:
            raise AsrRejected(f"PCM must be bytes-like, got {type(pcm).__name__}", code="invalid_pcm")
        if len(data) % 2:
            raise AsrRejected("odd byte length", code="invalid_pcm")
        limit = self._config.max_utterance_bytes
        if len(data) > limit:
            raise AsrRejected(f"{len(data)} bytes exceed the {limit} byte budget", code="oversize")
        if frame and len(data) != FRAME_BYTES:
            raise AsrRejected(f"push frames are {FRAME_BYTES} bytes, got {len(data)}", code="frame_size")
        return data

    def _scan_delta(self, delta: bytes) -> bool:
        """Audibility of ``delta`` only (push frames and final tails). The prefix is never rescanned."""
        if delta and not self._audible:
            self._audible = heard_speech(delta, self._config.sample_rate)
        return self._audible

    def _scan_upto(self, data: bytes) -> bool:
        """Audibility of the newly accepted bytes of a cumulative buffer."""
        if len(data) > self._scanned:
            self._scan_delta(data[self._scanned:])
            self._scanned = len(data)
        return self._audible

    def _break(self, reason: str) -> None:
        self._broken = True
        self._broken_reason = reason

    # ----------------------------------------------------------- jobs
    def _live_for(self, generation: int) -> Callable[[], bool]:
        return lambda: (not self._cancelled and not self._closed and self._generation == generation
                        and not self.engine.is_revoked(self.capture_epoch))

    def _ensure_decoder_stream(self) -> DecoderStream:  # worker thread
        if self._decoder_stream is None:
            self._decoder_stream = self.engine.decoder.create_stream(self._hint)
        elif self._rebuild:
            self._decoder_stream = self.engine.decoder.create_stream(self._hint)
            self.rebuilds += 1
        self._rebuild = False
        return self._decoder_stream

    def _run_prefix(self, data: bytes, *, final: bool) -> Callable[[], DecodeOutcome]:
        def run() -> DecodeOutcome:
            t0 = time.monotonic_ns()
            ds = self._ensure_decoder_stream()
            before = ds.samples_consumed
            text = ds.finish(data) if final else ds.decode_prefix(data)
            span = None if final else ds.confirmed_span()
            return DecodeOutcome(text, before, ds.samples_consumed, time.monotonic_ns() - t0,
                                 getattr(ds, "decode_calls", 0), span)

        return run

    def _run_delta(self, delta: bytes) -> Callable[[], DecodeOutcome]:
        def run() -> DecodeOutcome:
            t0 = time.monotonic_ns()
            ds = self._ensure_decoder_stream()
            before = ds.samples_consumed
            ds.feed(delta)
            text = ds.decode()
            return DecodeOutcome(text, before, ds.samples_consumed, time.monotonic_ns() - t0,
                                 getattr(ds, "decode_calls", 0), ds.confirmed_span())

        return run

    def _engine_fields(self) -> dict[str, Any]:
        return {"engine": self.engine.decoder.name, "engine_version": self.engine.decoder.version,
                "is_double": self.engine.is_double, "mode": self._mode, "audible": self._audible}

    def _emit(self, event: str, result: str, **extra: Any) -> dict[str, Any]:
        sink = self.engine.sink
        if sink is None:
            return {}
        level = "L1" if self.engine.is_double else None
        source = "synthetic" if self.engine.is_double else None
        return sink.emit(session_id=self.session_id, turn_id=self.turn_id, capture_epoch=self.capture_epoch,
                         event=event, result=result, level=level, source=source, ids=self._ids, **extra)

    def _emit_diag(self, event: str, result: str, diag: dict[str, Any]) -> None:
        self._emit(event, result, **diag)

    def _on_decoded(self, job: Job, *, final: bool) -> None:
        self.decode_seq += 1
        diag: dict[str, Any] = {
            **self._engine_fields(), "kind": job.kind, "decode_seq": self.decode_seq,
            "sample_start": 0,                              # the hypothesis always covers [0, sample_end)
            "sample_end": self.accepted_bytes // 2,
            "input_bytes": self.accepted_bytes, "input_samples": self.accepted_bytes // 2,
            "decode_ms": round(job.elapsed_ms, 3), "queued_ms": round(job.queued_ms, 3),
            "since_open_ms": round((time.monotonic_ns() - self.opened_ns) / 1e6, 3), "decoded": True,
        }
        if job.error is not None:                           # the decoder itself raised
            diag.update(code=event_code(getattr(job.error, "code", type(job.error).__name__), "decoder_failed"),
                        text_chars=0)
            self.diag = diag
            if final:
                self._emit_diag(EVENT_FINAL, "failed", diag)
            return
        outcome: DecodeOutcome = job.result
        diag["sample_end"] = outcome.samples_end
        diag["new_from_sample"] = outcome.samples_start     # where this decode's new input began
        try:
            text = postprocess(outcome.text, max_chars=self._config.max_text_chars)
        except AsrFailed as exc:
            job.error = exc
            diag.update(code=exc.code, text_chars=0)
            self.diag = diag
            if final:
                self._emit_diag(EVENT_FINAL, "failed", diag)
            return
        job.text = text
        diag["text_chars"] = len(text)
        self._decoded_upto = max(self._decoded_upto, outcome.samples_end * 2)
        if final:
            self._final_text = text
            self._final_count += 1
            self._hyp.update(text)
            diag.update(code="ok" if text else "no_text", final_count=self._final_count,
                        hypothesis_changes=self._hyp.changes,
                        retractions=self._hyp.retractions, stable_prefix_chars=self._hyp.stable_prefix)
            self.diag = diag
            self._emit_diag(EVENT_FINAL, "ok", diag)
            return
        self.previews_decoded += 1
        self._hyp.update(text)
        span = outcome.confirmed_span
        if (span is not None and type(span[0]) is int and type(span[1]) is int
                and 0 <= span[0] < span[1] < self.accepted_bytes // 2):
            self._span = (span[0], span[1])
        diag.update(code="ok" if text else "no_text", hypothesis_changes=self._hyp.changes,
                    retractions=self._hyp.retractions, stable_prefix_chars=self._hyp.stable_prefix)
        self.diag = diag
        if text and self._first_text_ns is None:
            self._first_text_ns = time.monotonic_ns()
            diag["first_text_after_open_ms"] = round((self._first_text_ns - self.opened_ns) / 1e6, 3)
            self._emit_diag(EVENT_PARTIAL_FIRST, "ok", diag)

    def _outcome(self, job: Job) -> str:
        err = job.error
        if err is None:
            return job.text or ""
        if isinstance(err, AsrError):
            raise err
        if isinstance(err, JobDiscarded):
            code = "cancelled" if self._cancelled else "closed"
            raise AsrRejected(f"decode result discarded ({err.reason})", code=code)
        if isinstance(err, DecoderError):
            raise AsrFailed(err.detail or err.code, code=err.code)
        if isinstance(err, PoolRejected):
            raise AsrRejected(str(err), code=err.code)
        raise AsrFailed(f"decode failed: {type(err).__name__}", code="decode_failed")

    async def _wait(self, job: Job, timeout_s: float | None, *, final: bool) -> str:
        waiter = self.engine.pool.wait(job)
        if timeout_s is not None and not waiter.done():
            try:
                async with asyncio.timeout(timeout_s):
                    await waiter
            except TimeoutError:
                if final:
                    self._emit(EVENT_FINAL, "timeout", **self._engine_fields(), kind="final", code="timeout",
                               decoded=False, decode_seq=self.decode_seq, sample_start=0,
                               sample_end=len(self._final_pcm or b"") // 2,
                               input_bytes=len(self._final_pcm or b""), input_samples=len(self._final_pcm or b"") // 2,
                               text_chars=0, final_count=self._final_count)
                raise AsrTimeout(f"{job.kind} decode exceeded {timeout_s}s", code="timeout")
        else:
            await waiter
        return self._outcome(job)

    def _final_timeout(self, timeout_s: float | None) -> float | None:
        return self._config.final_timeout_s if timeout_s is None else timeout_s

    def _preview_timeout(self, timeout_s: float | None) -> float | None:
        return self._config.preview_timeout_s if timeout_s is None else timeout_s

    def _submit_preview_job(self, run: Callable[[], DecodeOutcome]) -> Job | None:
        gen = self._generation
        try:
            return self.engine.pool.submit_preview(self.key, run, live=self._live_for(gen),
                                                   on_done=lambda job: self._on_decoded(job, final=False))
        except PoolOverflow:
            return None   # a preview is best effort: skipped, never queued beyond the bound

    # ----------------------------------------------------------- API
    async def preview_local(self, cumulative_pcm: bytes, *, timeout_s: float | None = None,
                            capture_epoch: int | None = None) -> str:
        """Cumulative mode: decode only what is new in ``cumulative_pcm`` and return the hypothesis."""
        self._require_live()
        self.check_identity(capture_epoch=capture_epoch)
        data = self._validate(cumulative_pcm)
        self._require_mode("cumulative")
        if self._final_job is not None:
            raise AsrRejected("turn is finalizing", code="finalized")
        if self._accepted and not data.startswith(self._accepted):
            # Truncated or changed prefix: refuse, never splice. State is untouched.
            raise AsrRejected("cumulative PCM is not a byte-exact extension of the accepted prefix",
                              code="prefix_mismatch")
        self._accepted = data
        self.previews_requested += 1
        if len(data) <= self._decoded_upto:
            return self._hyp.last      # nothing new since the last decode: no job, no replay
        if not self._scan_upto(data):
            self.previews_skipped += 1
            return ""      # silence: nothing to decode, "" is the honest preview
        job = self._submit_preview_job(self._run_prefix(data, final=False))
        if job is None:
            self.previews_skipped += 1
            return ""      # queue saturated: this preview is skipped (counted in pool stats)
        return await self._wait(job, self._preview_timeout(timeout_s), final=False)

    async def push(self, seq: int, pcm20: bytes, *, timeout_s: float | None = None,
                   capture_epoch: int | None = None) -> str:
        """Push mode: one 480-sample frame with a continuous u32 ``seq`` (wrap allowed)."""
        self._require_live()
        self.check_identity(capture_epoch=capture_epoch)
        if type(seq) is not int or not 0 <= seq <= U32_MASK:
            raise AsrRejected("seq must be an int in [0, 2**32)", code="invalid_seq")
        data = self._validate(pcm20, frame=True)
        self._require_mode("push")
        if self._final_job is not None:
            raise AsrRejected("turn is finalizing", code="finalized")
        if self._pushed_bytes + len(data) > self._config.max_utterance_bytes:
            self._break("oversize")
            raise AsrRejected("pushed audio exceeds the utterance budget", code="oversize")
        if self._expected_seq is not None and seq != self._expected_seq:
            self._break("frame_gap")
            raise AsrRejected(f"frame sequence gap: expected {self._expected_seq}, got {seq}", code="frame_gap")
        self._expected_seq = (seq + 1) & U32_MASK
        self._pushed.append(data)
        self._pushed_bytes += len(data)
        if not self._scan_delta(data):
            self.previews_skipped += 1
            return ""
        job = self._submit_preview_job(self._run_delta(data))
        if job is None:
            self.previews_skipped += 1
            return ""
        return await self._wait(job, self._preview_timeout(timeout_s), final=False)

    async def transcribe_local(self, utterance_pcm: bytes, *, timeout_s: float | None = None,
                               capture_epoch: int | None = None) -> str:
        """Decode the complete utterance. Idempotent for the same bytes; one valid final per turn."""
        try:
            self._require_live()
        except AsrRejected as exc:
            if exc.code in ("closed", "cancelled", "broken"):
                # Evidence for E12: a final was attempted after the stream was withdrawn/broken.
                self._emit_diag(EVENT_FINAL, "blocked", {**self._engine_fields(), "kind": "final",
                                                         "code": exc.code, "delivered": False, "decoded": False})
            raise
        self.check_identity(capture_epoch=capture_epoch)
        data = self._validate(utterance_pcm)
        if self._final_job is not None:
            if data != self._final_pcm:
                raise AsrRejected("a different final was already requested for this turn", code="final_conflict")
            return await self._wait(self._final_job, self._final_timeout(timeout_s), final=True)
        if self._mode is None:
            self._require_mode("cumulative")
        if self._mode == "push":
            if not self._pushed_matches(data):
                raise AsrRejected("utterance PCM does not match the pushed frames", code="prefix_mismatch")
            tail = data[self._pushed_bytes:]
            audible = self._scan_delta(tail)
        else:
            if self._accepted and not data.startswith(self._accepted):
                # The final is the authoritative complete input: decode it from scratch on a
                # fresh stream instead of splicing it onto a different prefix.
                self._rebuild = True
                self._audible, self._scanned = False, 0
            self._accepted = data
            audible = self._scan_upto(data)
        if not audible:
            self._final_pcm, self._final_text, self._final_count = data, "", 1
            diag = {**self._engine_fields(), "kind": "final", "code": "silence", "decoded": False, "silence": True,
                    "final_count": 1, "decode_seq": self.decode_seq, "sample_start": 0,
                    "sample_end": len(data) // 2, "input_bytes": len(data), "input_samples": len(data) // 2,
                    "text_chars": 0, "decode_ms": 0.0, "queued_ms": 0.0,
                    "since_open_ms": round((time.monotonic_ns() - self.opened_ns) / 1e6, 3),
                    "hypothesis_changes": self._hyp.changes, "retractions": self._hyp.retractions,
                    "stable_prefix_chars": self._hyp.stable_prefix}
            self.diag = diag
            self._emit_diag(EVENT_FINAL, "ok", diag)
            return ""
        gen = self._generation
        job = self.engine.pool.submit_final(self.key, self._run_prefix(data, final=True),
                                            live=self._live_for(gen),
                                            on_done=lambda j: self._on_decoded(j, final=True))
        self._final_job = job
        self._final_pcm = data
        return await self._wait(job, self._final_timeout(timeout_s), final=True)

    def _pushed_matches(self, data: bytes) -> bool:
        if len(data) < self._pushed_bytes:
            return False
        pos = 0
        for frame in self._pushed:
            if data[pos:pos + len(frame)] != frame:
                return False
            pos += len(frame)
        return True

    def confirmed_segment(self):
        """Independent stable clause span as the mainline's ``Segment`` (uid, start, end, stable, boundary).

        Returns ``None`` unless the decoder itself reported a stable clause span that lies
        strictly inside the accepted audio. The object is ``aivela.integration.clause_gate.Segment``
        (read-only import); the mainline re-decodes ``pcm[2*start:2*end]`` and must agree.
        """
        if self._closed or self._cancelled or self._broken or self._final_job is not None or self._span is None:
            return None
        start, end = self._span
        if not (type(start) is int and type(end) is int and 0 <= start < end < self.accepted_bytes // 2):
            return None
        try:
            from aivela.integration.clause_gate import Segment   # lazy: this import is heavy
        except Exception:  # noqa: BLE001 - mainline moved the type: no segment rather than a look-alike
            return None
        return Segment(self.turn_id, start, end, True, True)

    # ----------------------------------------------------------- lifecycle
    def _mark_cancelled(self, reason: str) -> bool:
        """Flags only; safe from any thread. Returns True on the first withdrawal."""
        if self._closed:
            return False
        first = not self._cancelled
        self._cancelled = True
        self._reason = str(reason or "cancelled")[:64]
        self._generation += 1
        return first

    def _after_withdraw(self) -> None:  # loop thread only; idempotent
        if self._withdrawn:
            return
        self._withdrawn = True
        # A final that already settled (delivered or failed) is not "blocked" by a later close.
        blocked = self._final_job is not None and not self._final_job.settled
        self.engine.pool.cancel(self.key)
        self.engine._retire(self)
        if blocked:
            self.diag = {**self.diag, "kind": "final", "code": event_code(self._reason, "closed"),
                         "delivered": False}
            self._emit_diag(EVENT_FINAL, "blocked", self.diag)

    async def cancel(self, reason: str = "cancelled") -> bool:
        """Withdraw the turn (revoked, aborted, broken). Late results are discarded. Idempotent."""
        if not self._mark_cancelled(reason):
            return False
        self._after_withdraw()
        return True

    async def close(self) -> None:
        """Release the turn. Always called by the host, also after ``cancel``. Idempotent."""
        if self._closed:
            return
        self._closed = True
        self._generation += 1
        self._after_withdraw()
        self._decoder_stream = None


# ------------------------------------------------------------------ engine


class AsrEngine:
    """Warmed weights (one decoder) shared by strictly isolated per-turn streams.

    ``decoder`` may be injected for tests (``ContractDecoder``). Without one, ``warmup``
    builds ``SherpaDecoder`` from the configuration; when the runtime or the weights
    are missing it raises ``AsrUnavailable`` and records the status - it never
    downloads, never installs and never falls back to a cloud service.
    """

    def __init__(self, decoder: Decoder | None = None, *, config: AsrConfig | None = None,
                 sink: EventSink | None = None, close_decoder: bool = True):
        self.config = config or AsrConfig()
        if not isinstance(self.config, AsrConfig):
            raise TypeError("config must be AsrConfig")
        self.decoder = decoder
        self.sink = sink
        self.close_decoder = close_decoder
        self.pool: DecodePool | None = None
        self.is_double = bool(getattr(decoder, "is_double", False))
        self.revoked_epochs: set[int] = set()
        self._live: dict[tuple[str, str], AsrStream] = {}
        self._serial = 0
        self._state = "cold"
        self._status: dict[str, Any] = {"status": "cold", "is_double": self.is_double}
        self._warm_lock: asyncio.Lock | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    # ----------------------------------------------------------- views
    @property
    def state(self) -> str:
        return self._state

    @property
    def live_streams(self) -> int:
        return len(self._live)

    def is_revoked(self, capture_epoch: int | None) -> bool:
        return capture_epoch is not None and capture_epoch in self.revoked_epochs

    def capabilities(self) -> dict[str, Any]:
        """Text-free status for the host: engine, version, double flag, input format, options."""
        dec = self.decoder
        info: dict[str, Any] = {
            "schema": SCHEMA, "producer": PRODUCER, "status": self._state, "is_double": self.is_double,
            "input": {"sample_rate": self.config.sample_rate, "frame_samples": self.config.frame_samples,
                      "frame_bytes": FRAME_BYTES, "max_utterance_s": self.config.max_utterance_s,
                      "max_utterance_bytes": self.config.max_utterance_bytes, "encoding": "PCM16LE mono"},
            "modes": ["cumulative", "push"], "events": [EVENT_PARTIAL_FIRST, EVENT_FINAL],
            "confirmed_segment": "decoder-dependent (None unless the decoder reports a stable clause span)",
            "workers": self.config.workers, "max_pending": self.config.max_pending,
            "text_postprocessing": "noise-tag strip only; negations, numbers, corrections, units, pronouns kept",
        }
        if dec is not None:
            info.update(engine=dec.name, engine_version=dec.version)
            if getattr(dec, "model_sha256", None):
                info["model_sha256"] = dict(dec.model_sha256)
            if getattr(dec, "decoding_method", None):
                info["decoding_method"] = dec.decoding_method
            if getattr(dec, "hotwords", None):
                info["hotwords"] = True
        info.update(self._status)
        return info

    # ----------------------------------------------------------- lifecycle
    async def warmup(self, config: AsrConfig | None = None) -> dict[str, Any]:
        """Load the weights once (off the event loop), start the worker pool. Idempotent.

        Raises ``AsrUnavailable`` when the offline runtime or the model is missing.
        """
        if config is not None:
            if not isinstance(config, AsrConfig):
                raise TypeError("config must be AsrConfig")
            if self._state != "cold" and config != self.config:
                raise AsrRejected("engine already warmed with a different configuration", code="rewarm")
            self.config = config
        if self._state == "closed":
            raise AsrRejected("engine closed", code="engine_closed")
        if self._state == "unavailable":
            raise AsrUnavailable(self._status.get("detail", "local ASR unavailable"),
                                 missing=tuple(self._status.get("missing", ())))
        if self._warm_lock is None:
            self._warm_lock = asyncio.Lock()
        async with self._warm_lock:
            if self._state == "ready":
                return dict(self._status)
            self._loop = asyncio.get_running_loop()
            t0 = time.monotonic_ns()
            if self.decoder is None:
                cfg = self.config
                try:
                    self.decoder = await asyncio.to_thread(
                        SherpaDecoder, model_dir=cfg.model_dir, extra_roots=cfg.extra_model_roots,
                        num_threads=cfg.num_threads, provider=cfg.provider, greedy=cfg.greedy,
                        hotwords_file=cfg.hotwords_file, hotwords_score=cfg.hotwords_score,
                        model_rate=cfg.model_rate, input_rate=cfg.sample_rate,
                        model_sha256=dict(cfg.model_sha256) or None)
                except DecoderUnavailable as exc:
                    self._state = "unavailable"
                    self._status = {"status": "unavailable", "reason": "unavailable", "detail": str(exc),
                                    "missing": list(exc.missing), "code": exc.code, "is_double": False}
                    raise AsrUnavailable(str(exc), missing=exc.missing) from exc
                self.is_double = False
            self.pool = DecodePool(workers=self.config.workers, max_pending=self.config.max_pending)
            self.pool.start()
            warm = self.pool.submit_final(("warm", self._serial), self.decoder.warm, live=lambda: True)
            await self.pool.wait(warm)
            warm_ms = (time.monotonic_ns() - t0) / 1e6
            self._state = "ready"
            self._status = {"status": "ready", "engine": self.decoder.name, "engine_version": self.decoder.version,
                            "is_double": self.is_double, "warmup_ms": round(warm_ms, 3)}
            return dict(self._status)

    def _require_ready(self) -> None:
        if self._state == "unavailable":
            raise AsrUnavailable(self._status.get("detail", "local ASR unavailable"),
                                 missing=tuple(self._status.get("missing", ())))
        if self._state == "closed":
            raise AsrRejected("engine closed", code="engine_closed")
        if self._state != "ready" or self.pool is None:
            raise AsrRejected("engine not warmed up", code="not_warmed")

    def open(self, session_id: str, turn_id: str, capture_epoch: int | None) -> AsrStream:
        """Synchronous: bind a fresh, isolated stream to (session, turn, capture epoch)."""
        self._require_ready()
        for name, value in (("session_id", session_id), ("turn_id", turn_id)):
            if not isinstance(value, str) or not _ID_RE.fullmatch(value):
                raise AsrRejected(f"invalid {name}", code="identity")
        if capture_epoch is not None and (type(capture_epoch) is not int or capture_epoch < 0):
            raise AsrRejected("capture_epoch must be a non-negative int or None", code="identity")
        if self.is_revoked(capture_epoch):
            raise AsrRejected("capture epoch was revoked", code="identity")
        key = (session_id, turn_id)
        if key in self._live:
            raise AsrRejected("turn already open", code="duplicate_turn")
        for stream in self._live.values():
            if stream.session_id == session_id and stream.capture_epoch != capture_epoch:
                raise AsrRejected("session already has a stream in another capture epoch", code="identity")
        self._serial += 1
        stream = AsrStream(self, session_id, turn_id, capture_epoch, self._serial)
        self._live[key] = stream
        return stream

    def revoke(self, reason: str = "capture.revoked", *, capture_epoch: int | None = None) -> int:
        """Device revoked / capture changed. Thread-safe; output stops immediately for the affected streams.

        With ``capture_epoch`` only streams bound to that epoch are withdrawn and the epoch is
        remembered as revoked; with ``None`` every live stream is withdrawn.
        """
        if capture_epoch is not None:
            if type(capture_epoch) is not int or capture_epoch < 0:
                raise AsrRejected("capture_epoch must be a non-negative int", code="identity")
            self.revoked_epochs.add(capture_epoch)
        targets = [s for s in list(self._live.values())
                   if capture_epoch is None or s.capture_epoch == capture_epoch]
        for stream in targets:
            if stream._mark_cancelled(reason):
                self._schedule(stream._after_withdraw)
        return len(targets)

    def _schedule(self, fn: Callable[..., None], *args: Any) -> None:
        loop = self._loop
        try:
            running = asyncio.get_running_loop()
        except RuntimeError:
            running = None
        if loop is not None and running is loop:
            fn(*args)
        elif loop is not None:
            try:
                loop.call_soon_threadsafe(fn, *args)
            except RuntimeError:
                pass

    def _retire(self, stream: AsrStream) -> None:
        self._live.pop((stream.session_id, stream.turn_id), None)

    async def close(self) -> None:
        """Withdraw every stream, stop the pool, release the weights. Idempotent."""
        if self._state == "closed":
            return
        self._state = "closed"
        for stream in list(self._live.values()):
            stream._mark_cancelled("engine_closed")
            stream._closed = True
            stream._after_withdraw()
        self._live.clear()
        if self.pool is not None:
            await self.pool.aclose()
        if self.decoder is not None and self.close_decoder:
            self.decoder.close()
        if self.sink is not None:
            self.sink.close()

    async def __aenter__(self) -> "AsrEngine":
        await self.warmup()
        return self

    async def __aexit__(self, *exc) -> None:
        await self.close()


def contract_double(scripts: Any = (), *, by_key: dict[str, Any] | None = None) -> ContractDecoder:
    """Test helper: a scripted decoder. Never use outside tests and synthetic replay."""
    return ContractDecoder(scripts, by_key=by_key)
