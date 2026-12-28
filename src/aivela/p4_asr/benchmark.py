"""P4.1 producer B - benchmark and stream diagnostics.

Run from the product root::

    .venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --capabilities
    .venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --synth-out synth.raw
    .venv/Scripts/python.exe -B -m aivela.p4_asr.benchmark --replay audio.raw --seq frames.txt --out DIR --allow-double

* ``--capabilities`` is a read-only probe (import spec, model files, checksums,
  CPU). It never downloads, installs or touches the network. When the runtime or
  the weights are missing the result says ``unavailable`` and lists what is
  missing; with ``--strict`` that exits with code 3.
* ``--replay`` reads raw PCM (24 kHz mono PCM16LE) and reports stream diagnostics:
  cumulative bytes, samples, sample ranges and - when a frame ``--seq`` sidecar
  (one u32 per line, optionally ``seq,t_ns``) is given - broken frames (seq gaps),
  u32 wrap-arounds, out-of-order frames and late arrivals. The PCM is then pushed
  through the real adapter exactly the way the mainline calls it (VAD segments,
  one stream per turn, cumulative ``preview_local`` every 9600 new bytes, one
  ``transcribe_local`` per utterance). Events are the two B events only.
* Recognition metrics (CER, negation/number preservation, first valid word time,
  retractions, final latency, warm-up, memory, real-time factor) carry a real
  value only when a real engine ran. The contract double (``--allow-double``)
  exercises the mechanics; its numbers are labelled synthetic and are never a
  recognition claim. Anything that could not be measured is reported as
  ``unavailable`` with a reason - never invented.

Report files never contain transcript text unless ``--include-text`` is given for
local debugging. ``events.jsonl`` never contains text at all.
"""

from __future__ import annotations

import argparse
import array
import asyncio
import json
import math
import os
import random
import re
import sys
import time
import unicodedata
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from .adapter import (
    NUMBER_RE, AsrConfig, AsrEngine, AsrError, AsrUnavailable, EventSink, has_valid_word, protected_tokens,
)
from .decoder import FRAME_BYTES, FRAME_SAMPLES, INPUT_RATE, U32_MASK, ContractDecoder, DoubleScript, probe_capabilities

TOOL = "aivela.p4_asr.benchmark"
EXIT_OK, EXIT_USAGE, EXIT_UNAVAILABLE = 0, 2, 3
METRIC_NAMES = (
    "character_error_rate", "negation_preservation", "number_preservation", "first_valid_word_ms",
    "partial_retractions", "final_after_endpoint_ms", "warmup_ms", "first_word_ms", "final_ms", "memory",
    "real_time_factor", "cpu_vs_accelerator",
)
NEGATIONS = ("不", "别", "没", "未", "无", "非", "勿", "莫", "no", "not", "never", "don't", "do not", "stop", "cancel")
SYNTHETIC_NOTE = "synthetic: produced by the contract double (test stand-in); not a recognition-quality claim"
DOUBLE_LINES = ("不是华东，是华南", "把 A03 改为 95 元", "别继续，等一下")


# ------------------------------------------------------------------ metrics


def normalize_for_cer(text: str) -> str:
    """CER normalisation: NFKC, case-fold, drop punctuation/separators/symbols/marks.

    Letters, digits and CJK characters remain, one character = one unit. Chinese
    numerals are *not* converted (一万 and 10000 differ on purpose); full-width
    digits and letters fold to their ASCII form by NFKC.
    """
    s = unicodedata.normalize("NFKC", text or "").casefold()
    return "".join(ch for ch in s if unicodedata.category(ch)[0] in "LN")


CER_RULES = {
    "units": "characters after normalisation (CJK ideographs one each, Latin letters and digits one each)",
    "normalisation": "NFKC, casefold, remove Unicode categories P (punctuation), Z (separators), S (symbols), M (marks)",
    "numerals": "not converted: 一万 and 10000 stay different",
    "formula": "(substitutions + deletions + insertions) / reference characters",
    "denominator": "reference characters after normalisation (aggregate: sum over samples)",
    "empty_reference": "excluded from the aggregate (no denominator)",
}


