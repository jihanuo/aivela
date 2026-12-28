"""V3 WP2 — LiveAgent / OpenCode real-time collaboration coordinator.

This module sits between the existing continuous voice/text entry points and
the existing trusted runtime (``TaskController``, ``TaskControlServer`` and
the OpenCode backend). It does not introduce a second task state machine:

- :class:`LiveIntent` is the schema-validated interaction contract. Model
  output is untrusted data; task ids, revisions, permissions and target
  ownership are resolved and checked against the trusted runtime.
- :func:`classify_intent` is a deterministic local classifier for common live
  interactions (status questions, natural-language corrections, pause/resume,
  stop, clarification). It is the offline fallback when no model classifier is
  configured. Explicit stop/pause/cancel words take the fast path without
  waiting for a model.
- :class:`LiveCoordinator` executes one intent against injected callbacks:
  delegating returns immediately with a ``task_id``; status questions read the
  real controller/journal state and never pause the task; corrections go
  through the existing ``update`` revision fence; ambiguous multi-task
  references ask the user instead of modifying the latest task.
- Response generations ensure a cancelled/late answer cannot overwrite a newer
  response. Nothing here bypasses the Gateway, confirmations or the journal.
"""

from __future__ import annotations

import itertools
import re
import time
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable, Optional

from ..tasks.controller import TERMINAL
from ..tasks.actions import StaleRevision
from freefall.audio.streaming import IncrementalPolicy, SpeechEvent
from freefall.audio.utterance import clean_transcript, is_stop

INTENT_SCHEMA_VERSION = 1
INTENT_KINDS = (
    "answer", "inspect", "annotate", "submit_task", "query_status",
    "revise_task", "pause", "resume", "cancel", "clarify",
)
_MODEL_KEYS = frozenset({
    "kind", "task_id", "expected_revision", "instruction", "references",
    "needs_clarification", "reply", "confidence",
})


class IntentSchemaError(ValueError):
    """The model (or caller) produced an intent outside the V3 schema."""


@dataclass(frozen=True)
class LiveIntent:
    kind: str
    task_id: str | None = None
    expected_revision: int | None = None
    instruction: str = ""
    references: tuple[dict, ...] = ()
    needs_clarification: bool = False
    reply: str = ""
    confidence: float | None = None
    raw_text: str = ""
    schema_version: int = INTENT_SCHEMA_VERSION

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "kind": self.kind,
            "task_id": self.task_id,
            "expected_revision": self.expected_revision,
            "instruction": self.instruction,
            "references": [dict(r) for r in self.references],
            "needs_clarification": self.needs_clarification,
            "reply": self.reply,
            "confidence": self.confidence,
            "raw_text": self.raw_text,
        }


def parse_model_intent(payload: Any, *, raw_text: str = "") -> LiveIntent:
    """Strictly validate an untrusted model intent payload.

    Unknown keys, wrong types and out-of-range values are rejected. ``kind``
    must be one of the closed set from the V3 interface contract.
    """
    if isinstance(payload, LiveIntent):
        return payload
    if isinstance(payload, str):
        import json

        try:
            payload = json.loads(payload)
        except Exception as exc:  # noqa: BLE001
            raise IntentSchemaError(f"intent JSON is invalid: {type(exc).__name__}") from exc
    if not isinstance(payload, dict):
        raise IntentSchemaError("intent must be a JSON object")
    extra = set(payload) - _MODEL_KEYS
    if extra:
        raise IntentSchemaError(f"unknown intent fields: {', '.join(sorted(extra))}")
    kind = payload.get("kind")
    if not isinstance(kind, str) or kind not in INTENT_KINDS:
        raise IntentSchemaError("intent kind is not supported")
    task_id = payload.get("task_id")
    if task_id is not None and (not isinstance(task_id, str) or not task_id.strip() or len(task_id) > 128):
        raise IntentSchemaError("task_id must be a short string or null")
    rev = payload.get("expected_revision")
    if rev is not None and (isinstance(rev, bool) or not isinstance(rev, int) or rev < 0):
        raise IntentSchemaError("expected_revision must be a non-negative integer or null")
    instruction = payload.get("instruction", "")
    if instruction is None:
        instruction = ""
    if not isinstance(instruction, str):
        raise IntentSchemaError("instruction must be a string")
    instruction = instruction.strip()[:2000]
    references = payload.get("references", [])
    if references is None:
        references = []
    if not isinstance(references, list) or len(references) > 16:
        raise IntentSchemaError("references must be a bounded list")
    clean_refs = []
    for ref in references:
        if not isinstance(ref, dict) or len(str(ref)) > 1000:
            raise IntentSchemaError("each reference must be a small object")
        clean_refs.append(dict(ref))
    needs = payload.get("needs_clarification", False)
    if not isinstance(needs, bool):
        raise IntentSchemaError("needs_clarification must be a boolean")
    reply = payload.get("reply", "")
    if reply is None:
        reply = ""
    if not isinstance(reply, str):
        raise IntentSchemaError("reply must be a string")
    confidence = payload.get("confidence")
    if confidence is not None:
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise IntentSchemaError("confidence must be a number")
        confidence = max(0.0, min(1.0, float(confidence)))
    return LiveIntent(
        kind=kind,
        task_id=task_id.strip() if isinstance(task_id, str) else None,
        expected_revision=rev,
        instruction=instruction,
        references=tuple(clean_refs),
        needs_clarification=needs,
        reply=reply.strip()[:1000],
        confidence=confidence,
        raw_text=raw_text or instruction,
    )


