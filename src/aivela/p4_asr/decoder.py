"""P4.1 producer B - decoder layer of the local streaming ASR package.

Three things live here:

* ``Decoder`` / ``DecoderStream``: the protocol every engine plug-in follows;
* ``SherpaDecoder``: the real binding to ``sherpa_onnx.OnlineRecognizer``. The
  import and the model lookup happen at construction time only, so a machine
  without the runtime or without the weights gets ``DecoderUnavailable`` (a
  clear exception). Nothing is downloaded, installed or sent to a cloud service;
* ``ContractDecoder``: the contract double used by tests and by the synthetic
  replay of the benchmark. It is scripted, it never recognises audio, and it
  reports ``is_double = True`` so every capability or diagnostic output says so.

Why this module binds ``OnlineRecognizer`` itself instead of reusing
``freefall.audio.streaming.SherpaOnnxStreamingASR``: that adapter silently
resets its stream when the cumulative buffer stops matching the prefix, which
is exactly the "splice" P4.1 forbids. Here the per-turn stream *raises* on a
prefix violation, the engine decides between rejecting and rebuilding, and the
recognizer is owned by the decoder so ``close()`` really releases it. Only the
model file lookup (``discover_sherpa_model``) and the pure-Python resampler are
reused from the existing implementation.
"""

from __future__ import annotations

import array
import hashlib
import importlib.util
import os
import platform
import threading
import time
from collections import deque
from dataclasses import dataclass, field
from typing import Any, Iterable, Protocol, runtime_checkable

INPUT_RATE = 24000
FRAME_SAMPLES = 480                      # 20 ms at 24 kHz (A's frame)
FRAME_BYTES = FRAME_SAMPLES * 2
DEFAULT_MODEL_RATE = 16000               # the bilingual zh-en Zipformer is a 16 kHz model
U32_MASK = 0xFFFFFFFF
MODEL_FILE_NAMES = (
    "encoder-epoch-99-avg-1.int8.onnx",
    "decoder-epoch-99-avg-1.int8.onnx",
    "joiner-epoch-99-avg-1.int8.onnx",
    "tokens.txt",
)


# ------------------------------------------------------------------ errors


class DecoderUnavailable(RuntimeError):
    """Offline dependency or model weight is missing. Nothing was downloaded."""

    def __init__(self, missing: Iterable[str], detail: str = ""):
        self.code = "unavailable"
        self.missing = tuple(missing)
        names = ", ".join(self.missing) or "unknown"
        super().__init__(f"local ASR unavailable: missing {names}" + (f" ({detail})" if detail else ""))


class ModelMismatch(DecoderUnavailable):
    """Weights are present but not the ones the configuration expects."""

    def __init__(self, missing: Iterable[str], detail: str = ""):
        super().__init__(missing, detail)
        self.code = "model_mismatch"


class DecoderError(RuntimeError):
    """Recognition failure. Never silently turned into an empty transcript."""

    def __init__(self, detail: str = "", *, code: str = "decoder_failed"):
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


# ---------------------------------------------------------------- protocol


@dataclass(frozen=True)
class DecodeOutcome:
    """What one synchronous decode returned (no transcript text is logged by the engine)."""

    text: str                              # raw engine hypothesis
    samples_start: int                     # input samples already consumed before this decode
    samples_end: int                       # input samples consumed after it ([start, end) was new)
    elapsed_ns: int                        # wall time of feed + decode on the worker thread
    decode_calls: int = 0                  # engine frames decoded in this call
    confirmed_span: tuple[int, int] | None = None   # optional stable clause span in input samples


@runtime_checkable
class DecoderStream(Protocol):
    """One isolated decoding state. Touched only from the pool's worker thread."""

    samples_consumed: int

    def feed(self, pcm16: bytes) -> int:
        """Append the *next* input-rate PCM16 block (push mode). Returns samples taken."""

    def decode_prefix(self, pcm16: bytes) -> str:
        """Make the stream cover ``pcm16`` (a byte-exact extension of what it consumed) and decode."""

    def decode(self) -> str:
        """Decode every frame that is ready and return the current hypothesis."""

    def finish(self, pcm16: bytes | None = None) -> str:
        """Optionally extend, flush the tail and return the final hypothesis exactly once."""

    def confirmed_span(self) -> tuple[int, int] | None:
        """Sample span [start, end) of a clause the engine itself considers complete and stable."""