def cer_counts(ref: str, hyp: str) -> tuple[int, int, int, int]:
    """Levenshtein split into substitutions, deletions, insertions and N (reference length)."""
    r, h = normalize_for_cer(ref), normalize_for_cer(hyp)
    n, m = len(r), len(h)
    prev = [(j, 0, 0, j) for j in range(m + 1)]           # empty reference: j insertions -> (cost, S, D, I)
    for i in range(1, n + 1):
        cur = [(i, 0, 0, i)] + [(0, 0, 0, 0)] * m
        for j in range(1, m + 1):
            if r[i - 1] == h[j - 1]:
                cur[j] = prev[j - 1]
            else:
                sub, dele, ins = prev[j - 1], prev[j], cur[j - 1]
                cur[j] = min((sub[0] + 1, sub[1] + 1, sub[2], sub[3]),
                             (dele[0] + 1, dele[1], dele[2] + 1, dele[3]),
                             (ins[0] + 1, ins[1], ins[2], ins[3] + 1))
        prev = cur
    cost, s, d, i = prev[m]
    return s, d, i, n


def character_error_rate(ref: str, hyp: str) -> dict[str, Any]:
    s, d, i, n = cer_counts(ref, hyp)
    return {"substitutions": s, "deletions": d, "insertions": i, "reference_chars": n,
            "errors": s + d + i, "cer": (s + d + i) / n if n else None}


def token_preservation(ref: str, hyp: str, tokens: tuple[str, ...]) -> dict[str, Any]:
    """Share of the reference's protected tokens (multiset) that survive in the hypothesis."""
    want, have = protected_tokens(ref), protected_tokens(hyp)
    total = kept = 0
    for tok in tokens:
        n = want.get(tok, 0)
        total += n
        kept += min(n, have.get(tok, 0))
    return {"tokens": total, "kept": kept, "rate": kept / total if total else None}


def number_preservation(ref: str, hyp: str) -> dict[str, Any]:
    want, have = Counter(NUMBER_RE.findall(ref.lower())), Counter(NUMBER_RE.findall(hyp.lower()))
    total = sum(want.values())
    kept = sum(min(n, have.get(tok, 0)) for tok, n in want.items())
    return {"tokens": total, "kept": kept, "rate": kept / total if total else None}


def percentile(values: list[float], p: float) -> float | None:
    """Sorted rank ceil(p*N) as the master plan specifies (P95 = ceil(0.95*N)-th sample)."""
    if not values:
        return None
    ordered = sorted(values)
    return ordered[max(0, min(len(ordered) - 1, math.ceil(p * len(ordered)) - 1))]


def distribution(values: list[float]) -> dict[str, Any]:
    return {"n": len(values), "p50": percentile(values, 0.5), "p95": percentile(values, 0.95),
            "p99": percentile(values, 0.99), "max": max(values) if values else None,
            "min": min(values) if values else None}


def unavailable(reason: str, **extra: Any) -> dict[str, Any]:
    return {"status": "unavailable", "reason": reason, "value": None, **extra}


def _status(ok: bool, reason: str) -> dict[str, Any]:
    return {"status": "ok", "reason": None} if ok else {"status": "unavailable", "reason": reason}


def memory_snapshot() -> dict[str, Any] | None:
    try:
        import psutil  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        return None
    proc = psutil.Process()
    mi = proc.memory_info()
    return {"rss_bytes": mi.rss, "peak_wset_bytes": getattr(mi, "peak_wset", None), "threads": proc.num_threads()}


# ------------------------------------------------------- synthetic PCM