# ------------------------------------------------------------- deterministic rules

_NEG_STOP = re.compile(
    r"^(?:don'?t|do\s+not|never|please\s+don'?t|不要|别|不用|先别|不能)\s*(?:stop|cancel|abort|停|停止|停下|取消)",
    re.IGNORECASE,
)
_STOP_POLITE = re.compile(
    r"^(?:please\s+|hey\s+)?(?:stop|cancel|abort|halt)(?:\s+(?:everything|it|now|that|the task|the current task))?[.!！。]*$"
    r"|^(?:请|快)?(?:停止|停下|停|取消)(?:一切|当前任务|任务|吧|一下)?[.!！。]*$",
    re.IGNORECASE,
)
_PAUSE_RE = re.compile(
    r"^(?:please\s+|hey\s+)?(?:pause|hold on|wait(?:\s+a\s+(?:moment|second|sec))?|pause\s+(?:it|the task))[.!！。?？]*$"
    r"|^(?:请|先)?(?:暂停|暂停一下|停一下|先停|稍等|等一下)[.!！。?？]*$",
    re.IGNORECASE,
)
_RESUME_RE = re.compile(
    r"^(?:please\s+)?(?:resume|continue|go on|keep going|carry on)(?:\s+(?:it|the task))?[.!！。?？]*$"
    r"|^(?:继续|继续吧|接着做|接着|恢复)[.!！。?？]*$",
    re.IGNORECASE,
)
_QUERY_RE = re.compile(
    r"(?:what(?:'s| is)? (?:the |your |current |task )*(?:progress|status|state|happening)|"
    r"what are you doing|how (?:far(?: (?:along|is the task|are you))?|is (?:it|the task)(?: going)?)|"
    r"where are we|task (?:status|progress)|any progress|are we done|still (?:running|working)|"
    r"(?:现在|目前|当前|这个|这个任务|任务)*(?:进度|进展|状态)(?:怎么样|如何|怎样|到哪|到哪一步)?[了啦吗呢]?|"
    r"(?:现在|目前|任务)?(?:做到哪|到哪一步|怎么样|完成了?吗|搞定了吗|还在跑吗|还在做吗|什么状态)[了啦吗呢]?)",
    re.IGNORECASE,
)


def is_progress_query(text: str) -> bool:
    """Only a standalone progress question; punctuation alone carries no intent."""
    return _QUERY_RE.fullmatch(" ".join(text.split()).rstrip(" .!?。！？")) is not None


def bound_voice_intent(text: str, intent: str, *, anchored: bool) -> str:
    """Closed set for trusted final transcripts. Never parse a task ID from speech."""
    value = " ".join(text.casefold().split()).rstrip(" .!?。！？")
    if not value:
        return "silence"
    if value in {"停", "停下", "停止", "全部停止", "停止全部", "立刻停止", "stop", "stop all", "stop everything"}:
        return "stop_all"
    if value in {"停止当前任务", "取消当前任务", "stop this task", "cancel this task", "cancel current task"}:
        return "cancel"
    if _PAUSE_RE.fullmatch(value) or value in {"我来改", "我来操作", "let me take over"}:
        return "takeover"
    if (_NEG_STOP.match(value) or _RESUME_RE.fullmatch(value)
            or value in {"可以", "批准", "允许", "好的", "yes", "ok", "approve", "confirm"}
            or re.search(r"(?:[，,。…]\s*(?:不[是对]?|no|actually)\s*[,，]|不对[，,]|i mean\b|说错了|应该是)", value)
            or (_DEICTIC_RE.search(value) and not anchored)):
        return "draft"
    if intent == "enqueue":
        return "enqueue"
    if anchored and re.match(r"^(?:把|将)?(?:这个|那个|它|这条)(?:改为|改成|换成|改一下|只保留)", value):
        return "revise"
    if is_progress_query(value) or value in {"现在到哪了", "到哪了", "到哪儿了", "进展如何", "还有多久"}:
        return "query"
    if re.match(
        r"^(?:(?:请|麻烦)?(?:改为|改成|修改|调整|换成|更新|只|仅|不要|先别|别发|取消发送|保留|排除|去掉|限制|筛选|加上|增加|跳过|删掉)"
        r"|(?:change|revise|update|modify|only|keep|skip|exclude|don't|do not|instead|remove)\b).+", value,
    ) or value in {"别发", "不要发送", "不要保存", "先别发"}:
        return "revise"
    return "draft"


_CORRECTION_RE = re.compile(
    r"(?:不对|不是|不要|别用|不用|算了|换一个|换个|换掉|改为|改成|换成|去掉|先别|"
    r"actually|no[, ]|not that|don'?t use|do not use|never mind|instead|rather|use the other|remove the second|change (?:it|that|the .*) to)",
    re.IGNORECASE,
)
_REVISE_PREFIX = re.compile(
    r"^(?:revise|update|modify|change(?:\s+it)?|修订|修改|调整|更新|改成|改为|换一个|换个|换掉)\s*[:：,，-]?\s*(.*)$",
    re.IGNORECASE,
)
_ANSWER_RE = re.compile(
    r"^(?:(?:why|how come|what happened|explain)\b|how (?:are|is|does|do|did)\b|what (?:is|are|does)\b|为什么|怎么|怎么回事|怎么会)",
    re.IGNORECASE,
)
_ANNOTATE_RE = re.compile(
    r"(?:show me|point (?:to|at)|highlight|mark|annotate|where is|where's|帮我标|标一下|指给我看|指一下|在哪|在哪里)",
    re.IGNORECASE,
)
_DEICTIC_RE = re.compile(r"(?:\bit\b|\bthat\b|\bthis\b|\bthe task\b|它|这个|那个|这条|该任务)", re.IGNORECASE)
_EXPLICIT_TASK = re.compile(r"\b(task[_-]?[a-zA-Z0-9]{1,20}|t_[a-zA-Z0-9]{1,20}|q_[a-zA-Z0-9]{1,20})\b|(?:任务|task)\s*[#：:]?\s*([a-zA-Z0-9_-]{1,24})")