@runtime_checkable
class Decoder(Protocol):
    name: str
    version: str
    is_double: bool
    input_rate: int
    frame_samples: int

    def create_stream(self, hint: str | None = None) -> DecoderStream: ...

    def warm(self) -> DecodeOutcome: ...

    def close(self) -> None: ...


def _resample(pcm16: bytes, src: int, dst: int) -> bytes:
    from freefall.audio.sources import resample   # lazy: keep import cost off the event loop start-up

    return resample(pcm16, src, dst)


class _Resampler:
    """Input rate -> model rate for PCM16, keeping 0..block-1 leftover samples across calls.

    Only the two shapes the shared pure-Python resampler handles exactly are
    accepted: an integer divisor (48k -> 16k) and 3:2 (24k -> 16k, three input
    samples give two output samples). Feeding a remainder separately would drop
    it, so every stream keeps its own leftover buffer and flushes it at finish.
    """

    def __init__(self, src: int, dst: int):
        self.src, self.dst = int(src), int(dst)
        if self.src == self.dst:
            self.block = 1
        elif self.src % self.dst == 0:
            self.block = self.src // self.dst
        elif 2 * self.src == 3 * self.dst:
            self.block = 3
        else:
            raise DecoderError(f"unsupported rate pair {src}->{dst}", code="unsupported_rate")
        self._left = b""

    def push(self, pcm16: bytes) -> bytes:
        if self.src == self.dst:
            return bytes(pcm16)
        buf = self._left + bytes(pcm16)
        n = len(buf) // (2 * self.block) * (2 * self.block)
        self._left = buf[n:]
        return _resample(buf[:n], self.src, self.dst)

    def flush(self) -> bytes:
        tail, self._left = self._left, b""
        return _resample(tail, self.src, self.dst) if tail else b""


def _split_prefix(consumed: bytes, pcm16: bytes) -> bytes:
    """Return the new part of ``pcm16`` or raise: a stream never splices or replays."""
    n = len(consumed)
    if n and pcm16[:n] != consumed:
        raise DecoderError("cumulative PCM is not a byte-exact extension of the consumed prefix",
                           code="prefix_violation")
    return pcm16[n:]