def synth_pcm(*, seconds: float | None = 6.0, rate: int = INPUT_RATE, seed: int = 20261228,
              plan: tuple[tuple[str, float, float], ...] | None = None) -> bytes:
    """Deterministic synthetic 24 kHz PCM16: syllable-like bursts between silences.

    ``plan`` entries are (kind, seconds, amplitude); kinds: ``speech`` (modulated
    bursts at ~3 Hz), ``noise``, ``silence``. With ``plan`` given, ``seconds`` is
    ignored. No microphone, no file, no network.
    """
    rng = random.Random(seed)
    out = array.array("h")
    exact = plan is None
    if plan is None:
        unit = (seconds or 6.0) / 6.0
        plan = (("silence", 0.5 * unit, 0.0), ("speech", 1.6 * unit, 0.25), ("silence", 0.8 * unit, 0.0),
                ("speech", 1.4 * unit, 0.22), ("silence", 1.7 * unit, 0.0))
    phase = 0.0
    for kind, dur, amp in plan:
        n = int(rate * dur)
        for i in range(n):
            if kind == "silence" or amp <= 0:
                out.append(0)
                continue
            if kind == "noise":
                out.append(int(rng.uniform(-1, 1) * amp * 32767))
                continue
            t = i / rate
            envelope = 0.5 * (1 + math.sin(2 * math.pi * 3.2 * t))          # syllable cadence ~3 Hz
            envelope *= min(1.0, i / (0.03 * rate), (n - i) / (0.03 * rate))
            f0 = 150 + 25 * math.sin(2 * math.pi * 0.7 * t)
            phase += 2 * math.pi * f0 / rate
            s = 0.6 * math.sin(phase) + 0.3 * math.sin(2 * phase) + 0.1 * math.sin(3 * phase)
            value = (s * envelope + rng.uniform(-0.05, 0.05)) * amp * 32767
            out.append(max(-32767, min(32767, int(value))))
    if exact and seconds:                             # exactly ``seconds`` of audio (segments are truncated)
        target = int(rate * seconds)
        del out[target:]
        out.extend([0] * (target - len(out)))
    return out.tobytes()


# ------------------------------------------------------ stream diagnostics


