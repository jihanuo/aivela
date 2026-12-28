"""Aivela V3.5 P4 · producer B: local streaming Chinese/English ASR with strict cancellation semantics.

Public surface (see ``README.md`` in this package for the wiring examples):

* :class:`AsrEngine` / :class:`AsrStream` / :class:`AsrConfig` - the host-facing adapter
* :class:`EventSink` - P4.1 JSONL diagnostics (``partial.first``, ``transcript.final``)
* :class:`SherpaDecoder` / :class:`ContractDecoder` / :func:`probe_capabilities` - decoder layer
* :class:`DecodePool` - bounded worker-thread decode pool
* :func:`postprocess` - the only text rewriting; negations, numbers and corrections are preserved
"""

from .adapter import (
    EVENT_FINAL, EVENT_PARTIAL_FIRST, PRODUCER, REQUIRED_EVENT_FIELDS, SCHEMA,
    AsrConfig,
    AsrEngine,
    AsrError,
    AsrFailed,
    AsrRejected,
    AsrStream,
    AsrTimeout,
    AsrUnavailable,
    EventSink,
    contract_double,
    event_code,
    has_valid_word,
    postprocess,
    protected_tokens,
)
from .decoder import (
    DEFAULT_MODEL_RATE,
    FRAME_BYTES,
    FRAME_SAMPLES,
    INPUT_RATE,
    ContractDecoder,
    DecodeOutcome,
    Decoder,
    DecoderError,
    DecoderStream,
    DecoderUnavailable,
    DoubleScript,
    ModelMismatch,
    SherpaDecoder,
    SherpaStream,
    probe_capabilities,
)
from .pool import DecodePool, Job, JobDiscarded, PoolOverflow, PoolRejected

__all__ = [
    "SCHEMA", "PRODUCER", "EVENT_FINAL", "EVENT_PARTIAL_FIRST", "REQUIRED_EVENT_FIELDS", "event_code",
    "AsrConfig", "AsrEngine", "AsrError", "AsrFailed", "AsrRejected", "AsrStream", "AsrTimeout",
    "AsrUnavailable", "EventSink", "contract_double", "has_valid_word", "postprocess", "protected_tokens",
    "ContractDecoder", "DecodeOutcome", "Decoder", "DecoderError", "DecoderStream", "DecoderUnavailable",
    "DoubleScript", "ModelMismatch", "SherpaDecoder", "SherpaStream", "probe_capabilities",
    "DecodePool", "Job", "JobDiscarded", "PoolOverflow", "PoolRejected",
    "DEFAULT_MODEL_RATE", "FRAME_BYTES", "FRAME_SAMPLES", "INPUT_RATE",
]