def _norm_tasks(active_tasks: Iterable[Any]) -> list[dict]:
    out = []
    for item in active_tasks or ():
        if isinstance(item, dict):
            tid = item.get("task_id") or item.get("id")
            status = item.get("status") or item.get("phase") or "running"
            rev = item.get("revision", 0)
            title = item.get("title", "")
        else:
            tid = getattr(item, "task_id", None) or getattr(item, "id", None)
            status = getattr(item, "status", None) or getattr(item, "phase", "running")
            rev = getattr(item, "revision", 0)
            title = getattr(item, "title", "")
        if isinstance(tid, str) and tid and str(status) not in TERMINAL:
            try:
                rev = int(rev or 0)
            except (TypeError, ValueError):
                rev = 0
            out.append({"task_id": tid, "status": str(status), "revision": rev, "title": str(title or "")[:120]})
    return sorted(out, key=lambda t: t["task_id"])


def _choose_target(text: str, tasks: list[dict]) -> tuple[dict | None, str | None]:
    """Return (target, clarification) using explicit ids/deictic rules."""
    if not tasks:
        return None, None
    if len(tasks) == 1:
        return tasks[0], None
    explicit = None
    for m in _EXPLICIT_TASK.finditer(text):
        token = next((g for g in m.groups() if g), None)
        if token:
            for t in tasks:
                if t["task_id"].casefold() == token.casefold():
                    explicit = t
                    break
        if explicit:
            break
    if explicit is None:
        for t in tasks:
            tid = t["task_id"]
            if re.search(r"(?<![A-Za-z0-9_-])" + re.escape(tid) + r"(?![A-Za-z0-9_-])", text, re.IGNORECASE):
                explicit = t
                break
    if explicit is not None:
        return explicit, None
    # More than one active task and no explicit id: if the user used an
    # ambiguous reference, ask. A bare global "stop" is handled earlier.
    if _DEICTIC_RE.search(text) or len(tasks) > 1:
        return None, "Which task do you mean? Active tasks: " + ", ".join(
            f"{t['task_id']} ({t['status']})" for t in tasks
        )
    return None, None


def classify_intent(
    text: str,
    active_tasks: Iterable[Any] = (),
    *,
    references: Iterable[dict] = (),
    allow_new_task: bool = True,
) -> LiveIntent:
    """Deterministic classifier for live interaction (EN + zh-CN).

    Returns a schema-valid :class:`LiveIntent`; it never mutates anything and
    never trusts text as authorization. ``submit_task`` still goes through the
    caller's queue/limits and ``cancel`` still goes through TaskControl.
    """
    raw = " ".join(str(text or "").split())
    low = raw.casefold()
    refs = tuple(dict(r) for r in (references or ()))
    if not raw:
        return LiveIntent(kind="clarify", needs_clarification=True, instruction="Say what you want Aivie to do.", raw_text=raw)
    tasks = _norm_tasks(active_tasks)
    one = tasks[0] if len(tasks) == 1 else None

    # Negated stop/delete phrases must never become a control or write intent.
    if _NEG_STOP.search(raw):
        return LiveIntent(kind="answer", reply="Okay, I will not stop the current task.", raw_text=raw, references=refs)

    # Fast deterministic controls (no model wait).
    if is_stop(raw) or _STOP_POLITE.match(raw):
        target, clar = _choose_target(raw, tasks)
        if clar:
            return LiveIntent(kind="clarify", needs_clarification=True, instruction=clar, raw_text=raw, references=refs)
        return LiveIntent(kind="cancel", task_id=target["task_id"] if target else None,
                          expected_revision=target["revision"] if target else None, raw_text=raw, references=refs)
    if _PAUSE_RE.match(raw):
        target, clar = _choose_target(raw, tasks)
        if clar:
            return LiveIntent(kind="clarify", needs_clarification=True, instruction=clar, raw_text=raw, references=refs)
        if target is None:
            return LiveIntent(kind="answer", reply="No active task to pause.", raw_text=raw, references=refs)
        return LiveIntent(kind="pause", task_id=target["task_id"], expected_revision=target["revision"], raw_text=raw, references=refs)
    if _RESUME_RE.match(raw):
        target, clar = _choose_target(raw, tasks)
        if clar:
            return LiveIntent(kind="clarify", needs_clarification=True, instruction=clar, raw_text=raw, references=refs)
        if target is None:
            return LiveIntent(kind="answer", reply="No paused task to resume.", raw_text=raw, references=refs)
        return LiveIntent(kind="resume", task_id=target["task_id"], expected_revision=target["revision"], raw_text=raw, references=refs)

    # Status questions are read-only and may summarize all active tasks.
    if is_progress_query(raw):
        target, clar = _choose_target(raw, tasks)
        if clar and _DEICTIC_RE.search(raw) and len(tasks) > 1:
            return LiveIntent(kind="clarify", needs_clarification=True, instruction=clar, raw_text=raw, references=refs)
        return LiveIntent(kind="query_status", task_id=target["task_id"] if target else None,
                          expected_revision=target["revision"] if target else None, raw_text=raw, references=refs)

    # Bare modification request without content: ask for a concrete change.
    m = _REVISE_PREFIX.match(raw)
    if m:
        instruction = (m.group(1) or "").strip()
        if instruction.casefold().startswith("to "):
            instruction = instruction[3:].strip()
        if not instruction:
            return LiveIntent(kind="clarify", needs_clarification=True,
                              instruction="What should I change? Say 'revise: <what to change>' or describe the correction.",
                              raw_text=raw, references=refs)
        target, clar = _choose_target(raw, tasks)
        if clar:
            return LiveIntent(kind="clarify", needs_clarification=True, instruction=clar, raw_text=raw, references=refs)
        if target is None:
            return LiveIntent(kind="answer", reply="No active task to revise; send it as a new task.", raw_text=raw, references=refs)
        return LiveIntent(kind="revise_task", task_id=target["task_id"], expected_revision=target["revision"],
                          instruction=instruction[:300], raw_text=raw, references=refs)

    # Natural-language corrections / constraints ("第二份资料不要使用", "actually use the other file").
    if _CORRECTION_RE.search(raw) and tasks:
        target, clar = _choose_target(raw, tasks)
        if clar:
            return LiveIntent(kind="clarify", needs_clarification=True, instruction=clar, raw_text=raw, references=refs)
        if target is not None:
            return LiveIntent(kind="revise_task", task_id=target["task_id"], expected_revision=target["revision"],
                              instruction=raw[:300], raw_text=raw, references=refs)

    # Open questions are answered by the live agent (if configured), never queued as tasks.
    if _ANSWER_RE.search(raw):
        return LiveIntent(kind="answer", instruction=raw[:500], raw_text=raw, references=refs)

    # In-place guidance / annotation requests.
    if _ANNOTATE_RE.search(raw):
        return LiveIntent(kind="annotate", instruction=raw[:300], raw_text=raw, references=refs,
                          needs_clarification=not bool(refs) and bool(re.search(r"这个|那个|this|that|it", low)))

    if not allow_new_task:
        return LiveIntent(kind="answer", reply="I can't start a new task right now.", raw_text=raw, references=refs)

    # Everything else is a task request for the existing task submitter/queue.
    return LiveIntent(kind="submit_task", instruction=raw[:1000], raw_text=raw, references=refs)