@dataclass
class StreamDiagnostics:
    rate: int
    frame_samples: int
    bytes: int = 0
    frames: int = 0
    trailing_bytes: int = 0
    seq_checked: bool = False
    broken_frames: int = 0
    missing_frames: int = 0
    wraparounds: int = 0
    out_of_order: int = 0
    late_frames: int = 0
    clock_backwards: int = 0
    discontinuities: list[dict[str, Any]] = field(default_factory=list)
    sample_ranges: list[list[int]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        checked = self.seq_checked
        return {
            "sample_rate": self.rate, "frame_samples": self.frame_samples, "cumulative_bytes": self.bytes,
            "samples": self.bytes // 2, "duration_ms": round((self.bytes // 2) / self.rate * 1000, 3),
            "frames": self.frames, "trailing_partial_bytes": self.trailing_bytes,
            "sample_ranges": self.sample_ranges,
            "sample_range_semantics": "half-open [start, end) in samples; a raw file is contiguous by construction",
            "frame_check": "performed" if checked else "unavailable (no --seq sidecar; contiguity assumed)",
            "broken_frames": self.broken_frames if checked else None,
            "missing_frames": self.missing_frames if checked else None,
            "wraparounds": self.wraparounds if checked else None,
            "out_of_order": self.out_of_order if checked else None,
            "late_frames": self.late_frames if checked else None,
            "clock_backwards": self.clock_backwards if checked else None,
            "discontinuities": self.discontinuities[:64],
        }


def read_seq_sidecar(path: str) -> tuple[list[int], list[int | None]]:
    """One u32 per line, optionally ``seq,t_ns``. Blank lines and ``#`` comments are ignored."""
    seqs: list[int] = []
    times: list[int | None] = []
    with open(path, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split(",")
            seqs.append(int(parts[0]))
            times.append(int(parts[1]) if len(parts) > 1 and parts[1].strip() else None)
    return seqs, times


def analyze_raw_stream(pcm: bytes, *, rate: int = INPUT_RATE, seqs: list[int] | None = None,
                       times_ns: list[int | None] | None = None, late_ms: float = 30.0) -> StreamDiagnostics:
    """Diagnose a raw PCM stream as A delivers it: 480 samples per frame, u32 seq with wrap-around."""
    d = StreamDiagnostics(rate=rate, frame_samples=FRAME_SAMPLES)
    d.bytes = len(pcm)
    frame_bytes = FRAME_SAMPLES * 2
    d.frames = len(pcm) // frame_bytes
    d.trailing_bytes = len(pcm) % frame_bytes
    d.sample_ranges = [[0, len(pcm) // 2]] if pcm else []
    if seqs is None:
        return d
    if len(seqs) != d.frames:
        raise ValueError(f"seq sidecar has {len(seqs)} entries but the PCM holds {d.frames} frames")
    d.seq_checked = True
    if not seqs:
        return d
    prev = seqs[0]
    prev_t: int | None = None
    for idx, seq in enumerate(seqs):
        if idx > 0:
            if prev == U32_MASK and seq == 0:
                d.wraparounds += 1
            # distance from the seq that should have come next (u32 modular)
            delta = (seq - ((prev + 1) & U32_MASK)) & U32_MASK
            if delta == 0:
                pass                                     # continuous
            elif delta < (1 << 31):
                d.broken_frames += 1
                d.missing_frames += delta
                d.discontinuities.append({"frame": idx, "sample": idx * FRAME_SAMPLES, "kind": "gap",
                                          "missing_frames": delta, "expected_seq": (prev + 1) & U32_MASK,
                                          "got_seq": seq})
            else:                                        # backwards: duplicate or late re-transmit
                d.out_of_order += 1
                d.discontinuities.append({"frame": idx, "sample": idx * FRAME_SAMPLES, "kind": "out_of_order",
                                          "expected_seq": (prev + 1) & U32_MASK, "got_seq": seq})
        prev = seq
        t = times_ns[idx] if times_ns else None
        if t is not None and idx > 0 and prev_t is not None:
            gap_ms = (t - prev_t) / 1e6
            if gap_ms < 0:
                d.clock_backwards += 1
            elif gap_ms > late_ms:
                d.late_frames += 1
                if len(d.discontinuities) < 64:
                    d.discontinuities.append({"frame": idx, "sample": idx * FRAME_SAMPLES, "kind": "late",
                                              "gap_ms": round(gap_ms, 3)})
        prev_t = t if t is not None else prev_t
    return d


# ------------------------------------------------------------- replay


@dataclass
class Utterance:
    index: int
    audio_ms: float = 0.0
    previews: int = 0
    first_text_audio_ms: float | None = None
    first_valid_audio_ms: float | None = None
    first_valid_wall_ms: float | None = None
    final_ms: float | None = None
    retractions: int = 0
    stable_prefix_chars: int = 0
    preview_wall_ms: float = 0.0
    text: str = ""
    code: str = ""


async def replay(engine: AsrEngine, pcm: bytes, *, rate: int = INPUT_RATE, chunk_bytes: int = FRAME_BYTES,
                 preview_step: int = 9600, realtime: bool = False, session_id: str = "b-replay",
                 capture_epoch: int = 1) -> dict[str, Any]:
    """Drive the adapter the way the mainline does: VAD segments, one stream per turn, cumulative mode."""
    from freefall.audio.vad import EnergyVAD   # read-only reuse of the mainline's VAD

    vad = EnergyVAD(rate=rate)
    stream = None
    hint_bytes = 0
    utterances: list[Utterance] = []
    current: Utterance | None = None
    opened_perf = 0.0
    errors: list[str] = []
    chunk_count = 0
    t_start = time.perf_counter()
    for offset in range(0, len(pcm), chunk_bytes):
        chunk = pcm[offset:offset + chunk_bytes]
        chunk_count += 1
        for event in vad.feed(chunk, emit_speech=False):
            if event.kind == "start":
                if stream is not None:        # defensive: the mainline aborts the previous turn here
                    await stream.cancel("superseded")
                    await stream.close()
                current = Utterance(len(utterances) + 1)
                opened_perf = time.perf_counter()
                stream = engine.open(session_id, f"u{current.index:04d}", capture_epoch)
                hint_bytes = 0
            elif event.kind == "end" and stream is not None:
                t0 = time.perf_counter()
                try:
                    text = await stream.transcribe_local(event.pcm)
                    code = str(stream.diagnostics().get("code", ""))
                except AsrError as exc:
                    text, code = "", exc.code
                    errors.append(f"u{(current.index if current else 0):04d}: {exc.code}")
                if current is not None:
                    diag = stream.diagnostics()
                    current.audio_ms = len(event.pcm) / 2 / rate * 1000
                    current.final_ms = (time.perf_counter() - t0) * 1000
                    current.text, current.code = text, code
                    current.retractions = int(diag.get("retractions", 0))
                    current.stable_prefix_chars = int(diag.get("stable_prefix_chars", 0))
                    utterances.append(current)
                await stream.close()
                stream, current = None, None
        if stream is not None:
            sample = vad.utterance()
            if len(sample) - hint_bytes >= preview_step:
                hint_bytes = len(sample)
                t0 = time.perf_counter()
                try:
                    text = await stream.preview_local(sample)
                    wall = (time.perf_counter() - t0) * 1000
                except AsrError as exc:
                    text, wall = "", 0.0
                    errors.append(f"preview: {exc.code}")
                if current is not None:
                    current.previews += 1
                    current.preview_wall_ms += wall
                    pos_ms = len(sample) / 2 / rate * 1000
                    if text and current.first_text_audio_ms is None:
                        current.first_text_audio_ms = pos_ms
                    if has_valid_word(text):
                        if current.first_valid_audio_ms is None:
                            current.first_valid_audio_ms = pos_ms
                        if current.first_valid_wall_ms is None:
                            current.first_valid_wall_ms = (time.perf_counter() - opened_perf) * 1000
        if realtime:
            await asyncio.sleep(chunk_bytes / 2 / rate)
    if stream is not None:                     # tail without an end event
        await stream.cancel("replay_end")
        await stream.close()
    return {"utterances": utterances, "errors": errors, "chunks": chunk_count,
            "wall_ms": (time.perf_counter() - t_start) * 1000, "audio_ms": len(pcm) / 2 / rate * 1000}


# ------------------------------------------------------------- report


def _redact(path: str | None) -> str | None:
    """Replace the user profile prefix with %USERPROFILE% so no user name reaches an evidence file."""
    if not path:
        return path
    home = os.environ.get("USERPROFILE") or os.environ.get("HOME")
    if not home:
        return path
    norm, home_norm = os.path.normpath(path), os.path.normpath(home)
    if os.path.normcase(norm).startswith(os.path.normcase(home_norm)):
        return "%USERPROFILE%" + norm[len(home_norm):]
    return path


def _quality_metrics(utts: list[Utterance], refs: dict[str, str] | None, is_double: bool) -> dict[str, Any]:
    out: dict[str, Any] = {}
    per: list[dict[str, Any]] = []
    S = D = I = N = 0
    neg_t = neg_k = num_t = num_k = 0
    for u in utts:
        key = f"u{u.index:04d}"
        if not refs or key not in refs:
            continue
        c = character_error_rate(refs[key], u.text)
        neg = token_preservation(refs[key], u.text, NEGATIONS)
        num = number_preservation(refs[key], u.text)
        per.append({"sample_id": key, **c, "negation": neg, "number": num})
        S += c["substitutions"]
        D += c["deletions"]
        I += c["insertions"]
        N += c["reference_chars"]
        neg_t += neg["tokens"]
        neg_k += neg["kept"]
        num_t += num["tokens"]
        num_k += num["kept"]
    self_check = {"note": SYNTHETIC_NOTE if is_double else "real engine",
                  "per_sample": per, "substitutions": S, "deletions": D, "insertions": I, "reference_chars": N,
                  "cer": (S + D + I) / N if N else None, "negation_rate": neg_k / neg_t if neg_t else None,
                  "number_rate": num_k / num_t if num_t else None}
    if is_double:
        for name in ("character_error_rate", "negation_preservation", "number_preservation"):
            out[name] = unavailable(SYNTHETIC_NOTE)
    elif not refs:
        for name in ("character_error_rate", "negation_preservation", "number_preservation"):
            out[name] = unavailable("no --references given")
    else:
        out["character_error_rate"] = {
            "status": "ok" if N else "unavailable", "reason": None if N else "every reference is empty after normalisation",
            "value": (S + D + I) / N if N else None, "substitutions": S, "deletions": D, "insertions": I,
            "reference_chars": N, "samples": len(per), "rules": CER_RULES,
        }
        out["negation_preservation"] = {"status": "ok" if neg_t else "unavailable", "value": neg_k / neg_t if neg_t else None,
                                        "kept": neg_k, "tokens": neg_t}
        out["number_preservation"] = {"status": "ok" if num_t else "unavailable", "value": num_k / num_t if num_t else None,
                                      "kept": num_k, "tokens": num_t}
    out["quality_self_check"] = self_check   # shows the formula path ran; not a claim when is_double
    return out


def build_report(args: argparse.Namespace, caps: dict[str, Any], engine: AsrEngine | None,
                 stream_diag: StreamDiagnostics | None, replay_out: dict[str, Any] | None,
                 refs: dict[str, str] | None, run_id: str, problem: str | None) -> dict[str, Any]:
    is_double = bool(engine and engine.is_double)
    metrics: dict[str, Any] = {}
    if replay_out is None:
        for name in METRIC_NAMES:
            metrics[name] = unavailable(problem or "no replay was run")
    else:
        utts = replay_out["utterances"]
        metrics.update(_quality_metrics(utts, refs, is_double))
        first_audio = [u.first_valid_audio_ms for u in utts if u.first_valid_audio_ms is not None]
        first_wall = [u.first_valid_wall_ms for u in utts if u.first_valid_wall_ms is not None]
        metrics["first_valid_word_ms"] = {
            **_status(bool(first_wall), "no preview with a valid word was produced"),
            "value": percentile(first_wall, 0.95), "from_vad_start_wall": distribution(first_wall),
            "audio_position_in_utterance": distribution(first_audio), "synthetic": is_double,
            "note": "VAD start of the replay to the first preview containing a word; the P95 <= 400 ms target "
                    "needs the mainline's rendering receipt (partial.first -> preview.presented)",
        }
        ret = [u.retractions for u in utts]
        metrics["partial_retractions"] = {**_status(bool(utts), "no utterance was segmented"),
                                          "value": sum(ret) if utts else None, "per_utterance": ret, "synthetic": is_double}
        fin = [u.final_ms for u in utts if u.final_ms is not None]
        metrics["final_after_endpoint_ms"] = {**_status(bool(fin), "no final was produced"),
                                              "value": percentile(fin, 0.95), **distribution(fin), "synthetic": is_double}
        warm = engine._status.get("warmup_ms") if engine else None
        metrics["warmup_ms"] = {"status": "ok", "value": warm, "synthetic": is_double}
        metrics["first_word_ms"] = {**_status(bool(first_wall), "no valid word"),
                                    "value": percentile(first_wall, 0.95), **distribution(first_wall), "synthetic": is_double}
        metrics["final_ms"] = metrics["final_after_endpoint_ms"]
        mem = memory_snapshot()
        metrics["memory"] = ({"status": "ok", **mem} if mem else unavailable("psutil is not installed; no memory probe"))
        audio_ms = sum(u.audio_ms for u in utts)
        preview_ms = sum(u.preview_wall_ms for u in utts)
        metrics["real_time_factor"] = {
            **_status(bool(audio_ms) and not is_double, SYNTHETIC_NOTE if is_double else "no audio"),
            "value": (preview_ms / audio_ms) if audio_ms and not is_double else None,
            "preview_wall_ms": round(preview_ms, 3), "audio_ms": round(audio_ms, 3),
            "note": "preview wall time / audio duration; final latency is reported separately",
        }
        metrics["cpu_vs_accelerator"] = unavailable("single provider run; compare by passing --provider per run")
    weakest = ("no recognition engine available" if engine is None else
               "contract double (test stand-in)" if is_double else
               "recorded/synthetic PCM replay; no microphone, no physical device")
    report: dict[str, Any] = {
        "schema": "p4.1", "producer": "B", "tool": TOOL, "run_id": run_id, "level": "L1",
        "level_reason": "weakest link: " + weakest,
        "source": "synthetic" if is_double else "replay",
        "capabilities": {**caps, "model_dir": _redact(caps.get("model_dir"))},
        "engine": {"name": engine.decoder.name if engine else None, "version": engine.decoder.version if engine else None,
                   "is_double": is_double, "status": engine.state if engine else "unavailable",
                   "problem": problem},
        "input": {"sample_rate": INPUT_RATE, "frame_samples": FRAME_SAMPLES, "frame_bytes": FRAME_BYTES,
                  "encoding": "PCM16LE mono"},
        "pcm": stream_diag.as_dict() if stream_diag else None,
        "replay": None if replay_out is None else {
            "utterances": len(replay_out["utterances"]), "chunks": replay_out["chunks"], "errors": replay_out["errors"],
            "wall_ms": round(replay_out["wall_ms"], 3), "audio_ms": round(replay_out["audio_ms"], 3),
            "realtime": bool(args.realtime), "pool_before_close": replay_out.get("pool_before_close"),
            "pool_after_close": replay_out.get("pool_after_close"),
        },
        "metrics": metrics,
        "privacy": {"transcripts_included": bool(args.include_text), "events_contain_text": False, "paths_redacted": True},
        "python": sys.version.split()[0],
    }
    if args.include_text and replay_out is not None:
        report["utterances_debug"] = [
            {"sample_id": f"u{u.index:04d}", "audio_ms": u.audio_ms, "previews": u.previews, "final_ms": u.final_ms,
             "retractions": u.retractions, "code": u.code, "text": u.text} for u in replay_out["utterances"]]
    return report


async def build_engine(args: argparse.Namespace, caps: dict[str, Any], sink: EventSink | None) -> tuple[AsrEngine | None, str | None]:
    """A real engine only when explicitly available; the double only when explicitly allowed."""
    want = args.engine
    missing = "unavailable: missing " + ", ".join(caps.get("missing", []))
    if want in ("auto", "sherpa"):
        if caps.get("available"):
            engine = AsrEngine(config=AsrConfig(model_dir=args.model_dir, num_threads=args.num_threads,
                                                provider=args.provider), sink=sink)
            try:
                await engine.warmup()
                return engine, None
            except AsrUnavailable as exc:
                await engine.close()
                return None, f"sherpa-onnx warm-up failed: {exc}"
        if want == "sherpa" or not args.allow_double:
            return None, missing
    if want == "double" or args.allow_double:
        scripts = [DoubleScript(text=DOUBLE_LINES[i % len(DOUBLE_LINES)], total_samples=24000) for i in range(64)]
        engine = AsrEngine(ContractDecoder(scripts), sink=sink)
        await engine.warmup()
        return engine, None
    return None, missing


async def amain(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=TOOL, description=__doc__.split("\n\n")[0])
    parser.add_argument("--capabilities", action="store_true", help="read-only probe of runtime, model, CPU")
    parser.add_argument("--replay", metavar="RAW", help="raw 24 kHz mono PCM16LE file to replay")
    parser.add_argument("--seq", metavar="TXT", help="frame sidecar: one u32 seq per line, optionally seq,t_ns")
    parser.add_argument("--synth-out", metavar="RAW", help="write deterministic synthetic PCM16LE and exit")
    parser.add_argument("--synth-seconds", type=float, default=6.0)
    parser.add_argument("--engine", choices=("auto", "sherpa", "double"), default="auto")
    parser.add_argument("--allow-double", action="store_true", help="permit the contract double (synthetic, L1)")
    parser.add_argument("--references", metavar="JSONL", help='reference transcripts: {"sample_id":"u0001","ref":"..."}')
    parser.add_argument("--out", metavar="DIR", help="write report.json and events.jsonl here")
    parser.add_argument("--run-id", default=None, help="anonymous run id for events (default: generated)")
    parser.add_argument("--clock-id", default="local")
    parser.add_argument("--realtime", action="store_true", help="pace the replay by the audio clock")
    parser.add_argument("--preview-bytes", type=int, default=9600)
    parser.add_argument("--provider", default="cpu")
    parser.add_argument("--num-threads", type=int, default=2)
    parser.add_argument("--model-dir", default=None)
    parser.add_argument("--late-ms", type=float, default=30.0, help="inter-arrival above this is a late frame")
    parser.add_argument("--include-text", action="store_true", help="debug only: include transcripts in report.json")
    parser.add_argument("--strict", action="store_true", help=f"exit {EXIT_UNAVAILABLE} when no real engine is available")
    args = parser.parse_args(argv)

    caps = probe_capabilities(model_dir=args.model_dir)
    if args.capabilities:
        print(json.dumps({**caps, "model_dir": _redact(caps.get("model_dir"))}, ensure_ascii=False, indent=2))
        return EXIT_UNAVAILABLE if args.strict and not caps["available"] else EXIT_OK
    if args.synth_out:
        pcm = synth_pcm(seconds=args.synth_seconds)
        with open(args.synth_out, "wb") as fh:
            fh.write(pcm)
        print(json.dumps({"written": _redact(args.synth_out), "bytes": len(pcm), "samples": len(pcm) // 2,
                          "rate": INPUT_RATE, "encoding": "PCM16LE mono"}, ensure_ascii=False))
        return EXIT_OK
    if not args.replay:
        parser.error("one of --capabilities, --replay or --synth-out is required")
        return EXIT_USAGE
    run_id = args.run_id or time.strftime("b%y%m%d-%H%M%S-") + str(os.getpid())
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,31}", run_id):
        parser.error("--run-id must match [a-z0-9][a-z0-9_-]{0,31}")
        return EXIT_USAGE
    with open(args.replay, "rb") as fh:
        pcm = fh.read()
    seqs, times = (None, None)
    if args.seq:
        seqs, times = read_seq_sidecar(args.seq)
    diag = analyze_raw_stream(pcm, seqs=seqs, times_ns=times, late_ms=args.late_ms)
    refs: dict[str, str] | None = None
    if args.references:
        refs = {}
        with open(args.references, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    obj = json.loads(line)
                    refs[obj["sample_id"]] = obj["ref"]
    sink = EventSink(run_id, clock_id=args.clock_id)
    engine, problem = await build_engine(args, caps, sink)
    replay_out = None
    if engine is not None:
        replay_out = await replay(engine, pcm, preview_step=args.preview_bytes, realtime=args.realtime)
        replay_out["pool_before_close"] = engine.pool.snapshot() if engine.pool else None
        await engine.close()
        replay_out["pool_after_close"] = engine.pool.snapshot() if engine.pool else None
    report = build_report(args, caps, engine, diag, replay_out, refs, run_id, problem)
    if args.out:
        os.makedirs(args.out, exist_ok=True)
        report_path = os.path.join(args.out, "report.json")
        events_path = os.path.join(args.out, "events.jsonl")
        with open(report_path, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        with open(events_path, "w", encoding="utf-8", newline="\n") as fh:
            for record in sink.lines:
                fh.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        print(json.dumps({"report": _redact(report_path), "events": _redact(events_path)}, ensure_ascii=False))
    sink.close()
    print(json.dumps({"run_id": run_id, "level": report["level"], "engine": report["engine"], "pcm": report["pcm"],
                      "metrics_status": {k: report["metrics"][k].get("status") for k in METRIC_NAMES}},
                     ensure_ascii=False, indent=2))
    return EXIT_OK if engine is not None else EXIT_UNAVAILABLE


def main(argv: list[str] | None = None) -> int:
    return asyncio.run(amain(argv))


if __name__ == "__main__":
    sys.exit(main())
