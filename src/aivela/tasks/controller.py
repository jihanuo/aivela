"""Task control (P4): what the user says becomes a task state change.

Intents and what the user sees (guide, P4 table):

===============  =========================  =========================================
user says        controller                 user sees
===============  =========================  =========================================
where are we     ``status``                 verified progress, the task keeps running
stop talking     ``stop_speaking``          old audio cleared, the task stays
wait             ``pause``                  dispatch frozen at once; ``pausing`` until the
                                            action in flight ended or was safely stopped,
                                            then ``paused``
skip type B      ``update``                 revision up, old queue void, whether finished
                                            items are affected is said
continue         ``resume``                 target and last action verified first
cancel this      ``cancel``                 the task is cancelled; done work is not undone
Esc twice        ``stop``                   local stop first (input, keys, confirmations,
                                            new dispatch), then the backend is interrupted
===============  =========================  =========================================

Two protocols the states keep:

- Modification: freeze writes, record the new constraints and bump the
  revision, void the old queue and confirmations, check the action in
  flight, then steer or interrupt. The task resumes only after the new plan
  is confirmed against the constraints — a revision number alone does not
  prove the model understood them. Every write re-checks version, target
  and authorization (``TaskRuntime`` does that at dispatch).
- Pause: dispatch freezes immediately; an action already running finishes or
  is safely stopped before ``paused`` is shown. A completion that arrives
  after a cancel or stop never reactivates the task.

Progress is only what was verified: counts from the action journal, never
the model's say-so.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Any

from freefall.computer_use.contracts import sensitive_target

from ..runtime.opencode.events import NormalizedEvent
from .actions import ActiveWriteBindings, OriginBusy, TASK_ORIGIN_SEP, make_task_origin
from .journal import TaskJournal

log = logging.getLogger("aivela.tasks.controller")

IDLE = "session.idle"
ERROR = "session.error"
STEP_ENDED = "session.next.step.ended"
STEP_FAILED = "session.next.step.failed"
UNKNOWN_EVENT = "session.unknown"

# Control states of a task (the product's own; `tasks.status` is untouched).
RUNNING = "running"
PAUSING = "pausing"
PAUSED = "paused"
UPDATING = "updating"
CANCELLED = "cancelled"
STOPPED = "stopped"
DONE = "done"
FAILED = "failed"
UNKNOWN = "unknown"

FROZEN = {PAUSING, PAUSED, UPDATING, CANCELLED, STOPPED, DONE, FAILED}
# A late completion in one of these states changes nothing.
TERMINAL = {CANCELLED, STOPPED, DONE, FAILED}
STOP_INTERRUPT_TIMEOUT_S = 0.5


@dataclass
class ControlState:
    task_id: str
    revision: int = 0
    status: str = RUNNING
    title: str = ""
    constraints: dict = field(default_factory=dict)
    reason: str = ""
    steer: dict | None = None
    plan_confirmed: bool = True
    errors: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)
    finished_at: float | None = None
    last_error: str = ""
    result_summary: str = ""
    # Bounded last assistant text from the backend events (never raw logs);
    # used as the human-readable result summary when the task completes.
    final_text: str = ""
    input_origin: str = "model"
    input_mode: str | None = None
    input_app: str | None = None
    commit_intent: bool = False
    pause_reasons: set[str] = field(default_factory=set)
    execution_epoch: int = 0

    def snapshot(self) -> dict:
        return {
            "task_id": self.task_id,
            "revision": self.revision,
            "status": self.status,
            "execution_epoch": self.execution_epoch,
            "pause_reasons": sorted(self.pause_reasons),
            "constraints": dict(self.constraints),
            "steer": self.steer,
            "plan_confirmed": self.plan_confirmed,
            "errors": self.errors[-3:],
            "created_at": self.created_at,
            "updated_at": self.updated_at,
            "finished_at": self.finished_at,
            "last_error": self.last_error,
            "result_summary": self.result_summary,
        }


class TaskController:
    """The intents above over one backend (P0), one task runtime (P1) and
    the action journal (P5)."""

    def __init__(
        self,
        backend,
        runtime,
        journal: TaskJournal | None = None,
        *,
        local_stop=None,
        pause_grace_s: float = 2.0,
        bindings: ActiveWriteBindings | None = None,
        origin: str | None = None,
        per_task_origins: bool = False,
    ):
        self.backend = backend
        self.runtime = runtime
        self.journal = journal
        # What the desktop app does on a local stop: release held input,
        # deny pending confirmations, clear queued commands. Injected, never
        # assumed: the public Session owns that path.
        self.local_stop = local_stop
        self.pause_grace_s = pause_grace_s
        # R2: which Brain session's MCP calls may write. The binding is set
        # here (the trusted submission path) and consumed by the loopback task
        # control entry; it is never taken from the model.
        self.bindings = bindings
        self.origin = origin
        # Opt-in per-task origins for bounded parallel execution. Off by
        # default: the single-task invariant (one active write task per Brain
        # session, refused before submit) is unchanged. When on, every task
        # gets its own unguessable task-session token and scoped origin; the
        # MCP call path must present that exact scoped origin (see
        # TaskControlServer.allow_task_origins) or its calls are refused.
        self.per_task_origins = bool(per_task_origins)
        self.states: dict[str, ControlState] = {}
        self._completion_waiters: dict[str, list[asyncio.Future]] = {}
        self._stop_interrupts: set[asyncio.Task] = set()
        # Optional trusted hook for resources owned outside the controller
        # (structured gateway subscriptions, scope fences); called when a task
        # enters a terminal state.
        self.on_terminal = None
        self.write_ready = None
        self.blank_lease = None

    # ------------------------------------------------------------------ start
    async def start(
        self,
        text: str,
        *,
        task_id: str | None = None,
        constraints: dict | None = None,
        title: str | None = None,
    ) -> dict:
        """Start a task: the backend owns the session, the runtime owns
        dispatch, the journal records the actions. ``title`` is the short
        user-facing label; ``text`` goes to the backend unchanged."""
        lease = self.blank_lease
        if lease is not None and (lease.phase != "submitting" or task_id != lease.context.task_id):
            raise OriginBusy("an isolated launch is awaiting the remainder of the command")
        # At most one active write task per Brain session. Refused before a
        # session is created, so a second concurrent task cannot leave an
        # orphan behind or steal the binding. The opt-in per-task-origin
        # mode keeps the same rule per task session: each started task gets
        # its own unguessable token, so two tasks never share one origin.
        if self.bindings is not None and self.origin is not None:
            if not self.per_task_origins and self.bindings.busy(self.origin):
                raise OriginBusy(f"the Brain session {self.origin} already has an active write task")
            if self.per_task_origins and self.bindings.binding(self.origin) is not None:
                raise OriginBusy(f"the Brain session {self.origin} has an unscoped active write task")
        submitted = await self.backend.submit(text, task_id=task_id)
        task_id = submitted["task_id"]
        state = ControlState(task_id, constraints=dict(constraints or {}))
        state.commit_intent = sensitive_target(title or text)
        state.title = " ".join((title or text).split())[:120]
        self.states[task_id] = state
        # The single submission path: the runtime binding follows the
        # session this start created, and an already-bound task is adopted,
        # never given a second session.
        self.runtime.adopt(task_id, submitted["session_id"], revision=0)
        if self.journal is not None:
            self.journal.bind_session(task_id, "opencode", submitted["session_id"], RUNNING, 0)
        if self.bindings is not None and self.origin is not None:
            if self.per_task_origins:
                token = secrets.token_urlsafe(18)
                try:
                    self.bindings.bind(self.origin, task_id, 0, task_session=token)
                except Exception:
                    self.states.pop(task_id, None)
                    raise
            else:
                self.bindings.bind(self.origin, task_id, 0)
        return self.snapshot(task_id)

    # ---------------------------------------------------------------- helpers
    def _state(self, task_id: str) -> ControlState:
        try:
            return self.states[task_id]
        except KeyError:
            raise KeyError(f"unknown task {task_id}") from None

    def snapshot(self, task_id: str) -> dict:
        return self._state(task_id).snapshot()

    def _set(self, state: ControlState, status: str) -> None:
        previous = state.status
        if previous in TERMINAL and status not in TERMINAL:
            return  # a late event never revives a finished task
        state.status = status
        state.updated_at = time.time()
        if status in TERMINAL:
            if previous not in TERMINAL:
                state.execution_epoch += 1
                state.pause_reasons.clear()
                state.finished_at = state.updated_at
            summary = {
                DONE: "Completed",
                FAILED: "Failed",
                CANCELLED: "Cancelled",
                STOPPED: "Stopped",
                UNKNOWN: "Result unknown",
            }.get(status, state.result_summary)
            if status == DONE and state.final_text.strip():
                summary = state.final_text.strip()[:400]
            state.result_summary = summary
        if state.errors:
            state.last_error = state.errors[-1]
        if status in TERMINAL and previous not in TERMINAL:
            if self.bindings is not None:
                # The task ended: its MCP origin has no active write task any
                # more, so late requests are refused instead of attaching to a
                # new task.
                self.bindings.release(state.task_id)
            if callable(self.on_terminal):
                try:
                    self.on_terminal(state.task_id)
                except Exception as exc:  # noqa: BLE001 - cleanup must not break control
                    state.errors.append(f"terminal cleanup: {exc}"[:200])
        try:
            self.runtime.update(state.task_id, state.revision, status="running" if status == RUNNING else status)
        except KeyError:
            pass
        for waiter in self._completion_waiters.pop(state.task_id, []):
            if not waiter.done():
                waiter.set_result(status)

    async def _wait_writer(self, task_id: str, timeout_s: float) -> bool:
        """True when no action of this task is in flight any more."""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout_s
        while self.runtime.active_writer == task_id:
            left = deadline - loop.time()
            if left <= 0:
                return False
            waiter = loop.create_future()
            self._completion_waiters.setdefault(task_id, []).append(waiter)
            try:
                await asyncio.wait_for(waiter, timeout=min(left, 0.2))
            except TimeoutError:
                pass
            finally:
                self._completion_waiters.get(task_id, [])[:] = [w for w in self._completion_waiters.get(task_id, []) if not w.done()]
        return True

    def _progress(self, state: ControlState) -> dict:
        """Verified facts from the journal: counts per operation, and the
        remaining count when the task said how many to do."""
        if self.journal is None:
            return {"verified": 0, "note": "no journal"}
        rows = self.journal.actions(state.task_id)
        verified = [r for r in rows if r["status"] == "verified"]
        succeeded = [r for r in rows if r["status"] == "succeeded"]
        writes = [r for r in verified if r["operation"].startswith("act:")]
        out: dict[str, Any] = {
            "verified": len(verified),
            "succeeded_unverified": len(succeeded),
            "actions": len(rows),
        }
        expected = state.constraints.get("count")
        if isinstance(expected, int) and expected > 0:
            out["remaining"] = max(0, expected - len(writes))
        return out

    def progress(self, task_id: str) -> dict:
        """Verified facts for one task (the same journal counts ``status``
        uses). A read-only public view for callers that must not reach into
        ``_progress``: the loopback entry builds the UI's status from it."""
        return self._progress(self._state(task_id))

    def task_origin(self, task_id: str) -> str | None:
        """The exact origin this task's MCP calls must present, or None.

        In the default mode this is the Brain session id. In per-task-origin
        mode it is the scoped origin bound at start; a caller that cannot
        deliver that exact origin to the task's MCP path must not treat the
        task as able to write."""
        if self.bindings is None:
            return None
        binding = self.bindings.binding_for_task(task_id)
        return binding.origin if binding is not None else None

    def _rebind(self, state: ControlState, revision: int) -> None:
        """Start a fresh write attempt for the task's existing origin."""
        if self.bindings is None or self.origin is None:
            return
        current = self.bindings.binding_for_task(state.task_id)
        if current is None:
            # No live binding to renew (the task never bound or already
            # released): never invent an unscoped origin as a fallback.
            return
        if current.task_session is not None:
            base = current.origin.rsplit(TASK_ORIGIN_SEP, 1)[0]
            self.bindings.bind(base, state.task_id, revision, task_session=current.task_session)
        else:
            self.bindings.bind(current.origin, state.task_id, revision)

    # ----------------------------------------------------------------- status
    async def status(self, task_id: str) -> dict:
        """Answer "where are we" from verified facts. Reads only: no new
        task, nothing submitted."""
        state = self._state(task_id)
        try:
            backend = await self.backend.status(task_id)
        except Exception as exc:  # noqa: BLE001 - the answer must still come back
            backend = {"status": "unreachable", "error": f"{type(exc).__name__}: {exc}"[:200]}
        return {
            "control": state.snapshot(),
            "progress": self._progress(state),
            "backend": backend,
            "note": "state to verify" if backend.get("status") in (UNKNOWN, "unreachable") else None,
        }

    # ---------------------------------------------------------- stop speaking
    async def stop_speaking(self, task_id: str) -> dict:
        """Stop the spoken reply; the task keeps running. The client clears
        its audio on the activity marker; this only records the intent."""
        state = self._state(task_id)
        return {"task_id": task_id, "speaking": False, "status": state.status}

    # ------------------------------------------------------------------ pause
    def hold(self, task_id: str, reason: str) -> int:
        """Withdraw a live attempt in this loop turn, before any callback or await."""
        state = self._state(task_id)
        if state.status in TERMINAL:
            raise ValueError("task finished")
        state.execution_epoch += 1
        state.pause_reasons.add(reason)
        if self.bindings is not None:
            self.bindings.freeze(task_id)
        if state.status == RUNNING:
            self._set(state, PAUSED)
        return state.execution_epoch

    def release_voice(self, task_id: str, epoch: int, *, restore: bool = False) -> bool:
        """A voice lease can remove only its own reason, never a user's hold."""
        state = self._state(task_id)
        if "voice" not in state.pause_reasons:
            return False
        state.pause_reasons.remove("voice")
        if state.execution_epoch != epoch or state.status != PAUSED or state.pause_reasons:
            return False
        if restore and state.plan_confirmed and self.runtime.active_writer != task_id:
            state.execution_epoch += 1
            self._set(state, RUNNING)
            self._rebind(state, state.revision)
        return True

    async def pause(self, task_id: str) -> dict:
        """Freeze dispatch at once; `pausing` until the action in flight is
        over or safely stopped; then `paused`."""
        state = self._state(task_id)
        if state.status in TERMINAL:
            return state.snapshot()
        # A v1.2 controller without hold negotiation resumes on an explicitly
        # applied revision. A bound runtime requires an explicit Resume.
        if self.write_ready is not None or state.pause_reasons:
            self.hold(task_id, "manual")
        self._set(state, PAUSING)
        if self.bindings is not None:
            # Withdraw the current attempt at once: a desktop request waiting
            # on the machine lease re-checks this binding before dispatch.
            self.bindings.freeze(task_id)
        if not await self._wait_writer(task_id, self.pause_grace_s):
            # Still acting after the grace period: a controlled interrupt of
            # the backend turn, then wait for the action to let go.
            try:
                await self.backend.interrupt(task_id)
            except Exception as exc:  # noqa: BLE001
                state.errors.append(f"interrupt: {exc}"[:200])
            await self._wait_writer(task_id, self.pause_grace_s)
        if self.runtime.active_writer == task_id:
            return state.snapshot()  # still pausing: never say paused early
        if state.status == PAUSING:
            self._set(state, PAUSED)
        return state.snapshot()

    # ------------------------------------------------------------------ update
    async def update(self, task_id: str, constraints: dict, reason: str) -> dict:
        """A modification: freeze, record, bump the revision, void the old
        queue, check the action in flight, steer. The task stays
        `updating` until ``confirm_plan`` accepts the new plan."""
        state = self._state(task_id)
        if state.status in TERMINAL:
            return state.snapshot()
        state.execution_epoch += 1
        self._set(state, UPDATING)
        state.constraints = {**state.constraints, **constraints}
        state.commit_intent = state.commit_intent or sensitive_target(reason)
        state.reason = reason[:200]
        state.plan_confirmed = False
        state.revision += 1
        if self.journal is not None:
            self.journal.add_revision(task_id, state.revision, state.constraints, reason)
        self.runtime.update(task_id, state.revision, status=UPDATING)
        if self.bindings is not None:
            # Freeze the old attempt while the plan is revised. No new binding
            # exists until the new plan is confirmed, so a request that was
            # queued for the old revision cannot be re-labelled as the new one.
            self.bindings.freeze(task_id)
        # The action in flight is checked; nothing new dispatches while frozen.
        revision = state.revision
        await self._wait_writer(task_id, self.pause_grace_s)
        if state.status != UPDATING or state.revision != revision:
            return state.snapshot()  # stop/cancel won while draining the writer
        try:
            steer = await self.backend.steer(task_id, reason or "the task constraints changed")
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"steer: {exc}"[:200])
            steer = {"applied": False, "status": "failed"}
        if state.status != UPDATING or state.revision != revision:
            return state.snapshot()
        state.steer = steer
        # A queued steer is pending, not applied; either way the plan still
        # has to be confirmed before the task runs again.
        return {**state.snapshot(), "steer": steer}

    async def confirm_plan(self, task_id: str, plan_ok: bool, *, note: str = "") -> dict:
        """The new plan was checked against the constraints (by the caller
        or a structured check). Only then does the task run again."""
        state = self._state(task_id)
        if state.status != UPDATING:
            return state.snapshot()
        state.plan_confirmed = bool(plan_ok)
        if plan_ok and self.write_ready and not self.write_ready(task_id):
            state.pause_reasons.add("target_changed")
        if plan_ok and not state.pause_reasons:
            self._set(state, RUNNING)
            # A confirmed new plan starts a fresh write attempt at the new
            # revision; the frozen attempt stays invalid. The task's existing
            # origin (scoped in per-task-origin mode) is kept.
            self._rebind(state, state.revision)
        else:
            # Not safe: stay frozen; the user is told and decides.
            if note and not plan_ok:
                state.errors.append(f"plan refused: {note}"[:200])
            self._set(state, PAUSED)
        return {**state.snapshot(), "plan_note": note}

    # ------------------------------------------------------------------ resume
    async def resume(self, task_id: str, *, target_ok: bool, last_action_ok: bool) -> dict:
        """Continue after a pause: the target and the last action are
        verified first. If either is wrong, nothing resumes."""
        state = self._state(task_id)
        if state.status not in (PAUSED, PAUSING):
            return state.snapshot()
        if (not target_ok or not last_action_ok or not state.plan_confirmed
                or "voice" in state.pause_reasons or self.runtime.active_writer == task_id):
            state.errors.append("resume refused: target or last action not verified")
            return {**state.snapshot(), "resumed": False}
        paused_revision = state.revision
        epoch = state.execution_epoch
        try:
            replan = getattr(self.backend, "resume_after_takeover", None)
            if "user_takeover" in state.pause_reasons and callable(replan):
                result = await replan(task_id)
            else:
                result = await self.backend.resume(task_id)
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"resume: {exc}"[:200])
            return {**state.snapshot(), "resumed": False}
        if state.status not in (PAUSED, PAUSING) or state.revision != paused_revision or state.execution_epoch != epoch:
            return {**state.snapshot(), "resumed": False}
        if isinstance(result, dict) and result.get("resumed") is False:
            # A busy session may still be processing the frozen attempt.
            # Never treat queued, terminal or unverifiable work as a new plan.
            return {**state.snapshot(), "resumed": False, "backend": result}
        if self.write_ready and not self.write_ready(task_id):
            return {**state.snapshot(), "resumed": False}
        state.pause_reasons.clear()
        state.execution_epoch += 1
        self._set(state, RUNNING)
        # Resume starts a new attempt at the current revision; the paused
        # attempt stays frozen so a delayed old request cannot write.
        revision = self.runtime.get(task_id).revision
        state.revision = max(state.revision, int(revision))
        self._rebind(state, state.revision)
        return {**state.snapshot(), "resumed": True, "backend": result}

    # ----------------------------------------------------------------- cancel
    async def cancel(self, task_id: str) -> dict:
        """Cancel the task. Done work is not undone; a completion that
        arrives later cannot reactivate it."""
        state = self._state(task_id)
        if state.status in TERMINAL:
            return state.snapshot()
        self._set(state, CANCELLED)
        try:
            await self.backend.interrupt(task_id)
        except Exception as exc:  # noqa: BLE001
            state.errors.append(f"cancel: {exc}"[:200])
        return state.snapshot()

    # ------------------------------------------------------------------- stop
    def freeze_stop(self, task_id: str) -> bool:
        """Revoke the write attempt synchronously. Only the winner interrupts."""
        state = self._state(task_id)
        if state.status in TERMINAL:
            return False
        self._set(state, STOPPED)
        return True

    async def interrupt_stopped(self, task_id: str) -> None:
        """Bound remote cleanup even if a backend ignores cancellation."""
        state = self._state(task_id)

        def reap(task):
            self._stop_interrupts.discard(task)
            if not task.cancelled() and task.exception() is not None:
                state.errors.append(f"stop: {task.exception()}"[:200])

        pending = asyncio.create_task(self.backend.interrupt(task_id))
        self._stop_interrupts.add(pending)
        pending.add_done_callback(reap)
        try:
            done, _ = await asyncio.wait({pending}, timeout=STOP_INTERRUPT_TIMEOUT_S)
            if not done:
                state.errors.append("stop: backend interruption unconfirmed")
        finally:
            if not pending.done():
                pending.cancel()

    async def stop(self, task_id: str, *, local: bool = True) -> dict:
        """Double Esc / global stop: the local stop first (input released,
        pending confirmations denied, new dispatch zero), then the backend
        session is interrupted. ``local=False`` is for a trusted local-stop
        wrapper that is already executing inside ``Session.stop``."""
        state = self._state(task_id)
        if not self.freeze_stop(task_id):
            return state.snapshot()
        if local and self.local_stop is not None:
            try:
                result = self.local_stop(task_id)
                if asyncio.iscoroutine(result):
                    await result
            except Exception as exc:  # noqa: BLE001
                state.errors.append(f"local stop: {exc}"[:200])
        await self.interrupt_stopped(task_id)
        return state.snapshot()

    # ------------------------------------------------------- backend progress
    async def on_event(self, task_id: str, event: NormalizedEvent) -> dict | None:
        """One backend event. A completion ends the task once; after a
        cancel or stop it is recorded and changes nothing."""
        state = self._state(task_id)
        if event.kind == "session.next.text.ended":
            data = event.data if isinstance(event.data, dict) else {}
            text = data.get("text")
            if isinstance(text, str) and text.strip():
                cleaned = " ".join("".join(ch for ch in text if ch.isprintable()).split())
                if cleaned:
                    state.final_text = cleaned[:400]
            return None
        if event.kind == IDLE:
            if state.status in TERMINAL:
                return {"ignored": True, "status": state.status}
            self._set(state, DONE)
            return {"done": True}
        if event.kind == ERROR:
            if state.status not in TERMINAL:
                self._set(state, FAILED)
            return {"failed": True}
        if event.kind == STEP_ENDED:
            finish = event.data.get("finish") if isinstance(event.data, dict) else None
            if finish == "tool-calls":
                return None
            if state.status in TERMINAL:
                return {"ignored": True, "status": state.status}
            self._set(state, DONE)
            return {"done": True}
        if event.kind == STEP_FAILED:
            if state.status not in TERMINAL:
                self._set(state, FAILED)
            return {"failed": True}
        if event.kind == UNKNOWN_EVENT:
            if state.status not in TERMINAL and state.status != UNKNOWN:
                self._set(state, UNKNOWN)
                state.result_summary = "Result unknown"
                return {"unknown": True}
        return None

    # --------------------------------------------------------------- shutdown
    async def shutdown(self) -> list[str]:
        """App exit: interrupt every unfinished task exactly once. Finished
        tasks keep their recorded end; a late event afterwards cannot revive
        them. The caller's local input is stopped before this runs."""
        stopped: list[str] = []
        for task_id, state in list(self.states.items()):
            if state.status in TERMINAL:
                continue
            await self.cancel(task_id)
            stopped.append(task_id)
        return stopped

    # ------------------------------------------------------------------ clear
    def forget(self, task_id: str) -> None:
        self.states.pop(task_id, None)
        if self.bindings is not None:
            self.bindings.release(task_id)