# -------------------------------------------------------------------- coordinator


@dataclass
class LiveMetrics:
    handled: int = 0
    clarified: int = 0
    revisions: int = 0
    status_queries: int = 0
    controls: int = 0
    submissions: int = 0
    superseded_responses: int = 0
    timeline: list[dict] = field(default_factory=list)


SessionCheck = Callable[[Any], bool]


def _default_trusted_session(session: Any) -> bool:
    if session is None:
        return False
    if isinstance(session, dict):
        return bool(session.get("owner")) and not bool(session.get("closed"))
    return bool(getattr(session, "owner", False)) and not bool(getattr(session, "closed", False))


class LiveCoordinator:
    """Execute schema-validated intents against the existing trusted runtime."""

    def __init__(
        self,
        *,
        controller: Any = None,
        task_control: Any = None,
        submit: Callable[[str, Any], Awaitable[Any] | Any] | None = None,
        answerer: Callable[[str, dict], Awaitable[str] | str] | None = None,
        annotate: Callable[[str, LiveIntent, Any], Awaitable[Any] | Any] | None = None,
        session_check: SessionCheck | None = None,
        policy: IncrementalPolicy | None = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.controller = controller
        self.task_control = task_control
        self.submit = submit
        self.answerer = answerer
        self.annotate = annotate
        self.session_check = session_check or _default_trusted_session
        self.policy = policy or IncrementalPolicy()
        self.clock = clock
        self.metrics = LiveMetrics()
        self._response_seq = itertools.count(1)
        self.response_generation = 0
        self.cancelled_responses: set[int] = set()
        self.last_intent: LiveIntent | None = None

    # ------------------------------------------------------------- helpers
    def active_tasks(self) -> list[dict]:
        states = getattr(self.controller, "states", None)
        if isinstance(states, dict) and states:
            out = []
            for tid, st in states.items():
                status = str(getattr(st, "status", "running"))
                if status in TERMINAL:
                    continue
                out.append({"task_id": str(tid), "status": status,
                            "revision": int(getattr(st, "revision", 0) or 0),
                            "title": str(getattr(st, "title", "") or "")})
            return _norm_tasks(out)
        return []

    async def _status_text(self, task_id: str | None) -> str:
        tasks = self.active_tasks()
        targets = [t for t in tasks if task_id is None or t["task_id"] == task_id]
        if not targets and task_id:
            return f"Task {task_id} is not active."
        if not targets:
            return "No active task right now."
        parts = []
        for t in targets:
            tid = t["task_id"]
            phase = t["status"]
            verified = actions = 0
            if self.controller is not None and hasattr(self.controller, "status"):
                try:
                    info = await self.controller.status(tid)
                    progress = info.get("progress") if isinstance(info, dict) else {}
                    control = info.get("control") if isinstance(info, dict) else {}
                    if isinstance(control, dict) and control.get("status"):
                        phase = str(control["status"])
                    if isinstance(progress, dict):
                        verified = int(progress.get("verified") or 0)
                        actions = int(progress.get("actions") or 0)
                except Exception:  # noqa: BLE001 - read-only progress must not break the answer
                    pass
            parts.append(f"{tid} is {phase} (revision {t['revision']}); verified actions: {verified} of {actions}")
        return ". ".join(parts) + "."

    async def _control(self, op: str, task_id: str, revision: int) -> dict:
        request = {"task_id": task_id, "revision": revision}
        if self.task_control is not None and hasattr(self.task_control, "_control"):
            return await self.task_control._control(op, request, None)
        if self.controller is None:
            raise RuntimeError("no task controller attached")
        if op == "pause":
            return await self.controller.pause(task_id)
        if op == "resume":
            ok = await self.controller.resume(task_id, target_ok=True, last_action_ok=True)
            return {"phase": getattr(self.controller.states.get(task_id), "status", "running"),
                    "revision": int(getattr(self.controller.states.get(task_id), "revision", revision)), "resumed": ok}
        if op == "cancel":
            return await self.controller.cancel(task_id)
        raise ValueError(f"unsupported control op {op}")

    async def _revise(self, task_id: str, expected_revision: int | None, instruction: str) -> dict:
        state = self.controller.states.get(task_id) if self.controller is not None else None
        current_rev = int(getattr(state, "revision", -1)) if state is not None else None
        if expected_revision is not None and current_rev is not None and expected_revision != current_rev:
            raise StaleRevision(f"task {task_id} is at revision {current_rev}, not {expected_revision}")
        revision = current_rev if current_rev is not None else expected_revision
        if revision is None:
            raise StaleRevision("revise needs a current task revision")
        if self.task_control is not None and hasattr(self.task_control, "_control"):
            return await self.task_control._control(
                "update",
                {"task_id": task_id, "revision": revision, "instruction": instruction,
                 "reason": instruction, "constraints": {}},
                None,
            )
        if self.controller is None:
            raise RuntimeError("no task controller attached")
        result = await self.controller.update(task_id, {}, instruction)
        steer = result.get("steer") if isinstance(result, dict) else None
        if isinstance(steer, dict) and steer.get("applied") is True:
            await self.controller.confirm_plan(task_id, True, note="steer admitted")
        return result

    def cancel_response(self, generation: int | None = None) -> None:
        """Cancel an in-flight/late response; old results must not overwrite newer state."""
        gen = generation if generation is not None else self.response_generation
        self.cancelled_responses.add(gen)
        self.response_generation += 1

    # ------------------------------------------------------------- handle
    async def handle_intent(self, intent: LiveIntent, trusted_session: Any, *,
                            reply_cb: Callable[[str], Any] | None = None) -> dict:
        """Execute one validated intent. Returns a small result dict; never blocks on task completion."""
        t0 = self.clock()
        if not self.session_check(trusted_session):
            return {"status": "refused", "error": "session is not a trusted owner session", "intent": intent.kind}
        if intent.kind == "clarify" or intent.needs_clarification:
            self.metrics.clarified += 1
            self.metrics.handled += 1
            reply = intent.reply or intent.instruction or "Please clarify the target."
            await self._reply(reply_cb, reply)
            return {"status": "clarify", "reply": reply, "candidates": self.active_tasks(),
                    "intent": "clarify", "timeline": {"intent_ready": t0}}

        tasks = self.active_tasks()
        task = next((t for t in tasks if t["task_id"] == intent.task_id), None) if intent.task_id else None
        if intent.task_id and task is None:
            # A completed/unknown task id is not silently retargeted.
            self.metrics.handled += 1
            return {"status": "refused", "error": f"unknown or inactive task {intent.task_id}", "intent": intent.kind}

        if intent.kind == "query_status":
            self.metrics.status_queries += 1
            reply = await self._status_text(intent.task_id)
            self.metrics.handled += 1
            await self._reply(reply_cb, reply)
            return {"status": "ok", "intent": "query_status", "task_id": intent.task_id, "reply": reply,
                    "timeline": {"intent_ready": t0, "replied": self.clock()}}

        if intent.kind == "answer":
            reply = intent.reply
            if not reply and self.answerer is not None:
                gen = self.response_generation
                reply = await self.answerer(intent.instruction or intent.raw_text, intent.as_dict())
                if gen != self.response_generation or gen in self.cancelled_responses:
                    self.metrics.superseded_responses += 1
                    return {"status": "superseded", "intent": "answer"}
            reply = reply or "No answer model is configured for open questions right now."
            self.metrics.handled += 1
            await self._reply(reply_cb, reply)
            return {"status": "ok", "intent": "answer", "reply": reply, "timeline": {"intent_ready": t0}}

        if intent.kind in ("pause", "resume", "cancel"):
            target = task
            if target is None:
                if len(tasks) == 1:
                    target = tasks[0]
                elif len(tasks) > 1:
                    self.metrics.clarified += 1
                    reply = intent.reply or "Which task do you mean? Active tasks: " + ", ".join(t["task_id"] for t in tasks)
                    await self._reply(reply_cb, reply)
                    return {"status": "clarify", "reply": reply, "candidates": tasks, "intent": intent.kind}
                else:
                    self.metrics.handled += 1
                    return {"status": "ok", "intent": intent.kind, "accepted": False, "reply": "No active task."}
            if intent.expected_revision is not None and intent.expected_revision != target["revision"]:
                self.metrics.handled += 1
                return {"status": "stale", "error": f"task {target['task_id']} is at revision {target['revision']}"}
            try:
                result = await self._control(intent.kind, target["task_id"], target["revision"])
            except Exception as exc:  # noqa: BLE001 - report refusal, never crash the live loop
                self.metrics.handled += 1
                return {"status": "refused", "intent": intent.kind, "error": " ".join(str(exc).split())[:200]}
            self.metrics.controls += 1
            self.metrics.handled += 1
            phase = result.get("phase") if isinstance(result, dict) else target["status"]
            reply = {"pause": "Pausing the current task.", "resume": "Resuming the current task.",
                     "cancel": "Stopping the current task."}[intent.kind]
            await self._reply(reply_cb, reply)
            return {"status": "ok", "intent": intent.kind, "task_id": target["task_id"],
                    "phase": phase, "revision": result.get("revision", target["revision"]) if isinstance(result, dict) else target["revision"],
                    "timeline": {"intent_ready": t0, "control_sent": self.clock()}}

        if intent.kind == "revise_task":
            target = task
            if target is None:
                if len(tasks) == 1:
                    target = tasks[0]
                elif len(tasks) > 1:
                    self.metrics.clarified += 1
                    reply = "Which task should I change? Active tasks: " + ", ".join(t["task_id"] for t in tasks)
                    await self._reply(reply_cb, reply)
                    return {"status": "clarify", "reply": reply, "candidates": tasks, "intent": "clarify"}
                else:
                    self.metrics.handled += 1
                    return {"status": "ok", "intent": "revise_task", "accepted": False, "reply": "No active task to revise."}
            instruction = intent.instruction.strip()
            if not instruction:
                self.metrics.clarified += 1
                reply = "What should I change? Describe the correction."
                await self._reply(reply_cb, reply)
                return {"status": "clarify", "reply": reply, "candidates": tasks, "intent": "clarify"}
            try:
                result = await self._revise(target["task_id"], intent.expected_revision, instruction)
            except StaleRevision as exc:
                self.metrics.handled += 1
                return {"status": "stale", "intent": "revise_task", "task_id": target["task_id"],
                        "error": " ".join(str(exc).split())[:200]}
            except Exception as exc:  # noqa: BLE001
                self.metrics.handled += 1
                return {"status": "refused", "intent": "revise_task", "task_id": target["task_id"],
                        "error": " ".join(str(exc).split())[:200]}
            self.metrics.revisions += 1
            self.metrics.handled += 1
            phase = result.get("phase") if isinstance(result, dict) else "updating"
            new_rev = result.get("revision") if isinstance(result, dict) else None
            reply = "Updating the current task with that correction."
            await self._reply(reply_cb, reply)
            return {"status": "ok", "intent": "revise_task", "task_id": target["task_id"],
                    "phase": phase, "revision": new_rev,
                    "timeline": {"intent_ready": t0, "revise_sent": self.clock()}}

        if intent.kind in ("annotate", "inspect"):
            if intent.needs_clarification:
                self.metrics.clarified += 1
                reply = "What should I point to? Select it or tell me the name."
                await self._reply(reply_cb, reply)
                return {"status": "clarify", "reply": reply, "intent": "clarify"}
            if self.annotate is None:
                return {"status": "unavailable", "intent": intent.kind, "error": "annotation/inspection is not attached"}
            try:
                r = self.annotate(intent.instruction, intent, trusted_session)
                if hasattr(r, "__await__"):
                    r = await r
            except Exception as exc:  # noqa: BLE001
                return {"status": "refused", "intent": intent.kind, "error": " ".join(str(exc).split())[:200]}
            self.metrics.handled += 1
            return {"status": "ok", "intent": intent.kind, "result": r, "timeline": {"intent_ready": t0}}

        if intent.kind == "submit_task":
            text = (intent.instruction or intent.raw_text).strip()
            if not text:
                self.metrics.clarified += 1
                return {"status": "clarify", "intent": "clarify", "reply": "What would you like me to do?"}
            if self.submit is None:
                return {"status": "unavailable", "intent": "submit_task", "error": "no task submitter is attached"}
            # Delegation returns after submission; it never waits for task completion.
            r = self.submit(text, trusted_session)
            if hasattr(r, "__await__"):
                r = await r
            self.metrics.submissions += 1
            self.metrics.handled += 1
            return {"status": "ok", "intent": "submit_task", "result": r,
                    "timeline": {"intent_ready": t0, "task_submitted": self.clock()}}

        return {"status": "refused", "error": f"unsupported intent kind {intent.kind}"}

    async def handle_text(self, text: str, trusted_session: Any, *,
                          references: Iterable[dict] = (), active_tasks: Iterable[Any] | None = None,
                          reply_cb: Callable[[str], Any] | None = None,
                          allow_new_task: bool = True) -> dict:
        generation = next(self._response_seq)
        self.response_generation = generation
        tasks = list(active_tasks) if active_tasks is not None else self.active_tasks()
        intent = classify_intent(text, tasks, references=references, allow_new_task=allow_new_task)
        self.last_intent = intent
        out = await self.handle_intent(intent, trusted_session, reply_cb=reply_cb)
        # Keep the generation this turn started with; a barge-in/new turn may
        # have advanced self.response_generation while we awaited.
        out["response_generation"] = generation
        return out

    async def handle_model_output(self, payload: Any, trusted_session: Any, *,
                                  active_tasks: Iterable[Any] | None = None,
                                  raw_text: str = "", reply_cb: Callable[[str], Any] | None = None) -> dict:
        """Validate untrusted model JSON, then bind it to trusted state.

        The model may name a task id/revision, but those only select among
        trusted active tasks; mismatch/staleness is refused, never silently
        retargeted.
        """
        try:
            intent = parse_model_intent(payload, raw_text=raw_text)
        except IntentSchemaError as exc:
            self.metrics.handled += 1
            return {"status": "refused", "intent": "invalid_schema", "error": str(exc)[:200]}
        tasks = _norm_tasks(active_tasks if active_tasks is not None else self.active_tasks())
        if intent.kind in ("revise_task", "pause", "resume", "cancel"):
            if intent.task_id:
                found = next((t for t in tasks if t["task_id"] == intent.task_id), None)
                if found is None:
                    self.metrics.handled += 1
                    return {"status": "refused", "intent": intent.kind, "error": "task is not active in the trusted runtime"}
                if intent.expected_revision is None:
                    intent = LiveIntent(**{**intent.__dict__, "expected_revision": found["revision"]})
            else:
                if len(tasks) == 1:
                    found = tasks[0]
                    intent = LiveIntent(**{**intent.__dict__, "task_id": found["task_id"], "expected_revision": found["revision"]})
                elif len(tasks) > 1:
                    return await self.handle_intent(
                        LiveIntent(kind="clarify", needs_clarification=True,
                                   instruction="Which task do you mean? Active tasks: " + ", ".join(t["task_id"] for t in tasks)),
                        trusted_session, reply_cb=reply_cb)
        self.last_intent = intent
        return await self.handle_intent(intent, trusted_session, reply_cb=reply_cb)

    async def handle_speech_event(self, event: SpeechEvent, trusted_session: Any, *,
                                  references: Iterable[dict] = (), active_tasks: Iterable[Any] | None = None,
                                  reply_cb: Callable[[str], Any] | None = None) -> dict:
        """Only a final transcript may delegate/control; partial/stable never mutate."""
        decision = self.policy.decide(event.kind, event.text)
        if event.kind not in ("final",):
            return {"status": "ignored", "reason": decision.reason, "kind": event.kind}
        if not decision.allow_task and not decision.correction:
            return {"status": "ignored", "reason": decision.reason, "kind": event.kind}
        if event.generation != getattr(self, "_speech_generation", event.generation):
            return {"status": "ignored", "reason": "stale speech generation"}
        self._speech_generation = event.generation
        return await self.handle_text(
            event.text, trusted_session, references=references, active_tasks=active_tasks,
            reply_cb=reply_cb, allow_new_task=decision.allow_task,
        )

    async def _reply(self, reply_cb: Callable[[str], Any] | None, text: str) -> None:
        if reply_cb is None:
            return
        r = reply_cb(text)
        if hasattr(r, "__await__"):
            await r


_DEICTIC_REPLY = re.compile(r"(?:这个|那个|它|这条|this|that|it|selected|刚才标|标注|highlight)", re.IGNORECASE)


class LiveTurnController:
    """Connect voice transcripts / typed turns to LiveCoordinator, context
    resolution and cancellable TTS replies.

    This is the application-facing turn loop for V3: it captures the context
    anchor, resolves references when a projection is attached, cancels an old
    reply when a new turn/barge-in arrives, and speaks replies through the
    injected TTS playback service. It does not bypass TaskControl/Gateway and
    does not require a paid cloud voice API.
    """

    def __init__(
        self,
        coordinator: LiveCoordinator,
        *,
        tts: Any = None,
        context: Any = None,
        policy: Optional[IncrementalPolicy] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        self.coordinator = coordinator
        self.tts = tts
        self.context = context
        self.policy = policy or coordinator.policy
        self.clock = clock
        self.anchor: Any = None
        self.last_reply: str = ""
        self.last_result: dict | None = None
        self.reply_sequence = itertools.count(1)
        self.active_reply_id: str | None = None
        self.replies: list[dict] = []

    async def capture_context(self, env: Any, **kwargs: Any) -> int:
        """Project fresh DesktopRegistry state and capture the interaction anchor."""
        if self.context is None:
            return 0
        n = self.context.sync_registry(env, **kwargs)
        self.anchor = self.context.capture_anchor(
            window_id=kwargs.get("active_window"),
            annotations=kwargs.get("annotations"),
        )
        return n

    async def cancel_response(self, *, reason: str = "superseded") -> None:
        """Cancel the in-flight reply/TTS; old answers must not overwrite new state."""
        self.coordinator.cancel_response()
        if self.tts is not None:
            stop = getattr(self.tts, "stop", None)
            if callable(stop):
                try:
                    r = stop()
                    if hasattr(r, "__await__"):
                        await r
                except Exception:  # noqa: BLE001 - cancellation must not break the turn
                    pass
        self.active_reply_id = None

    async def barge_in(self) -> bool:
        """User started speaking/cancelled: stop old reply and invalidate its generation."""
        cancelled = False
        if self.tts is not None:
            cancel = getattr(self.tts, "barge_in", None)
            if callable(cancel):
                try:
                    r = cancel()
                    cancelled = bool(await r) if hasattr(r, "__await__") else bool(r)
                except Exception:  # noqa: BLE001
                    cancelled = False
        await self.cancel_response(reason="barge_in")
        return cancelled

    async def _speak(self, text: str, *, generation: int) -> dict:
        cleaned = " ".join(str(text or "").split()).strip()
        if not cleaned:
            return {"status": "empty"}
        # A newer turn/cancel may have landed while the coordinator was answering.
        if generation != self.coordinator.response_generation:
            return {"status": "superseded"}
        rid = f"resp_{next(self.reply_sequence)}"
        self.active_reply_id = rid
        self.last_reply = cleaned
        entry: dict[str, Any] = {"response_id": rid, "text": cleaned[:500], "generation": generation}
        if self.tts is not None:
            speak = getattr(self.tts, "speak", None)
            if callable(speak):
                try:
                    out = speak(rid, cleaned)
                    out = await out if hasattr(out, "__await__") else out
                    entry["tts"] = out
                except Exception as exc:  # noqa: BLE001 - reply text remains available without audio
                    entry["tts"] = {"status": "error", "error": type(exc).__name__}
        self.replies.append(entry)
        return entry

    async def handle_speech_event(self, event: SpeechEvent, trusted_session: Any, *,
                                  active_tasks: Iterable[Any] | None = None,
                                  annotations: Iterable[dict] = ()) -> dict:
        t0 = self.clock()
        if event.kind != "final":
            return {"status": "ignored", "kind": event.kind, "reason": "only final transcripts can start or change work"}
        decision = self.policy.decide(event.kind, event.text)
        if not decision.allow_task and not decision.correction:
            return {"status": "ignored", "kind": event.kind, "reason": decision.reason}

        generation = self.coordinator.response_generation
        # A new final turn supersedes any still-speaking old response.
        if self.active_reply_id is not None or getattr(getattr(self, "tts", None), "playback", None) is not None:
            if getattr(getattr(getattr(self, "tts", None), "playback", None), "speaking", False):
                await self.cancel_response(reason="new turn")

        references: list[dict] = []
        if self.context is not None:
            rr = self.context.resolve(
                event.text,
                anchor=self.anchor,
                annotations=annotations or (self.anchor.annotations if self.anchor is not None else ()),
            )
            if rr.status == "resolved" and rr.chosen:
                references.append(rr.chosen)
            elif rr.status in ("clarify", "stale", "reobserve") and _DEICTIC_REPLY.search(event.text or ""):
                gen = self.coordinator.response_generation
                reply = {
                    "clarify": "Which target do you mean? Please select it or name it.",
                    "stale": "That target changed or expired. Please select it again or re-open it.",
                    "reobserve": "I need a fresh observation of that target before I can use it.",
                }[rr.status]
                spoken = await self._speak(reply, generation=gen)
                self.last_result = {
                    "status": "clarify", "intent": "clarify", "reference_status": rr.status,
                    "reply": reply, "response_id": spoken.get("response_id"),
                    "timeline": {"intent_ready": t0, "replied": self.clock()},
                }
                return self.last_result

        # The coordinator assigns its own generation on handle_text; any reply
        # produced before a newer turn is checked against it inside _speak.
        async def reply_cb(text: str) -> None:
            gen = self.coordinator.response_generation
            await self._speak(text, generation=gen)

        out = await self.coordinator.handle_text(
            event.text,
            trusted_session,
            references=references,
            active_tasks=active_tasks,
            reply_cb=reply_cb,
            allow_new_task=decision.allow_task,
        )
        # Some paths (e.g. answer with reply field) return text without calling reply_cb.
        if isinstance(out, dict) and out.get("reply") and not any(
            r.get("generation") == out.get("response_generation") for r in self.replies
        ):
            await self._speak(out["reply"], generation=int(out.get("response_generation") or self.coordinator.response_generation))
        if isinstance(out, dict):
            out["timeline"] = {**(out.get("timeline") or {}), "turn_done": self.clock()}
            if references and "references" not in out:
                out["references"] = [r.get("entity_id") for r in references if isinstance(r, dict)]
        self.last_result = out
        return out

    async def handle_text(self, text: str, trusted_session: Any, *, active_tasks: Iterable[Any] | None = None,
                          annotations: Iterable[dict] = ()) -> dict:
        """Typed turn through the same context/coordinator/TTS path."""
        t0 = self.clock()
        if getattr(getattr(getattr(self, "tts", None), "playback", None), "speaking", False):
            await self.cancel_response(reason="new turn")
        references: list[dict] = []
        if self.context is not None:
            rr = self.context.resolve(text, anchor=self.anchor, annotations=annotations)
            if rr.status == "resolved" and rr.chosen:
                references.append(rr.chosen)

        async def reply_cb(message: str) -> None:
            await self._speak(message, generation=self.coordinator.response_generation)

        out = await self.coordinator.handle_text(text, trusted_session, references=references,
                                                  active_tasks=active_tasks, reply_cb=reply_cb)
        if isinstance(out, dict) and out.get("reply") and not any(
            r.get("generation") == out.get("response_generation") for r in self.replies
        ):
            await self._speak(out["reply"], generation=int(out.get("response_generation") or self.coordinator.response_generation))
        if isinstance(out, dict):
            out["timeline"] = {**(out.get("timeline") or {}), "turn_done": self.clock()}
        self.last_result = out
        return out


__all__ = [
    "INTENT_KINDS",
    "INTENT_SCHEMA_VERSION",
    "IntentSchemaError",
    "LiveCoordinator",
    "LiveIntent",
    "LiveMetrics",
    "LiveTurnController",
    "classify_intent",
    "parse_model_intent",
]