def sha256_file(path: str, *, chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        while True:
            block = fh.read(chunk)
            if not block:
                break
            h.update(block)
    return h.hexdigest()


# ------------------------------------------------------------ sherpa-onnx


class SherpaStream:
    """One ``OnlineStream``; input is 24 kHz PCM16, the model gets its own rate."""

    def __init__(self, decoder: "SherpaDecoder", stream: Any):
        self._decoder = decoder
        self._rec = decoder.recognizer
        self._stream = stream
        self._rate = decoder.model_rate
        self._res = _Resampler(decoder.input_rate, decoder.model_rate)
        self.consumed = b""                   # input PCM this stream has taken (prefix reference)
        self.decode_calls = 0
        self.finished = False

    @property
    def samples_consumed(self) -> int:
        return len(self.consumed) // 2

    def _accept(self, delta: bytes) -> None:
        if not delta:
            return
        data = self._res.push(delta)
        if data:
            arr = array.array("h")
            arr.frombytes(data)
            try:
                self._stream.accept_waveform(self._rate, [v / 32768.0 for v in arr])
            except Exception as exc:  # noqa: BLE001
                raise DecoderError(f"accept_waveform failed: {type(exc).__name__}", code="accept") from exc
        self.consumed += delta

    def feed(self, pcm16: bytes) -> int:
        if self.finished:
            raise DecoderError("stream already finished", code="finished")
        self._accept(bytes(pcm16))
        return len(pcm16) // 2

    def decode_prefix(self, pcm16: bytes) -> str:
        if self.finished:
            raise DecoderError("stream already finished", code="finished")
        self._accept(_split_prefix(self.consumed, bytes(pcm16)))
        return self.decode()

    def decode(self) -> str:
        if self.finished:
            raise DecoderError("stream already finished", code="finished")
        try:
            while self._rec.is_ready(self._stream):
                self._rec.decode_stream(self._stream)
                self.decode_calls += 1
            text = self._rec.get_result(self._stream)
        except Exception as exc:  # noqa: BLE001
            raise DecoderError(f"decode failed: {type(exc).__name__}", code="decode") from exc
        return str(text or "")

    def finish(self, pcm16: bytes | None = None) -> str:
        if self.finished:
            raise DecoderError("stream already finished", code="finished")
        if pcm16:
            self._accept(_split_prefix(self.consumed, bytes(pcm16)))
        tail = self._res.flush()          # the 0-2 input samples kept back by the 3:2 resampler
        if tail:
            arr = array.array("h")
            arr.frombytes(tail)
            self._stream.accept_waveform(self._rate, [v / 32768.0 for v in arr])
        try:
            self._stream.input_finished()
        except Exception:  # noqa: BLE001 - older runtimes without input_finished
            pass
        try:
            while self._rec.is_ready(self._stream):
                self._rec.decode_stream(self._stream)
                self.decode_calls += 1
            text = self._rec.get_result(self._stream)
        except Exception as exc:  # noqa: BLE001
            raise DecoderError(f"finish failed: {type(exc).__name__}", code="finish") from exc
        self.finished = True
        return str(text or "")

    def confirmed_span(self) -> tuple[int, int] | None:
        # Token timestamps of this runtime are not exposed/verified by this build,
        # so no independent stable clause span is claimed. The mainline keeps B-class off.
        return None


class SherpaDecoder:
    """Real local engine: one shared ``OnlineRecognizer`` (weights reused), one stream per turn.

    All recognizer calls happen on the pool's worker thread; ``close()`` drops the
    recognizer reference so the memory is released when the engine is closed.
    """

    name = "sherpa-onnx"
    is_double = False

    def __init__(self, *, model_dir: str | os.PathLike | None = None, extra_roots: Iterable[str] = (),
                 num_threads: int = 2, provider: str = "cpu", greedy: bool = True,
                 hotwords_file: str | None = None, hotwords_score: float = 1.5,
                 model_rate: int = DEFAULT_MODEL_RATE, input_rate: int = INPUT_RATE,
                 model_sha256: dict[str, str] | None = None, feature_dim: int = 80):
        self.input_rate = int(input_rate)
        self.frame_samples = FRAME_SAMPLES
        self.model_rate = int(model_rate)
        _Resampler(self.input_rate, self.model_rate)          # validate the rate pair before loading anything
        if importlib.util.find_spec("sherpa_onnx") is None:
            raise DecoderUnavailable(("sherpa_onnx",), "the pip package is not importable in this interpreter")
        from freefall.audio.streaming import discover_sherpa_model   # lazy: file lookup only

        files = discover_sherpa_model(model_dir, extra_roots=tuple(extra_roots))
        if files is None:
            raise DecoderUnavailable(("model",), "bilingual streaming zh-en Zipformer files not found")
        self.model = dict(files)
        self.model_sha256: dict[str, str] = {}
        expected = dict(model_sha256 or {})
        for key in ("encoder", "decoder", "joiner", "tokens"):
            name = os.path.basename(files[key])
            digest = sha256_file(files[key])
            self.model_sha256[name] = digest
            want = expected.get(name)
            if want is not None and want.lower() != digest:
                raise ModelMismatch(("model_checksum",), f"{name} sha256 differs from the configured value")
        import sherpa_onnx  # noqa: PLC0415 - delayed on purpose

        self.version = str(getattr(sherpa_onnx, "__version__", "unknown"))
        method = "greedy_search" if greedy else "modified_beam_search"
        kwargs: dict[str, Any] = dict(
            tokens=files["tokens"], encoder=files["encoder"], decoder=files["decoder"],
            joiner=files["joiner"], num_threads=max(1, int(num_threads)), sample_rate=self.model_rate,
            feature_dim=int(feature_dim), decoding_method=method, provider=str(provider),
        )
        if hotwords_file:
            # A user vocabulary is only ever a host/user supplied file (never generated
            # here, never derived from a worksheet). sherpa-onnx applies hotwords in
            # modified_beam_search only, so that method is selected together with them.
            kwargs.update(hotwords_file=str(hotwords_file), hotwords_score=float(hotwords_score),
                          decoding_method="modified_beam_search")
        try:
            self.recognizer = sherpa_onnx.OnlineRecognizer.from_transducer(**kwargs)
        except Exception as exc:  # noqa: BLE001
            raise DecoderUnavailable(("recognizer",), f"from_transducer failed: {type(exc).__name__}") from exc
        self.num_threads = max(1, int(num_threads))
        self.provider = str(provider)
        self.decoding_method = kwargs["decoding_method"]
        self.hotwords = bool(hotwords_file)
        self.streams_created = 0
        self._closed = False

    def create_stream(self, hint: str | None = None) -> SherpaStream:
        if self._closed:
            raise DecoderError("decoder closed", code="closed")
        self.streams_created += 1
        return SherpaStream(self, self.recognizer.create_stream())

    def warm(self, seconds: float = 0.2) -> DecodeOutcome:
        t0 = time.monotonic_ns()
        stream = self.create_stream("warm")
        stream.feed(b"\x00\x00" * int(self.input_rate * seconds))
        stream.decode()
        stream.finish()
        return DecodeOutcome("", 0, stream.samples_consumed, time.monotonic_ns() - t0, stream.decode_calls)

    def close(self) -> None:
        self._closed = True
        self.recognizer = None  # type: ignore[assignment]


# ---------------------------------------------------------- contract double


@dataclass
class DoubleScript:
    """What a ``ContractStream`` will "recognise". Test data, not audio understanding.

    ``text`` is revealed proportionally to ``samples_consumed / total_samples``;
    ``partial_at`` gives explicit checkpoints (fed samples -> hypothesis), which is
    how a retraction ("打开…" then "不对，别打开…") is scripted. Failure and blocking
    options let tests exercise the error and cancellation paths deterministically.
    """

    text: str = ""
    total_samples: int | None = None
    partial_at: tuple[tuple[int, str], ...] = ()
    final_text: str | None = None
    fail_on_decode: int | None = None
    fail_finish: bool = False
    block: threading.Event | None = None
    span: tuple[int, int] | None = None
    span_after: int = 0
    raw: bool = False              # skip the audibility gate (used for noise-tag cases)


class ContractStream:
    """Records exactly what it was fed; never interprets it."""

    def __init__(self, decoder: "ContractDecoder", script: DoubleScript):
        self.decoder = decoder
        self.script = script
        self.fed = bytearray()
        self.feeds = 0
        self.decodes = 0
        self.finishes = 0
        self.finished = False
        self._audible = False

    @property
    def samples_consumed(self) -> int:
        return len(self.fed) // 2

    @property
    def fed_bytes(self) -> bytes:
        return bytes(self.fed)

    def _accept(self, delta: bytes) -> None:
        if not delta:
            return
        self.fed += delta
        self.feeds += 1
        if not self.script.raw and not self._audible:
            from freefall.audio.utterance import heard_speech

            self._audible = heard_speech(bytes(delta), self.decoder.input_rate)

    def feed(self, pcm16: bytes) -> int:
        self._accept(bytes(pcm16))
        return len(pcm16) // 2

    def decode_prefix(self, pcm16: bytes) -> str:
        self._accept(_split_prefix(bytes(self.fed), bytes(pcm16)))
        return self.decode()

    def _gate(self) -> None:
        if self.script.block is not None:
            self.script.block.wait(timeout=30.0)

    def decode(self) -> str:
        self.decodes += 1
        self._gate()
        if self.script.fail_on_decode == self.decodes:
            raise DecoderError("scripted decode failure", code="scripted_failure")
        if not self.script.raw and not self._audible:
            return ""
        hit = None
        for at, text in sorted(self.script.partial_at):   # the latest checkpoint reached so far wins
            if self.samples_consumed >= at:
                hit = text
        if hit is not None:
            return hit
        total = self.script.total_samples or self.samples_consumed
        ratio = min(1.0, self.samples_consumed / total) if total else 1.0
        return self.script.text[: int(len(self.script.text) * ratio + 1e-9)]

    def finish(self, pcm16: bytes | None = None) -> str:
        if pcm16:
            self._accept(_split_prefix(bytes(self.fed), bytes(pcm16)))
        self.finishes += 1
        self._gate()
        if self.script.fail_finish:
            raise DecoderError("scripted finish failure", code="scripted_failure")
        self.finished = True
        if not self.script.raw and not self._audible:
            return ""
        final = self.script.final_text
        return self.script.text if final is None else final

    def confirmed_span(self) -> tuple[int, int] | None:
        span = self.script.span
        if span is None or self.samples_consumed < self.script.span_after:
            return None
        if not 0 <= span[0] < span[1] < self.samples_consumed:
            return None
        return span


class ContractDecoder:
    """Scripted stand-in for tests and synthetic replay. ``is_double`` is always True."""

    name = "contract-double"
    is_double = True
    version = "double-1"          # short code: event extras may not carry long strings

    def __init__(self, scripts: Iterable[DoubleScript | str] = (), *, by_key: dict[str, DoubleScript | str] | None = None,
                 input_rate: int = INPUT_RATE):
        self.input_rate = int(input_rate)
        self.frame_samples = FRAME_SAMPLES
        self._queue: deque[DoubleScript] = deque(
            s if isinstance(s, DoubleScript) else DoubleScript(text=str(s)) for s in scripts)
        self._by_key = {k: (s if isinstance(s, DoubleScript) else DoubleScript(text=str(s)))
                        for k, s in (by_key or {}).items()}
        self.streams: list[ContractStream] = []
        self._assigned: dict[str, DoubleScript] = {}   # a rebuilt stream of the same turn keeps its script
        self._closed = False

    def create_stream(self, hint: str | None = None) -> ContractStream:
        if self._closed:
            raise DecoderError("decoder closed", code="closed")
        script = self._assigned.get(hint) if hint is not None else None
        if script is None:
            if hint is not None and hint in self._by_key:
                script = self._by_key[hint]
            else:
                script = self._queue.popleft() if self._queue else DoubleScript()
            if hint is not None:
                self._assigned[hint] = script
        stream = ContractStream(self, script)
        self.streams.append(stream)
        return stream

    def warm(self) -> DecodeOutcome:
        return DecodeOutcome("", 0, 0, 0, 0)

    def close(self) -> None:
        self._closed = True


# ------------------------------------------------------------- probe


def _has_module(name: str) -> bool:
    try:
        return importlib.util.find_spec(name) is not None
    except Exception:  # noqa: BLE001
        return False


def probe_capabilities(*, model_dir: str | os.PathLike | None = None,
                       extra_roots: Iterable[str] = ()) -> dict[str, Any]:
    """Read-only probe. No download, no install, no network, no system change.

    Reports independently whether the runtime and the weights are present, so the
    reason for ``unavailable`` is explicit.
    """
    from freefall.audio.streaming import discover_sherpa_model

    sherpa = _has_module("sherpa_onnx")
    model = None
    try:
        model = discover_sherpa_model(model_dir, extra_roots=tuple(extra_roots))
    except Exception:  # noqa: BLE001
        model = None
    files: dict[str, dict[str, Any]] = {}
    if model:
        for key in ("encoder", "decoder", "joiner", "tokens"):
            name = os.path.basename(model[key])
            try:
                files[name] = {"present": True, "bytes": os.path.getsize(model[key]),
                               "sha256": sha256_file(model[key])}
            except OSError as exc:
                files[name] = {"present": False, "error": type(exc).__name__}
    missing = ([] if sherpa else ["sherpa_onnx"]) + ([] if model else ["model"])
    return {
        "schema": "p4.1",
        "producer": "B",
        "engine": "sherpa-onnx",
        "available": not missing,
        "reason": "ready" if not missing else "unavailable",
        "missing": missing,
        "sherpa_onnx_installed": sherpa,
        "model_available": bool(model),
        "model_dir": model["dir"] if model else None,
        "model_repo": "csukuangfj/sherpa-onnx-streaming-zipformer-bilingual-zh-en-2023-02-20",
        "model_files": files,
        "model_rate": DEFAULT_MODEL_RATE,
        "input_rate": INPUT_RATE,
        "frame_samples": FRAME_SAMPLES,
        "frame_bytes": FRAME_BYTES,
        "languages": ["zh", "en"],
        "decoding": "greedy_search (default) or modified_beam_search with a host/user hotwords file",
        "cpu": {
            "identifier": os.environ.get("PROCESSOR_IDENTIFIER") or platform.processor() or "unknown",
            "machine": platform.machine(),
            "logical_cpus": os.cpu_count(),
            "instructions": "unavailable (this build has no instruction-set probe)",
        },
        "numpy_installed": _has_module("numpy"),
        "onnxruntime_installed": _has_module("onnxruntime"),
        "psutil_installed": _has_module("psutil"),
        "contract_double": {"available": True, "test_only": True, "recognises_audio": False},
        "network": "none (probe is read-only)",
    }
